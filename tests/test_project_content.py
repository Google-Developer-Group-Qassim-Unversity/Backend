"""What a member writes can never run on a visitor's page."""

import httpx
import pytest

from app.exceptions import ProjectRefused
from app.services import project_github
from app.services.project_content import EXCERPT_LENGTH, clean_readme, to_excerpt, to_html


@pytest.mark.parametrize(
    "attack",
    [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        "[x](javascript:alert(1))",
        "[x](JaVaScRiPt:alert(1))",
        "[x](data:text/html;base64,PHNjcmlwdD4=)",
        "[x](vbscript:x)",
        "![x](https://tracker.example/pixel.gif)",
        '```x" onmouseover="alert(1)\ncode\n```',
        "[x](https://a.example 'a\" onclick=\"alert(1)')",
        "<iframe src=https://evil.example></iframe>",
        "<a href='https://a.example' style='position:fixed'>x</a>",
    ],
)
def test_nothing_runs(attack):
    html = to_html(attack)
    for tag in ("<script", "<img", "<iframe", "<a href='", "<style"):
        assert tag not in html
    assert 'href="javascript' not in html.lower() and 'href="data' not in html and 'href="vb' not in html
    # Written out as text is fine; as an attribute it is not.
    import re

    for opened in re.findall(r"<[a-z][^>]*>", html):
        assert not re.search(r"\s(on\w+|style)=", re.sub(r'"[^"]*"', '""', opened)), opened


def test_what_members_write_comes_out_formatted():
    html = to_html(
        "# عنوان\n\nنص **مهم** و [رابط](https://a.example)\n\n```python\nprint('<b>')\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |"
    )
    assert '<h2 dir="auto">عنوان</h2>' in html
    assert '<a href="https://a.example" rel="nofollow noopener ugc">' in html
    assert '<pre dir="ltr"><code class="language-python">print(' in html and "&lt;b&gt;" in html
    assert "<table" in html


def test_the_excerpt_is_the_opening_text():
    assert to_excerpt("# عنوان\n\n```\ncode\n```\n\nأول **جملة** في `ESP32`.\n\nثانية") == "أول جملة في ESP32. ثانية"
    assert len(to_excerpt("كلمة " * 500)) <= EXCERPT_LENGTH + 3
    assert to_excerpt("") == ""


def test_a_readme_loses_its_html_and_pictures_but_not_its_code():
    readme = (
        '<p align="center"><img src="logo.png"></p>\n\n# Farm\n\n[![CI](https://a/b.svg)](https://a)\n![shot](s.png)\n'
        "<!-- note -->\nUse `List<int>` when x < 3.\n\n```html\n<div>kept</div>\n```\n"
    )
    clean = clean_readme(readme)
    assert "align" not in clean and "logo.png" not in clean and "b.svg" not in clean and "note" not in clean
    assert "`List<int>` when x < 3." in clean and "<div>kept</div>" in clean


def _github(monkeypatch, handler):
    real = httpx.Client
    monkeypatch.setattr(
        project_github.httpx, "Client", lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs)
    )


def test_a_repository_is_read_from_github_alone(monkeypatch):
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        if request.url.path.endswith("/readme"):
            return httpx.Response(200, text="# Farm\n\n<b>hi</b>")
        return httpx.Response(
            200, json={"html_url": "https://github.com/GDG/Farm", "private": False, "description": None}
        )

    _github(monkeypatch, handler)
    found = project_github.read("https://github.com/gdg/farm.git")
    assert (found.url, found.name, found.readme) == ("https://github.com/GDG/Farm", "Farm", "# Farm\n\nhi")
    assert set(asked) == {"api.github.com"}


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(404), "github_not_found"),
        (httpx.Response(200, json={"html_url": "https://github.com/a/b", "private": True}), "github_not_found"),
        (httpx.Response(403), "github_unavailable"),
        (httpx.Response(301, headers={"location": "http://169.254.169.254/"}), "github_unavailable"),
    ],
)
def test_a_repository_that_cannot_be_used(monkeypatch, response, code):
    _github(monkeypatch, lambda request: response)
    with pytest.raises(ProjectRefused) as refused:
        project_github.check("https://github.com/a/b")
    assert refused.value.code == code

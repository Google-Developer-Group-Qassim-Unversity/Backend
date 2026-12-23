"""Tests for magazines made from an uploaded PDF: the upload, its pages, and the magazine that shows them."""

import io

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import text

from app.DB.main import db_session
from app.services import magazine_files
from app.services.permissions.catalogue import Perm
from tests.access_doubles import ADMIN, StaffEverywhere
from tests.conftest import FAKE_ADMIN_CREDENTIALS, _as
from tests.r2_support import R2_ENV
from tests.utils import assert_2xx, assert_conflict, assert_forbidden, assert_not_found, assert_unprocessable

CDN = R2_ENV["R2_PUBLIC_URL"]

pytestmark = pytest.mark.usefixtures("r2_env")


@pytest.fixture(autouse=True)
def _as_admin():
    with _as(ADMIN, FAKE_ADMIN_CREDENTIALS):
        yield


def _pdf(pages: int = 3, size: tuple[int, int] = (595, 842)) -> bytes:
    document = pdfium.PdfDocument.new()
    for _ in range(pages):
        document.new_page(*size)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _upload(client: TestClient, content: bytes, name: str = "مجلة ديسمبر.pdf"):
    return client.post("/magazines/files", files={"file": (name, content, "application/pdf")})


def _details(**fields) -> dict:
    return {"title": "مجلة قوقل لشهر ديسمبر", "publish_date": "2026-12-23", **fields}


def test_an_uploaded_pdf_becomes_a_magazine(clerk_client: TestClient, client: TestClient, fake_r2):
    response = _upload(clerk_client, _pdf(pages=3))
    assert response.status_code == 202, response.text
    file = response.json()
    assert (file["status"], file["page_count"], file["pages_ready"]) == ("processing", 3, 0)
    assert (file["page_width"], file["page_height"]) == (1600, 2264)

    # TestClient runs the background task before it returns, so the pages are done.
    file = clerk_client.get(f"/magazines/files/{file['id']}").json()
    base = f"{CDN}/magazines/{file['id']}"
    assert (file["status"], file["pages_ready"]) == ("ready", 3)
    assert file["page_images"] == [f"{base}/page-00{n}.webp" for n in (1, 2, 3)]
    assert file["thumbnails"] == [f"{base}/thumb-00{n}.webp" for n in (1, 2, 3)]

    stored = fake_r2.get_object(Bucket=R2_ENV["R2_BUCKET_NAME"], Key=f"magazines/{file['id']}/page-003.webp")
    assert Image.open(io.BytesIO(stored["Body"].read())).size == (1600, 2264)
    pdf = fake_r2.get_object(Bucket=R2_ENV["R2_BUCKET_NAME"], Key=f"magazines/{file['id']}/magazine.pdf")
    assert pdf["ContentType"] == "application/pdf"
    assert pdf["ContentDisposition"].startswith("attachment;")

    created = clerk_client.post("/magazines", json=_details(file_id=file["id"]))
    assert created.status_code == 201, created.text
    magazine = client.get(f"/magazines/{created.json()['slug']}").json()
    assert magazine["pages"] == 3
    assert magazine["pdf_url"] == magazine["download_url"] == f"{base}/magazine.pdf"
    assert (magazine["cover_page"], magazine["cover_image"]) == (1, f"{base}/page-001.webp")
    assert magazine["file"]["page_images"] == file["page_images"]


def test_the_cover_and_the_pdf_can_be_changed_later(clerk_client: TestClient, fake_r2):
    first = _upload(clerk_client, _pdf(pages=3)).json()["id"]
    second = _upload(clerk_client, _pdf(pages=2)).json()["id"]
    magazine = clerk_client.post("/magazines", json=_details(file_id=first, cover_page=2)).json()
    url = f"/magazines/{magazine['id']}"
    assert magazine["cover_image"].endswith(f"{first}/page-002.webp")

    moved = clerk_client.patch(url, json={"cover_page": 3}).json()
    assert moved["cover_image"].endswith(f"{first}/page-003.webp")
    beyond = clerk_client.patch(url, json={"cover_page": 4})
    assert_unprocessable(beyond)
    assert beyond.json()["code"] == "no_such_page"

    assert moved["file"]["direction"] == "rtl"
    assert clerk_client.patch(url, json={"direction": "ltr"}).json()["file"]["direction"] == "ltr"

    replaced = clerk_client.patch(url, json={"file_id": second}).json()
    assert (replaced["file"]["id"], replaced["pages"], replaced["cover_page"]) == (second, 2, 1)
    assert second in replaced["pdf_url"] and second in replaced["cover_image"]

    # Sending the same links back, as the older Admin form does, keeps the uploaded PDF.
    same = {key: replaced[key] for key in ("pdf_url", "download_url", "cover_image", "pages")}
    assert clerk_client.patch(url, json=same).json()["file"]["id"] == second
    # A different link replaces it.
    linked = clerk_client.patch(url, json={"pdf_url": "https://heyzine.com/flip-book/x.html"}).json()
    assert (linked["file"], linked["cover_page"]) == (None, None)

    assert_2xx(clerk_client.delete(url))


@pytest.mark.parametrize(("content", "code"), [(b"GIF89a, not a PDF", "not_a_pdf"), (b"", "not_a_pdf")])
def test_a_file_that_is_not_a_pdf_is_refused(clerk_client: TestClient, fake_r2, content, code):
    response = _upload(clerk_client, content)
    assert_unprocessable(response)
    assert response.json()["code"] == code


def test_limits_are_refused_with_their_own_code(clerk_client: TestClient, fake_r2, monkeypatch):
    monkeypatch.setattr(magazine_files, "MAX_PAGES", 2)
    too_long = _upload(clerk_client, _pdf(pages=3))
    assert_unprocessable(too_long)
    assert too_long.json()["code"] == "too_many_pages"

    monkeypatch.setattr(magazine_files, "MAX_FILE_SIZE_BYTES", 10)
    too_large = _upload(clerk_client, _pdf())
    assert (too_large.status_code, too_large.json()["code"]) == (413, "file_too_large")


def test_a_failed_file_says_so_and_cannot_be_published(clerk_client: TestClient, fake_r2, monkeypatch):
    def broken(*_args):
        raise RuntimeError("storage is down")

    monkeypatch.setattr(magazine_files, "_render_and_store", broken)
    file_id = _upload(clerk_client, _pdf()).json()["id"]
    assert clerk_client.get(f"/magazines/files/{file_id}").json()["status"] == "failed"
    refused = clerk_client.post("/magazines", json=_details(file_id=file_id))
    assert_conflict(refused)
    assert refused.json()["code"] == "file_not_ready"


def test_a_file_nothing_works_on_any_more_reads_as_failed(clerk_client: TestClient, fake_r2, monkeypatch):
    monkeypatch.setattr(magazine_files, "process", lambda *_args: None)
    file_id = _upload(clerk_client, _pdf()).json()["id"]
    assert clerk_client.get(f"/magazines/files/{file_id}").json()["status"] == "processing"
    with db_session() as session:
        session.execute(
            text("UPDATE magazine_files SET updated_at = NOW() - INTERVAL 10 MINUTE WHERE id = :id"), {"id": file_id}
        )
        session.commit()
    assert clerk_client.get(f"/magazines/files/{file_id}").json()["status"] == "failed"


def test_a_magazine_needs_a_file_or_its_links_but_not_both(clerk_client: TestClient):
    links = {"pdf_url": "https://example.com/a.pdf", "cover_image": "https://example.com/a.png", "pages": 4}
    assert_unprocessable(clerk_client.post("/magazines", json=_details()))
    assert_unprocessable(clerk_client.post("/magazines", json=_details(file_id="x", **links)))
    assert_unprocessable(clerk_client.post("/magazines", json=_details(cover_page=2, **links)))
    assert_not_found(clerk_client.post("/magazines", json=_details(file_id="nope")))
    assert_not_found(clerk_client.get("/magazines/files/nope"))


def test_uploading_needs_the_magazines_permission(clerk_client: TestClient, fake_r2):
    with _as(StaffEverywhere(granted=frozenset()), FAKE_ADMIN_CREDENTIALS):
        assert_forbidden(_upload(clerk_client, _pdf()))
        assert_forbidden(clerk_client.get("/magazines/files/x"))
    with _as(StaffEverywhere(granted=frozenset({Perm.MAGAZINES_MANAGE})), FAKE_ADMIN_CREDENTIALS):
        assert _upload(clerk_client, _pdf()).status_code == 202

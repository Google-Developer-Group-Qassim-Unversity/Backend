"""Public GitHub repositories as a project's source.

Only the owner and repository names are taken from what a member typed. The
request always goes to ``api.github.com``, so an address can't point this server
anywhere else.
"""

import logging
import re
from dataclasses import dataclass

import httpx

from app.config import config
from app.exceptions import ProjectRefused
from app.services.project_content import clean_readme

logger = logging.getLogger(__name__)

API = "https://api.github.com"
MAX_README_BYTES = 1024 * 1024
_REPOSITORY = re.compile(
    r"https://(?:www\.)?github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?"
)


@dataclass(frozen=True)
class Repository:
    url: str
    name: str
    description: str
    readme: str


def _parse(address: str) -> tuple[str, str]:
    match = _REPOSITORY.fullmatch(address.strip())
    if match is None or set(match[2]) <= {"."}:
        raise ProjectRefused("github_url_invalid", "Use a repository address: https://github.com/owner/name", 422)
    return match[1], match[2]


def _get(client: httpx.Client, path: str, accept: str) -> bytes | None:
    """The body, at most ``MAX_README_BYTES`` of it, or None when GitHub has nothing there."""
    headers = {"Accept": accept, "User-Agent": "project-gallery", "X-GitHub-Api-Version": "2022-11-28"}
    if config.GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {config.GITHUB_TOKEN}"
    url = f"{API}{path}"
    try:
        # A renamed repository answers with one redirect, to its id on the same host.
        for _ in range(2):
            with client.stream("GET", url, headers=headers) as response:
                if response.status_code == 404:
                    return None
                if response.is_redirect:
                    url = str(response.headers.get("location", ""))
                    if not url.startswith(f"{API}/"):
                        break
                    continue
                response.raise_for_status()
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) >= MAX_README_BYTES:
                        break
                return body[:MAX_README_BYTES]
    except httpx.HTTPError as error:
        logger.warning("GitHub did not answer for a project: %s", type(error).__name__)
        raise ProjectRefused("github_unavailable", "GitHub did not answer. Try again in a while.", 502) from error
    raise ProjectRefused("github_unavailable", "GitHub did not answer. Try again in a while.", 502)


def _look_up(client: httpx.Client, address: str) -> dict:
    owner, name = _parse(address)
    body = _get(client, f"/repos/{owner}/{name}", "application/vnd.github+json")
    try:
        found = httpx.Response(200, content=body).json() if body else None
    except ValueError as error:
        raise ProjectRefused("github_unavailable", "GitHub did not answer. Try again in a while.", 502) from error
    # A token could see more than the public can.
    if not isinstance(found, dict) or found.get("private") is not False:
        raise ProjectRefused("github_not_found", "There is no public repository at that address", 422)
    return found


def check(address: str) -> str:
    """The repository's own address, once GitHub confirms it is there."""
    with httpx.Client(timeout=8) as client:
        owner, name = _parse(_look_up(client, address)["html_url"])
    return f"https://github.com/{owner}/{name}"


def read(address: str) -> Repository:
    with httpx.Client(timeout=8) as client:
        found = _look_up(client, address)
        owner, name = _parse(found["html_url"])
        readme = _get(client, f"/repos/{owner}/{name}/readme", "application/vnd.github.raw+json")
    return Repository(
        url=f"https://github.com/{owner}/{name}",
        name=name,
        description=str(found.get("description") or "")[:300],
        readme=clean_readme((readme or b"").decode("utf-8", errors="replace").replace("\x00", "")),
    )

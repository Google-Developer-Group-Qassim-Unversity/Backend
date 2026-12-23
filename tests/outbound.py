"""Record the outbound HTTP requests and in-process emails this service sends.

The backend talks to neighbour services over HTTP (the leaderboard app cache
reset, Clerk, Notion, Google Calendar/Meet) and sends emails in-process through
``app/services/email_delivery.py``.

This intercepts at the httpx transport and at ``email_delivery._dispatch`` so
every real HTTP request and MIME ``EmailMessage`` is captured and can be
asserted on without hitting any real external service or SMTP/SES server.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from email.message import EmailMessage
import json
from typing import Any

import httpx


@dataclass
class SentEmail:
    """One MIME email captured at ``email_delivery._dispatch``."""

    provider: str
    from_address: str | None
    sender: str
    to: list[str]
    bcc: list[str]
    subject: str
    html: str
    text: str
    attachments: list[tuple[str, str, bytes]]
    message: EmailMessage

    @property
    def recipients(self) -> list[str]:
        return self.bcc if self.bcc else self.to


def _split_addrs(header: str | None) -> list[str]:
    if not header:
        return []
    return [addr.strip() for addr in header.split(",") if addr.strip()]


def _extract_email(msg: EmailMessage, provider, from_address) -> SentEmail:
    html_part = ""
    text_part = ""
    attachments: list[tuple[str, str, bytes]] = []
    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            disp = part.get_content_disposition()
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True) or b""
            if disp == "attachment":
                attachments.append((part.get_filename() or "", ctype, payload))
            elif ctype == "text/html":
                html_part = payload.decode("utf-8", errors="replace").rstrip("\r\n")
            elif ctype == "text/plain":
                text_part = payload.decode("utf-8", errors="replace").rstrip("\r\n")
    else:
        payload = msg.get_payload(decode=True) or b""
        if msg.get_content_type() == "text/html":
            html_part = payload.decode("utf-8", errors="replace").rstrip("\r\n")
        else:
            text_part = payload.decode("utf-8", errors="replace").rstrip("\r\n")
    return SentEmail(
        provider=provider.value if hasattr(provider, "value") else str(provider),
        from_address=from_address.value
        if from_address is not None and hasattr(from_address, "value")
        else from_address,
        sender=str(msg.get("From") or ""),
        to=_split_addrs(msg.get("To")),
        bcc=_split_addrs(msg.get("Bcc")),
        subject=str(msg.get("Subject") or ""),
        html=html_part,
        text=text_part,
        attachments=attachments,
        message=msg,
    )


@dataclass
class RecordedRequest:
    """One outbound request, captured before it left the process."""

    method: str
    url: httpx.URL
    headers: httpx.Headers
    content: bytes

    @property
    def path(self) -> str:
        return self.url.path

    @property
    def params(self) -> httpx.QueryParams:
        """Query parameters. Use ``params.get_list(name)`` for repeated keys -
        ``emails`` is sent once per recipient."""
        return self.url.params

    @property
    def text(self) -> str:
        return self.content.decode()

    @property
    def json(self) -> Any:
        return json.loads(self.content)

    def __repr__(self) -> str:  # shows up in failure output, so make it readable
        return f"<{self.method} {self.url}>"


@dataclass
class _Stub:
    status_code: int = 200
    json_body: Any = None
    content: bytes | None = None
    exc: Exception | None = None


@dataclass
class OutboundRecorder:
    """Records every outbound request and answers it with a canned response.

    Assert with :meth:`to` / :meth:`one`; override a response with
    :meth:`stub` when the test is about what happens when a neighbour fails.
    """

    calls: list[RecordedRequest] = field(default_factory=list)
    emails: list[SentEmail] = field(default_factory=list)
    _stubs: dict[str, _Stub] = field(default_factory=dict)
    # (method, path) -> stub, for a path that answers several methods differently.
    _method_stubs: dict[tuple[str, str], _Stub] = field(default_factory=dict)
    _email_error: Exception | None = None

    def fail_emails(self, exc: Exception) -> None:
        self._email_error = exc

    def record_email(self, msg: EmailMessage, provider: Any, from_address: Any, *, log_label: str) -> None:
        if self._email_error is not None:
            raise self._email_error
        self.emails.append(_extract_email(msg, provider, from_address))

    def one_email(self) -> SentEmail:
        assert len(self.emails) == 1, f"Expected 1 sent email, got {len(self.emails)}: {self.emails}"
        return self.emails[0]

    # ---------- inspection ----------

    def to(self, path: str) -> list[RecordedRequest]:
        """Every recorded request to ``path``, in order."""
        return [call for call in self.calls if call.path == path]

    def one(self, path: str) -> RecordedRequest:
        """The single recorded request to ``path``; fails if there isn't exactly one."""
        matches = self.to(path)
        assert len(matches) == 1, "\n".join(
            [
                "\nAssertion failed:",
                f"\tExpected: exactly one outbound request to {path}",
                f"\tActual:   {len(matches)}",
                f"\tAll outbound requests: {self.calls or '(none)'}",
            ]
        )
        return matches[0]

    @property
    def paths(self) -> list[str]:
        return [call.path for call in self.calls]

    # ---------- stubbing ----------

    def stub(
        self,
        path: str,
        *,
        method: str | None = None,
        status_code: int = 200,
        json: Any = None,
        content: bytes | None = None,
        exc: Exception | None = None,
    ) -> None:
        """Answer ``path`` with something other than the default.

        ``method`` limits the stub to one HTTP method, for a path that serves
        several (Clerk's ``/v1/users/<id>`` is read and deleted), and wins over
        a stub for every method. ``exc`` raises instead of responding, for the
        connection-failure paths ``email_gateway`` maps onto ``ServiceUnavailable``.
        """
        stub = _Stub(status_code=status_code, json_body=json, content=content, exc=exc)
        if method is None:
            self._stubs[path] = stub
        else:
            self._method_stubs[(method.upper(), path)] = stub

    # ---------- transport ----------

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(
            RecordedRequest(method=request.method, url=request.url, headers=request.headers, content=request.content)
        )

        stub = self._method_stubs.get((request.method, request.url.path)) or self._stubs.get(request.url.path)
        if stub is None:
            return _default_response(request)
        if stub.exc is not None:
            raise stub.exc
        if stub.content is not None:
            return httpx.Response(stub.status_code, content=stub.content)
        return httpx.Response(stub.status_code, json=stub.json_body)


def _body(request: httpx.Request) -> dict:
    try:
        return json.loads(request.content or b"{}")
    except json.JSONDecodeError:
        return {}


def _default_response(request: httpx.Request) -> httpx.Response:
    """What external HTTP services return."""
    path = request.url.path

    # the leaderboard app: app/api/revalidate/route.ts
    if path == "/api/revalidate":
        return httpx.Response(200, json={"revalidated": True})

    # Clerk's Backend API (app/services/clerk_api.py), for the member app's account routes.
    if request.url.host == "api.clerk.com":
        return _clerk_response(request)

    # Notion (app/services/notion_client.py): the design team's board.
    if request.url.host == "api.notion.com":
        return _notion_response(request)

    # Google (app/services/google_meet.py): Meet links, as the meetings account on its own calendar.
    if request.url.host in ("oauth2.googleapis.com", "meet.googleapis.com") or (
        request.url.host == "www.googleapis.com" and f"/calendars/{MEET_CALENDAR_ID}/" in path
    ):
        return _google_meet_response(request)

    # Google Calendar (app/services/google_calendar.py): the team's calendar.
    if request.url.host == "www.googleapis.com" and path.startswith("/calendar/v3/"):
        return _calendar_response(request)

    raise AssertionError(
        f"Unstubbed outbound request: {request.method} {request.url}\n"
        "Add it to tests/outbound.py:_default_response with the response the real "
        "service returns, or stub it in the test with outbound.stub(...)."
    )


def _clerk_response(request: httpx.Request) -> httpx.Response:
    """Clerk's answers to a metadata merge and a user delete. Reading a user has no
    default: a test stubs ``/v1/users/<id>`` with the user it is about."""
    path = request.url.path
    parts = path.split("/")  # ["", "v1", "users", "<id>", ...]
    if request.method == "PATCH" and len(parts) == 5 and parts[2] == "users" and parts[4] == "metadata":
        return httpx.Response(
            200, json={"object": "user", "id": parts[3], "public_metadata": _body(request).get("public_metadata", {})}
        )
    if request.method == "DELETE" and len(parts) == 4 and parts[2] == "users":
        return httpx.Response(200, json={"object": "user", "id": parts[3], "deleted": True})
    raise AssertionError(f"Unstubbed Clerk call: {request.method} {request.url} - stub it with outbound.stub(...)")


NOTION_PAGE_ID = "11111111-2222-3333-4444-555555555555"
NOTION_PAGE_URL = "https://www.notion.so/Intro-to-ML-11111111222233334444555555555555"


def _notion_response(request: httpx.Request) -> httpx.Response:
    """The shapes Notion's public API (version 2022-06-28) answers with, as far as the sync reads them."""
    path = request.url.path
    if request.method == "GET" and path.startswith("/v1/databases/"):
        return httpx.Response(200, json={"object": "database", "properties": {"Name": {"type": "title"}}})
    if request.method == "PATCH" and path.startswith("/v1/databases/"):
        return httpx.Response(200, json={"object": "database"})
    if request.method == "POST" and path == "/v1/pages":
        return httpx.Response(200, json={"object": "page", "id": NOTION_PAGE_ID, "url": NOTION_PAGE_URL})
    if request.method == "PATCH" and path.startswith("/v1/pages/"):
        return httpx.Response(200, json={"object": "page", "id": path.rsplit("/", 1)[1]})
    if request.method == "GET" and path.endswith("/children"):
        return httpx.Response(
            200,
            json={
                "results": [
                    {"id": "block-ours", "type": "synced_block", "synced_block": {"synced_from": None}},
                    {"id": "block-theirs", "type": "paragraph", "paragraph": {"rich_text": []}},
                ],
                "has_more": False,
            },
        )
    if request.method == "PATCH" and path.endswith("/children"):
        return httpx.Response(200, json={"results": []})
    if request.method == "DELETE" and path.startswith("/v1/blocks/"):
        return httpx.Response(200, json={"object": "block", "archived": True})
    raise AssertionError(f"Unexpected Notion call: {request.method} {request.url}")


def _calendar_response(request: httpx.Request) -> httpx.Response:
    """Google Calendar v3 as the sync reads it: a write echoes the entry back, a delete has no body."""
    if request.method in ("PUT", "POST") and "/events" in request.url.path:
        body = _body(request)
        return httpx.Response(200, json={"kind": "calendar#event", "id": request.url.path.rsplit("/", 1)[1], **body})
    if request.method == "DELETE" and "/events/" in request.url.path:
        return httpx.Response(204)
    raise AssertionError(f"Unexpected Google Calendar call: {request.method} {request.url}")


# The meetings account's calendar in the tests; the team's calendar (``_calendar_response``) is any other id.
MEET_CALENDAR_ID = "c_meet@group.calendar.google.com"
MEET_EVENT_ID = "5kq3v0a7l9m2b1c8d4e6f0g2h4"
MEET_CODE = "abc-mnop-xyz"
MEET_URL = f"https://meet.google.com/{MEET_CODE}"
MEET_CALENDAR_URL = "https://www.google.com/calendar/event?eid=NWtxM3Yw"


def _google_meet_response(request: httpx.Request) -> httpx.Response:
    """What Google's OAuth, Calendar v3 and Meet v2 endpoints answer, as far as ``google_meet`` reads them."""
    path = request.url.path
    if request.url.host == "oauth2.googleapis.com" and path == "/token":
        return httpx.Response(200, json={"access_token": "ya29.test", "expires_in": 3599, "token_type": "Bearer"})
    if request.url.host == "www.googleapis.com" and "/calendar/v3/calendars/" in path:
        if request.method == "POST":
            body = _body(request)
            return httpx.Response(
                200,
                json={
                    "id": MEET_EVENT_ID,
                    "status": "confirmed",
                    "htmlLink": MEET_CALENDAR_URL,
                    "hangoutLink": MEET_URL,
                    "conferenceData": {
                        "conferenceId": MEET_CODE,
                        "entryPoints": [
                            {"entryPointType": "video", "uri": MEET_URL, "label": f"meet.google.com/{MEET_CODE}"}
                        ],
                    },
                    "start": body.get("start"),
                    "end": body.get("end"),
                },
            )
        if request.method == "PATCH":
            return httpx.Response(200, json={"id": path.rsplit("/", 1)[1], "status": "confirmed"})
        if request.method == "DELETE":
            return httpx.Response(204)
    if request.url.host == "meet.googleapis.com":
        if request.method == "GET" and path.startswith("/v2/spaces/"):
            return httpx.Response(
                200, json={"name": "spaces/jQCFfuBOdN5z", "meetingUri": MEET_URL, "meetingCode": MEET_CODE}
            )
        if request.method == "POST" and path.startswith("/v2/spaces/") and path.endswith("/members"):
            body = json.loads(request.content or b"{}")
            return httpx.Response(
                200,
                json={
                    "name": "spaces/jQCFfuBOdN5z/members/member-1",
                    "email": body.get("email"),
                    "role": body.get("role"),
                },
            )
        if request.method == "PATCH" and path.startswith("/v2/spaces/"):
            return httpx.Response(200, json={"name": "spaces/jQCFfuBOdN5z"})
    raise AssertionError(f"Unexpected Google call: {request.method} {request.url}")

"""Tests for Row 15: event report and photo upload for Media."""

from io import BytesIO

from app.services.permissions.catalogue import Perm
from tests.factories import make_create_event_payload


def test_media_and_event_editors_can_upload_reports_and_photos(club, seed_refs, r2_env, fake_r2):
    # Create an AI event as super admin.
    admin = club.super_admin(club.person())
    ai = club.department("AI")
    media = club.department("Media")
    media_leader = club.join(club.person(), media, "leader")
    other_dept = club.department("Cyber")
    other_leader = club.join(club.person(), other_dept, "leader")
    plain_member = club.join(club.person(), other_dept)

    club.sign_in(admin)
    event_resp = club.client.post("/events/", json=make_create_event_payload(seed_refs=seed_refs, department_id=ai.id))
    assert event_resp.status_code == 201, event_resp.text
    event_id = event_resp.json()["id"]

    # Unauthorized department leader without events.edit on AI or events.media_upload -> 403.
    club.sign_in(other_leader)
    denied = club.client.post(
        "/upload/event-media/",
        params={"event_id": event_id, "kind": "report"},
        files={"file": ("summary.pdf", BytesIO(b"%PDF-1.4 sample"), "application/pdf")},
    )
    assert denied.status_code == 403

    # Media leader holds events.media_upload via TEAM_PERMISSIONS and can upload a report (unpublished by default).
    club.sign_in(media_leader)
    report_resp = club.client.post(
        "/upload/event-media/",
        params={"event_id": event_id, "kind": "report"},
        files={"file": ("Event_Report.pdf", BytesIO(b"%PDF-1.4 report bytes"), "application/pdf")},
    )
    assert report_resp.status_code == 201, report_resp.text
    report = report_resp.json()
    assert report["kind"] == "report"
    assert report["label"] == "Event Report"
    assert report["published"] is False
    assert f"event-reports/event-{event_id}/" in report["url"]

    # Media leader can upload a photo (and optionally mark it published).
    photo_resp = club.client.post(
        "/upload/event-media/",
        params={"event_id": event_id, "kind": "photo", "label": "Opening Keynote", "published": True},
        files={"file": ("keynote.png", BytesIO(b"\x89PNG\r\n\x1a\nfake"), "image/png")},
    )
    assert photo_resp.status_code == 201, photo_resp.text
    photo = photo_resp.json()
    assert photo["kind"] == "photo"
    assert photo["label"] == "Opening Keynote"
    assert photo["published"] is True
    assert f"event-photos/event-{event_id}/" in photo["url"]

    # Admin details sees both; public GET /events/{id} only sees published links.
    details = club.client.get(f"/events/{event_id}/details").json()
    assert {l["id"] for l in details["content_links"]} == {report["id"], photo["id"]}

    public_event = club.client.get(f"/events/{event_id}").json()
    assert [l["id"] for l in public_event["content_links"]] == [photo["id"]]

    # Wrong file type is rejected with 422.
    bad_photo = club.client.post(
        "/upload/event-media/",
        params={"event_id": event_id, "kind": "photo"},
        files={"file": ("script.pdf", BytesIO(b"%PDF-1.4"), "application/pdf")},
    )
    assert bad_photo.status_code == 422

    bad_report = club.client.post(
        "/upload/event-media/",
        params={"event_id": event_id, "kind": "report"},
        files={"file": ("pic.png", BytesIO(b"\x89PNG"), "image/png")},
    )
    assert bad_report.status_code == 422

    # Media leader can edit/delete report/photo links via /content-links, but cannot touch slides links.
    renamed = club.client.put(
        f"/events/{event_id}/content-links/{report['id']}", json={"label": "Final Report", "published": True}
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["label"] == "Final Report"

    no_slides = club.client.post(
        f"/events/{event_id}/content-links",
        json={"label": "Sneaky Slides", "url": "https://example.com/slides", "kind": "slides"},
    )
    assert no_slides.status_code == 403

    # Super admin creates a slides link; Media leader cannot edit or delete it.
    club.sign_in(admin)
    slide = club.client.post(
        f"/events/{event_id}/content-links", json={"label": "Deck", "url": "https://example.com/deck", "kind": "slides"}
    ).json()
    club.sign_in(media_leader)
    assert (
        club.client.put(f"/events/{event_id}/content-links/{slide['id']}", json={"label": "Hijacked"}).status_code
        == 403
    )
    assert club.client.delete(f"/events/{event_id}/content-links/{slide['id']}").status_code == 403

    # Media leader CAN delete their own photo link.
    assert club.client.delete(f"/events/{event_id}/content-links/{photo['id']}").status_code == 200

    # Granting events.media_upload to a plain member lets them upload photos too.
    club.sign_in(plain_member)
    assert (
        club.client.post(
            "/upload/event-media/",
            params={"event_id": event_id, "kind": "photo"},
            files={"file": ("shot.webp", BytesIO(b"RIFFwebp"), "image/webp")},
        ).status_code
        == 403
    )

    club.grant(plain_member, other_dept, Perm.EVENTS_MEDIA_UPLOAD, by=media_leader)
    granted_ok = club.client.post(
        "/upload/event-media/",
        params={"event_id": event_id, "kind": "photo"},
        files={"file": ("shot.webp", BytesIO(b"RIFFwebp"), "image/webp")},
    )
    assert granted_ok.status_code == 201, granted_ok.text

"""Tests for magazines CRUD, visibility, seeding, and permissions (GDG-23)."""

from fastapi.testclient import TestClient

from app.services.permissions.catalogue import Perm
from tests.access_doubles import ADMIN, StaffEverywhere
from tests.conftest import FAKE_ADMIN_CREDENTIALS, _as
from tests.utils import assert_2xx, assert_conflict, assert_forbidden, assert_not_found


def test_seeded_magazines_are_listed_newest_first_and_resolvable_by_slug(client: TestClient):
    resp = client.get("/magazines")
    assert_2xx(resp)
    slugs = [m["slug"] for m in resp.json()]
    assert slugs == ["gdg-volume-6", "gdg-volume-3", "gdg-volume-2", "gdg-volume-1"]

    by_slug = client.get("/magazines/gdg-volume-1")
    assert_2xx(by_slug)
    mag = by_slug.json()
    assert mag["title"] == "مجلة قوقل لشهر سبتمبر 2025"
    assert mag["pages"] == 8
    assert mag["is_hidden"] is False
    assert (
        mag["download_url"] == "https://cdnm.heyzine.com/files/uploaded/v3/4717de5304387ca163598b0fd1dbe640f160190f.pdf"
    )

    by_id = client.get(f"/magazines/{mag['id']}")
    assert_2xx(by_id)
    assert by_id.json()["slug"] == "gdg-volume-1"

    # Non-ASCII identifier returns 404 (never a MySQL ascii_bin collation error)
    assert_not_found(client.get("/magazines/مجلة"))


def test_create_hide_unhide_update_and_delete_magazine(clerk_client: TestClient, client: TestClient):
    with _as(ADMIN, FAKE_ADMIN_CREDENTIALS):
        create_resp = clerk_client.post(
            "/magazines",
            json={
                "slug": "gdg-volume-7",
                "title": "GDG Qassim Vol 7",
                "description": "Winter issue",
                "pdf_url": "https://example.com/vol7.pdf",
                "download_url": "https://example.com/vol7-download.pdf",
                "cover_image": "https://example.com/vol7.png",
                "publish_date": "2026-12-20",
                "pages": 20,
                "is_hidden": True,
            },
        )
        assert create_resp.status_code == 201
        created = create_resp.json()
        assert created["slug"] == "gdg-volume-7"
        assert created["is_hidden"] is True
        assert created["download_url"] == "https://example.com/vol7-download.pdf"

        # Duplicate slug returns 409
        dup = clerk_client.post(
            "/magazines",
            json={
                "slug": "gdg-volume-7",
                "title": "Duplicate",
                "pdf_url": "https://example.com/dup.pdf",
                "cover_image": "https://example.com/dup.png",
                "publish_date": "2026-12-21",
                "pages": 4,
            },
        )
        assert_conflict(dup)

        # Staff with magazines.manage sees it via include_hidden=true and direct get
        admin_slugs = [m["slug"] for m in clerk_client.get("/magazines?include_hidden=true").json()]
        assert "gdg-volume-7" in admin_slugs
        assert_2xx(clerk_client.get("/magazines/gdg-volume-7"))

    # Hidden magazine is excluded from public / non-staff reads
    public_slugs = [m["slug"] for m in client.get("/magazines").json()]
    assert "gdg-volume-7" not in public_slugs
    assert_not_found(client.get("/magazines/gdg-volume-7"))
    assert_forbidden(client.get("/magazines?include_hidden=true"))

    # Unhide & edit title
    with _as(ADMIN, FAKE_ADMIN_CREDENTIALS):
        patch_resp = clerk_client.patch(
            f"/magazines/{created['id']}",
            json={"is_hidden": False, "title": "GDG Qassim Vol 7 Updated", "pages": 24, "download_url": None},
        )
        assert_2xx(patch_resp)
        assert patch_resp.json()["is_hidden"] is False
        assert patch_resp.json()["title"] == "GDG Qassim Vol 7 Updated"
        assert patch_resp.json()["pages"] == 24
        assert patch_resp.json()["download_url"] is None

        # Invalid download_url scheme returns 422
        bad = clerk_client.patch(f"/magazines/{created['id']}", json={"download_url": "javascript:alert(1)"})
        assert bad.status_code == 422

    # Now visible to public
    assert "gdg-volume-7" in [m["slug"] for m in client.get("/magazines").json()]

    # Delete
    with _as(ADMIN, FAKE_ADMIN_CREDENTIALS):
        assert_2xx(clerk_client.delete(f"/magazines/{created['id']}"))
        assert_not_found(clerk_client.get(f"/magazines/{created['id']}"))


def test_magazines_write_requires_permission(clerk_client: TestClient):
    payload = {
        "title": "مجلة جديدة",
        "pdf_url": "https://example.com/new.pdf",
        "cover_image": "https://example.com/new.png",
        "publish_date": "2026-12-22",
        "pages": 10,
    }
    with _as(StaffEverywhere(granted=frozenset()), FAKE_ADMIN_CREDENTIALS):
        assert_forbidden(clerk_client.post("/magazines", json=payload))
        assert_forbidden(clerk_client.get("/magazines?include_hidden=true"))

    with _as(StaffEverywhere(granted=frozenset({Perm.MAGAZINES_MANAGE})), FAKE_ADMIN_CREDENTIALS):
        resp = clerk_client.post("/magazines", json=payload)
        assert resp.status_code == 201
        assert resp.json()["slug"] == "magazine-2026-12"


def test_an_address_is_made_from_an_english_title_or_the_month(clerk_client: TestClient):
    links = {"pdf_url": "https://example.com/a.pdf", "cover_image": "https://example.com/a.png", "pages": 4}

    def slug(title: str) -> str:
        body = {"title": title, "publish_date": "2026-12-22", **links}
        return clerk_client.post("/magazines", json=body).json()["slug"]

    with _as(ADMIN, FAKE_ADMIN_CREDENTIALS):
        assert slug("GDG Magazine - December 2026") == "gdg-magazine-december-2026"
        assert slug("مجلة قوقل لشهر ديسمبر 2026") == "magazine-2026-12"
        # A second issue in the same month still gets its own address.
        assert slug("عدد خاص PDF").startswith("magazine-2026-12-")

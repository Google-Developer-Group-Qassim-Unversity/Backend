"""An inventory of the guard every route enforces.

This is a security regression test, not a style check. Phase 3 of the refactor
moved guards from route parameters into decorators, and four `/emails` routes
silently dropped from `admin_guard` to `authenticated_guard` in the process -
the existing tests could not catch it, because they override the guards.

If a route's auth changes, this test fails and the diff shows exactly which
route and in which direction. Update the mapping deliberately, never reflexively.

The six endpoints that previously had no auth at all - the `/actions` writes and
both `/submissions_manual/google/*` routes - are now guarded. `/actions` reads
stay public: the leaderboard app consumes them.

Five routes in `/points` and `/submissions` used to depend on the Clerk bearer
directly rather than on a named guard. They were recorded here as public, which
was wrong - they did require a token. They now go through
`optional_clerk_guard` / `authenticated_guard` like everything else, so this
table describes them accurately and `dependency_overrides` can reach them.

The two `/wallet/*-pass` routes moved from `None` to `optional_clerk_guard` for
the same reason. They always read the caller's token - by pulling the
Authorization header off the request and calling the guard by hand, inside a
`try/except Exception` - which this test could not see. The token is a
dependency now, so the table describes what they actually do. Neither route
rejects an anonymous caller; both still issue a guest card.

The five `/wallet/apple/v1/*` routes are Apple's PassKit web service, called by
Wallet and never by the apps: no Clerk session there. Three take the pass's
own `Authorization: ApplePass <token>` (`apple_pass_token`, the
`apple_pass_holder` dependency in `app/routers/wallet.py`); the list of a
device's updated serials and the log are public in Apple's design (the device
library id is the list's secret).
"""

import pytest
from fastapi.routing import APIRoute

from app.main import app

# Clerk's own guards, named as they are. Everything stricter is a permission guard
# (app/services/permissions/guards.py) and is named by its ``auth_label``: a
# permission key such as "events.edit", "events.edit for event" when it is checked
# against the department of the event in the path, or "super_admin".
# ``signed_in_guard`` requires a session like ``authenticated_guard`` but answers
# 401 instead of 403 (the member app's account routes); it reads the token through
# ``optional_clerk_guard``, which is why it outranks it below.
CLERK_GUARDS = {"authenticated_guard", "signed_in_guard", "optional_clerk_guard"}


def _guards(dependant) -> set[str]:
    found = set()
    call = getattr(dependant, "call", None)
    label = getattr(call, "auth_label", None)
    if label:
        found.add(label)
    elif (name := getattr(call, "__name__", None)) in CLERK_GUARDS:
        found.add(name)
    for sub in dependant.dependencies:
        found |= _guards(sub)
    return found


def _strictness(label: str) -> int:
    if label == "super_admin":
        return 4
    if label not in CLERK_GUARDS:
        # The staff baseline (admin.access) is weaker than any specific permission on the same route.
        return 2 if label == "admin.access" else 3
    return 0 if label == "optional_clerk_guard" else 1


def _strictest(guards: set[str]) -> str | None:
    return max(guards, key=_strictness, default=None)


# route -> the strictest guard it enforces (a permission label, a Clerk guard, or None when public)
EXPECTED_AUTH: dict[str, str | None] = {
    "GET /club-structure/public": "optional_clerk_guard",
    "GET /club-structure": "club_structure.view",
    "GET /club-structure/roles": "club_structure.view",
    "GET /club-structure/departments/{department_id:int}": "club_structure.view",
    "GET /club-structure/departments/{department_id:int}/roster": "club_structure.view",
    "GET /club-structure/members/{member_id:int}": "club_structure.view",
    "GET /club-structure/history": "club_structure.view",
    "POST /club-structure/departments": "club_structure.manage",
    "PUT /club-structure/departments/{department_id:int}": "club_structure.manage",
    "POST /club-structure/departments/{department_id:int}/archive": "club_structure.manage",
    "POST /club-structure/departments/{department_id:int}/restore": "club_structure.manage",
    "POST /club-structure/semesters/{semester_id}/departments/{department_id:int}": "club_structure.manage",
    "DELETE /club-structure/semesters/{semester_id}/departments/{department_id:int}": "club_structure.manage",
    "POST /club-structure/semesters/{semester_id}/departments/{department_id:int}/members": "club_structure.manage_roster for department",
    "DELETE /club-structure/semesters/{semester_id}/departments/{department_id:int}/members/{member_id:int}": "club_structure.manage_roster for department",
    "PUT /club-structure/semesters/{semester_id}/departments/{department_id:int}/members/{member_id:int}/roles/{role_key}": "club_structure.manage_roster for department",
    "DELETE /club-structure/semesters/{semester_id}/departments/{department_id:int}/members/{member_id:int}/roles/{role_key}": "club_structure.manage_roster for department",
    "POST /club-structure/semesters/{semester_id}/copy-from/{source_semester_id}": "club_structure.manage",
    "DELETE /actions/{action_id:int}": "points.catalogue",
    "DELETE /attendance/{event_id}/manual": "attendance.take for event",
    "DELETE /bonuses/{bonus_id}": "points.custom",
    "DELETE /custom/departments/{log_id}": "points.custom",
    "DELETE /custom/members/{log_id}": "points.custom",
    "DELETE /events/{event_id:int}": "super_admin",
    "GET /events/{event_id:int}/deletion-impact": "super_admin",
    "GET /events/{event_id:int}/deletion-impact/{resource}": "super_admin",
    "DELETE /events/{event_id:int}/content-links/{link_id}": "admin.access",
    "DELETE /events/{event_id:int}/recommendations/{member_id:int}": "submissions.recommend",
    "DELETE /semesters/{semester_id}": "semesters.manage",
    "DELETE /submissions/{form_id:int}": "authenticated_guard",
    "GET /": None,
    "GET /actions": None,
    "GET /actions/all": None,
    "GET /attendance/{event_id:int}": "optional_clerk_guard",
    "GET /bonuses": "points.custom",
    "GET /bonuses/by-event/{event_id:int}": "points.custom",
    "GET /bonuses/{bonus_id}": "points.custom",
    "GET /custom/departments/{event_id:int}": "points.custom",
    "GET /custom/members/{event_id:int}": "points.custom",
    "GET /departments": None,
    "GET /departments/{department_id:int}": None,
    "GET /emails/blast/eligible-count": "emails.blast",
    "GET /emails/certificate-event/eligible-count/{event_id:int}": "emails.event for event",
    "GET /emails/certificate-event/logs/stream/{event_id:int}": "emails.event for event",
    "GET /emails/jobs/{job_id:int}": "admin.access",
    "GET /emails/sends": "emails.logs",
    "GET /emails/sends/{id:int}": "emails.logs",
    "GET /emails/sends/{id:int}/certificate-sample": "emails.logs",
    "GET /emails/stats/dashboard": "admin.access",
    "GET /events/": "optional_clerk_guard",
    "GET /events/me": "authenticated_guard",
    "GET /events/paginated": "events.view",
    "GET /events/open": None,
    "GET /events/submissions/{event_id:int}": "submissions.review for event",
    "GET /events/{event_id:int}": "optional_clerk_guard",
    "GET /events/{event_id:int}/details": "events.view",
    "GET /events/{event_id:int}/drive-recording-candidates": "events.edit for event",
    "GET /events/{event_id:int}/history": "events.view",
    "GET /events/{event_id:int}/form": "optional_clerk_guard",
    "GET /events/{event_id:int}/recommendations": "submissions.review for event",
    "GET /forms/{form_id:int}": "forms.manage for form",
    "GET /forms/{form_id:int}/schema": "submissions.review for form",
    "GET /forms/google-auth/status": "forms.admin",
    "GET /health": None,
    "GET /health/db": None,
    "GET /health/sentry": None,
    # Public for the same reason as /health/sentry: an external uptime check
    # has to reach it without a token, and that is the entire point of it -
    # the club Google token expires every seven days (docs/GOOGLE_FORMS.md)
    # and nothing else notices. It reveals that the integration is down, not
    # any credential.
    "GET /health/google": None,
    "GET /health/print-status": None,
    "GET /members/": "members.view",
    "GET /members/me": "authenticated_guard",
    "GET /soob-draw/entry": "authenticated_guard",
    "POST /soob-draw/entry": "authenticated_guard",
    "POST /notifications/devices": "authenticated_guard",
    "DELETE /notifications/devices/{device_id}": "authenticated_guard",
    "GET /notifications/preferences": "authenticated_guard",
    "PATCH /notifications/preferences": "authenticated_guard",
    "GET /notifications/me": "authenticated_guard",
    "POST /notifications/broadcast": "notifications.broadcast",
    "DELETE /members/me": "signed_in_guard",
    "GET /members/paginated": "members.view",
    "GET /members/stats": "members.view",
    "GET /members/uni-id/{uni_id}": "members.view",
    "GET /members/{member_id:int}": "members.view",
    "GET /points/departments/total": "optional_clerk_guard",
    "GET /points/departments/{department_id:int}": "optional_clerk_guard",
    "GET /points/members/total": "optional_clerk_guard",
    "GET /points/members/{member_id:int}": "optional_clerk_guard",
    "GET /points/monthly": "optional_clerk_guard",
    "GET /points/semesters": None,
    "GET /semesters": "admin.access",
    "GET /submissions/me": "authenticated_guard",
    "GET /submissions/sync-jobs/{job_id:int}": "admin.access",
    "GET /submissions/{form_id:int}": "authenticated_guard",
    "GET /upload/drive-storage-quota": "admin.access",
    "GET /wallet/health": None,
    "GET /wallet/me": "authenticated_guard",
    "GET /wallet/{uuid}": None,
    "PATCH /members/me": "authenticated_guard",
    "PATCH /wallet/me": "authenticated_guard",
    "POST /actions": "points.catalogue",
    "POST /attendance/{event_id:int}": "authenticated_guard",
    "POST /attendance/{event_id}/backfill": "attendance.backfill for event",
    "POST /attendance/{event_id}/manual": "attendance.take for event",
    "POST /attendance/{event_id}/scan": "attendance.take for event",
    "POST /bonuses": "points.custom",
    "POST /cache/reset": "cache.reset",
    "GET /expiry-reminder": "settings.expiry_reminder",
    "PUT /expiry-reminder": "settings.expiry_reminder",
    "GET /expiry-reminder/me": "authenticated_guard",
    "POST /custom/departments": "points.custom",
    "POST /custom/members": "points.custom",
    "POST /emails/acceptance/blasts/{event_id:int}": "emails.event for event",
    "POST /emails/acceptance/test": "emails.event",
    "POST /emails/blast": "emails.blast",
    "POST /emails/blast/test": "emails.blast",
    "POST /emails/custom/{event_id:int}": "emails.event for event",
    "POST /emails/custom/{event_id:int}/test": "emails.event for event",
    "POST /emails/direct": "emails.direct",
    "POST /emails/download-certificate/{event_id:int}": "authenticated_guard",
    "POST /emails/manual-certificate": "certificates.manual",
    "POST /emails/{event_id:int}": "emails.event for event",
    "POST /events/": "admin.access",  # events.create_direct in the handler; events.create for the app (docs/DIRECT_EVENTS_COMPAT.md)
    "POST /events/{event_id:int}/content-links": "admin.access",
    "POST /events/{event_id:int}/drive-recording-candidates/{file_id}/make-public": "events.edit for event",
    "POST /events/{event_id:int}/recommendations": "submissions.recommend",
    "POST /forms/{event_id:int}/attach": "forms.manage for event",
    "POST /forms/{event_id:int}/unattach": "forms.manage for event",
    "POST /forms/google-auth/start": "forms.admin",
    "POST /forms/google-auth/exchange": "forms.admin",
    "POST /forms/watches/renew": "forms.admin",
    "POST /members/": "authenticated_guard",
    "POST /members/onboarding": "signed_in_guard",
    "POST /members/batch": "members.create",
    "POST /members/manual": "members.create",
    "POST /semesters": "semesters.manage",
    "POST /submissions/google/webhook": None,
    "POST /submissions/{form_id:int}": "authenticated_guard",
    "POST /submissions_manual/google/run/{google_form_id}": "forms.admin",
    "POST /submissions_manual/google/{google_form_id}": "forms.admin",
    "POST /upload/": "uploads",
    "POST /upload/drive-slides/": "events.edit for event",
    "POST /upload/email-attachment": "uploads",
    "POST /upload/event-media/": "admin.access",
    "POST /wallet/apple-pass": "optional_clerk_guard",
    "POST /wallet/google-pass": "optional_clerk_guard",
    "PUT /actions/reorder": "points.catalogue",
    "PUT /actions/{action_id:int}": "points.catalogue",
    "PUT /bonuses/by-event/{event_id:int}": "points.custom",
    "PUT /bonuses/{bonus_id}": "points.custom",
    "PUT /custom/departments/{log_id}": "points.custom",
    "PUT /custom/members/{log_id}": "points.custom",
    "PUT /events/{event_id:int}": "events.edit for event",
    "GET /events/{event_id:int}/points": "events.view",
    "PUT /events/{event_id:int}/points": "events.edit for event",
    "PUT /events/{event_id:int}/content-links/{link_id}": "admin.access",
    "PUT /events/{event_id:int}/meeting-url": "events.edit for event",
    "PUT /events/{event_id:int}/registration": "events.edit for event",
    "PUT /events/{event_id:int}/status": "events.edit for event",
    "PUT /forms/{form_id:int}": "forms.manage for form",
    "PUT /semesters/{semester_id}": "semesters.manage",
    "PUT /submissions/reset-email-sent/{event_id:int}": "submissions.review for event",
    "PUT /submissions/accept": "submissions.review",
    "PUT /wallet/me": "authenticated_guard",
    # Apple's PassKit web service (docs/WALLET.md); see the module docstring.
    "POST /wallet/apple/v1/devices/{device_library_id}/registrations/{pass_type_id}/{serial_number}": (
        "apple_pass_token"
    ),
    "DELETE /wallet/apple/v1/devices/{device_library_id}/registrations/{pass_type_id}/{serial_number}": (
        "apple_pass_token"
    ),
    "GET /wallet/apple/v1/passes/{pass_type_id}/{serial_number}": "apple_pass_token",
    "GET /wallet/apple/v1/devices/{device_library_id}/registrations/{pass_type_id}": None,
    "POST /wallet/apple/v1/log": None,
    # Answers "not staff" for anyone signed in who is not; see app/services/permissions.
    "GET /access/me": "authenticated_guard",
    "GET /access/events/{event_id:int}": "admin.access",
    # The permissions screens.
    "GET /permissions/catalogue": "admin.access",
    "GET /permissions/assignments": "permissions.manage",
    "PUT /permissions/shared": "permissions.manage",
    "PUT /permissions/departments/{department_id:int}": "permissions.manage",
    "GET /permissions/super-admins": "super_admin",
    "POST /permissions/super-admins": "super_admin",
    "DELETE /permissions/super-admins/{member_id:int}": "super_admin",
    "GET /permissions/members/{member_id:int}": "super_admin",
    # Your own access, explained: every staff member can see theirs.
    "GET /permissions/me": "admin.access",
    "GET /permissions/departments/{department_id:int}/grants": "permissions.grant for department",
    "POST /permissions/departments/{department_id:int}/grants": "permissions.grant for department",
    "DELETE /permissions/departments/{department_id:int}/grants/{grant_id}": "permissions.grant for department",
    # Events pipeline: staff at the door; the routes marked admin.access check the
    # pipeline permissions for the request's department in app/services/event_pipeline.py.
    "GET /pipeline/me": "admin.access",
    "GET /pipeline/calendar": "admin.access",
    "PUT /pipeline/calendar/bans": "pipeline.bans",
    "DELETE /pipeline/calendar/bans": "pipeline.bans",
    "PATCH /pipeline/calendar/blocks/{block_id}": "pipeline.bans",
    "DELETE /pipeline/calendar/blocks/{block_id}": "pipeline.bans",
    "POST /pipeline/requests": "admin.access",
    "GET /pipeline/requests": "admin.access",
    "GET /pipeline/requests/{request_id}": "admin.access",
    "GET /pipeline/requests/{request_id}/qr": "admin.access",
    "PUT /pipeline/requests/{request_id}/dates": "admin.access",
    "PUT /pipeline/requests/{request_id}/details": "admin.access",
    "PUT /pipeline/requests/{request_id}/event": "admin.access",
    "POST /pipeline/requests/{request_id}/cancel": "admin.access",
    "DELETE /pipeline/requests/{request_id}": "admin.access",
    "PUT /pipeline/requests/{request_id}/briefs/{team}": "admin.access",
    "PUT /pipeline/requests/{request_id}/deliverables/{team}": "admin.access",
    "POST /pipeline/requests/{request_id}/deliverables/logistics/meet": "admin.access",
    "POST /pipeline/requests/{request_id}/poster": "admin.access",
    "POST /pipeline/requests/{request_id}/template": "admin.access",
    "DELETE /pipeline/requests/{request_id}/template": "admin.access",
    "PUT /pipeline/requests/{request_id}/tasks/{team}/extras/{item}": "admin.access",
    # Monthly targets for the departments (GDG-59).
    "GET /kpi/targets": "kpi.targets",
    "PUT /kpi/targets/{month}": "kpi.targets",
    "POST /pipeline/requests/{request_id}/submit": "admin.access",
    "GET /pipeline/notifications": "admin.access",
    "POST /pipeline/notifications/{notification_id}/read": "admin.access",
    "POST /pipeline/notifications/read-all": "admin.access",
    "POST /pipeline/sweep": "super_admin",
    "GET /pipeline/overlaps": "pipeline.override_bookings",
    "GET /pipeline/inbox": "admin.access",
    "GET /pipeline/exceptions": "admin.access",
    "POST /pipeline/exceptions": "admin.access",
    "POST /pipeline/exceptions/{exception_id}/answer": "pipeline.answer_exceptions",
    "POST /pipeline/exceptions/{exception_id}/withdraw": "admin.access",
    "PUT /pipeline/requests/{request_id}/tasks/{team}/taken": "admin.access",
    "DELETE /pipeline/requests/{request_id}/tasks/{team}/taken": "admin.access",
    "POST /pipeline/requests/{request_id}/amend": "admin.access",
    "POST /pipeline/requests/{request_id}/tasks/{team}/reopen": "admin.access",
    "POST /pipeline/requests/{request_id}/publish": "admin.access",
    "POST /pipeline/requests/{request_id}/return": "pipeline.design",
    "POST /pipeline/requests/{request_id}/resubmit": "admin.access",
    "POST /pipeline/requests/{request_id}/tasks/{team}/complete": "admin.access",
    # Magazines (GDG-23).
    "GET /magazines": "optional_clerk_guard",
    "GET /magazines/{identifier}": "optional_clerk_guard",
    "POST /magazines/files": "magazines.manage",
    "GET /magazines/files/{file_id}": "magazines.manage",
    "POST /magazines": "magazines.manage",
    "PATCH /magazines/{magazine_id}": "magazines.manage",
    "DELETE /magazines/{magazine_id}": "magazines.manage",
    # Attendance feedback (GDG-26).
    "PUT /attendance/{event_id:int}/feedback": "authenticated_guard",
    "GET /attendance/{event_id:int}/feedback/me": "authenticated_guard",
    "GET /attendance/{event_id:int}/feedback": "attendance.feedback_view for event",
    # Point requests (GDG-36).
    "POST /point-requests": "points.request",
    "GET /point-requests": "points.request or points.request_review",
    "GET /point-requests/{request_id}": "points.request or points.request_review",
    "POST /point-requests/{request_id}/approve": "points.request_review",
    "POST /point-requests/{request_id}/reject": "points.request_review",
    "DELETE /point-requests/{request_id}": "points.request or points.request_review",
    # The project gallery: public, the owner's own (checked in the handler), and Admin.
    "GET /project-gallery": None,
    "PUT /project-gallery": "settings.project_gallery",
    "GET /projects": None,
    "GET /projects/filters": None,
    "POST /projects/visits": None,
    "GET /projects/mine": "authenticated_guard",
    "GET /projects/mine/{project_id}": "authenticated_guard",
    "GET /projects/events": "authenticated_guard",
    "GET /projects/events/{event_id:int}/eligibility": "optional_clerk_guard",
    "GET /projects/events/{event_id:int}/teammates": "authenticated_guard",
    "POST /projects/github": "authenticated_guard",
    "POST /projects": "authenticated_guard",
    "PATCH /projects/{project_id}": "authenticated_guard",
    "POST /projects/{project_id}/submit": "authenticated_guard",
    "POST /projects/{project_id}/images": "authenticated_guard",
    "DELETE /projects/{project_id}/teammates/me": "authenticated_guard",
    "DELETE /projects/{project_id}": "authenticated_guard",
    "GET /projects/admin": "projects.review or projects.review_all or projects.hide or projects.intake or projects.feature or projects.delete",
    "GET /projects/admin/stats": "projects.review or projects.review_all or projects.hide or projects.intake or projects.feature or projects.delete",
    "GET /projects/admin/events": "projects.review or projects.review_all or projects.hide or projects.intake or projects.feature or projects.delete",
    "PUT /projects/admin/events/{event_id:int}": "projects.intake for event",
    "GET /projects/admin/{project_id}": "projects.review or projects.review_all or projects.hide or projects.intake or projects.feature or projects.delete",
    "POST /projects/admin/{project_id}/approve": "projects.review or projects.review_all or projects.hide or projects.intake or projects.feature or projects.delete",
    "POST /projects/admin/{project_id}/reject": "projects.review or projects.review_all or projects.hide or projects.intake or projects.feature or projects.delete",
    "PUT /projects/admin/{project_id}/hidden": "projects.review or projects.review_all or projects.hide or projects.intake or projects.feature or projects.delete",
    "PUT /projects/admin/{project_id}/featured": "projects.feature",
    "DELETE /projects/admin/{project_id}": "projects.delete",
    "GET /projects/{project_id}": "optional_clerk_guard",
}


def actual_auth() -> dict[str, str | None]:
    out = {}
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in sorted(route.methods):
                out[f"{method} {route.path}"] = _strictest(_guards(route.dependant))
    return out


def test_every_route_is_in_the_inventory():
    assert sorted(actual_auth()) == sorted(EXPECTED_AUTH), "a route was added or removed - update EXPECTED_AUTH"


@pytest.mark.parametrize("route", sorted(EXPECTED_AUTH))
def test_route_enforces_its_expected_guard(route):
    assert actual_auth()[route] == EXPECTED_AUTH[route]


def test_no_route_silently_becomes_public():
    public = {r for r, g in actual_auth().items() if g is None}
    assert public == {r for r, g in EXPECTED_AUTH.items() if g is None}

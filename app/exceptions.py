from datetime import date

from fastapi import HTTPException


class KnownHttpException(HTTPException):
    """A deliberate, expected failure that is part of the API contract.

    `code` is the optional machine-readable half of the response. `detail` is
    written for whoever is reading logs; clients that show a message to a user
    should switch on `code` and supply their own localized copy, because only
    the client knows the reader's language.
    """

    code: str | None = None


class NotFound(KnownHttpException):
    def __init__(self, resource: str, identifier: str | int):
        super().__init__(status_code=404, detail=f"{resource} with id '{identifier}' not found or does not exist")


class Conflict(KnownHttpException):
    def __init__(self, resource: str, identifier: str | int):
        super().__init__(status_code=409, detail=f"{resource} with id '{identifier}' already exists")


class ClubStructureConflict(KnownHttpException):
    def __init__(self, detail: str):
        super().__init__(status_code=409, detail=detail)


class InvalidClubStructure(KnownHttpException):
    def __init__(self, detail: str):
        super().__init__(status_code=422, detail=detail)


class InvalidEventId(KnownHttpException):
    code = "invalid_event_id"

    def __init__(self, detail: str = "Invalid event_id; integer expected"):
        super().__init__(status_code=422, detail=detail)


class PermissionDenied(KnownHttpException):
    """The caller lacks a permission (app/services/permissions). ``detail`` names it, so the UI can say what is missing."""

    code = "permission_denied"

    def __init__(self, permission: str):
        super().__init__(status_code=403, detail=f"You need the '{permission}' permission for this")


class PermissionConflict(KnownHttpException):
    """A permissions change the rules refuse. ``code`` says which rule."""

    def __init__(self, code: str, detail: str, status_code: int = 409):
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


class SuperAdminRequired(KnownHttpException):
    code = "super_admin_required"

    def __init__(self):
        super().__init__(status_code=403, detail="Only super admins can do this")


class DepartmentForbidden(KnownHttpException):
    """The caller cannot act for this department in the events pipeline."""

    code = "department_forbidden"

    def __init__(self, department_id: int, action: str = "act for"):
        super().__init__(status_code=403, detail=f"You cannot {action} department {department_id}")


class PipelineConflict(KnownHttpException):
    """An events-pipeline rule refused the change. ``code`` says which rule."""

    def __init__(self, code: str, detail: str, status_code: int = 409):
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


class IncompleteRequest(KnownHttpException):
    """Submit found fields still missing. ``detail`` lists them the way FastAPI lists a 422."""

    code = "incomplete"

    def __init__(self, missing: list[str]):
        super().__init__(
            status_code=422, detail=[{"loc": field.split("."), "msg": f"{field} is required"} for field in missing]
        )


class EventHasNoPoints(KnownHttpException):
    """Some older events were saved without a department or without what they pay: there is nothing to show or adjust."""

    code = "event_has_no_points"

    def __init__(self):
        super().__init__(status_code=409, detail="This event was saved without points or without a department")


class DataIntegrityError(HTTPException):
    """Exception raised when a data integrity violation is detected.
    (basically raise whenver somethign that should NEVER happen, happens.)
    """

    def __init__(self, message: str):
        super().__init__(status_code=500, detail=message)


class EmptyBody(KnownHttpException):
    def __init__(self):
        super().__init__(status_code=400, detail="Request body must contain HTML content")


class GatewayTimeout(KnownHttpException):
    def __init__(self, detail: str = "Upstream request timed out"):
        super().__init__(status_code=504, detail=detail)


class BadGateway(KnownHttpException):
    def __init__(self, detail: str = "Upstream returned an error"):
        super().__init__(status_code=502, detail=detail)


class ServiceUnavailable(KnownHttpException):
    def __init__(self, detail: str = "Failed to connect to upstream service"):
        super().__init__(status_code=503, detail=detail)


class GoogleFormAuthExpired(KnownHttpException):
    """Google rejected the club account's stored credentials.

    Distinct from `NotFound` (no such form) and from a plain `BadGateway`: the
    form exists and Google is up, but the one refresh token every form is read
    with (see docs/GOOGLE_FORMS.md) has been revoked or expired - not
    something re-attaching this one form can fix, since it's a single
    app-wide credential, not a per-form link.
    """

    def __init__(self, google_form_id: str):
        super().__init__(
            status_code=502,
            detail=(
                f"Google rejected the club account's stored credentials while reading form '{google_form_id}'. "
                "Reconnect the club Google account in Admin Settings (or run scripts/setup_google_oauth.py)."
            ),
        )


class GoogleFormsOAuthNotConfigured(KnownHttpException):
    """In-app Google Forms OAuth reconnect is unavailable because a required setting is unset."""

    code = "google_oauth_not_configured"

    def __init__(self, reason: str):
        super().__init__(
            status_code=503, detail=f"Google Forms OAuth reconnect is not configured on this server ({reason})"
        )


class GoogleFormsOAuthStateInvalid(KnownHttpException):
    """The OAuth state token was missing, expired, tampered with, or belonged to another admin."""

    code = "invalid_oauth_state"

    def __init__(self, detail: str = "OAuth state is invalid or expired; start the connection again"):
        super().__init__(status_code=400, detail=detail)


class GoogleFormsOAuthExchangeFailed(KnownHttpException):
    """Google rejected the authorization code exchange or could not be reached."""

    code = "oauth_exchange_failed"

    def __init__(self, detail: str = "Google rejected the authorization code; try connecting again"):
        super().__init__(status_code=502, detail=detail)


class GoogleFormsOAuthMissingRefreshToken(KnownHttpException):
    """Google returned an access token without a refresh token."""

    code = "missing_refresh_token"

    def __init__(self):
        super().__init__(
            status_code=422,
            detail=(
                "Google did not return a refresh token. Revoke the app at "
                "https://myaccount.google.com/permissions on the club account and try again."
            ),
        )


class GoogleFormsOAuthWrongAccount(KnownHttpException):
    """The signed-in Google account does not own the club's template form."""

    code = "wrong_google_account"

    def __init__(self, email: str):
        super().__init__(
            status_code=422,
            detail=(
                f"The signed-in Google account ({email}) does not own the club's template form. "
                "Sign in with the club Google account instead."
            ),
        )


class FormNotFoundById(NotFound):
    def __init__(self, form_id: int):
        super().__init__("Form", form_id)


class FormNotFound(NotFound):
    def __init__(self, event_id: int):
        super().__init__("Form for event", event_id)


class FormNotAttached(KnownHttpException):
    def __init__(self, form_id: int):
        super().__init__(status_code=409, detail=f"Form {form_id} is not attached to a Google Form yet")


class SubmissionNotFound(NotFound):
    def __init__(self, form_id: int):
        super().__init__("Submission for form", form_id)


class RegistrationClosed(KnownHttpException):
    """A member tried to register or cancel a registration while registration is not open."""

    code = "registration_closed"

    def __init__(self, form_id: int):
        super().__init__(status_code=409, detail=f"Registration for form {form_id} is closed")


class RegistrationNotSupported(KnownHttpException):
    """An admin tried to update registration settings on an event whose form_type is 'none'."""

    code = "registration_not_supported"

    def __init__(self, event_id: int):
        super().__init__(
            status_code=409, detail=f"Event {event_id} does not support registration (form_type is 'none')"
        )


class EventNotFound(NotFound):
    def __init__(self, id: str | int):
        super().__init__("Event", id)


class EventDayNotFound(NotFound):
    code = "event_day_not_found"

    def __init__(self, id: str):
        super().__init__("Event day", id)


class InvalidEventDays(KnownHttpException):
    """An event cannot be on these days."""

    code = "invalid_days"

    def __init__(self, detail: str):
        super().__init__(status_code=422, detail=detail)


class DayHasAttendance(KnownHttpException):
    """An edit would remove a day somebody attended."""

    code = "day_has_attendance"

    def __init__(self, count: int, dates: list[date]):
        super().__init__(
            status_code=409,
            detail=f"{count} attendance records are on the days this removes ({', '.join(d.isoformat() for d in dates)}). "
            "Remove that attendance first, or move the day instead.",
        )


class SeparateDays(KnownHttpException):
    """A start and an end cannot describe the new days of an event whose days do not simply follow each other."""

    code = "separate_days"

    def __init__(self):
        super().__init__(
            status_code=409,
            detail="This event is on separate days. Change its days one by one, or move the whole event together.",
        )


class ActionNotFound(NotFound):
    def __init__(self, id: str | int):
        super().__init__("Action", id)


class MemberNotFound(NotFound):
    def __init__(self, id: str | int):
        super().__init__("Member", id)


class SemesterNotFound(NotFound):
    def __init__(self, id: str | int):
        super().__init__("Semester", id)


class NoSemestersDefined(KnownHttpException):
    def __init__(self):
        super().__init__(
            status_code=409,
            detail="No semesters are defined. Add one from the admin app before using semester-scoped endpoints.",
        )


class NoSemesterForDate(KnownHttpException):
    """An event ends before the oldest semester, so it has no semester to belong to."""

    code = "no_semester_for_date"

    def __init__(self, day: date):
        super().__init__(
            status_code=422,
            detail=f"No semester had started by {day.isoformat()}. Add that semester from the admin app first.",
        )


class SemesterHasEvents(KnownHttpException):
    code = "semester_has_events"

    def __init__(self, name: str, event_count: int):
        super().__init__(
            status_code=409, detail=f"{name} has {event_count} events and cannot be deleted. Move or delete them first."
        )


class SemesterHasRoster(KnownHttpException):
    code = "semester_has_roster"

    def __init__(self, name: str):
        super().__init__(
            status_code=409, detail=f"{name} has a club structure roster and cannot be deleted. Empty its roster first."
        )


class AttendanceTokenError(KnownHttpException):
    """The attendance token in a check-in request could not be accepted.

    Every subclass carries a `code` because the member app renders a message
    for a student standing at the door, in their own language. `detail` stays
    English and developer-facing; it is never what the student reads.
    """

    def __init__(self, status_code: int, code: str, detail: str):
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


class AttendanceTokenAbsent(AttendanceTokenError):
    def __init__(self):
        super().__init__(400, "token_absent", "No attendance token provided")


class AttendanceTokenMalformed(AttendanceTokenError):
    """Not parseable as a JWT at all - almost always a truncated link.

    A shared attendance URL that loses even its last character arrives here,
    so treat this as "the link is broken", not "the token is wrong".
    """

    def __init__(self):
        super().__init__(400, "token_malformed", "Malformed attendance token")


class AttendanceTokenExpired(AttendanceTokenError):
    def __init__(self):
        super().__init__(401, "token_expired", "Attendance token has expired")


class AttendanceTokenNotYetValid(AttendanceTokenError):
    def __init__(self):
        super().__init__(401, "token_not_yet_valid", "Attendance token is not valid yet")


class AttendanceTokenBadSignature(AttendanceTokenError):
    def __init__(self):
        super().__init__(401, "token_bad_signature", "Invalid attendance token signature")


class AttendanceTokenBadAlgorithm(AttendanceTokenError):
    def __init__(self):
        super().__init__(400, "token_bad_algorithm", "Invalid attendance token algorithm")


class AttendanceTokenMissingClaim(AttendanceTokenError):
    def __init__(self, claim: str):
        super().__init__(400, "token_missing_claim", f"Token missing required claim: {claim}")


class AttendanceTokenEventMismatch(AttendanceTokenError):
    def __init__(self):
        super().__init__(400, "token_event_mismatch", "Token event ID does not match the requested event")


class AttendanceTokenInvalid(AttendanceTokenError):
    def __init__(self, reason: str):
        super().__init__(400, "token_invalid", f"Invalid attendance token ({reason})")


class CheckInRefused(KnownHttpException):
    """A valid attendance token, but this member cannot check in with it now.

    The Arabic ``detail`` is what the Website showed before these had codes,
    and still matches on, so it stays word for word. The member app switches
    on ``code``.
    """

    def __init__(self, code: str, detail: str):
        super().__init__(status_code=400, detail=detail)
        self.code = code


class CheckInOutsideEventDates(CheckInRefused):
    def __init__(self):
        super().__init__("outside_event_dates", "لا يمكنك تسجيل الحضور خارج فترة الحدث")


class AlreadyCheckedIn(CheckInRefused):
    def __init__(self):
        super().__init__("already_checked_in", "!انت سجلت حضورك لهذا الحدث اليوم")


class CheckInNotRegistered(CheckInRefused):
    def __init__(self):
        super().__init__("not_registered", "ما عبيت فورم الحدث")


class CheckInNotAccepted(CheckInRefused):
    def __init__(self):
        super().__init__("not_accepted", "ما انقبلت في الحدث")


class CheckInEventNotPublished(CheckInRefused):
    def __init__(self):
        super().__init__("event_not_published", "لا يمكنك تسجيل الحضور لحدث غير منشور")


class CardSignatureInvalid(KnownHttpException):
    """A staff scan sent a member card QR signature that this server did not make (app/services/card_qr.py)."""

    code = "card_signature_invalid"

    def __init__(self):
        super().__init__(status_code=403, detail="This card's QR signature is not valid; ask for the member's card")


class CardSignatureRequired(KnownHttpException):
    """``ATTENDANCE_REQUIRE_CARD_SIGNATURE`` is on and the scanned QR had no signature (an old pass or a copied link)."""

    code = "card_signature_required"

    def __init__(self):
        super().__init__(
            status_code=403, detail="This card's QR has no signature; the member has to show the card from the app"
        )


class DriveIntegrationNotConfigured(KnownHttpException):
    """The Google Drive / Workspace integration credentials are missing or expired."""

    code = "drive_not_configured"

    def __init__(self, detail: str = "Drive integration not configured — contact a super admin"):
        super().__init__(status_code=503, detail=detail)


class DrivePolicyBlocked(KnownHttpException):
    """The Google Workspace organization policy blocked public link sharing."""

    code = "drive_policy_blocked"

    def __init__(self, detail: str = "The workspace policy blocked public sharing — contact the board"):
        super().__init__(status_code=403, detail=detail)


# ---------- the member app's own account routes (app/services/member_accounts.py) ----------


class NotSignedIn(KnownHttpException):
    """No session token, or one that Clerk's keys do not verify."""

    code = "not_authenticated"

    def __init__(self, detail: str = "Sign in again: the session token is missing or could not be verified"):
        super().__init__(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


class MemberLinkedToAnotherLogin(KnownHttpException):
    """The caller's university ID belongs to a member record that a different sign-in uses."""

    code = "member_claimed"

    def __init__(self, member_id: int):
        super().__init__(status_code=409, detail=f"Member {member_id} is already linked to a different sign-in")


class MemberEmailInUse(KnownHttpException):
    """The personal email is already on another member's record."""

    code = "email_in_use"

    def __init__(self):
        super().__init__(
            status_code=409,
            detail="This email is already on another member's record. If it is yours, verify it on your "
            "account first; otherwise use a different email.",
        )


class InvalidPersonalEmail(KnownHttpException):
    """The personal email breaks a rule that depends on how the caller signed up."""

    def __init__(self, code: str, message: str):
        super().__init__(status_code=422, detail=[{"loc": ["body", "personal_email"], "msg": message, "type": code}])
        self.code = code


class StaffAccountDeletion(KnownHttpException):
    """A member on this semester's club roster, or a super admin, asked to delete their account."""

    code = "member_is_staff"

    def __init__(self, member_id: int):
        super().__init__(
            status_code=409, detail=f"Member {member_id} has a club role this semester; an admin has to remove it first"
        )


class MemberAlreadyExists(KnownHttpException):
    """Signing up would create a second record for a member who already has one under another sign-in."""

    code = "member_exists"

    def __init__(self, member_id: int):
        super().__init__(
            status_code=409,
            detail=f"Member {member_id} has this phone number. Sign in with the account that record uses, or have "
            "an admin move the record to this one",
        )


class AccountRecordNotProven(KnownHttpException):
    """The member record linked to this sign-in does not match what the sign-in proved to Clerk."""

    code = "member_not_verified"

    def __init__(self, member_id: int):
        super().__init__(
            status_code=409,
            detail=f"Member {member_id} does not match the university ID or email this sign-in proved; an admin "
            "has to check it",
        )


class ClerkUnavailable(KnownHttpException):
    """A call to the Clerk Backend API failed. Nothing about it is permanent: retry."""

    code = "clerk_unavailable"

    def __init__(self, detail: str = "Clerk could not be reached. Try again."):
        super().__init__(status_code=502, detail=detail)


class ClerkNotConfigured(KnownHttpException):
    """``CLERK_SECRET_KEY`` is not set for this deployment, or Clerk refuses it."""

    code = "clerk_not_configured"

    def __init__(self):
        super().__init__(status_code=503, detail="Account changes are not available on this server yet")


class PushNotConfigured(KnownHttpException):
    """This server has no APNs key (``APNS_KEY_ID``/``APNS_PRIVATE_KEY``), so it cannot send app notifications."""

    code = "push_not_configured"

    def __init__(self):
        super().__init__(status_code=503, detail="App notifications are not set up on this server yet")


class BroadcastLimitReached(KnownHttpException):
    code = "broadcast_limit"

    def __init__(self, limit: int):
        super().__init__(status_code=429, detail=f"At most {limit} app announcements a day; try again tomorrow")


class PushUrlNotAllowed(KnownHttpException):
    code = "url_not_allowed"

    def __init__(self):
        super().__init__(status_code=422, detail="The link must be one of the app's own links (see docs/PUSH.md)")


class MagazineFileRejected(KnownHttpException):
    """An uploaded magazine PDF cannot be used. ``code`` says why."""

    def __init__(self, code: str, detail: str, status_code: int = 422):
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


class ProjectRefused(KnownHttpException):
    """Something the project gallery's rules don't allow. ``code`` says which, for the Website to word."""

    def __init__(self, code: str, detail: str, status_code: int = 409):
        super().__init__(status_code=status_code, detail=detail)
        self.code = code

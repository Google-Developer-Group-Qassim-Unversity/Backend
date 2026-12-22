from datetime import date

from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from sqlalchemy import delete, select
from app.DB.schema import Events, FormRegistrationStatus, Forms, FormAccessGrants, FormType, PipelineLocks
from app.routers.models import Form_model
from app.exceptions import EventNotFound, FormNotFound, FormNotFoundById, DataIntegrityError


def create_form(session: Session, form: Form_model):
    """Create a new form in the database"""
    try:
        if form.form_type == FormType.NONE:
            reg_status = FormRegistrationStatus.NOT_OPEN
        else:
            reg_status = (
                FormRegistrationStatus(form.registration_status)
                if form.registration_status is not None
                else FormRegistrationStatus.NOT_OPEN
            )
        new_form = Forms(
            google_form_id=form.google_form_id,
            form_type=form.form_type,
            google_watch_id=form.google_watch_id,
            google_responders_url=form.google_responders_url,
            admin_google_email=form.admin_google_email,
            event_id=form.event_id,
            registration_status=reg_status,
        )
        session.add(new_form)
        session.flush()
        return new_form
    except IntegrityError:
        # This is an impossible state in normal operation - events always create forms.
        # If we reach here, something is wrong (race condition, manual DB manipulation, or bug).
        raise DataIntegrityError(f"Cannot create form for event {form.event_id} - form may already exist")


def update_form(session: Session, form_id: int, form: Form_model):
    """Update a form's type and registration status from what a client sent.

    The Google ids, link and email in ``form`` are ignored: clients send the
    whole row back, and one that was not shown those fields would wipe them.
    Only ``set_google_form`` writes them. event_id is not updatable either
    (forms are 1-1 with events).
    """
    existing_form = session.scalar(select(Forms).where(Forms.id == form_id))
    if not existing_form:
        raise FormNotFoundById(form_id)

    existing_form.form_type = form.form_type
    if form.form_type == FormType.NONE:
        existing_form.registration_status = FormRegistrationStatus.NOT_OPEN
    else:
        if "registration_status" in form.model_fields_set and form.registration_status is not None:
            existing_form.registration_status = FormRegistrationStatus(form.registration_status)
    # event_id is NOT updatable - forms are permanently bound to their events

    session.flush()
    return existing_form


def set_google_form(
    session: Session,
    form: Forms,
    *,
    form_type: FormType,
    google_form_id: str | None,
    google_watch_id: str | None,
    google_responders_url: str | None,
    admin_google_email: str | None,
) -> Forms:
    """Link a form to its Google Form, or unlink it with every field None. For attach and unattach only."""
    form.form_type = form_type
    form.google_form_id = google_form_id
    form.google_watch_id = google_watch_id
    form.google_responders_url = google_responders_url
    form.admin_google_email = admin_google_email
    session.flush()
    return form


def set_form_watch_id(session: Session, form_id: int, google_watch_id: str):
    """Point a form at a newly registered watch.

    Narrower than `update_form` on purpose: the watch renewal sweep
    (`app/services/form_watches.py`) replaces expired watches one at a time
    and must not touch any other column while doing it.
    """
    form = session.scalar(select(Forms).where(Forms.id == form_id))
    if not form:
        raise FormNotFoundById(form_id)
    form.google_watch_id = google_watch_id
    session.flush()
    return form


WATCH_RENEWAL_CLAIM = "form-watches:"


def claim_watch_renewal(session: Session, day: date) -> bool:
    """Claim ``day``'s renewal of the Google Forms watches; False when it was already claimed.

    The claim is a ``pipeline_locks`` row named after the day, so it holds
    across workers and restarts. Call it under the sweep's lock, which is what
    keeps two workers from claiming at once.
    """
    name = f"{WATCH_RENEWAL_CLAIM}{day.isoformat()}"
    # A plain read, then deletes by key: a DELETE ... LIKE could scan, and wait on, a held booking lock.
    claims = session.scalars(select(PipelineLocks).where(PipelineLocks.name.startswith(WATCH_RENEWAL_CLAIM))).all()
    if any(claim.name == name for claim in claims):
        return False
    for claim in claims:
        session.delete(claim)
    session.add(PipelineLocks(name=name))
    session.flush()
    return True


def get_watched_forms(session: Session):
    """Every form with a Google Forms watch to keep alive."""
    statement = select(Forms).where(Forms.google_form_id.is_not(None), Forms.google_watch_id.is_not(None))
    return session.scalars(statement).all()


def get_form_by_id(session: Session, form_id: int):
    """Get a specific form by ID"""
    statement = select(Forms).where(Forms.id == form_id)
    form = session.scalars(statement).first()
    return form


def get_form_by_event_id(session: Session, event_id: int):
    """Get a form by event ID"""
    event = session.scalar(select(Events).where(Events.id == event_id))
    if not event:
        raise EventNotFound(event_id)

    statement = select(Forms).where(Forms.event_id == event_id)
    form = session.scalars(statement).first()
    if not form:
        # Legacy events may not have forms - this is valid for old production data
        raise FormNotFound(event_id)
    return form


def get_form_by_google_form_id(session: Session, google_form_id: str):
    statement = select(Forms).where(Forms.google_form_id == google_form_id)
    form = session.scalars(statement).first()
    return form


def grant_form_access(session: Session, form_id: int, google_email: str):
    """Record that google_email has been given Drive access to this form. Idempotent."""
    normalized = google_email.strip().lower()
    existing = session.scalar(
        select(FormAccessGrants).where(FormAccessGrants.form_id == form_id, FormAccessGrants.google_email == normalized)
    )
    if existing:
        return existing

    grant = FormAccessGrants(form_id=form_id, google_email=normalized)
    session.add(grant)
    session.flush()
    return grant


def get_form_access_grants(session: Session, form_id: int) -> list[str]:
    """Every email currently granted Drive access to this form."""
    statement = select(FormAccessGrants.google_email).where(FormAccessGrants.form_id == form_id)
    return list(session.scalars(statement).all())


def clear_form_access_grants(session: Session, form_id: int):
    """Forget every recorded grant for this form - used when the form itself is detached."""
    session.execute(delete(FormAccessGrants).where(FormAccessGrants.form_id == form_id))

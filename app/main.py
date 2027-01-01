import asyncio
import logging
from contextlib import asynccontextmanager

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration

from app.sentry_health import install_delivery_watcher
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from app.clients import close_http_client, open_http_client
from app.config import config, get_settings
from app.DB.main import get_engine
from app.error_handlers import register_exception_handlers
from app.logging_config import configure_logging
from app.legacy_app import LegacyAppMiddleware
from app.middleware import RequestContextMiddleware
from app.services import pipeline_sweep, wallet_push
from app.services.push import apns, redact as push_redact
from app.routers import (
    attendance,
    attendance_feedback,
    emails,
    upload,
    members,
    events,
    departments,
    action,
    bonuses,
    custom,
    forms,
    submissions,
    submissions_manual,
    points,
    point_requests,
    semesters,
    health,
    cache,
    wallet,
    club_structure,
    access,
    permissions,
    pipeline,
    pipeline_requests,
    kpi,
    notifications,
    magazines,
    project_gallery,
    projects,
    recommendations,
    soob_draw,
    expiry_reminder,
)

# `event_level=ERROR` is the sentry-sdk default, stated here because it is the
# contract the rest of the codebase logs against: WARNING is an expected outcome
# worth keeping in the pm2 log, ERROR means something is broken and costs a slot
# in a finite monthly error quota. Blurring the two is not free - logging routine
# bad attendance links at ERROR exhausted the quota for a week in September 2026
# and every real bug in that window was rejected at ingest alongside them.
sentry_sdk.init(
    dsn=config.SENTRY_DSN,
    # Its own environment per deployment, so staging errors are told apart
    # from prod's and can be filtered out of its alerts.
    environment=config.ENV,
    traces_sample_rate=0.2,
    integrations=[LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)],
    # APNs device tokens are part of the request URL; keep them out of breadcrumbs and traces.
    before_breadcrumb=push_redact.before_breadcrumb,
    before_send=push_redact.before_send,
    before_send_transaction=push_redact.before_send_transaction,
)
install_delivery_watcher()

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    # Touch the settings the app cannot serve a single request without, so a
    # missing one is a failed boot rather than a 500 on whichever endpoint
    # happens to need it first. The rest stay lazy: an instance with no R2 or
    # Google Wallet credentials should still start and serve everything else.
    config.DATABASE_URL
    config.CLERK_GUARD
    await open_http_client()
    await apns.open_client()
    # The events pipeline's timer (app/services/pipeline_sweep.py). Not under
    # the test suite, which runs the sweep by hand with a frozen clock.
    sweeper = None
    if get_settings().ENV.lower() != "testing":
        sweeper = asyncio.create_task(pipeline_sweep.sweep_forever())
    logger.info("Startup complete")

    yield

    if sweeper is not None:
        sweeper.cancel()
    await close_http_client()
    await apns.close_client()
    await wallet_push.close_client()

    # get_engine is lru_cached; calling it here when nothing ever built an
    # engine would create one purely to throw it away.
    if get_engine.cache_info().currsize:
        get_engine().dispose()
        logger.info("Database engine disposed")


app = FastAPI(lifespan=lifespan)

# Old event statuses for iOS builds before 1.2.0 (docs/EVENT_LIFECYCLE_COMPAT.md).
app.add_middleware(LegacyAppMiddleware)

app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"]
)
app.add_middleware(RequestContextMiddleware)


register_exception_handlers(app)


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/docs")


app.include_router(health.router)
app.include_router(members.router)
app.include_router(events.router)
app.include_router(points.router)
app.include_router(point_requests.router)
app.include_router(semesters.router)
app.include_router(attendance.router)
app.include_router(attendance_feedback.router)
app.include_router(emails.router)
app.include_router(departments.router)
app.include_router(action.router)
app.include_router(bonuses.router)
app.include_router(custom.router)
app.include_router(forms.router)
app.include_router(submissions.router)
app.include_router(submissions_manual.router)
app.include_router(upload.router)
app.include_router(cache.router)
app.include_router(wallet.router)
app.include_router(club_structure.router)
app.include_router(access.router)
app.include_router(permissions.router)
app.include_router(pipeline.router)
app.include_router(pipeline_requests.router)
app.include_router(kpi.router)
app.include_router(notifications.router)
app.include_router(magazines.router)
app.include_router(project_gallery.router)
app.include_router(projects.router)
app.include_router(recommendations.router)
app.include_router(soob_draw.router)
app.include_router(expiry_reminder.router)

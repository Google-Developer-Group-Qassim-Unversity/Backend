# Google Forms: one club account, not one per admin

Until this redesign, attaching a Google Form to an event meant the admin doing
their own OAuth against `drive` (the broad, restricted scope - full read/write/
delete on their entire Drive), `forms.body`, and `forms.responses.readonly`,
so the app could copy a template form into *their* Google account. Every admin
saw Google's "this app isn't verified, it wants access to your Drive" warning,
because Google's OAuth verification is a property of who authorizes, not of
the app in the abstract - and here, every admin authorized separately.

On top of that, the resulting refresh token was handled badly: it travelled
through a callback URL query string, `localStorage`, an httpOnly cookie, and a
plaintext `forms.google_refresh_token` column, with no encryption anywhere.

## The fix: one identity, authorized once

A single Google account - the club's own Gmail - owns every form. It
authorizes **once**, outside the running app entirely, via
`scripts/setup_google_oauth.py` run locally by whoever administers that
account. The resulting refresh token goes into Infisical as
`GOOGLE_REFRESH_TOKEN` (`/admin-backend`, both `dev` and `prod`) - never into
the database, never into a file. Because only that one account ever completes
OAuth, and it's controlled by the club rather than by an individual admin,
no admin sees a consent screen again.

The scope for that one grant is still the full `drive` scope, not the
narrower `drive.file` - `drive.file` only sees files this OAuth client
created or the user explicitly picked through it, so it can't
`files.copy()` a pre-existing template file id at all (it 404s as if the
file doesn't exist, regardless of whether the club account can otherwise
open it). Full `drive` is what makes the copy step work. This is still a
strict improvement over the old design: only this one, deliberately
consenting account ever completes OAuth against it, instead of every admin.

Admins are invited as **Drive editors on the specific form**
(`drive.permissions.create(role='writer')`) instead of owning anything. That
triggers Google's native "shared with you" notification - there's no
in-app editing UI to build or maintain, admins just open the form in Google
Forms directly.

## Architecture

- `app/routers/submissions.py::get_google_credentials()` takes no arguments
  and builds credentials from `config.GOOGLE_REFRESH_TOKEN` - the one club
  token every Forms/Drive call in the backend uses. There is no per-event or
  per-admin token anymore.
- `POST /forms/{event_id}/attach` (`app/routers/forms.py`) is **idempotent**:
  if the event's form has no `google_form_id` yet, it copies the template
  (`config.TEMPLATE_FORM_FILE_ID`) within the club's own Drive, names the
  copy and the form's own title after the event (two separate calls - Drive's
  `files.copy` only renames the file, the form's title as respondents see it
  is set through `forms.batchUpdate`'s `updateFormInfo`), registers a Forms
  API watch (`config.GOOGLE_FORMS_TOPIC_NAME`) for the Pub/Sub sync pipeline,
  and records the responder URL. None of this repeats on a later call with a
  different email - it only shares the existing form with whatever
  `admin_google_email` the request carries. This is what powers "request
  access for a different email" in the UI: same endpoint, no re-copy, no
  re-rename.
- The request body's email is validated against `config.GOOGLE_ALLOWED_EMAIL_DOMAINS`
  (default `gmail.com,googlemail.com`) before any Drive call - Drive's API
  otherwise queues a pending share for a non-Google address with no error at
  all, which would look like success and never resolve.
- `POST /forms/{event_id}/unattach` deletes the Forms watch, revokes
  **every** admin's Drive permission (not just the most recent one - see
  below), and resets the form row (`form_type='registration'`, all
  `google_*`/`admin_google_email` columns cleared). The form file itself
  stays in the club's Drive; only access to it changes.
- `GET /forms/{form_id}/schema` is new: the old per-admin OAuth cookie session
  used to serve the responses page's column headers directly from the
  frontend. With that gone, the backend now exposes the form's schema
  (`fetch_schema`, unchanged) through an authenticated route instead.
- `PUT /events/{event_id}/status` (`app/routers/events.py`) also publishes or
  unpublishes the event's Google Form (`submissions.py::set_form_publish_state`,
  `forms.setPublishSettings`) whenever the transition crosses the "open"
  boundary, for events whose form is `form_type=google` with a `google_form_id`
  set. **This is not optional** - confirmed empirically that copying the
  template via `drive.files.copy` does not carry over "accepting responses";
  a freshly copied form shows members an unpublished-form page until
  something explicitly publishes it. The Forms API call happens before the
  DB write and is allowed to raise (no try/except) - a failed publish must
  not leave the event "open" while the form still silently rejects
  submissions, which is exactly the failure mode this exists to prevent.

## Multiple admins, one form

`forms.admin_google_email` is a single column - it only ever remembers the
most recently granted email. Early on this was also used to decide "does the
admin viewing this page currently have access", by comparing it against the
email this browser last saved locally. That breaks the moment a second admin
requests access: the column gets overwritten, and the first admin's
still-valid Drive permission now looks revoked to them - a false "request
access" prompt for access they never lost, confirmed by hitting it with two
real admin accounts on the same event.

The `form_access_grants` table (`form_id`, `google_email`, unique per pair)
fixes this by recording every grant, not just the latest. `Forms.granted_emails`
(a relationship-backed property, not a mapped column) exposes the full list
through `Form_model`; `POST /forms/{event_id}/attach` inserts into it
alongside the Drive `permissions.create` call, and `POST
/forms/{event_id}/unattach` revokes Drive access for everyone in it before
clearing it. `admin_google_email` still exists purely as a "last requested"
display convenience - it is no longer what "do I have access" is checked
against; the frontend now checks its saved email against `granted_emails`.

## Who can see and change the Google fields

`GET /events/{event_id}/form` is public, but `google_form_id`,
`google_watch_id`, `admin_google_email` and `granted_emails` are blank unless
the caller is staff (`events.view`). `GET /forms/{form_id}` needs
`forms.manage`.

`PUT /forms/{form_id}` changes only the form type and registration status.
Clients send the whole row back, so it accepts the Google fields and ignores
them; otherwise a client that was shown blanks would unlink the form on its
next save. Only attach and unattach write them (`set_google_form` in
`app/DB/forms.py`).

## Two seven-day clocks

Both of these expire on a timer, both fail quietly, and both have bitten
production. Neither is a bug to fix once - they are standing maintenance.

### The refresh token expires every 7 days

The OAuth client's consent screen is in **Testing** publishing status, and
Google expires refresh tokens issued by a testing client after **seven days**.
Not idle-expiry: a timer that starts the moment the token is minted. Re-mint
with `scripts/setup_google_oauth.py` and paste the result into Infisical
(`/admin-backend`, `dev` and `prod`), then `pm2 restart GDG-backend`.

This is only fixable properly by leaving Testing status, and every route out
has a real cost:

| Option | Why it is not done |
|---|---|
| Publish the app | The **Publish app** button is disabled until the Branding page is complete, and the `drive` scope is *restricted*, so staying unverified past that means Google's warning screen and a 100-user lifetime cap |
| Service account | No Workspace domain, so no domain-wide delegation; the service account would have to own every form in its own Drive, with no human-browsable UI |
| Drop to `drive.file` | Would mean building forms with `forms.create` instead of `drive.files.copy`, losing the editable template and a faster, more reliable copy |

Until one of those changes, **`GET /health/google` is the safety net.** It
attempts a refresh and answers `{"valid": false, "reason": "invalid_grant"}`
once the token is dead. Point an uptime check at it. There is deliberately no
"days remaining" countdown - Google does not report when a token was minted,
so that number could only come from a hand-maintained config value that would
eventually lie.

On 2026-09-20 the token expired at ~13:09 UTC and nothing noticed for seven
hours: the only symptom was a Starlette `RuntimeError: Caught handled
exception, but response already started.` on the webhook path (a background
task raising after the 200 is already sent), the real `GoogleFormAuthExpired`
appeared only in `job_boundary`'s log line, and Sentry was over quota. 11 form
submissions sat unmatched while the event ran the next morning.

### Forms watches expire every 7 days

`forms.watches.create` in `attach_form` is what makes a form notify us at all.
`watches.renew` extends a watch by seven days and resets `expireTime`; once a
watch has actually expired, the only fix is to create a new one. The Forms API
reference says renewing an expired watch fails with `NOT_FOUND`, but Google
really answers 403 `PERMISSION_DENIED` (seen 2026-12-22), the same as for a form
the account can't open. `watches.list` tells them apart: it is empty for the
first and a 403 for the second.

This is the quieter of the two. A dead credential at least raises; an expired
watch just stops sending notifications, so a form attached more than a week
before its event looks exactly like a form nobody filled in.

`app/services/form_watches.py` renews all of them, and recreates any that
already expired (writing the new id back to `forms.google_watch_id`). The
pipeline sweep (`app/services/pipeline_sweep.py`) runs it on the first sweep of
each day in Riyadh; six days of slack means a missed run costs nothing. The day
is claimed with a `form-watches:<date>` row in `pipeline_locks`, so the four
workers and a restart still make one renewal a day. A dead credential or a
failing form is an ERROR in the log and Sentry, and is tried again the next day.
A form the club account can't open (403, such as one from before the cutover
below) is only a WARNING, and the other forms are still renewed.
`POST /forms/watches/renew` (`forms.admin`) runs it now.

**Staging and local dev renew but never recreate.** Their databases are copies
of production's on the same Google account, and Google allows one watch per
form for the whole project, so a watch recreated there would block
production's. They count it as `expired` and leave it.

**Watches can outlive their DB row.** `1uAEk3DoFgcNqdyIyiGrCuEMsjVqjxWazbPDBmh_Pohk`
sent 98 notifications over two days against a form with no `forms` row at all,
each one a `NotFound` deep inside a background task. Nothing reconciles in
either direction - `watches.list` is per-form, so a watch on a form we have
never heard of is not discoverable from here. Deleting a stray one needs its
form id and watch id explicitly.

## What this is not

This does not touch Google's response-sync logic at all.
`extract_email_answer` and the email-shape matching in `sync_form_submissions`
(see [GOOGLE_FORMS_SYNC.md](GOOGLE_FORMS_SYNC.md)) are unrelated to
credentials and must not be touched by future changes here - that doc's fix
for unstable per-form question IDs still applies exactly as before.

## Hard cutover

This was a deliberate hard cutover: forms attached under the old per-admin
OAuth flow are not migrated. Any event still mid-flow when this shipped
simply gets re-attached through `POST /forms/{event_id}/attach` like any
other event.

## Reconnecting from Admin Settings (encrypted DB storage)

An admin with `forms.admin` can also reconnect the club Google account directly
from **Settings → Google Forms** in the admin panel without running
`scripts/setup_google_oauth.py`, updating Infisical, or restarting PM2:

1. `POST /forms/google-auth/start` returns Google's OAuth consent URL with a
   short-lived signed `state` token bound to the acting admin.
2. Google redirects back to `{ADMIN_APP_URL}/settings/google-forms/callback`
   (register this URL under the OAuth client's **Authorized redirect URIs** in
   Google Cloud Console; override with `GOOGLE_FORMS_OAUTH_REDIRECT_URI` if needed).
3. The Admin app posts `{code, state}` to `POST /forms/google-auth/exchange`.
   The backend verifies `state`, exchanges the code server-to-server, confirms
   the signed-in Google account owns `TEMPLATE_FORM_FILE_ID` (rejecting personal
   admin accounts), encrypts the refresh token with `GOOGLE_TOKEN_ENCRYPTION_KEY`
   (HKDF-SHA256 + Fernet), stores it in `google_oauth_credentials`, and clears
   the credential health cache.

`get_google_credentials()` prefers the encrypted `google_oauth_credentials` row
and falls back to `GOOGLE_REFRESH_TOKEN` when no row is stored or
`GOOGLE_TOKEN_ENCRYPTION_KEY` is unset. Every worker reads MySQL directly, so
reconnecting takes effect across all workers immediately with no restart.

## Env vars

See [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md) for
`GOOGLE_REFRESH_TOKEN`, `GOOGLE_TOKEN_ENCRYPTION_KEY`,
`GOOGLE_FORMS_OAUTH_REDIRECT_URI`, `TEMPLATE_FORM_FILE_ID`,
`GOOGLE_FORMS_TOPIC_NAME`, and `GOOGLE_ALLOWED_EMAIL_DOMAINS`.

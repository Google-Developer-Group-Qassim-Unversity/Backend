# Events pipeline

A department books dates, fills in the event and two briefs, and the request
moves Design + Logistics → Media → ready → published as a real event. The
plan and every decision are on Notion (GDG → Features → Events pipeline).

## Stages

`draft` (24-hour hold) → `in_review` (Design + Logistics) ⇄ `returned` (once,
12 hours to fix) → `media` (Design and Logistics both done) → `ready` (all three done) →
`published` (an open row in `events`).

`cancelled` (`POST /pipeline/requests/{id}/cancel`): the requesting department
(or a super admin) drops a request at any stage before publish. It gives up
its dates, every team it had reached gets a notification and an email, and
Design's Notion card turns "Cancelled". It stays readable, listed under
`?stage=cancelled`, until someone deletes it for good (`DELETE
/pipeline/requests/{id}`, cancelled requests only): the row and everything
hanging off it go, the history stays with `request_deleted` as its last entry,
and the Notion card moves to the trash.

Media posts the poster on the club's accounts, so its part opens only when the poster and the place are both done. If
Design or Logistics is reopened before Media finished, Media's part closes and opens again when they are done. A part
Media had finished and was asked to redo stays open. An event published early still goes to Media once both are done.

## Which days

A booking is a list of days, `event_requests.dates`, at most `MAX_BOOKING_DAYS` (4) of them. Most are in a row, and
some have free days between ("Sunday and Tuesday"). The limit counts the days used, never the stretch they cover.
The days between belong to whoever books them, and one that is taken or closed blocks nothing.

- `start_date` and `end_date` are columns calculated from `dates`; nothing can set them. The code asks
  `app/booking_days.py` what a list of days means.
- The API takes `dates`. A client that sends only `start_date` and `end_date` means every date between them when it
  books. When it moves a booking, both ends moving by the same amount move every day with them, and anything
  else is every date between. Responses always carry both, plus `dates`.
- Logistics' confirmation sent without `dates` keeps the days it had, so an old form never fills a gap.
- Google Calendar and the Meet series repeat on the other days (`RDATE`) instead of daily. Notion's "Event date"
  holds one stretch, so it shows the first days in a row, and the card's text lists every day.

## Closed days

Logistics closes days in blocks (`booking_blocks`): one or more days, next to
each other or not, with a required reason and the member who closed them. Each
closed day is a `booking_bans` row pointing at its block. The calendar shows
every closed day's reason, block and closer. `PUT /pipeline/calendar/bans`
makes a block (a day already closed moves to it), `DELETE
/pipeline/calendar/bans` reopens single days, `PATCH` / `DELETE
/pipeline/calendar/blocks/{id}` change a block's reason or reopen it whole. A
block left with no days is deleted.

## Who can do what

Permissions live in `app/services/permissions/catalogue.py` and are enforced by
the guards in `app/services/permissions/guards.py` (see `docs/PERMISSIONS.md`).
A department's current-semester leader and VPs act for it and can grant that to
its members; super admins act for every department and hold every catalogue
permission automatically.

A super admin may also book over other requests when booking or re-dating.
`GET /pipeline/overlaps?from=&to=` lists existing bookings and potential email
recipients. The booking then says what happens to each request in `bumps`:

- `keep` leaves it unchanged, so both bookings coexist. No override email or
  notification is sent. This is the only choice for a published event.
- `reschedule` sends it back to a draft holding no dates (`undated_reason`
  `overridden`). Its details and briefs stay, the teams' parts go back to
  briefs, and Logistics' confirmation is dropped.
- `cancel` cancels it.

Rescheduled or cancelled requests get an override notification and email.
Holders of `pipeline.override_bookings` can book over existing requests, never
over a closed day: a closed day is closed for everyone, including super admins,
direct events and moved events, until someone with `pipeline.bans` reopens it
(approving an exception for a closed day reopens it). Closing a day leaves
published events on it where they are. `pipeline.override_lockout`, `pipeline.edit_submitted` /
`pipeline.edit_any_request`, and `pipeline.publish_early` lift the lockout,
post-submit freeze, and all-teams-done gate (super admins hold all of these
automatically). The 4-day limit, one live hold per department, the 24-hour hold
at submit, and Design's one return within two days bind everyone. Design,
Logistics and Media are the
departments on the current semester's roster whose names contain those words,
ignoring case (`app/DB/pipeline_teams.py`); none or two matches leaves the team
unset, and submit says so. Their leaders and VPs get the team's permissions
from `TEAM_PERMISSIONS` in `app/services/permissions/catalogue.py`.

## Time

Every rule reads the clock through `app/services/event_pipeline_clock.py`
(UTC `now`, Riyadh `today`); tests freeze it. Reads never trust stale rows: an
expired hold is free the moment it expires.

The sweep (`app/services/pipeline_sweep.py`) does the side effects - marking
expired holds, growing late penalties - every 5 minutes inside the backend.
All four workers run the loop; `GET_LOCK('pipeline_sweep')` lets one sweep at
a time. `POST /pipeline/sweep` (super admin) runs it now.

## Deliverables

What a team hands back, the way a brief is what the requesting team asks for:
JSON on the team's `event_request_tasks` row (`deliverable`,
`deliverable_version`), one Pydantic model per team in
`app/services/event_deliverables.py`. A team cannot finish while
`deliverable_missing` lists anything.

- **Logistics confirms the event as it was booked**: dates, each day's mode,
  daily times, venue and room, the Google Meet link for online days, the
  responsible club member (`GET /pipeline/people`), event type and
  description. It opens prefilled from the request and the Logistics brief
  (`PUT .../deliverables/logistics` saves a draft). Confirming
  (`POST .../tasks/logistics/complete`) checks it, and other dates move the
  request under the booking rules, inside the booking lock; the requesting
  department gets a `dates_changed` notification and email.
- **What Logistics changes, it explains.** `event_deliverables.changes`
  compares the confirmation with the prefill (`CONFIRMED_FIELDS`: dates, day
  modes, times, venue, room, type, description; a blank on either side is
  not a change). Any change makes `change_reason` required
  (`confirm.change_reason` in `deliverable_missing`; the task's
  `confirmation_changes` lists the fields). The reason and the list of
  changes go to the requesting department: with the `dates_changed` email
  when the dates moved, otherwise with a `confirmation_changed` one; both
  land in the notification payload and in the history (`dates_moved`, and
  Logistics' `task_done`).
- **A Meet link can be generated** (`POST .../deliverables/logistics/meet`)
  when the confirmation has an online day, dates and times: a calendar event
  with a Meet room on the club's events calendar, through the organizer
  account in `GOOGLE_MEET_*` (`app/services/google_meet.py`; the room is set
  open to anyone with the link, hosts present, attendance report, nothing
  recorded). The link and the calendar event id are kept on the confirmation;
  generating again replaces both and deletes the old event. Confirming moves
  the calendar event to the confirmed times after the commit, best effort.
  `actions.can_generate_meet` is false, and the button hidden, until the four
  settings are set. The team's calendar entry (below) shows the link in its
  description like any other Meet link, through its own sync.
- **Design uploads the poster** (`POST .../poster`, PNG/JPEG/WebP up to
  10 MB, stored in R2 under `event-images/`). Design can replace it until the
  event is published.
- **Design hands over the presentation template** (`POST .../template`: a
  PDF or PowerPoint file up to 30 MB, stored in R2 under `event-templates/`,
  or a `url` form field such as a Google Slides link; `DELETE .../template`
  takes it back). Optional, until the event's last day. It is
  `template_url` and `template_name` on Design's deliverable, next to the
  poster.
- **Media says where it shared the event**: the club's WhatsApp and Telegram
  channels (`whatsapp_telegram`), X, Instagram, TikTok, or `other` with its
  name in `other_platform`, each with the post's link in `links` if it has
  one (`PUT .../deliverables/media` saves a draft; it opens empty). WhatsApp
  and Telegram are required (`share.whatsapp_telegram`); the rest is
  optional. A ticked `other` needs its name (`share.other_platform`) and a
  link must be a web link (`share.links.<platform>`). Media's `task_done`
  history keeps the platforms; its draft saves leave no history.

## Delivery points

Design, Logistics and Media earn up to 50 points on each event they work
(GDG-59; `app/services/pipeline_kpi.py` has the rubric). Items come from
what the team hands over (poster, confirmation, WhatsApp + Telegram, the
template, the Meet link, each platform), from finishing on time (Design a day
before the event, Logistics three, Media two; decided the first time the team
finishes), and from extras the team ticks on the request
(`PUT .../tasks/{team}/extras/{item}`: hospitality, bus, organisation,
campaign, coverage; organisation and coverage open on the event's last day).
An item that doesn't fit the event (the bus without an on-site day, the Meet
link without an online one) doesn't count towards the maximum. Everything
locks three days after the event's last day.

- The request's `kpi` shows each team's items and total to whoever holds
  `kpi.view` (super admins by default); each task's `extras` lists its ticks
  for the team, and `actions.can_tick` says which teams can tick now.
- The ticks, the on-time result and the grant id live in the task's `kpi`
  JSON. Ticks leave no history.
- Publishing grants each team's total to its department, as grants on one
  hidden bonus attached to the event: they count in the department's total
  without a line in public history. Later ticks, the template, or a team
  finishing after publish update the grants until the lock. A cancelled
  request earns nothing.
- `GET /kpi/targets?month=YYYY-MM` and `PUT /kpi/targets/{month}`
  (`kpi.targets`) give every leaderboard department of that month's semester
  0 to 50 target points, on one hidden bonus per month (`monthly_targets`),
  and show what each earned from delivery points on events that started that
  month.

## Who did what

Every "who" sits next to its "when". On `event_requests`:
`requested_by`/`requested_at`, `submitted_by`/`submitted_at`,
`returned_by`/`returned_at`, `published_by`/`published_at`,
`cancelled_by`/`cancelled_at`. On each team's task: `done_by`/`done_at`.

`pipeline_history` (`app/services/pipeline_history.py`) keeps everything in
order, written in the same transaction as the change: booking, new dates,
edits, submit, return
(with the notes), resubmit (with any lateness), Logistics' confirmation edits
and date moves (from and to), every poster upload (with the one it replaced),
each team finishing, publish, cancel, bans (on the calendar and on each
request they undated), and a published event being deleted. What the sweep
does on its own has no actor. Typing into a form is one row per person per 30
minutes. `request_id` has no foreign key, so the history outlives a request
deleted with its event. The request page shows it as "Who did what".

## Emails

A department email goes to every member of the department's current roster.
Every send is an `email_jobs` row (type `blast`) and shows in the email jobs
page. On staging and in local development it goes to whoever did the step
instead (`app/services/email_redirect.py`, `docs/STAGING.md`).

## Design's Notion board

When a request reaches Design, the backend writes its card on the design
team's Notion board and keeps it in sync - returned, resubmitted, poster
uploaded, dates moved, done, published, cancelled - without blocking any step:
the transition commits, the card is written after, and the sweep retries what
failed. `app/services/pipeline_notion.py` says what a card holds; the setup steps
are on Notion (Events pipeline → Design's Notion board). Off until
`NOTION_TOKEN` and `NOTION_DESIGN_DATABASE_ID` are set.

## The team's Google Calendar

Every request is on one Google Calendar from the moment its dates are booked
(`app/services/pipeline_calendar.py`): tentative and titled `[Held]` while it
is a draft, then `[In review]`, `[Returned]`, `[Media]`, `[Ready]`, and plain
once published - the colour is the stage too. The description has who asked,
which teams are done, each day's mode, the Meet link, the poster and a link to
the request. A request with daily times is a daily entry over its days;
without, all day. Before Logistics confirms, times and venue are the ones
asked for; after publish, the entry follows the event, so edits and Meet-link
changes from the events page show up. It comes off when the request stops
holding dates (hold expired, ban, cancel) and when its event is deleted.

Same shape as the Notion card: every transition marks the request's row in
`pipeline_calendar_entries` in its own transaction, the write happens after
the commit, and the sweep retries what failed (error kept on the row). The row
has no foreign key, so it outlives a request deleted with its event. The entry
id is derived from the request id and the environment, so a write can always
be run again and staging never touches prod's entries.

It is written as the account that can edit the calendar - a person's own,
not the club's - with a token of its own, on a published OAuth client of its
own so the token does not expire weekly: `GOOGLE_CALENDAR_ID`,
`GOOGLE_CALENDAR_REFRESH_TOKEN`, `GOOGLE_CALENDAR_CLIENT_ID` and
`GOOGLE_CALENDAR_CLIENT_SECRET` (`docs/ENVIRONMENT_VARIABLES.md`). Either
unset, nothing is sent and the marks wait; setting them writes them all.

## Publish and amendments

Submitting a request creates its linked draft row in `events` (`event_requests.event_id`).
While the event is in the pipeline, core facts and event settings are edited from
the request (`PUT /pipeline/requests/{id}/event`, `POST /pipeline/requests/{id}/amend`),
which keeps the draft event, booking calendar, Google Calendar, Notion card and
team tasks in sync.

`POST /pipeline/requests/{id}/publish` moves the linked event to `published`,
applying the points tier from `composite_actions` (see `docs/HARDCODED_ACTION_IDS.md`),
Logistics' confirmed schedule/venue/Meet link, and Design's poster. A late penalty
is applied on an event bonus. After publish, edits from either the pipeline
or the Events page flow through the same sync path.

## Not built yet

- Brief attachments are links, not uploads.

## Asking for a late or closed day

A department that needs a day inside the lockout, or one Logistics closed, asks for it with a reason
(`POST /pipeline/exceptions`, `app/services/booking_exceptions.py`): one open question per department,
never for a day another event holds. Whoever holds `pipeline.answer_exceptions` approves or declines.
Approving books the days as an ordinary draft in the asker's name, with the usual 24-hour hold. Both
steps email the other side.

## Who has a team's task

`PUT /pipeline/requests/{id}/tasks/{team}/taken` puts the caller's name and an optional expected day on
an open task; anyone who works that team can take it over or drop it (`DELETE`). It is on every
request in a list (`task_states[].taken_by`), so the requesting department sees a name. It isn't in the
history, whose actions shipped app builds know by name.

## The warning before a hold ends

The sweep emails a draft's department once, 4 hours before its 24-hour hold ends (`warn_ending_holds`,
`HOLD_WARNING`). `GET /pipeline/me` returns these limits as `rules`, so Admin explains the real ones.

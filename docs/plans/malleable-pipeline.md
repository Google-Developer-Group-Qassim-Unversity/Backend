# Malleable events pipeline

Status: decided and built as **Direction A** on `docs/malleable-pipeline-design` (stacked on `feat/gdg-56-pipeline-event-bridge` in Backend and Admin).
Mocks: `~/code/projects/gdg-q/mocks/malleable-pipeline/index.html`.

## Decisions settled by Albrrak773

1. **Direction A** wins, with the UI critic's fixes folded in (localized course-of-bricks booking calendar with overlap resolution, per-day online/on-site rows, reopened diffs inside `DoorPanel` with one action per `Door`, 5-column mobile station rail, 44px targets, Najdi Arabic copy).
2. **The draft event stays at submit** (GDG-56 decision 1 kept).
3. **Permissions:** `pipeline.edit_event_settings` (`dept`) is seeded in the migration to every department holding `pipeline.request` today (including `shared_permissions` when `pipeline.request` is shared). Every other new key starts super-admin-only.
4. **Published events are editable from both `/pipeline/requests/{id}` (with team reopen in the same sheet) and `/events/{id}`.** Both flow through one canonical write path so the request, live event, booking calendar, Google Calendar, Notion, Meet, and teams stay in sync.
5. **Early publish is wired up** via `pipeline.publish_early` (`club`, super-admin-only by default), keeping the existing `publish-panel.tsx` copy.

## Goal

On the Events page, an admin can change any fact about an event at any time. In the events pipeline, a request freezes as soon as a department submits it. When something outside the club changes, such as the college moving a hall, shifting a date, or forcing a session online, the team gets stuck.

The goal is simple: a request in the pipeline should be as easy to change as an event. Anyone holding the right permission (super admins automatically, plus any department granted that permission) should be able to change a request's core facts at any stage, before or after publish, while the pipeline keeps the event, calendar, Notion, and teams' work honest.

## What is stiff today

Every stuck scenario below comes straight from `app/services/event_pipeline.py`, `app/services/pipeline_event.py`, and `Admin/components/pipeline/request-view.tsx` on `feat/gdg-56-pipeline-event-bridge`.

### 1. The college moves the date

`event_pipeline.redate()` (`PUT /pipeline/requests/{id}/dates`) exists, but it was built only for a request that lost its dates to a ban or an expired hold:

- **Hidden in the Admin UI.** `request-view.tsx` (line 163) renders `<Redate>` only when `!request.start_date || holdRanOut`. Once a request holds dates, there is no button anywhere in the Admin app to change them, not even for a super admin.
- **Hardcoded to super admins.** `event_pipeline.py` (line 540) rejects `PUT /dates` with `409 still_held` unless `caller.access.is_super_admin`.
- **Blocked inside the 4-day lockout.** `_check_bookable()` (line 385) refuses any `start_date < today + 4` for everyone, including super admins. If the college pushes Tuesday's event to Thursday two days out, the pipeline cannot move it.
- **Silently leaves downstream work stale.** Even if a super admin calls `PUT /dates` directly, `redate()` trims `request.day_modes` to overlapping days (leaving newly added days with no mode at all), never touches Logistics' saved `task.deliverable` (which keeps the old dates, day modes, venue, and Meet link), never updates the Google Meet calendar event, never calls `notion.mark()`, and never notifies or reopens Design, Logistics, or Media.
- Logistics can move dates once while its task is `open` (`_apply_confirmation`, line 1181), which updates `request.start_date`/`end_date`/`day_modes` and notifies the requesting department. Even then, it still obeys the 4-day lockout, cannot bump or overlap, never notifies Design (whose poster may already carry the old date) or Media, and locks the moment Logistics clicks Done.

### 2. The hall or venue changes after Logistics confirms

Once Logistics marks its task `done`, `_require_open_task()` (line 997) rejects `PUT /deliverables/logistics` and `POST /tasks/logistics/complete` with `409 cannot_complete`. Request details and briefs are frozen (`EDITABLE_STAGES = {DRAFT, RETURNED}`, line 655). Under GDG-56, `PUT /events/{id}` rejects the draft event with `409 in_pipeline` (`pipeline_event.refuse_if_held`, line 335).

If the college reassigns Hall 1 to Hall 3 while the request is in `in_review` (with Logistics done), `media`, or `ready`, nobody in the club can update the hall anywhere in the system until the event goes live with the wrong hall and someone rushes to patch `/events`.

### 3. Switching online and on-site mid-pipeline

Whether each day is `on_site` or `online` lives in two JSON maps: `request.day_modes` (frozen after submit) and `logistics.deliverable.day_modes` (frozen once Logistics is done). Switching on-site to online mid-pipeline requires updating `day_modes`, generating or pasting a Meet link (`check_meet_generation`, line 1050, rejects once Logistics is done), and clearing the venue. Switching online to on-site requires a venue/room and possibly buses for female students. Today none of that can happen after Logistics finishes, and even while Logistics is open, flipping the mode never alerts Design (poster says "Online" vs "Hall 2") or Media.

### 4. Renaming or editing details after submit

Once a request moves past `draft`, `can_edit()` (line 658) is `False` for everyone, including super admins. The only way to unlock `DetailsForm` or a brief is for Design to click Return (`can_return`, line 874). Return only works if the request is still in `in_review`, Design's task is still `open`, `return_count == 0`, and fewer than 48 hours have passed since submit (`RETURN_WINDOW`). Worse, returning puts the department on a 12-hour fix clock (`FIX_WINDOW`) with a late penalty (`1` point per late day). Fixing a workshop title, presenter name, description, or points tier should never require burning Design's one return or threatening a penalty.

### 5. Something changes after publish

Once published, `pipeline_event.holds(request)` becomes `False`. The Events page takes over (`PUT /events/{id}`), which updates `events`, triggers member push notifications (`push_cases.event_changed`), and marks `pipeline_calendar`.

Meanwhile `event_requests` stays frozen at its publish-time snapshot:

- **Booking overlaps drift.** `takes_its_days()` and `overlapping()` read `event_requests.start_date` and `end_date`. If a published event moves from Monday to Thursday via `/events`, the pipeline calendar still blocks Monday and leaves Thursday open for another department to book over it.
- **Teams are left in the dark.** `PUT /events/{id}` does not call `pipeline_notion.mark()`, does not write to `pipeline_history`, and does not notify or reopen Design, Logistics, or Media. Members get a push notification about Thursday, while Design's poster and Media's posts still say Monday.
- **The pipeline request page is dead.** You cannot amend dates, place, poster, or details from `/pipeline/requests/{id}` after publish.

## What we keep, change, or replace from GDG-56

GDG-56 (`feat/gdg-56-pipeline-event-bridge`) is useful groundwork. Here is how each part holds up under this goal:

- **Keep:** `pipeline_event.sync()` projecting pipeline facts onto the draft event, publish as a status flip (`draft -> published`) with `open_registration`, cancel deleting the draft event, sweep backfill for existing requests, and the Publish station's member preview and checklist.
- **Replace (GDG-56 decision 2):** GDG-56 let anyone holding `pipeline.request` edit the draft event's settings (`level`, `meeting_url_visibility`). That violates the permission rule. Those settings get their own permission (`pipeline.edit_event_settings`).
- **Change (GDG-56 decision 3):** "Edits never reset approvals" was true only when settings were the only editable fields. Once dates, location, mode, and title can change mid-pipeline, edits need clear reopen and notification rules.
- **Change (GDG-56 decision 7 & post-publish boundary):** After publish, `/events` and the pipeline must stop drifting apart. Post-publish edits must keep `event_requests` (dates, title, calendar reservation) and Notion in sync, and let editors notify or reopen teams when a live event moves. Whether `/events/{id}/edit` stays locked (`409 in_pipeline`) before publish depends on the direction below.
- **Revisit (GDG-56 decision 1: draft event at submit vs booking):** During the 24-hour draft, the request is already completely editable: dates, times, venue, mode, title, and briefs can all change freely and no teams are involved. Creating an `events` row at booking forces either fake placeholder titles, times, and point logs (since `events` and `logs` require them) or making core `events` columns nullable across the backend, Website, and iOS app, and then deleting churn rows every time a 24-hour hold expires. Keeping draft creation at submit (Directions A and B) gives zero churn and still solves every post-submit stiffness problem. Only Direction C creates the event at booking, and that is one of its main costs.

## Directions

Three genuinely different ways to make the pipeline malleable. Each maps directly to a clickable mock in `~/code/projects/gdg-q/mocks/malleable-pipeline/`.

### Direction A: Unified amendment sheet with smart impact and selective reopen (recommended)

Keep the five-station request page and GDG-56's draft-event projection. Add one unified **Edit event** (`تعديل الفعالية`) flow accessible from the request header at any stage (in review, returned, media, ready, or published) for anyone with the matching permission.

How it works:

1. Clicking **Edit event** opens a slide-over sheet (full-screen sheet on phones) with the event's live canonical facts: title, description, dates (with calendar picker and lockout/overlap override when permitted), daily times, per-day online/on-site mode, venue/room or Meet link, presenter, registration, and points tier.
2. As fields change, an **Impact on teams** section at the bottom of the sheet shows the exact diff (`old -> new`) and computes a smart default per team (`Reopen`, `Notify only`, or `No change`). An editor holding `pipeline.reopen_tasks` can toggle any team's action before saving, and writes a short reason for the change.
3. One backend service (`pipeline_amendment.apply`) writes the change atomically: updates `event_requests` and Logistics' confirmed deliverable together (so the two never disagree), syncs the draft or live `events` row, updates `pipeline_calendar`, `pipeline_notion`, and the Google Meet calendar event, records one immutable amendment entry in `pipeline_history` (plus `event_history` and member push if published), reopens chosen tasks without wiping their deliverables, and sends notifications/emails.
4. Teams see a highlighted **What changed** banner at the top of their station showing `old -> new`, who changed it, and why, with their previous work still intact to update.
5. After publish, editing on `/events/{id}/edit` also runs a lightweight sync-back to `event_requests` (updating `start_date`, `end_date`, `title`, and Notion) so calendar bookings never drift, while editing from the request page lets an admin update the live event and optionally open a post-publish revision task for Design, Logistics, or Media without unpublishing the event.

**Costs:**

- **Schema and migrations:** Small and additive. New enum values on `PipelineHistoryAction` (`amended`, `task_reopened`, `event_synced_back`) and `PipelineNotificationKind` (`request_amended`, `task_reopened`), plus two nullable columns on `event_request_tasks` (`reopened_at`, `reopen_note` or `last_change` JSON) so each station can render what changed since the team last finished. No columns moved off `event_requests` or `events`.
- **iOS v1.1.3 compatibility:** Full. Existing response shapes, stage enums, and task statuses stay unchanged. New `actions` booleans and change metadata are additive. Reopened tasks use the existing `open` status, which v1.1.3 already lists in the team inbox.
- **Team approvals:** Smart defaults protect teams from silent breakage (moving a date defaults to reopening Design, Logistics, and Media), while explicit override prevents pointless churn (fixing "Hall 2" to "Hall 2B" can notify Design instead of forcing a new poster upload).
- **Main downside:** The data still lives across `event_requests`, `logistics.deliverable`, and `events`, so all post-submit edits must flow through `pipeline_amendment.apply` to guarantee they stay in sync.

### Direction B: Direct station unlocking with fixed automatic rules

Keep the strict ownership model of the five stations. No separate amendment sheet. Instead, unlock each station's existing form in place for anyone with the matching permission:

- On the **Event** station, an **Edit** button unlocks `DetailsForm` and an inline date picker even after submit.
- On the **Logistics** station, an **Edit confirmation** button unlocks `LogisticsConfirmation` even after Logistics is `done`.
- On **Design** and **Media**, a **Reopen** button returns the task to `open` with a note.

Consequences are fixed rules in backend code (no per-edit picker): changing dates or mode always reopens Logistics, Design, and Media; changing venue always reopens Design and Media; changing title or description notifies without reopening. After publish, `/events` owns the event and writes back dates/title to `event_requests` plus sends a passive notice to teams.

**Costs:**

- **Schema and migrations:** Same small additive migration as Direction A.
- **iOS v1.1.3 compatibility:** Full (same additive contract).
- **Team approvals:** Rigid. Fixed rules either over-reopen (changing a room number reopens Design and blocks publish until Design clicks Done again) or under-reopen (renaming a talk does not reopen Design even though the old title is painted on the poster).
- **Main downside:** Compound emergencies fragment across stations. When the college moves a workshop's date and pushes it online, the editor has to unlock the Event station to change dates and mode, save, jump to the Logistics station to generate a Meet link and clear the hall, save again, and only then see what happened to Design and Media. It also exposes the awkward split between "what the department asked" on Event and "what Logistics confirmed" on Logistics.

### Direction C: One event record from booking, pipeline as a side rail

Drop the two-record model completely. Create the `draft` row in `events` at booking (or at first save) and add an `event_schedule_days` table (`event_id`, `date`, `mode`, `start_time`, `end_time`, `venue`, `room`) as the single source of truth for event schedule and place. `event_requests` shrinks to workflow only: `event_id` (NOT NULL, unique), stage, hold timer, briefs, task statuses, and a read-only `submitted_snapshot` JSON taken at submit so Logistics can still see what was originally asked.

There is no longer a separate "pipeline details form" and "Events edit page", and GDG-56's `409 in_pipeline` edit lock goes away. The request page becomes an Event-first editor (mirroring `/events/[id]`) with the three teams (Design, Logistics, Media) in a live readiness rail beside the editor. Editing any field updates `events` directly and flags affected teams in the rail, identically before and after publish.

**Costs:**

- **Schema and migrations:** Heavy. Needs a new `event_schedule_days` table, nullable `events` columns or deferred point logs for bookings that have no title/points tier yet, and a data migration copying every existing `event_requests` row and Logistics confirmation into `events` + `event_schedule_days`. Every query on `events`, `logs`, Website, and the public API must be audited for draft/nullable safety.
- **iOS v1.1.3 compatibility:** Possible, but expensive. The backend has to keep a compatibility serializer that reconstructs `EventRequestDetail.details` and `logistics.deliverable` from `events` + `event_schedule_days`, and translates v1.1.3's `PUT /details` and `PUT /deliverables/logistics` writes back onto `events`, until every shipped iOS build ages out.
- **Team approvals:** Cleanest long-term model once built, because there is literally one record to edit from booking through post-event.
- **Main downside:** High migration and regression risk across `events`, `logs`, Website, and iOS, and it replaces the five-station mental model the teams already learned.

### Comparison

| Dimension | A: Amendment sheet + impact | B: Unlocked stations + fixed rules | C: Single event record + rail |
|---|---|---|---|
| Compound edit (date + hall -> online) | One sheet, one save | Jump across 2-3 stations | One form, direct save |
| Team reopen control | Smart defaults, editor can override | Fixed backend rules | Manual/flagged per team in rail |
| Schema & migration risk | Low (additive enums + 2 task cols) | Low (same as A) | High (`events` + new table + data backfill) |
| iOS v1.1.3 compatibility | Native, additive | Native, additive | Needs read/write compatibility adapter |
| Fits GDG-56 groundwork | Extends directly | Extends directly | Replaces GDG-56's sync and Events lock |
| Post-publish team follow-up | Full (in-place + optional revision) | Passive notice only | Full (same screen before/after publish) |

## What happens to the pipeline on each change

### Stage and lifecycle rules

- **In `draft` (before submit):** Every field and date is freely editable with no reason required and no team notifications. Re-dating still enforces calendar rules unless the caller holds the override permissions.
- **After submit, before publish (`in_review`, `returned`, `media`, `ready`):** Amendments require a short reason (shown to affected teams and logged). If any team is reopened:
  - Reopening Design or Logistics moves a `ready` or `media` request back to `in_review` (so Publish waits until the reopened team finishes again). If Design is reopened while Media is `open`, Media stays visible with a "Design is updating the poster" notice rather than losing its draft.
  - Reopening only Media moves a `ready` request back to `media`.
  - **Existing deliverables are never deleted.** Design keeps its uploaded poster (ready to replace); Logistics keeps its confirmation prefilled with the newly amended values; Media keeps its saved links.
- **After publish (`published`):** Editing never unpublishes the live event (`stage` stays `published`, `events.status` stays `published`).
  - `events` updates immediately, triggering `push_cases.event_changed` for registrants on date/time/location/link changes and writing an `event_history` row.
  - `event_requests` updates in the same transaction so `takes_its_days()` reserves the new dates and releases the old ones.
  - If the editor reopens Design, Logistics, or Media on a published request, that task flips to `open` with a post-publish revision badge and appears in `GET /pipeline/inbox` (updating `inbox()` to include `published` requests that have an `open` task). When Design uploads a new poster on a published request, it immediately updates `events.image_url`.

### Impact matrix (smart defaults in Direction A)

| Change | Design (`open` / `done`) | Logistics (`open` / `done`) | Media (`open` / `done`) | Requesting dept | Sync & external systems |
|---|---|---|---|---|---|
| **Dates or daily times** | `done`: **Reopen** (poster shows date/time). `open`: **Notify** | `done`: **Reopen** (hall/Meet booking must match), unless editor confirmed new booking or Logistics edited. `open`: **Notify** + prefill updates | `done`: **Reopen** (posts carry old date/time). `open`: **Notify** | **Notify** (if edited by someone else) | Calendar lock + overlap/lockout checks; sync `events`; update `pipeline_calendar`, Notion card, and Google Meet calendar event; push registrants if published |
| **Online <-> on-site or day modes** | `done`: **Reopen** (poster shows venue vs online). `open`: **Notify** | `done`: **Reopen** (needs venue/room or Meet link, unless supplied in the same edit). `open`: **Notify** | `done`: **Reopen** (post copy changes). `open`: **Notify** | **Notify** (if edited by someone else) | Sync `location_type`, `location`, `meeting_url` on `events`; enforce Meet link / venue rules; update calendar & Notion; push registrants if published |
| **Venue or hall / room** | `done`: **Notify** by default (reopen toggleable; venue switch suggests **Reopen**, room tweak suggests **Notify**). `open`: **Notify** | If edited by Logistics or with confirmed venue/room: stays `done` and updates confirmation in place. Otherwise `done`: **Reopen** | `done`: **Notify** (toggleable to reopen if already posted). `open`: **Notify** | **Notify** (if edited by someone else) | Sync `events.location` and `logistics.deliverable.venue`/`room`; update calendar & Notion; push registrants if published |
| **Meet link** | Untouched (posters do not print raw Meet URLs) | Stays `done` (updates `logistics.deliverable.meet_link` in place) | Untouched | **Notify** (if edited by someone else) | Sync `events.meeting_url`; push registrants per visibility if published |
| **Title (rename) or event type** | `done`: **Reopen** (title is on the poster). `open`: **Notify** | **Notify** only (hall reservation rarely breaks) | `done`: **Reopen** (posts carry title). `open`: **Notify** | **Notify** (if edited by someone else) | Sync `events.name`, `pipeline_calendar`, Google Meet event title, and Notion title |
| **Description or presenter** | `done`: **Notify** (toggleable to reopen if presenter is on poster). `open`: **Notify** | **Notify** only | `done`: **Notify**. `open`: **Notify** | **Notify** (if edited by someone else) | Sync `events.description` and Notion card body |
| **Registration, audience, official, points tier, partners** | **Notify** only if audience or registration changed | **Notify** if audience (campus side / buses) or `is_official` changed; else untouched | **Notify** if registration changed | **Notify** (if edited by someone else) | Sync `events.is_official`, `forms.form_type`, `_sync_points()`; reset `meeting_url_visibility` from `accepted` to `public` if registration turns off |
| **Event-only settings (`level`, `meeting_url_visibility`)** | Untouched | Untouched | Untouched | Untouched | Sync `events` directly (as in GDG-56) |
| **Poster replaced by Design** (even at `ready` or `published`) | Stays `done` | Untouched | `done`/`open`: **Notify** (new poster ready) | **Notify** | Sync `events.image_url` and Notion card |

### Notifications and history

- **Who gets told:** Every reopened or notified team receives a `PipelineNotifications` dashboard entry (`request_amended` or `task_reopened`) and a bilingual department email listing the exact field changes (`old -> new`), the editor's reason, and whether their task was reopened or only updated for awareness. If an editor amends a request belonging to another department, the requesting department gets the same notification and email.
- **History:** Draft autosaves keep the 30-minute collapsing in `pipeline_history.py` (`DETAILS_EDITED`, `BRIEF_EDITED`). Post-submit amendments write a distinct, **never-collapsed** `PipelineHistoryAction.AMENDED` row storing:
  - `changes`: `{field: [old, new]}`
  - `reason`: text entered by the editor
  - `reopened`: list of team names reopened
  - `notified`: list of team names notified
  - `stage_before` / `stage_after`
  Standalone task reopens write `PipelineHistoryAction.TASK_REOPENED` with `team` and `reason`. Post-publish edits from `/events` write `PipelineHistoryAction.EVENT_SYNCED_BACK` alongside the `event_history` row so both timelines agree.

## New permissions

Rule (also added to `gdg-backend/AGENTS.md`): every "who can do X" is its own key in `app/services/permissions/catalogue.py` (`Perm` + `CATALOGUE`), grantable to and revocable from any department on `/permissions`. Never piggy-back on an existing permission or hardcode `is_super_admin`. Super admins hold every catalogue permission automatically through `Access.can()`.

Why some permissions come in `dept` and `club` pairs: in `access.py`, a `dept`-scoped permission only matches the holder's own department(s). If Logistics or an Operations team needs to fix dates or details on *another* department's request, they need a `club`-scoped permission (the same pattern `club_structure.manage_roster` / `club_structure.manage` and `permissions.grant` / `permissions.manage` already use).

### Catalogue additions

| Key (`Perm`) | Scope | English label | Arabic label | Gates | Default assignment |
|---|---|---|---|---|---|
| `pipeline.view_all` | `club` | See all departments' requests | عرض طلبات جميع الأقسام | Viewing any department's requests and calendar details without being a super admin | None (super admins only) |
| `pipeline.edit_submitted` | `dept` | Edit a submitted request's details | تعديل تفاصيل طلب القسم بعد إرساله | Amending details/briefs on the department's own submitted requests (`in_review` through `ready`) | None (super admins only) |
| `pipeline.edit_any_request` | `club` | Edit any department's submitted request | تعديل أي طلب بعد إرساله | Amending details/briefs on *any* department's submitted requests (also implies read visibility) | None (super admins only) |
| `pipeline.redate` | `dept` | Change a request's dates | تغيير تواريخ طلب القسم | Moving dates on the department's own request while it still holds dates | None (super admins only) |
| `pipeline.redate_any` | `club` | Change any request's dates | تغيير تواريخ أي طلب | Moving dates on *any* department's request while it holds dates (replaces `is_super_admin` in `redate()`) | None (super admins only) |
| `pipeline.override_lockout` | `club` | Book or move within the lockout window | الحجز أو النقل ضمن فترة القفل | Bypassing `LOCKOUT_DAYS` (today + 3 days) when booking or re-dating | None (super admins only) |
| `pipeline.override_bookings` | `club` | Book over banned or taken days | الحجز فوق الأيام المغلقة أو المحجوزة | Booking/re-dating over banned days and bumping/coexisting with overlapping requests (replaces `is_super_admin` in `_check_bookable()` and `GET /pipeline/overlaps`) | None (super admins only) |
| `pipeline.edit_confirmation` | `club` | Edit Logistics' confirmation after it is done | تعديل تأكيد اللوجستيات بعد إنهائه | Changing confirmed venue, room, times, mode, or Meet link after Logistics marked `done` | None (super admins only) |
| `pipeline.reopen_tasks` | `club` | Reopen a finished team's task | إعادة فتح مهمة فريق بعد إنهائها | Reopening Design, Logistics, or Media back to `open` (and overriding default reopen choices) | None (super admins only) |
| `pipeline.edit_event_settings` | `dept` | Edit a pipeline draft event's settings | تعديل إعدادات مسودة الفعالية في المسار | `PUT /pipeline/requests/{id}/event` (`level`, `meeting_url_visibility`); replaces GDG-56 decision 2 | None until approved (or seed to `shared_permissions` if every dept should set its own draft's level/visibility as in GDG-56) |
| `pipeline.edit_published` | `dept` | Amend a published event from the pipeline | تعديل فعالية منشورة من المسار | Amending a `published` request from the pipeline (and syncing changes to the live event). Combined with `pipeline.edit_any_request` for cross-department published edits | None (super admins only) |
| `pipeline.publish_early` | `club` | Publish a request before all teams finish | نشر طلب قبل إنهاء كل الفرق | Optional: publishing before `stage == ready` (currently shown in `publish-panel.tsx` copy for super admins, though `can_publish()` blocks it in code) | None (super admins only) |

**Nothing changes for existing users on deploy:** none of the new keys are seeded into `shared_permissions`, `department_permissions`, or `TEAM_PERMISSIONS` by default. Super admins immediately get every key via `Access.can()`, matching and expanding their current powers; Albrrak773 can grant any key (for example, granting `pipeline.edit_confirmation` and `pipeline.redate_any` to Logistics, or `pipeline.edit_event_settings` to all leaders/VPs) straight from `/permissions` with no deploy.

### Cleanup of existing `is_super_admin` hardcodes in the pipeline

While implementing the catalogue above, remove these remaining role hardcodes in `event_pipeline.py` and `pipeline.py`:

- `event_pipeline.py:389` (`_check_bookable` bans and bumps) -> `caller.access.can(Perm.PIPELINE_OVERRIDE_BOOKINGS)`
- `pipeline.py:135` (`GET /pipeline/overlaps` `Depends(SuperAdmin)`) -> `Depends(Require(Perm.PIPELINE_OVERRIDE_BOOKINGS))`
- `event_pipeline.py:540` (`redate` on a held request) -> `caller.access.can(Perm.PIPELINE_REDATE, request.department_id) or caller.access.can(Perm.PIPELINE_REDATE_ANY)`
- `event_pipeline.py:992, 1120` (redundant `is_super_admin or can(...)` in `can_complete` and `can_upload_poster`) -> `caller.access.can(...)` directly.

## Recommendation

**Pick Direction A (Unified amendment sheet with smart impact and selective reopen).**

1. It solves all five stuck scenarios in one coherent flow: moving dates (even inside the 4-day lockout), swapping a hall after Logistics confirmed, flipping online/on-site, renaming after submit, and keeping post-publish edits synced with the calendar and teams.
2. Real university changes are compound (date + hall, or hall -> online). Fixing them in one sheet with a clear diff and smart-default team checkboxes matches how an admin actually works during a last-minute reschedule, instead of hopping across three stations (Direction B) or risking a high-blast-radius `events` + `logs` migration and iOS adapter (Direction C).
3. It builds straight on GDG-56's zero-migration draft event and Publish station, replaces GDG-56's permission piggy-backing with the new catalogue, and leaves a clean path to Direction C later if `events` ever gains multi-day schedule support.

## Small decisions made

These do not change the overall direction and are settled unless Albrrak773 wants to tweak them:

1. **Draft autosave collapsing stays draft-only.** Post-submit amendments write their own immutable `AMENDED` history row with `{from, to}`, reason, reopened teams, and notified teams; they never collapse into a 30-minute edit window.
2. **Reopening never wipes deliverables.** Reopened Design keeps its poster (ready to replace); reopened Logistics keeps its confirmation prefilled with the amended values; reopened Media keeps its share links.
3. **Reason is required after submit, optional in draft.** Every post-submit change shows the teams *why* the hall or date moved, matching the pattern Logistics' confirmation already uses (`change_reason`).
4. **Canonical sync on every amendment.** When an amendment changes dates, times, day modes, venue, room, or Meet link, the backend updates both `event_requests` and `logistics.deliverable` (if Logistics has saved one) in the same transaction, then syncs `events`, `pipeline_calendar`, `pipeline_notion`, and the Google Meet calendar event. The two copies can no longer drift out of sync.
5. **Post-publish edits never unpublish.** Amending a published request (or editing on `/events`) keeps `events.status == published` and `request.stage == published`, pushes registrants via `push_cases.event_changed`, updates `event_requests` dates/title so booking overlap checks stay accurate, and optionally opens a revision task in `GET /pipeline/inbox` for Design/Logistics/Media.
6. **Design can replace the poster after publish too** (when a post-publish amendment reopens Design, or via a poster update), immediately updating `events.image_url`.
7. **Super admin `BehalfFrame` rule stays consistent.** When someone with a club-wide permission amends another department's request, the sheet shows whose event they are amending and notifies that department automatically.

## Fundamental forks for Albrrak773's call

1. **Direction A vs B vs C.** Do you want **A** (one unified amendment sheet with smart defaults and selective reopen, recommended), **B** (unlock each station in place with fixed auto-reopen rules), or **C** (collapse request data into `events` + `event_schedule_days` from booking and drop the separate pipeline/events editors)?
2. **Draft event at submit vs at booking (revisiting GDG-56 decision 1).** Under Direction A or B, keep creating the draft event at **submit** (clean, no placeholder rows or expired-draft churn), or create it at **booking** anyway?
3. **Default permission seeds.** Keep **every** new permission super-admin-only at deploy (you assign them on `/permissions` afterwards), or pre-seed any obvious ones on deploy, specifically:
   - `pipeline.edit_event_settings` to `shared_permissions` (all department leaders/VPs, matching GDG-56's intent)?
   - `pipeline.edit_confirmation` and/or `pipeline.redate_any` to Logistics?
4. **Post-publish edits: two-way from both pages, or Events-page-only with sync-back?** Should a published event be editable from **both** `/pipeline/requests/{id}` (so you can reopen Design/Logistics/Media in the same move) and `/events/{id}` (which syncs dates/title back to the pipeline), or stay editable only on `/events/{id}` with a "notify/reopen pipeline teams" hook?
5. **Early publish (`pipeline.publish_early`).** `publish-panel.tsx` already has copy for publishing before all teams finish, while `event_pipeline.can_publish()` currently forbids it even for super admins. Should we add `pipeline.publish_early` to make that real, or remove the early-publish UI copy?

## UI critic review (folded into mocks)

An Opus UI critic pass compared all three mocks against real Admin screenshots (`pipeline/requests/r5` and `events/209/edit`) and `DESIGN.md`. It picked **A** as the clearest direction and flagged 16 issues, all now folded into `~/code/projects/gdg-q/mocks/malleable-pipeline/`:

- Replaced native US date/time inputs (`12/29/2026`, `06:00 PM`) with the Admin's localized Gregorian range trigger, Arabic time selects, and a course-of-bricks booking calendar with an explicit overlap/conflict resolution state.
- Moved reopened-team diffs and reasons inside `DoorPanel` with one primary action per `Door` (cutting stacked ochre boxes and stripes), and added per-day `on_site`/`online` rows inside Variant A's drawer.
- Fixed the phone station rail to fit all 5 columns at 390px without sideways scrolling, brought phone touch targets up to 44px, made Variant A's rail interactive, made Variant C's team view read-only, and cleaned Arabic copy (removing tanween, mixed registers, and colloquial `وش`).

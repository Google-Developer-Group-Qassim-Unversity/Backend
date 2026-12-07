# GDG-56: one event from request to publish

Status: built as direction A (revised) on `feat/gdg-56-pipeline-event-bridge`, in Backend and
Admin. Mocks: `~/code/projects/gdg-q/mocks/gdg-56/index.html` (variant D is what was built).

How the direction was picked: Albrrak773 asked not to review mocks, so a UI critic (an Opus agent
using the DragPath `ui-critic` brief) compared A, B and C against screenshots of the real Admin,
picked A, and asked for a revision (D). A second pass approved D with copy and role fixes, and a
third pass reviewed the built screens.

## How it works today

A department books dates and gets an **event request** (`event_requests`). It fills in the
details and two briefs, submits, and the request moves through Design, Logistics and Media
(`draft → in_review ⇄ returned → media → ready`). Each team hands something back: Logistics
confirms when and where, Design uploads the poster, Media says where it shared.

The **event** (`events`) does not exist until the department presses Publish. Publish builds it
in one go from the request and what the teams handed over (`event_pipeline.event_for` →
`create_full_event`), and it goes live at once, with registration open. From then on the event
is edited on the Events page and the request is a read-only record. `event_requests.event_id`
points at the event after publish.

## The problem

Everything that belongs to the event and not to the request can only be set after the event is
already public:

- its level, who sees the meeting link, and whether registration opens with the event;
- a check of the event page as members will see it.

So a team publishes, then rushes to the Events page to fix what members are already looking at.
The request and the event also hold the same facts (name, dates, place, description) in two
shapes, with no link between them until publish, and no way to see the event while the teams
work on it.

The ticket proposed creating a draft event early and editing it from the Events page. That puts
a second editor next to the pipeline: the same name and dates would be editable in two places,
and the pipeline's approvals would not know about edits made on the Events page.

The goal is: the event exists while the request is worked on, it is shaped inside the pipeline,
every field has exactly one place where it is edited, and publishing is the moment the same
event goes public.

## Directions

### A. The request carries its draft event (recommended, built)

The event is created as a **draft** the moment the request is submitted, and linked through the
existing `event_id`. From then on:

- **What the pipeline owns, the pipeline writes.** Name, description, dates and times, place,
  online or on-site, the Meet link, the poster and the points tier are projected onto the draft
  event after every pipeline change (one function, `pipeline_event.sync`). Before Logistics
  finishes, the event shows what the department asked for; once Logistics confirms, it shows
  the confirmation; Design's poster shows as soon as it is uploaded. Nobody types these into
  the event.
- **What only the event has is set in the pipeline.** The last station keeps its name, Publish
  ("النشر"), and grows into the event: a member preview, the two event-only settings (level, who
  sees the meeting link), a checklist of what goes out with who handed over each part, and the
  publish door. Like the Events page, the door's main action is "publish and open registration",
  with "publish without opening registration" in its overflow menu.
- **Publish flips the same event** from draft to published. Nothing is created at publish.
- **The Events page shows the draft read-only**: its manage tab shows the lifecycle track at
  "draft" and one action, "open the request"; the edit tab is hidden. `GET /events/{id}` says
  which request holds it (`in_pipeline_request_id`), and the edit and status endpoints refuse a
  pipeline draft (`409 in_pipeline`), so there is no second editor. Content links, which the
  pipeline never touches, stay on the Events page.

Good at: one record from submit on, the event is visible and shapable while the teams work, and
it needs no schema change. Costs: the pipeline's fields live on the request and are copied onto
the event (a projection, like the calendar entry), so the copy code must run after every change.
The event does not exist during the 24-hour draft.

### B. One record: the request edits the event

The event-shaped columns move off `event_requests` onto `events`, and the request keeps only the
process: stage, hold, briefs, tasks, history. The draft event exists from booking. The request
page becomes one event sheet with a section per party (details: department; when and where:
Logistics; poster: Design; sharing: Media; event page: department), each editing the event row
directly.

Good at: no copy at all; the purest answer to "no duplicate data". Costs: the biggest change by
far. An event holds one start and one end, while a request holds a mode per day and daily times,
so `events` needs new columns or those stay on the request anyway. A just-booked request has no
name, place or points tier, which `events` requires, so placeholders creep in. Logistics' "what
was asked versus what is confirmed" needs a snapshot taken at submit. Every existing request's
columns move in a data migration, and the shipped iOS builds read the request's `details`, which
would have to be rebuilt from the event.

### C. A "Prepare" step at the end

Nothing changes until every team is done. At `ready` the draft event is created, and the request
gets a final "Prepare" station that embeds the Events page's own tabs (registration, Google Form,
meeting link, content, points) inside the pipeline. The department prepares, then publishes.

Good at: the full Events editor is available before going live, with nothing new to build for
the settings themselves; no projection while the teams work. Costs: shaping starts only at the
very end, so nothing can be prepared in parallel with the teams; Design can still replace the
poster until publish, so a small projection is needed anyway; and it brings the whole Events
editor into the pipeline, including fields the pipeline already owns (name, dates), which would
then have two editors again unless each tab is trimmed.

## Recommendation

**A.** It is the smallest change that makes the request and its event one thing: the event
exists from submit, the pipeline is the only place it is shaped until publish, and publish is a
status flip. It needs no migration (`event_id` already exists), keeps every endpoint the shipped
iOS builds call, and lets points, the leaderboard and the public lists ignore the draft for free,
since they already count only published events and hide drafts.

If the decision is B or C instead, the groundwork carries over: the draft event linked by
`event_id`, publish as a status flip, cancel deleting the draft, the Events page guard, and the
backfill are the same in all three. C changes only when the draft is created and which settings
the last station shows; B starts from A's projection and moves fields one at a time.

## How A works, in detail

| Moment | What happens to the event |
|---|---|
| Booking, draft | No event yet. The draft is the department's 24-hour form. |
| Submit | `create_full_event` makes a `draft` event from the request; `event_id` set; its form is `not_open`. The submitter is recorded as its creator. |
| Any pipeline change (details, briefs, poster, Logistics confirm, re-date, return, resubmit) | `sync` projects the pipeline's fields onto the draft. |
| Settings saved in the pipeline | Level and meeting link visibility saved on the draft. |
| Re-scheduled by a super admin (back to draft, no dates) | The draft stays, settings kept; dates stay at the last known ones until new ones are booked. |
| Publish | Final `sync`, then status `draft → published`, `published_at` set. Registration opens unless the body says `open_registration: false` (a shipped app build sends no body and gets today's behaviour). Late penalty as today. |
| Cancel (or cancelled by a super admin's booking) | The draft is deleted. It was never public and had no registrations. |
| Published | The pipeline stops writing. The Events page owns the event, as today. |

Projected fields and their source:

| Event field | From |
|---|---|
| `name`, `is_official`, points tier and department logs | Request details |
| `description`, start and end, `location_type`, `location` | The request as asked; Logistics' confirmation once it is done |
| `meeting_url` | Logistics' confirmation, when a day is online |
| `image_url` | Design's poster, as soon as it is uploaded |
| Form type `none` / `registration` | Request details (`registration`). A Google Form attached on the Events page is kept. |

Set in the pipeline's last station: `level` and `meeting_url_visibility`
(`PUT /pipeline/requests/{id}/event`). Whether registration opens is chosen at the publish button
(`POST /pipeline/requests/{id}/publish` with `open_registration`).

## Decisions made on Albrrak773's behalf

1. **The draft event is created at submit, not at booking.** At submit the details are complete
   (name, times, points tier), so the event needs no placeholders. The 24-hour draft stays the
   department's private form.
2. **Who edits the event's settings**: whoever can act for the requesting department
   (`pipeline.request`), and super admins. The teams see them read-only; their own parts reach
   the event through their deliverables.
3. **Edits never reset approvals.** Settings are not part of any team's job, and the department's
   details stay frozen after submit as today.
4. **Cancelled requests never publish**: cancelling deletes the draft event, and the Events page
   cannot publish a pipeline draft.
5. **Existing requests are backfilled, not migrated.** The sweep (every 5 minutes) gives every
   submitted, not-yet-published request its draft event, and publish makes one if it is still
   missing. No migration, so nothing to dry-run, and a request that cannot be built (no points
   tier) is logged and skipped instead of failing a deploy.
6. **No schema change.** `event_requests.event_id` already links the two. Editing the event's
   settings is recorded as `details_edited` with an `event` key in the request's history, and as
   `edited` in the event's history.
7. **The Events page shows the draft read-only.** `PUT /events/{id}`, `PUT /events/{id}/status`,
   `PUT /events/{id}/meeting-url`, `PUT /events/{id}/registration`, `DELETE /events/{id}` and the
   Google Form routes (`PUT /forms/{id}`, `POST /forms/{event_id}/attach` and `/unattach`) answer
   `409 in_pipeline` for a pipeline draft. Bonus and discount points stay open: they sit on the
   logs' adjustment, which the pipeline never writes. Content links stay editable there. The
   registration setup (attendance mode, Google Form) waits until the event is published, as it
   did before this change.
8. **Shipped iOS builds keep working.** Every pipeline response keeps its shape (`event` and
   `actions.can_edit_event` are new keys). The app reads `event_id` only on a published request.
   Its Events list already hides drafts; its admin screen may show a pipeline draft, and its
   publish button gets the `409` with a message saying to publish from the request.
9. **The submitter is the draft event's creator**, and the request records who published it
   (`published_by`). Before, the event's creator was whoever pressed Publish.
10. **Publish still sends nothing extra.** As today, publishing from the pipeline sends no push
   notification; the event simply becomes visible.

## Left out

- The event during the 24-hour draft (direction B's territory).
- Google Form setup and content links inside the pipeline (they stay on the Events page; C would
  bring them in).
- GDG-38 and GDG-45 (acceptance email drafts and resends) touch the same event later; untouched.

## Review fixes

An independent review (Gemini) of both branches found, and these now handle:

- A draft's meeting link never reaches `GET /events/` or a non-staff `GET /events/{id}`.
- Department points are counted by date and never drop below one day.
- The sweep's backfill locks each request and checks again, so it can't race a publish or cancel.
- Switching a request to no registration turns an "accepted only" link to "everyone", and the
  pipeline refuses "accepted only" for an event without registration (`409 accepted_needs_registration`).
- A re-date after Logistics confirmed moves the event (the request's dates win).

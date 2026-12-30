# Event days, attendance and what a day pays

An event has days, a member attends a day, and the event says what one day pays. Everything else is
calculated: an event's start and end, how many days it has, who gets a certificate, and all points.

| Table | A row is | Rules the database keeps |
|---|---|---|
| `event_days` | one day of an event: `starts_at`, `ends_at` (Riyadh wall clock), `date` (generated: the date it starts) | one day per event and date; a day with attendance cannot be deleted |
| `attendances` | a member attended a day: `method` (`qr`, `card`, `manual`, `import`), `recorded_at`, `recorded_by` | once per member and day |
| `event_points` | what one day pays: one row for each attendee, one for the department (`events.department_id`) | one per event and recipient |

- Days need not follow each other (Sunday and Wednesday), and may have different times. The day that runs
  past midnight is one day, named by the date it starts.
- `events.start_datetime` and `end_datetime` are no longer columns: `Events` calculates them from the days,
  in Python and in SQL. Nothing can set them; change the days with `event_days.replace`.
- `phase` is `live` during the days and overnight between two in a row. In a gap it is `upcoming` again until the
  next day starts, so nobody is told the event is on that day.
- A member's points for an event are the days they attended times what a day pays. The department's are the
  event's days times what a day pays. A certificate needs every day.
- `method`, `recorded_at` and `recorded_by` are null on attendance from before revision `b9c0d1e2f3a4` when
  nobody knows them.

The code: `app/DB/event_days.py` (making, changing and finding days), `app/DB/attendances.py`,
`app/DB/event_points.py`, and the totals in `app/DB/points.py`.

## Which day a check-in counts for

`event_days.at(event, now)`: the day running now. Otherwise, before 06:00
(`ATTENDANCE_EARLY_HOURS_THRESHOLD`), the day of the evening before, unless today's day starts in those
hours itself. Otherwise the day on today's date. On none of these the check-in is refused
(`outside_event_dates`). Staff marking by hand or importing always name the day.

## Changing an event's days

`PUT /events/{id}` with `days` says exactly which days the event has. A day sent with its `id` keeps its
attendance when its date or time changes; a day left out is removed, and refused with
`409 day_has_attendance` when someone attended it.

Without `days`, a new start and end change consecutive days (moved, longer or shorter). Separate days can
only move together that way; anything else is refused with `409 separate_days`.

An events-pipeline request keeps its own list of days (`docs/EVENTS_PIPELINE.md`), the same as its event's, and
one pair of times for all of them. Changing either changes the other.

## Shipped iOS builds

They know only a start, an end and a day number. These stay until 90 days after the last TestFlight upload
that needs them (the build that reads `days` and sends `event_day_id` starts that clock):

| What | Where | Why |
|---|---|---|
| `day` / `days` as numbers, on requests and in the event's history | `event_days.by_calendar_number`, `calendar_number` | the app counts calendar dates from the first day. On separate days the dates between have numbers and no day: marking skips them, a scan or an import refuses them |
| `dates` on an attendance record | `attendances.shipped_app_date` | the app works the day out again from one time. It gets the real time when that gives the right day, and the day at the event's start time otherwise |
| editing with only a start and an end | `event_days.planned` | the app's edit form has nothing else |

What an old build shows wrong for an event on separate days: it counts the dates between as days ("day 3 of 4",
an attendance chip and a reminder for a date with nothing on it). Its certificate button and the member's own days
are right, because they read `attendance_dates`.

# Creating an event directly: compatibility with shipped iOS builds

Events go through booking and the teams. Creating one without them (`POST /events/`, on any day, past
or taken, but not on a closed day still to come) needs `events.create_direct`. Super admins hold it; a super admin can give it to
anyone else on `/permissions`.

Shipped app builds show their "new event" button to whoever holds `events.create`, which leaders and
VPs have. So a request with an `X-App-Version` header is still accepted with `events.create`
(`create_event` in `app/routers/events.py`). Admin never sends that header.

**Remove it** 90 days after the last TestFlight upload whose event form is gated by `events.create`:
drop the header check, then `events.create` from the catalogue and from Admin's `lib/access.ts`.

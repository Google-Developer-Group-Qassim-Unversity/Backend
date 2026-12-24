# Hardcoded action IDs

The code no longer names `actions` rows by id. This page keeps what those ids mean in production, because
migrations and old notes still do.

- **Points tiers** (which department action goes with which attendance action) are rows of
  `composite_actions`, read by `get_composite_pairs`.
- **Whether an event can be attended** is no longer a property of its action. Every event can: what a day
  pays its attendees is the `attendee` row of `event_points` ([EVENT_DAYS.md](EVENT_DAYS.md)). A twitter
  space pays 0.
- `POST /actions` can therefore add a new kind of event without a code change, and `DELETE /actions/{id}`
  refuses an action that a tier or an event uses.

Any database that is not production has other ids. Dumped from production on 2026-09-03:

| dept | department action | member | member action | pts |
|---|---|---|---|---|
| 51 | Organized an On-site course | 76 | On-site course attendance | 6 |
| 52 | Organized an Online course | 77 | Online course attendance | 4 |
| 53 | Organized a Bootcamp | 78 | Bootcamp attendance | 10 |
| 54 | Organized a Technical meetup / Monthly session | 79 | Meetup or Monthly session attendance | 3 |
| 86 | Organized an Online Bootcamp | 87 | Online Bootcamp attendance | 6 |
| 88 | Organized a massive event (300+) | 89 | massive event attendance | 15 |
| 90 | Organized a twitter space | 91 | attend a twitter space | **0** |
| 105 | Host a Tournament | 108 | مشاركة في بطولة | 5 |

```sql
SELECT id, action_name, ar_action_name, action_type, points, `order`, is_hidden
FROM actions
WHERE id IN (51,52,53,54,86,88,90,105, 76,77,78,79,87,89,91,108)
ORDER BY id;
```

`action_type` does not follow the tiers: 51-54 and 86-91 are `composite`, 76-79 are `member`, 105 is
`department` and 108 is `bonus`.

# Water (contract 1.0)

Eight glasses a day, shown as a small card on Today in the app. Approved by the founder on
2026-12-27. Built on `feat/water`, on top of `feat/programs`.

## Off switch

`WATER_ENABLED` (`true` or `false`, default `false`). When it is off, every Water route answers
404 `water_not_enabled` after sign-in. Turning it off hides the feature and keeps the data. No
other endpoint reads this setting.

## Rules

- Eight glasses, numbered 1 to 8. The day keeps which ones are full.
- Only today can change. The request's timezone decides what today is. Any other day answers
  409 `water_day_closed`.
- `is_correction: true` corrects a past day on purpose, up to 31 days back. The Review page uses it.
- A save replaces the whole day, so repeating a request is safe. The last save wins.
- A day with no full glass has no row.
- History is the last 7 days, oldest first, and today is last. `has_history` is true once there is
  a day before today.

## Endpoints

| Method and path                       | Purpose                             |
| ------------------------------------- | ----------------------------------- |
| `GET /api/v1/water?timezone=`         | Today's glasses and the last 7 days |
| `PUT /api/v1/water/days/{local_date}` | Replace today's full glasses        |

## Data and privacy

One new table, `water_days`, owned by the account and removed with it. How much someone drinks is
personal, so logs carry an operation name and a request ID only: never a count or a date. The
privacy policy must mention it before anyone else uses Water.

## Reverting

Before merge: delete the branch. After merge: set `WATER_ENABLED=false`. To remove it fully, run
`alembic downgrade 0009_programs` (this deletes all water data), then revert the merge.

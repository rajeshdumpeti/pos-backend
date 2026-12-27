# Programs (contract 1.0)

A program is a plan followed day by day for 1 to 26 weeks. It lives inside Life in the app.
Approved by the founder on 2026-12-27. Built on `feat/programs`, separate from everything else.

## Off switch

`PROGRAMS_ENABLED` (`true` or `false`, default `false`). When it is off, every Programs route
answers 404 `programs_not_enabled` after sign-in. Turning it off hides the feature and keeps the
data. No other endpoint reads this setting.

## Rules

- One open program per account. The database enforces it (`uq_programs__one_open_per_account`).
- Up to 10 habits. Their points add up to 10 a day.
- A habit has a target that may change by week (an amount or a time of day), or no target.
- A weekday that is off is a rest day. It earns the habit's points.
- A day counts once something is recorded for it. A day with nothing recorded has no score.
- Only today and yesterday can be logged. The request's timezone decides what today is.
- A week is complete with at least 6 of 7 days logged and an average of 7 or more, before
  rounding. Paused days are left out: with 5 days left, 4 must be logged.
- Pausing starts today. Resuming starts today. A week paused for all 7 days is `paused`.
- Editing changes today and later days. Earlier days keep the habits and points they had.
- Ending keeps the history. Deleting removes the program and every check-in at once.
- A finished program stays current for 7 days, or until a new one starts.

## Endpoints

| Method and path                                | Purpose                                      |
| ---------------------------------------------- | -------------------------------------------- |
| `GET /api/v1/programs?timezone=`               | Current program and up to 20 past ones       |
| `POST /api/v1/programs`                        | Start one. Needs `Idempotency-Key`           |
| `GET /api/v1/programs/{id}?timezone=`          | One program                                  |
| `PUT /api/v1/programs/{id}`                    | Replace name, check-in time and habits       |
| `DELETE /api/v1/programs/{id}`                 | Delete with all check-ins (204)              |
| `POST /api/v1/programs/{id}/pause`             | Also `/resume` and `/end`                    |
| `PATCH /api/v1/programs/{id}/days/{date}`      | Log a day. Only the given fields change      |
| `GET /api/v1/programs/{id}/weeks/{n}?timezone=`| One week: scores, habits, one thing to fix   |

`PUT`, `pause`, `resume` and `end` need `expected_version`. Logging does not change the version,
so ticking a habit never conflicts with another tick.

Error codes: `program_not_found`, `programs_not_enabled`, `program_version_conflict`,
`program_state_conflict`, `program_already_active`, `program_idempotency_conflict`.

## Data and privacy

Six new tables: `programs`, `program_habits`, `program_habit_targets`, `program_pauses`,
`program_days`, `program_day_entries`. All are owned by the account and are removed with it.
The food note and mood are personal. They are never logged, and logs carry an operation name and
a request ID only. The privacy policy must cover them before anyone else uses Programs.

## Reverting

Before merge: delete the branch. After merge: set `PROGRAMS_ENABLED=false`. To remove it fully,
run `alembic downgrade 0008_notification_inbox` (this deletes all program data), then revert the
merge.

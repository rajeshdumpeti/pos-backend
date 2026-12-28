# Focus (contract 1.0)

A timer for one thing, with a break. The timer itself runs on the phone. The server keeps finished
rounds and nothing else. Prototype "POS Focus" liked by the founder on 2026-12-27, coding approved on
2026-12-28. Based on FOCS-01 of the Master PRD.

## The switch

`FOCUS_ENABLED` (`true` or `false`, default `false`). When it is off, every Focus route answers
404 `focus_not_enabled` after sign-in.

| Method and path                                | Purpose                                          |
| ---------------------------------------------- | ------------------------------------------------ |
| `GET /api/v1/focus?timezone=`                  | Today's rounds, last 7 days, own words from before |
| `PUT /api/v1/focus/rounds/{id}`                | Save a finished round, or correct it             |
| `DELETE /api/v1/focus/rounds/{id}?timezone=`   | Delete one round                                 |

Every answer is the whole view, so the app always shows what is really stored.

## Rules

- The phone chooses the round's ID. The same round sent twice is stored once.
- A name is optional. Nobody needs a to-do, and own words never become one here.
- `plan_item_id` links a round to a task. If the task is gone or belongs to someone else, the time is
  kept without the link. Focus time never marks a task as done.
- `focused_seconds` leaves out the pauses. From 1 minute to 4 hours, never more than the clock time
  between start and end.
- `recent_titles`: the last 5 different own words, for quick reuse. Names of linked tasks are not in it.
- A round can be saved up to 31 days later. A day keeps at most 100 rounds.
- No score, no streak and no goal: focus time says how long, never how good.
- Logs carry an operation and a request ID. Never a title or a length.

One active timer per account is a rule of the app. The server cannot see a running timer, so two
phones could run one each.

## Reverting

Before merge: delete the branch. After merge: set `FOCUS_ENABLED=false`. To remove it fully, run
`alembic downgrade 0011_workout` (this deletes the saved rounds) and revert the merge.

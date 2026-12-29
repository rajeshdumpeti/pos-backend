# Review (contract 1.0)

The facts of one week, and the person's answers about it. The app turns them into pictures and
words. Prototype "POS Review" approved by the founder on 2026-12-28. Based on REPT-01 and section
8.2 of the Master PRD.

## The switch

`REVIEW_ENABLED` (`true` or `false`, default `false`). When it is off, every Review route answers
404 `review_not_enabled` after sign-in. Water and Focus are part of the answer only when their own
switches are on; otherwise they are `null`, which is not the same as empty.

| Method and path                               | Purpose                                             |
| --------------------------------------------- | --------------------------------------------------- |
| `GET /api/v1/review/weeks/{monday}?timezone=` | Facts and answers of one week                       |
| `PATCH /api/v1/review/weeks/{monday}`         | Star, reason, note, observation, change, reviewed   |
| `PATCH /api/v1/review/days/{date}`            | The evening question: what was good, and a note     |
| `PUT /api/v1/review/observations/{code}`      | "That's not right", or bring it back                |

Every answer is the whole week, so the app always shows what is really stored.

## Rules

- A week starts on Monday. A week that has not begun cannot be read. The timezone of the request
  decides on which day something was finished.
- Facts only, no grade. A day without a record is missing from the list, never zero.
- `tasks`: planned for this week, finished in this week, or put off in this week. Their state is the
  state now.
- `path`: the days a task was planned for, in order, when it was put off. Undo, another time on the
  same day, and doing it earlier are not putting off. Moves from before migration 0013 are unknown.
- `coming_days`: the next 7 days a change can go to, with the times that are taken.
- Review never changes the plan. The app first moves, creates or deletes the task through the Plan
  endpoints and then saves which task it was. That one move does not count as "put off again".
- `before` holds last week's answers and how last week's change stands now.
- Answers stay when their task is deleted: the title is kept with the answer.
- PATCH changes only what is sent. Null takes an answer back.
- Observations and their rules live in the app. The server knows only their codes.
- Logs carry an operation and a request ID. Never a word, a reason or a date.

## Two optional extras in other parts

Correcting a past day needs them. Without the new field nothing changes.

- `POST /api/v1/plan/items/{id}/complete`: optional `completed_at`, about when it was really done. Up
  to 31 days back and not before the task existed.
- `PUT /api/v1/water/days/{date}`: optional `is_correction: true` allows a day up to 31 days back. A
  normal tap still changes only today.

## Reverting

Before merge: delete the branch. After merge: set `REVIEW_ENABLED=false`. To remove it fully, run
`alembic downgrade 0013_plan_item_moves` (this deletes the saved answers) and revert the merge.

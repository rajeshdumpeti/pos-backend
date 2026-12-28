# Today board (contract 1.0)

What the new Today screen needs, added next to the existing contracts. Nothing that existed before
changed, and there is no migration. Approved by the founder on 2026-12-27 with the "POS Today"
prototype. An app that does not know these endpoints keeps working as before.

| Method and path                                       | Purpose                                  |
| ----------------------------------------------------- | ---------------------------------------- |
| `GET /api/v1/today/board?timezone=`                   | Today's items, last 7 days, still open   |
| `POST /api/v1/plan/items/{id}/reopen`                 | Undo a completion                        |
| `DELETE /api/v1/plan/items/{id}?expected_version=`    | Delete one item for good (204)           |

## Rules

- The board gives facts. The app decides the words, the order of the coach and the chart.
- Items come in Plan's order: timed, untimed, completed. At most 100 are listed; `item_count` and
  `completed_count` always count all of them.
- `days` has exactly 7 entries, today last. They show how each day looks now: an unfinished task
  that was moved to another day counts on its new day. A day with no items says nothing about the
  person, so the app must not show it as a failure or a zero score.
- `earlier` is what is still open from before today: 20 newest, with the true number beside it.
  Nothing moves by itself.
- Completing an item clears its priority (existing rule). `reopen` therefore takes `is_priority`,
  so undo brings the item back exactly as it was. Repeating it is safe.
- Undo plans the reminder again when the start is still ahead.
- Deleting needs the version the person saw. If the item changed since, the answer is 409 and nothing
  is deleted. It cannot be undone, so the app asks first. Its waiting reminder is cancelled; a
  message already in the inbox stays, without a link.
- Logs carry an operation name, a request ID and a version. Never a title.

## Reverting

Revert the `feat/today` merge. There is no data to clean up.

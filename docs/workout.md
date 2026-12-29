# Workout (contract 1.0)

A training plan, what was really done, and small choices about days. It lives inside Life in the
app. Approved by the founder on 2026-12-27. Built on `feat/workout`, separate from everything else.

## Off switch

`WORKOUT_ENABLED` (`true` or `false`, default `false`). When it is off, every Workout route answers
404 `workout_not_enabled` after sign-in. Turning it off hides the feature and keeps the data. No
other endpoint reads this setting.

## Who decides what

The server keeps facts and protects them. The app works out whose turn it is and the coach's next
step from those facts. That is on purpose: a gym often has no signal, and the coach must work there
too. One set of rules in one place also means the phone and the server can never disagree.

## Rules

- One plan per account, with 1 to 7 sessions of 1 to 15 exercises. The database enforces one plan.
- Sessions take turns on the training days. A finished workout with `takes_plan_turn`, or a
  `skipped` day, moves the turn on.
- Changing the training days counts from today. Earlier weeks keep the days they had (`schedules`).
- `start_over` replaces the plan. Turns before `rotation_from` belong to the old one.
- Deleting or changing a plan never changes a finished workout.
- Planned values and done values are stored apart. A set that was not done has no amount: unknown is
  never stored as zero.
- A substitution keeps both the planned and the performed exercise.
- Loads are whole grams and distances whole meters. Showing other units never changes a record.
- The exercise name is stored with every record, so history reads the same when the app's list
  changes. A person's own exercise only needs a key that starts with a letter.
- A workout can arrive late, up to 366 days, because a phone can be without a signal. One day ahead
  is accepted, so a wrong phone clock never costs someone a workout.
- Up to 10 workouts a day.
- One day can be prepared up to a week ahead (`day_setups`): when, which session, and exercises that
  are `added`, `changed` or `left_out`. It never changes the plan. An exercise without a load has an
  unknown load, never a guessed one. `set_amounts` is only there when the sets differ. When a day has
  both a choice ("not today") and a setup, the later one counts.
- A set is counted in reps, seconds, minutes or steps (`0017_workout_steps`), each with its own limit.
  Steps are typed by the person, 30,000 at most. POS does not read them from the phone.

## Safe to repeat

A phone may lose its signal after the server saved something, so every change can be sent again:

- The phone chooses the workout ID. The same workout sent many times is stored once.
- The same plan sent again is answered with the saved plan, not with a conflict.
- Day choices, day setups, rest notes and next targets replace what is there.

A different content with an old `expected_version` answers 409 `workout_version_conflict`.

## Endpoints

| Method and path                                          | Purpose                                 |
| -------------------------------------------------------- | --------------------------------------- |
| `GET /api/v1/workout?timezone=`                          | Plan, last 40 workouts, choices, notes  |
| `PUT /api/v1/workout/plan`                               | Create, change or start over            |
| `DELETE /api/v1/workout/plan?timezone=&expected_version=`| Delete the plan, keep the history       |
| `GET /api/v1/workout/workouts?limit=&cursor=`            | All workouts, newest first              |
| `GET /api/v1/workout/workouts/{id}`                      | One workout                             |
| `PUT /api/v1/workout/workouts/{id}`                      | Save a finished workout, or correct one |
| `DELETE /api/v1/workout/workouts/{id}`                   | Delete one (204)                        |
| `PATCH /api/v1/workout/days`                             | Move, add or skip days, all or nothing  |
| `PUT /api/v1/workout/days/{date}/rest-note`              | How the body feels on a rest day        |
| `PUT /api/v1/workout/days/{date}/setup`                  | Prepare one day, or remove the setup    |
| `PUT` / `DELETE /api/v1/workout/next-targets/{key}`      | Overrule the coach, or go back          |

Error codes: `workout_not_enabled`, `workout_not_found`, `workout_plan_not_found`,
`workout_version_conflict`, `workout_day_full`.

## Data and privacy

Twelve tables, all owned by the account and removed with it: `workout_plans`,
`workout_plan_schedules`, `workout_plan_sessions`, `workout_plan_exercises`, `workouts`,
`workout_entries`, `workout_sets`, `workout_day_choices`, `workout_rest_notes`,
`workout_next_targets`, and since migration `0016_workout_day_setup` `workout_day_setups` and
`workout_setup_exercises`. Notes and how the body feels are personal. They are never logged: logs carry
an operation name and a request ID only. POS gives no medical advice and stores no body weight here.
The privacy policy must cover workouts and rest notes before anyone else uses this.

## Not in contract 1.0

Calories (they belong to Food), supersets, and how to perform an exercise (decided: POS does not
show it).

## Reverting

Before merge: delete the branch. After merge: set `WORKOUT_ENABLED=false`. To remove it fully, run
`alembic downgrade 0010_water` (this deletes all workout data), then revert the merge. To remove only
the day setups, run `alembic downgrade 0015_account_deleted_email` and revert `feat/workout-voice`.
To remove only the steps, run `alembic downgrade 0016_workout_day_setup` and revert
`feat/workout-finish`: walks stay and are counted in minutes again, about 100 steps for one minute.

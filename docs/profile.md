# Profile (contract 1.0)

The page behind the avatar: name, how weights are shown, a new password, and deleting the account.
Prototype "POS Profile" approved by the founder on 2026-12-28. Based on SETT-01, DATA-002, DATA-006,
DATA-008 and SEC-006 of the Master PRD.

## The switch

`PROFILE_ENABLED` (`true` or `false`, default `false`). When it is off, every route below answers 404
`profile_not_enabled` after sign-in.

| Method and path                        | Purpose                                                    |
| -------------------------------------- | ---------------------------------------------------------- |
| `GET /api/v1/account/profile`          | Name, email, how weights are shown                         |
| `PATCH /api/v1/account/profile`        | Change the name or the weight unit                         |
| `GET /api/v1/account/deletion-summary` | What deleting would remove, in numbers                     |
| `POST /api/v1/account/password`        | New password; this phone stays signed in, others don't     |
| `POST /api/v1/account/deletion`        | Delete the account and everything in it                    |

Logging out on every phone already exists: `DELETE /api/v1/auth/sessions`.

## Rules

- The weight unit changes only how weights are shown, in the workout plan too. Stored loads are
  grams. A goal from sign-up keeps the unit it was written in. The plan keeps its version.
- The new password follows the sign-up rule (15 to 1024 characters, not a well-known one) and must
  differ from the old one. Open reset links stop working.
- **Five wrong passwords, then fifteen minutes** (founder, 2026-12-28). Changing the password and
  deleting count together. Tries are forgotten after fifteen minutes or after a right password.
- A wrong password is **403** `password_incorrect` with `tries_left`, never 401: the session is fine.
  Too many tries is 429 `password_tries_exceeded` with `Retry-After`.
- People who joined with Google have no password. A fresh proof of the connected Google account
  confirms the deletion instead (`docs/google-sign-in.md`).
- Deleting is one transaction: everything or nothing. There is no waiting time and no way back.

## What deleting removes

Everything with the account's ID goes through `ON DELETE CASCADE`: plan, moves, water, focus,
workouts, programs, review, inbox, jobs, sessions, email address. Waiting emails and the password
tries are deleted by hand. `test_everything_that_belongs_to_an_account_goes_with_it` fails when a new
table forgets this.

What stays:

- Security events, without the account they belonged to, and one `account_deleted` event with a
  request ID and a time.
- One goodbye email in the outbox (`account_deleted`). The dispatcher removes the row, with its
  address, once it is sent or has finally failed.
- Backups. The email and the app promise **30 days**. The hosted database must not keep backups any
  longer than that.

## Privacy

Passwords are `SecretStr`, never logged and never repeated in an error. Logs carry an operation, an
outcome and a request ID.

## Release and reverting

Migration `0015_account_deleted_email` lets the outbox carry the new kind of email. Update the email
worker together with the server: an older worker cannot send it.

Before merge: delete the branch. After merge: set `PROFILE_ENABLED=false`. To remove it fully, run
`alembic downgrade 0014_review` (this drops goodbye emails that were not sent yet) and revert the
merge.

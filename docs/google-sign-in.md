# Continue with Google (GOOGLE-M1)

Approved by the founder on 2026-12-29 with the "POS login flow" prototype. Off by default. Apple is
planned to join the same way later; the table already allows it.

## The switch

| Variable                 | Meaning                                                                    |
| ------------------------ | -------------------------------------------------------------------------- |
| `GOOGLE_SIGN_IN_ENABLED` | `true` or `false`, default `false`. Off: 404 `google_sign_in_not_enabled`  |
| `GOOGLE_CLIENT_IDS`      | The server (web) client ID and the iPhone client ID, separated by a comma  |

Client IDs are public. There is **no client secret** anywhere in POS. The server does not start when
the switch is on without IDs, or when a value is not a client ID.

No migration and no new dependency: `external_provider_identities` exists since `0002`.

## `POST /api/v1/auth/google/sessions`

The app sends the ID token Google gave it, first alone:

| Stored                                    | Answer                         | The app then                          |
| ----------------------------------------- | ------------------------------ | ------------------------------------- |
| This Google account is known              | 200, an ordinary session       | opens POS                             |
| Nobody has this email                     | 409 `google_sign_up_required`  | asks, sends `create_account: true`    |
| The email was registered, never confirmed | 409 `google_sign_up_required`  | the same; the old registration goes   |
| The email has an account with a password  | 409 `google_password_required` | asks for that password, sends it      |
| The email belongs to another Google login | 403 `account_unavailable`      | says so                               |

The same ID token is good for all steps within ten minutes. Afterwards: 400
`google_credential_invalid`, ask Google again. A wrong password is 403 `google_password_incorrect`.
No refusal is a 401, so no app signs anybody out because of one.

Sessions are the same as with email: 30 days, extended with use, 90 at most.

## Rules

- **The proof** must be signed by Google (RS256 only), be for one of our client IDs, be at most ten
  minutes old and carry a confirmed email. Google's public keys are kept for as long as Google says
  (5 minutes to a day). If Google is away, known keys work for up to a day.
- **The Google account counts, not its email.** An address can move to another person.
- **Connecting needs the POS password, once** (founder, 2026-12-29). Tries count together with the
  sign-in page: 10 per email in 15 minutes.
- **An unconfirmed registration is not an account.** Otherwise somebody could register a stranger's
  email with a password they know and wait until the stranger uses Google. It is deleted, with its
  password and codes, when the owner of the email joins with Google.
- **Legal acceptance** is the same rule as for email (`require_legal_acceptance`).
- People who join with Google have no password. "Forgot password" sends them nothing.

## Profile

`GET /api/v1/account/profile` also says `has_password` and `google_connected`.
`POST /api/v1/account/deletion` takes either `password` or `google_id_token` (a fresh proof of the
connected account; another one is 403 `google_account_mismatch`).

## Privacy

ID tokens, emails and names are never logged and never repeated in an error. Kept from Google: its
account number, the email and the times of the first and last sign-in. The name is copied once, when
the account is made. Google's access tokens never reach the server.

## Reverting

Set `GOOGLE_SIGN_IN_ENABLED=false`. People who joined with Google can't sign in until it is on
again; nothing is lost. There is no database change to undo.

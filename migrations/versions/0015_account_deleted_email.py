"""Profile: the outbox may carry one more kind of email. No table and no row changes."""

from alembic import op

revision = "0015_account_deleted_email"
down_revision = "0014_review"
branch_labels = None
depends_on = None

_TABLE = "authentication_email_outbox"
_NAME = "ck_authentication_email_outbox__valid_message_kind"


def _allow(kinds: str) -> None:
    op.drop_constraint(op.f(_NAME), _TABLE, type_="check")
    op.create_check_constraint(op.f(_NAME), _TABLE, f"message_kind IN ({kinds})")


def upgrade() -> None:
    _allow("'email_verification', 'password_reset', 'account_deleted'")


def downgrade() -> None:
    # The older code cannot send this kind.
    op.execute(f"DELETE FROM {_TABLE} WHERE message_kind = 'account_deleted'")
    _allow("'email_verification', 'password_reset'")

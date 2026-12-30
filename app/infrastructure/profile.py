"""PostgreSQL Profile repository, Unit of Work and composition.

Profile owns no table. It changes a few fields of the account and, on request, deletes it.
"""

from datetime import datetime
import hashlib
from uuid import UUID, uuid4

from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.application.authentication_persistence import (
    AuthenticationPersistenceUnavailableError,
)
from app.application.google_sign_in import GoogleIdentityVerifier
from app.application.profile import PasswordTries, ProfileService
from app.config import Settings, decode_authentication_key
from app.domain.profile import DeletionSummary, ShownWeight
from app.infrastructure.authentication.models import (
    AuthenticationAttemptStateModel,
    AuthenticationEmailOutboxModel,
    RefreshSessionModel,
    UserAccountModel,
)
from app.infrastructure.authentication.registration import (
    AesGcmOutboxCipher,
    Argon2idPasswordHasher,
    LocalCompromisedPasswordChecker,
    SafeAuthenticationEventLogger,
)
from app.infrastructure.authentication.unit_of_work import (
    SqlAlchemyAuthenticationUnitOfWork,
)
from app.infrastructure.database import create_session_factory
from app.infrastructure.database_diagnostics import raise_safe_database_error
from app.infrastructure.focus_models import FocusRoundModel
from app.infrastructure.food_models import FoodEntryModel
from app.infrastructure.onboarding_models import OnboardingStateModel
from app.infrastructure.planning_models import PlanItemModel
from app.infrastructure.program_models import ProgramModel
from app.infrastructure.review_models import ReviewWeekModel
from app.infrastructure.water_models import WaterDayModel
from app.infrastructure.workout_models import WorkoutModel, WorkoutPlanModel

_NO_SYNC = {"synchronize_session": False}
_SYSTEM = {ShownWeight.KILOGRAMS: "metric", ShownWeight.POUNDS: "imperial"}
_WEIGHT = {system: weight for weight, system in _SYSTEM.items()}
_PURPOSE = hashlib.sha256(b"pos:profile-password").hexdigest()


def _digest(account_id: UUID) -> str:
    return hashlib.sha256(f"pos:profile-password:{account_id}".encode()).hexdigest()


class SqlAlchemyProfileRepository:
    def __init__(self, session) -> None:
        self._session = session

    def _run(self, statement):
        try:
            return self._session.execute(statement, execution_options=_NO_SYNC)
        except SQLAlchemyError as error:
            raise_safe_database_error(
                AuthenticationPersistenceUnavailableError,
                "Profile persistence operation failed",
                error,
            )

    def weight_unit(self, account_id: UUID) -> ShownWeight | None:
        """A workout plan carries the unit people really see; otherwise the sign-up choice."""
        planned = self._run(
            select(WorkoutPlanModel.weight_unit).where(
                WorkoutPlanModel.user_account_id == account_id
            )
        ).scalar_one_or_none()
        if planned is not None:
            return ShownWeight(planned)
        chosen = self._run(
            select(OnboardingStateModel.unit_system).where(
                OnboardingStateModel.user_account_id == account_id
            )
        ).scalar_one_or_none()
        return None if chosen is None else _WEIGHT[chosen]

    def set_weight_unit(
        self, account_id: UUID, unit: ShownWeight, now: datetime
    ) -> None:
        self._run(
            update(OnboardingStateModel)
            .where(
                OnboardingStateModel.user_account_id == account_id,
                OnboardingStateModel.unit_system.is_distinct_from(_SYSTEM[unit]),
            )
            .values(
                unit_system=_SYSTEM[unit],
                unit_system_confirmed=True,
                version=OnboardingStateModel.version + 1,
                updated_at=now,
            )
        )
        # Loads are grams. Only the way they are shown changes, so the plan keeps its version.
        self._run(
            update(WorkoutPlanModel)
            .where(WorkoutPlanModel.user_account_id == account_id)
            .values(weight_unit=unit.value)
        )

    def set_name(self, account_id: UUID, name: str, now: datetime) -> None:
        self._run(
            update(UserAccountModel)
            .where(UserAccountModel.id == account_id)
            .values(display_name=name, updated_at=now)
        )
        self._session.expire_all()

    def summary(self, account_id: UUID) -> DeletionSummary:
        def count(model, *where) -> int:
            return self._run(
                select(func.count())
                .select_from(model)
                .where(model.user_account_id == account_id, *where)
            ).scalar_one()

        seconds = self._run(
            select(func.coalesce(func.sum(FocusRoundModel.focused_seconds), 0)).where(
                FocusRoundModel.user_account_id == account_id
            )
        ).scalar_one()
        return DeletionSummary(
            tasks=count(PlanItemModel),
            workouts=count(WorkoutModel),
            water_days=count(WaterDayModel),
            focus_minutes=int(seconds) // 60,
            reviews=count(ReviewWeekModel, ReviewWeekModel.reviewed_at.is_not(None)),
            programs=count(ProgramModel),
            food_days=self._run(
                select(func.count(FoodEntryModel.local_date.distinct())).where(
                    FoodEntryModel.user_account_id == account_id
                )
            ).scalar_one(),
        )

    def tries(self, account_id: UUID) -> PasswordTries | None:
        row = self._run(
            select(
                AuthenticationAttemptStateModel.failed_attempts,
                AuthenticationAttemptStateModel.last_attempt_at,
                AuthenticationAttemptStateModel.locked_until,
            ).where(
                AuthenticationAttemptStateModel.identity_digest == _digest(account_id),
                AuthenticationAttemptStateModel.risk_bucket_digest == _PURPOSE,
            )
        ).one_or_none()
        return None if row is None else PasswordTries(*row)

    def save_tries(self, account_id: UUID, tries: PasswordTries) -> None:
        now = tries.last_failed_at
        changed = {
            "failed_attempts": tries.failed,
            "last_attempt_at": now,
            "locked_until": tries.locked_until,
            "updated_at": now,
        }
        if tries.failed == 1:
            changed["window_started_at"] = now
        self._run(
            insert(AuthenticationAttemptStateModel)
            .values(
                id=uuid4(),
                identity_digest=_digest(account_id),
                risk_bucket_digest=_PURPOSE,
                created_at=now,
                **{"window_started_at": now, **changed},
            )
            .on_conflict_do_update(
                index_elements=["identity_digest", "risk_bucket_digest"], set_=changed
            )
        )

    def clear_tries(self, account_id: UUID) -> None:
        self._run(
            delete(AuthenticationAttemptStateModel).where(
                AuthenticationAttemptStateModel.identity_digest == _digest(account_id)
            )
        )

    def revoke_other_sessions(
        self, account_id: UUID, keep: UUID, now: datetime
    ) -> int:
        return self._run(
            update(RefreshSessionModel)
            .where(
                RefreshSessionModel.user_account_id == account_id,
                RefreshSessionModel.id != keep,
                RefreshSessionModel.revoked_at.is_(None),
            )
            .values(revoked_at=now, revocation_reason="password_changed")
        ).rowcount

    def delete_account(self, account_id: UUID) -> None:
        # Emails keep an address and would only lose their owner, so they go first.
        self._run(
            delete(AuthenticationEmailOutboxModel).where(
                AuthenticationEmailOutboxModel.user_account_id == account_id
            )
        )
        self.clear_tries(account_id)
        # Everything else belongs to the account and goes with it (ON DELETE CASCADE).
        self._run(delete(UserAccountModel).where(UserAccountModel.id == account_id))
        self._session.expunge_all()


class SqlAlchemyProfileUnitOfWork(SqlAlchemyAuthenticationUnitOfWork):
    @property
    def profile(self) -> SqlAlchemyProfileRepository:
        return SqlAlchemyProfileRepository(self._require_session())


def compose_profile(
    engine: Engine,
    settings: Settings,
    google: GoogleIdentityVerifier | None = None,
) -> ProfileService | None:
    if settings.auth_outbox_encryption_key is None:
        return None
    factory = create_session_factory(engine)
    return ProfileService(
        lambda request_id: SqlAlchemyProfileUnitOfWork(factory, request_id=request_id),
        Argon2idPasswordHasher(
            time_cost=settings.argon2_time_cost,
            memory_cost_kib=settings.argon2_memory_cost_kib,
            parallelism=settings.argon2_parallelism,
        ),
        LocalCompromisedPasswordChecker(),
        AesGcmOutboxCipher(
            decode_authentication_key(
                settings.auth_outbox_encryption_key, "AUTH_OUTBOX_ENCRYPTION_KEY"
            ),
            key_id=settings.auth_outbox_encryption_key_id,
            key_version=settings.auth_outbox_encryption_key_version,
        ),
        SafeAuthenticationEventLogger(),
        google=google,
    )

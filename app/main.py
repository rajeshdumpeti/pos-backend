"""FastAPI application composition and ASGI entry point."""

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.api import create_api_router, register_exception_handlers
from app.application import MockResourceService, ResourceUnitOfWorkFactory
from app.application.email_registration import (
    EmailRegistrationService,
    LegalPolicyStatus,
    RegistrationPolicyResult,
)
from app.application.session_lifecycle import EmailSessionService
from app.application.password_recovery import PasswordRecoveryService
from app.config import AuthenticationLegalConsentMode, Settings, load_settings
from app.core.authentication_security import AuthenticationSecurityMiddleware
from app.infrastructure.authentication.abuse_control import compose_admission
from app.infrastructure.authentication.registration import SafeAuthenticationEventLogger
from app.core import NoStoreMiddleware, configure_cors, configure_request_ids
from app.infrastructure import (
    InMemoryResourceStore,
    InMemoryResourceUnitOfWorkFactory,
)
from app.infrastructure.authentication.composition import compose_email_registration
from app.infrastructure.authentication.registration import (
    SafeAuthenticationAvailabilityDiagnostic,
)
from app.infrastructure.authentication.session_composition import compose_email_sessions
from app.infrastructure.authentication.password_recovery_composition import (
    compose_password_recovery,
)
from app.infrastructure.database import create_database_engine, dispose_database_engine
from app.application.onboarding import OnboardingService
from app.infrastructure.onboarding import compose_onboarding
from app.application.planning import PlanService
from app.infrastructure.planning import compose_planning
from app.api.routes.planning import create_planning_router
from app.application.notifications import NotificationService
from app.infrastructure.notifications import compose_notifications
from app.api.routes.notifications import create_notification_router
from app.api.routes.features import create_features_router
from app.application.feature_flags import FeatureFlagService
from app.application.programs import ProgramService
from app.infrastructure.programs import compose_programs
from app.api.program_errors import register_program_errors
from app.api.routes.programs import create_programs_router
from app.application.water import WaterService
from app.infrastructure.water import compose_water
from app.api.water_errors import register_water_errors
from app.api.routes.water import create_water_router
from app.application.food import FoodService
from app.infrastructure.food import compose_food
from app.api.food_errors import register_food_errors
from app.api.routes.food import create_food_router
from app.application.workouts import WorkoutService
from app.infrastructure.workouts import compose_workouts
from app.api.workout_errors import register_workout_errors
from app.api.routes.workouts import create_workouts_router
from app.application.focus import FocusService
from app.infrastructure.focus import compose_focus
from app.api.focus_errors import register_focus_errors
from app.api.routes.focus import create_focus_router
from app.application.review import ReviewService
from app.infrastructure.review import compose_review
from app.api.review_errors import register_review_errors
from app.api.routes.review import create_review_router
from app.application.profile import ProfileService
from app.infrastructure.profile import compose_profile
from app.api.profile_errors import register_profile_errors
from app.api.routes.profile import create_profile_router
from app.application.google_sign_in import GoogleIdentityVerifier, GoogleSignInService
from app.infrastructure.authentication.google_composition import (
    compose_google_sign_in,
    compose_google_verifier,
)
from app.api.google_sign_in_errors import register_google_sign_in_errors
from app.api.routes.google_sign_in import create_google_sign_in_router


AUTHENTICATION_CONTRACT_VERSION = "1.2.0"


def create_app(
    app_settings: Settings | None = None,
    resource_unit_of_work_factory: ResourceUnitOfWorkFactory | None = None,
    email_registration_service: EmailRegistrationService | None = None,
    email_session_service: EmailSessionService | None = None,
    password_recovery_service: PasswordRecoveryService | None = None,
    onboarding_service: OnboardingService | None = None,
    plan_service: PlanService | None = None,
    notification_service: NotificationService | None = None,
    program_service: ProgramService | None = None,
    water_service: WaterService | None = None,
    food_service: FoodService | None = None,
    workout_service: WorkoutService | None = None,
    focus_service: FocusService | None = None,
    review_service: ReviewService | None = None,
    profile_service: ProfileService | None = None,
    google_sign_in_service: GoogleSignInService | None = None,
    google_verifier: GoogleIdentityVerifier | None = None,
) -> FastAPI:
    """Compose one isolated FastAPI application from concrete local dependencies."""
    resolved_settings = app_settings if app_settings is not None else load_settings()
    application = FastAPI(title="POS Local Mock API", version="0.1.0")

    admission, close_admission = compose_admission(resolved_settings)
    application.add_event_handler("shutdown", close_admission)
    application.add_middleware(
        AuthenticationSecurityMiddleware,
        admission=admission,
        settings=resolved_settings,
        diagnostic=SafeAuthenticationEventLogger(),
    )
    configure_cors(application, resolved_settings)
    configure_request_ids(application)
    application.add_middleware(NoStoreMiddleware)
    register_exception_handlers(application)
    register_program_errors(application)
    register_water_errors(application)
    register_food_errors(application)
    register_workout_errors(application)
    register_focus_errors(application)
    register_review_errors(application)
    register_profile_errors(application)
    register_google_sign_in_errors(application)

    if resource_unit_of_work_factory is None:
        resource_store = InMemoryResourceStore()
        resource_unit_of_work_factory = InMemoryResourceUnitOfWorkFactory(
            resource_store
        )

    resource_service = MockResourceService(resource_unit_of_work_factory)
    authentication_availability_diagnostic = SafeAuthenticationAvailabilityDiagnostic()
    authentication_composition = None
    session_composition = None
    password_recovery_composition = None
    onboarding_composition = None
    if email_registration_service is None:
        authentication_composition = compose_email_registration(resolved_settings)
        if authentication_composition is not None:
            email_registration_service = authentication_composition.service
    if email_session_service is None:
        session_composition = compose_email_sessions(
            resolved_settings,
            shared_engine=(
                None
                if authentication_composition is None
                else authentication_composition.engine
            ),
            verification_continuation=email_registration_service,
        )
        if session_composition is not None:
            email_session_service = session_composition.service
    if password_recovery_service is None:
        shared_engine = (
            authentication_composition.engine
            if authentication_composition is not None
            else session_composition.engine if session_composition is not None else None
        )
        password_recovery_composition = compose_password_recovery(
            resolved_settings, shared_engine=shared_engine
        )
        if password_recovery_composition is not None:
            password_recovery_service = password_recovery_composition.service

    if onboarding_service is None:
        shared_engine = (
            authentication_composition.engine
            if authentication_composition is not None
            else (
                session_composition.engine
                if session_composition is not None
                else (
                    password_recovery_composition.engine
                    if password_recovery_composition is not None
                    else None
                )
            )
        )
        onboarding_composition = compose_onboarding(
            resolved_settings, shared_engine=shared_engine
        )
        if onboarding_composition is not None:
            onboarding_service = onboarding_composition.service

    database_engine = next(
        (composition.engine for composition in (
            authentication_composition, session_composition,
            password_recovery_composition, onboarding_composition,
        ) if composition is not None),
        None,
    )
    if database_engine is None and resolved_settings.database_url is not None:
        database_engine = create_database_engine(
            resolved_settings.database_url, settings=resolved_settings
        )
        application.add_event_handler(
            "shutdown", lambda: dispose_database_engine(database_engine)
        )
    application.state.database_engine = database_engine

    application.include_router(
        create_api_router(
            resource_service,
            email_registration_service,
            authentication_availability_diagnostic,
            email_session_service,
            password_recovery_service,
            (
                RegistrationPolicyResult(
                    legal_consent_required=(
                        resolved_settings.auth_legal_consent_mode
                        is AuthenticationLegalConsentMode.REQUIRED
                    ),
                    legal_policy_status=(
                        LegalPolicyStatus.ACTIVE
                        if resolved_settings.auth_legal_consent_mode
                        is AuthenticationLegalConsentMode.REQUIRED
                        else LegalPolicyStatus.DEFERRED_NONPRODUCTION
                    ),
                    terms_version=(
                        resolved_settings.current_terms_version
                        if resolved_settings.auth_legal_consent_mode
                        is AuthenticationLegalConsentMode.REQUIRED
                        else None
                    ),
                    terms_url=(
                        resolved_settings.current_terms_url
                        if resolved_settings.auth_legal_consent_mode
                        is AuthenticationLegalConsentMode.REQUIRED
                        else None
                    ),
                    privacy_version=(
                        resolved_settings.current_privacy_version
                        if resolved_settings.auth_legal_consent_mode
                        is AuthenticationLegalConsentMode.REQUIRED
                        else None
                    ),
                    privacy_url=(
                        resolved_settings.current_privacy_url
                        if resolved_settings.auth_legal_consent_mode
                        is AuthenticationLegalConsentMode.REQUIRED
                        else None
                    ),
                )
                if (
                    resolved_settings.auth_legal_consent_mode
                    is AuthenticationLegalConsentMode.DEFERRED_NONPRODUCTION
                    or (
                        resolved_settings.current_terms_version is not None
                        and resolved_settings.current_terms_url is not None
                        and resolved_settings.current_privacy_version is not None
                        and resolved_settings.current_privacy_url is not None
                    )
                )
                else None
            ),
            onboarding_service,
        )
    )

    if plan_service is None and onboarding_composition is not None:
        plan_service = compose_planning(onboarding_composition.engine)
    application.include_router(
        create_planning_router(plan_service, onboarding_service, email_session_service)
    )

    if notification_service is None and onboarding_composition is not None:
        notification_service = compose_notifications(onboarding_composition.engine)
    application.include_router(
        create_notification_router(
            notification_service, onboarding_service, email_session_service
        )
    )

    application.include_router(
        create_features_router(
            FeatureFlagService(
                resolved_settings.voice_entry_mode,
                resolved_settings.voice_entry_allowlist,
            ),
            onboarding_service,
            email_session_service,
        )
    )

    if program_service is None and onboarding_composition is not None:
        program_service = compose_programs(onboarding_composition.engine)
    application.include_router(
        create_programs_router(
            program_service,
            onboarding_service,
            email_session_service,
            enabled=resolved_settings.programs_enabled,
        )
    )

    if water_service is None and onboarding_composition is not None:
        water_service = compose_water(onboarding_composition.engine)
    application.include_router(
        create_water_router(
            water_service,
            onboarding_service,
            email_session_service,
            enabled=resolved_settings.water_enabled,
        )
    )

    if food_service is None and onboarding_composition is not None:
        food_service = compose_food(onboarding_composition.engine)
    application.include_router(
        create_food_router(
            food_service,
            onboarding_service,
            email_session_service,
            enabled=resolved_settings.food_enabled,
        )
    )

    if workout_service is None and onboarding_composition is not None:
        workout_service = compose_workouts(onboarding_composition.engine)
    application.include_router(
        create_workouts_router(
            workout_service,
            onboarding_service,
            email_session_service,
            enabled=resolved_settings.workout_enabled,
        )
    )

    if focus_service is None and onboarding_composition is not None:
        focus_service = compose_focus(onboarding_composition.engine)
    application.include_router(
        create_focus_router(
            focus_service,
            onboarding_service,
            email_session_service,
            enabled=resolved_settings.focus_enabled,
        )
    )

    if review_service is None and onboarding_composition is not None:
        review_service = compose_review(
            onboarding_composition.engine,
            with_water=resolved_settings.water_enabled,
            with_focus=resolved_settings.focus_enabled,
        )
    application.include_router(
        create_review_router(
            review_service,
            onboarding_service,
            email_session_service,
            enabled=resolved_settings.review_enabled,
        )
    )

    if google_verifier is None:
        google_verifier = compose_google_verifier(resolved_settings)
    if google_sign_in_service is None and database_engine is not None:
        google_sign_in_service = compose_google_sign_in(
            database_engine,
            resolved_settings,
            google_verifier,
            email_session_service,
            admission,
        )
    application.include_router(
        create_google_sign_in_router(
            google_sign_in_service, enabled=resolved_settings.google_sign_in_enabled
        )
    )

    if profile_service is None and onboarding_composition is not None:
        profile_service = compose_profile(
            onboarding_composition.engine, resolved_settings, google_verifier
        )
    application.include_router(
        create_profile_router(
            profile_service,
            email_session_service,
            enabled=resolved_settings.profile_enabled,
        )
    )

    def authentication_contract_openapi() -> dict[str, object]:
        if application.openapi_schema is None:
            schema = get_openapi(
                title=application.title,
                version=application.version,
                routes=application.routes,
            )
            schema["x-pos-authentication-contract-version"] = (
                AUTHENTICATION_CONTRACT_VERSION
            )
            schema["x-pos-today-contract-version"] = "1.0"
            schema["x-pos-today-board-contract-version"] = "1.0"
            schema["x-pos-plan-contract-version"] = "1.0"
            schema["x-pos-inbox-contract-version"] = "1.0"
            schema["x-pos-programs-contract-version"] = "1.0"
            schema["x-pos-water-contract-version"] = "1.0"
            schema["x-pos-food-contract-version"] = "1.0"
            schema["x-pos-workout-contract-version"] = "1.0"
            schema["x-pos-focus-contract-version"] = "1.0"
            schema["x-pos-review-contract-version"] = "1.0"
            schema["x-pos-profile-contract-version"] = "1.0"
            application.openapi_schema = schema
        return application.openapi_schema

    application.openapi = authentication_contract_openapi
    if authentication_composition is not None:
        application.add_event_handler(
            "shutdown",
            lambda: dispose_database_engine(authentication_composition.engine),
        )
    if session_composition is not None and authentication_composition is None:
        application.add_event_handler(
            "shutdown", lambda: dispose_database_engine(session_composition.engine)
        )
    if (
        password_recovery_composition is not None
        and authentication_composition is None
        and session_composition is None
    ):
        application.add_event_handler(
            "shutdown",
            lambda: dispose_database_engine(password_recovery_composition.engine),
        )
    if (
        onboarding_composition is not None
        and authentication_composition is None
        and session_composition is None
        and password_recovery_composition is None
    ):
        application.add_event_handler(
            "shutdown", lambda: dispose_database_engine(onboarding_composition.engine)
        )

    return application


app = create_app()

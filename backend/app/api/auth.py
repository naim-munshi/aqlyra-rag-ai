from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from app.api.dependencies import get_current_user
from app.auth.admin_access import is_admin_user
from app.models.user import User
from sqlalchemy.orm import Session

from app.auth.security import (
    InvalidVerificationTokenError,
    InvalidTokenError,
    create_access_token,
    create_refresh_token,
    decode_refresh_token_claims,
    decode_legacy_refresh_token_claims,
    create_email_verification_token,
    decode_email_verification_token,
)
from app.core.rate_limit import (
    limit_refresh_request,
    limit_login_identity,
    limit_login_request,
    limit_resend_request,
    limit_register_request,
    limit_password_reset_request,
    limit_verify_request,
)
from app.config.settings import settings
from app.database.connection import get_auth_db, get_db, get_recovery_db, get_enrollment_db, get_google_db
from app.schemas.auth import (
    EmailVerificationRequest,
    EmailVerificationResendRequest,
    PendingEmailClaimRequest,
    GoogleCredentialRequest,
    RegistrationResponse,
    PasswordResetRequest,
    PasswordResetConfirmRequest,
    PasswordResetMessage,
    TokenResponse,
    RefreshTokenRequest,
    VerificationDispatchResponse,
)
from app.schemas.user import UserCreate, UserLogin, UserResponse
from app.services.email_service import (
    EmailDeliveryError,
    send_verification_email,
    send_password_reset_email,
)
from app.services.email_verification_service import (
    VerificationCodeError,
    VerificationResendTooSoonError,
    discard_verification_code,
    issue_verification_code,
    verify_email_code,
)
from app.services.google_identity_service import (
    InvalidGoogleCredentialError,
    verify_google_credential,
)
from app.services.password_reset_service import (
    PasswordResetError,
    issue_password_reset,
    discard_password_reset,
    reset_password,
)
from app.services.refresh_session_service import (
    InvalidRefreshSessionError,
    RefreshTokenReplayError,
    create_refresh_session,
    rotate_refresh_session,
    rotate_legacy_refresh_session,
)
from app.services.user_service import (
    DuplicateUserError,
    authenticate_user,
    create_user,
    discard_new_registration_after_email_failure,
    get_or_create_google_user,
    get_or_create_staged_google_user,
    get_user_by_email,
    get_enrollment_user_by_email,
)

router = APIRouter(
    prefix="/auth",
    tags=["Authentication"],
)


def _user_response(user: User) -> UserResponse:
    """Return the public profile with the same verified-admin policy as /users/me."""
    return UserResponse.model_validate(user).model_copy(
        update={"is_admin": is_admin_user(user)}
    )


def _issued_session(db: Session, user: User) -> TokenResponse:
    """Issue a persisted refresh family and a short-lived access token."""
    token_version = int(user.auth_epoch)
    refresh_token = create_refresh_session(
        db, user, token_version=token_version,
    )
    return TokenResponse(
        access_token=create_access_token(
            subject=str(user.id),
            token_version=token_version,
        ),
        refresh_token=refresh_token,
        user=_user_response(user),
    )


@router.post(
    "/register",
    response_model=RegistrationResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(limit_register_request),
    ],
)
def register_user(
    user_data: UserCreate,
    db: Session = Depends(get_enrollment_db),
) -> RegistrationResponse:
    try:
        user = create_user(
            db=db,
            user_data=user_data,
            email_verified=(
                not settings.EMAIL_VERIFICATION_REQUIRED
            ),
        )

        verification_email_sent = False
        verification_token: str | None = None

        if settings.EMAIL_VERIFICATION_REQUIRED:
            issued_code = issue_verification_code(
                db,
                user=user,
                enforce_cooldown=False,
            )
            try:
                send_verification_email(
                    recipient_email=user.email,
                    code=issued_code.code,
                )
                verification_email_sent = True
                verification_token = (
                    create_email_verification_token(
                        subject=str(user.id),
                        challenge_id=(
                            issued_code.challenge_id
                        ),
                    )
                )
            except EmailDeliveryError as exc:
                discard_verification_code(
                    db,
                    challenge_id=issued_code.challenge_id,
                )
                # The restricted enrollment role must never DELETE users:
                # cascading deletes could affect private tenant data. Keep an
                # unverified row recoverable via the existing mailbox proof flow.
                cleaned_up = False
                if not settings.TENANT_RLS_NEON_JWT_ENABLED:
                    cleaned_up = discard_new_registration_after_email_failure(
                        db, user_id=str(user.id)
                    )
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=(
                        "Verification email unavailable. Registration was "
                        "not completed; please try again."
                        if cleaned_up
                        else "Verification email unavailable. An unfinished "
                        "registration may remain; use email recovery."
                    ),
                ) from exc

        return RegistrationResponse(
            **UserResponse.model_validate(
                user
            ).model_dump(),
            verification_required=(
                settings.EMAIL_VERIFICATION_REQUIRED
            ),
            verification_email_sent=(
                verification_email_sent
            ),
            verification_token=(
                verification_token
            ),
        )

    except DuplicateUserError as exc:
        if exc.field == "email" and settings.EMAIL_VERIFICATION_REQUIRED:
            existing = get_user_by_email(
                db, str(user_data.email).strip().lower()
            )
            if existing is not None and existing.email_verified_at is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "This email has an unfinished registration. "
                        "Use pending email recovery to verify and "
                        "secure the mailbox before activating an account."
                    ),
                ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(limit_login_request),
    ],
)
def login_user(
    login_data: UserLogin,
    db: Session = Depends(get_auth_db),
) -> TokenResponse:
    user = authenticate_user(
        db=db,
        email=str(login_data.email),
        password=login_data.password,
    )

    if user is None:
        limit_login_identity(
            str(login_data.email)
        )

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={
                "WWW-Authenticate": "Bearer",
            },
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive",
        )

    if (
        settings.EMAIL_VERIFICATION_REQUIRED
        and user.email_verified_at is None
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required",
        )

    return _issued_session(db, user)


@router.post(
    "/verify-email",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(limit_verify_request),
    ],
)
def verify_email(
    request_data: EmailVerificationRequest,
    db: Session = Depends(get_enrollment_db),
    auth_db: Session = Depends(get_auth_db),
) -> TokenResponse:
    try:
        user_id, challenge_id = (
            decode_email_verification_token(
                request_data.verification_token
            )
        )
        user = verify_email_code(
            db,
            user_id=user_id,
            challenge_id=challenge_id,
            code=request_data.code,
            existing_password=request_data.password,
            auth_db=auth_db,
        )
    except (
        InvalidVerificationTokenError,
        VerificationCodeError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive",
        )

    return _issued_session(auth_db, user)


@router.post(
    "/claim-pending-email",
    response_model=TokenResponse,
    dependencies=[Depends(limit_verify_request)],
)
def claim_pending_email(
    request_data: PendingEmailClaimRequest,
    db: Session = Depends(get_enrollment_db),
    auth_db: Session = Depends(get_auth_db),
) -> TokenResponse:
    """The mailbox holder replaces untrusted pending credentials after OTP proof."""
    try:
        user_id, challenge_id = decode_email_verification_token(
            request_data.verification_token
        )
        user = verify_email_code(
            db,
            user_id=user_id,
            challenge_id=challenge_id,
            code=request_data.code,
            claim_username=request_data.username,
            claim_password=request_data.new_password,
        )
    except (InvalidVerificationTokenError, VerificationCodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return _issued_session(auth_db, user)


@router.post(
    "/resend-verification",
    response_model=VerificationDispatchResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(limit_resend_request),
    ],
)
def resend_verification(
    request_data: EmailVerificationResendRequest,
    db: Session = Depends(get_enrollment_db),
) -> VerificationDispatchResponse:
    generic_message = (
        "If the account is awaiting verification, "
        "a new code has been sent."
    )
    email = str(request_data.email).strip().lower()
    if settings.TENANT_RLS_NEON_JWT_ENABLED:
        user = get_enrollment_user_by_email(db, email)
    else:
        user = get_user_by_email(db, email)

    if user is None or user.email_verified_at is not None:
        return VerificationDispatchResponse(
            message=generic_message
        )

    try:
        issued_code = issue_verification_code(
            db,
            user=user,
            enforce_cooldown=True,
        )
    except VerificationResendTooSoonError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Please wait before requesting another code",
            headers={
                "Retry-After": str(exc.retry_after),
            },
        ) from exc

    try:
        send_verification_email(
            recipient_email=user.email,
            code=issued_code.code,
        )
    except EmailDeliveryError as exc:
        discard_verification_code(
            db,
            challenge_id=issued_code.challenge_id,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Verification email is temporarily unavailable",
        ) from exc

    return VerificationDispatchResponse(
        message=generic_message,
        verification_token=(
            create_email_verification_token(
                subject=str(user.id),
                challenge_id=issued_code.challenge_id,
            )
        ),
    )


@router.post(
    "/google",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(limit_login_request),
    ],
)
def google_login(
    request_data: GoogleCredentialRequest,
    db: Session = Depends(get_google_db),
    auth_db: Session = Depends(get_auth_db),
) -> TokenResponse:
    try:
        identity = verify_google_credential(
            request_data.credential
        )
        if settings.TENANT_RLS_NEON_JWT_ENABLED:
            user = get_or_create_staged_google_user(
                db, google_subject=identity.subject, email=identity.email,
                email_authoritative=identity.email_authoritative,
            )
        else:
            user = get_or_create_google_user(
                db, google_subject=identity.subject, email=identity.email,
            )
    except InvalidGoogleCredentialError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Google credential",
        ) from exc
    except DuplicateUserError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive",
        )

    return _issued_session(auth_db, user)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(limit_refresh_request)],
)
def refresh_session(
    request_data: RefreshTokenRequest,
    db: Session = Depends(get_auth_db),
) -> TokenResponse:
    """Rotate a persisted refresh ticket without extending its fixed deadline."""
    try:
        try:
            user_id, version, session_id, generation, token_id = decode_refresh_token_claims(
                request_data.refresh_token,
            )
        except InvalidTokenError:
            # Roll existing 14-day refresh tickets into persisted families
            # without extending their absolute expiry.
            user_id, version, token_id, issued_at, expires_at = decode_legacy_refresh_token_claims(
                request_data.refresh_token,
            )
            rotated = rotate_legacy_refresh_session(
                db,
                user_id=user_id,
                token_version=version,
                token_id=token_id,
                issued_at=issued_at,
                expires_at=expires_at,
            )
        else:
            rotated = rotate_refresh_session(
                db,
                user_id=user_id,
                token_version=version,
                session_id=session_id,
                generation=generation,
                token_id=token_id,
            )
    except RefreshTokenReplayError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired. Please sign in again.",
        ) from exc
    except (InvalidTokenError, InvalidRefreshSessionError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired. Please sign in again.",
        ) from exc

    user = rotated.user
    if settings.EMAIL_VERIFICATION_REQUIRED and user.email_verified_at is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email verification required.",
        )

    return TokenResponse(
        access_token=create_access_token(
            subject=str(user.id),
            token_version=rotated.token_version,
        ),
        refresh_token=create_refresh_token(
            subject=str(user.id),
            token_version=rotated.token_version,
            session_id=rotated.session.session_id,
            generation=rotated.session.generation,
            issued_at=rotated.session.issued_at,
            expires_at=rotated.session.expires_at,
        ),
        user=_user_response(user),
    )


@router.post("/logout", status_code=status.HTTP_200_OK)
def revoke_user_sessions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_auth_db),
) -> dict[str, bool]:
    """Server-side revoke all previously issued JWT sessions for this user.

    Uses the existing auth_epoch added by the password-reset migration.
    Works across API processes, without a Redis availability dependency.
    """
    user = db.scalar(
        select(User).where(User.id == str(current_user.id)).with_for_update()
    )
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Session is no longer valid")
    user.auth_epoch += 1
    db.commit()
    return {"success": True}


@router.post(
    "/request-password-reset",
    response_model=PasswordResetMessage,
    dependencies=[Depends(limit_password_reset_request)],
)
def request_password_reset(
    body: PasswordResetRequest,
    db: Session = Depends(get_recovery_db),
) -> PasswordResetMessage:
    # Generic response prevents account enumeration.
    generic = PasswordResetMessage(
        message="If this email has an eligible account, a reset code will be sent."
    )
    email = str(body.email).strip().lower()
    issued = issue_password_reset(db, email)
    if issued is None:
        return generic
    try:
        send_password_reset_email(recipient_email=issued[0], code=issued[1])
    except EmailDeliveryError:
        discard_password_reset(db, email)
    return generic


@router.post(
    "/reset-password",
    response_model=PasswordResetMessage,
    dependencies=[Depends(limit_password_reset_request)],
)
def confirm_password_reset(
    body: PasswordResetConfirmRequest,
    db: Session = Depends(get_recovery_db),
) -> PasswordResetMessage:
    try:
        reset_password(
            db, str(body.email).strip().lower(), body.code, body.new_password
        )
    except PasswordResetError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset code",
        ) from exc
    return PasswordResetMessage(
        message="Password updated. Please sign in with your new password."
    )

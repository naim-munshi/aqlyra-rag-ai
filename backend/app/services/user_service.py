import hashlib
import re
import secrets

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, load_only

from app.auth.security import (
    hash_password,
    verify_password,
)
from app.core.datetime_utils import utc_now_naive
from app.models.user import User
from app.models.email_verification_code import EmailVerificationCode
from app.schemas.user import UserCreate


class DuplicateUserError(Exception):
    def __init__(self, field: str) -> None:
        self.field = field
        super().__init__(
            f"A user with this {field} already exists",
        )


def get_user_by_id(
    db: Session,
    user_id: str,
) -> User | None:
    statement = select(User).where(
        User.id == user_id,
    )

    return db.scalar(statement)


def get_tenant_user_by_id(db: Session, user_id: str) -> User | None:
    """Staged tenant projection matches the verifier's restricted column grants.

    Auth lifecycle must use its own service credentials, never this projection
    for password verification or credential mutations.
    """
    statement = select(User).options(load_only(
        User.id, User.email, User.username, User.email_verified_at,
        User.auth_epoch, User.is_active, User.created_at, User.updated_at,
        raiseload=True,
    )).where(User.id == user_id)
    return db.scalar(statement)


def get_user_by_email(
    db: Session,
    email: str,
) -> User | None:
    statement = select(User).where(
        User.email == email,
    )

    return db.scalar(statement)


def get_enrollment_user_by_email(db: Session, email: str) -> User | None:
    """Return only non-secret fields needed by the enrollment lifecycle."""
    statement = select(User).options(load_only(
        User.id, User.email, User.username, User.email_verified_at,
        User.auth_epoch, User.is_active, User.created_at, User.updated_at,
        raiseload=True,
    )).where(User.email == email)
    return db.scalar(statement)


def verify_pending_user_password(
    db: Session, *, user_id: str, password: str,
) -> int | None:
    """Verify a pending account password using the isolated auth credential.

    Return the auth_epoch observed with the password hash. Enrollment compares
    this value while holding the pending user row lock, preventing a password
    reset racing between password proof and OTP consumption.
    """
    try:
        row = db.execute(
            select(
                User.hashed_password, User.auth_epoch,
                User.is_active, User.email_verified_at,
            ).where(User.id == user_id)
        ).one_or_none()
        if (
            row is None
            or not row.is_active
            or row.email_verified_at is not None
            or not verify_password(password, row.hashed_password)
        ):
            return None
        return int(row.auth_epoch)
    finally:
        # Do not retain the auth transaction while the enrollment transaction
        # updates the account. The auth query is intentionally non-locking;
        # enrollment checks the observed epoch under its own row lock.
        db.rollback()


def get_user_by_username(
    db: Session,
    username: str,
) -> User | None:
    statement = select(User).where(
        User.username == username,
    )

    return db.scalar(statement)


def get_user_by_google_subject(
    db: Session,
    google_subject: str,
) -> User | None:
    statement = select(User).where(
        User.google_subject == google_subject,
    )

    return db.scalar(statement)


def create_user(
    db: Session,
    user_data: UserCreate,
    *,
    email_verified: bool,
) -> User:
    normalized_email = str(user_data.email).strip().lower()
    normalized_username = user_data.username.strip().lower()

    # Enrollment needs only existence checks, never the credential projection.
    existing_email = db.scalar(
        select(User.id).where(User.email == normalized_email)
    )
    if existing_email is not None:
        # A pending email registration has NOT proven mailbox control.
        # Allowing an unauthenticated second registration to replace its
        # password would enable verification-code races and account
        # pre-hijacking. Recovery requires a separate mailbox-verified flow.
        raise DuplicateUserError("email")

    if db.scalar(select(User.id).where(User.username == normalized_username)) is not None:
        raise DuplicateUserError("username")

    user = User(
        username=normalized_username,
        email=normalized_email,
        hashed_password=hash_password(
            user_data.password,
        ),
        email_verified_at=(
            utc_now_naive()
            if email_verified
            else None
        ),
    )

    db.add(user)

    try:
        db.commit()
        db.refresh(user, attribute_names=[
            "id", "email", "username", "email_verified_at", "auth_epoch",
            "is_active", "created_at", "updated_at",
        ])
    except IntegrityError as exc:
        db.rollback()

        raise DuplicateUserError(
            "email or username",
        ) from exc

    return user



def discard_new_registration_after_email_failure(
    db: Session, *, user_id: str
) -> bool:
    """Remove only a never-verified, unclaimed registration with no OTPs.

    A failed email must not leave a permanently reserved email/username.
    Never remove a verified, Google-linked, or separately challenged record.
    """
    pending = db.scalar(
        select(User).where(User.id == user_id).with_for_update()
    )
    if (
        pending is None
        or pending.email_verified_at is not None
        or pending.google_subject is not None
    ):
        db.rollback()
        return False

    another_code = db.scalar(
        select(EmailVerificationCode.id)
        .where(EmailVerificationCode.user_id == user_id)
        .limit(1)
    )
    if another_code is not None:
        db.rollback()
        return False

    db.delete(pending)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False
    return True


def _google_username(
    db: Session,
    *,
    email: str,
    subject: str,
) -> str:
    local_part = email.partition("@")[0]
    base = re.sub(
        r"[^a-zA-Z0-9_-]+",
        "_",
        local_part,
    ).strip("_-").lower()
    base = base or "google_user"

    if len(base) < 3:
        base = f"{base}_user"

    suffix = hashlib.sha256(
        subject.encode("utf-8")
    ).hexdigest()[:8]

    for number in range(100):
        ending = (
            f"_{suffix}"
            if number == 0
            else f"_{suffix}_{number}"
        )
        candidate = (
            base[: 50 - len(ending)]
            + ending
        )

        if db.scalar(select(User.id).where(User.username == candidate)) is None:
            return candidate

    raise RuntimeError(
        "Unable to allocate a unique Google username"
    )


def get_or_create_google_user(
    db: Session,
    *,
    google_subject: str,
    email: str,
) -> User:
    user = get_user_by_google_subject(
        db,
        google_subject,
    )

    if user is not None:
        return user

    user = get_user_by_email(
        db,
        email,
    )

    if user is not None:
        if (
            user.google_subject is not None
            and user.google_subject != google_subject
        ):
            raise DuplicateUserError(
                "Google account"
            )

        if user.email_verified_at is None:
            user.username = _google_username(
                db,
                email=email,
                subject=google_subject,
            )
            user.hashed_password = hash_password(
                secrets.token_urlsafe(48)
            )

        user.google_subject = google_subject
        user.email_verified_at = utc_now_naive()

        try:
            db.commit()
            db.refresh(user)
        except IntegrityError as exc:
            db.rollback()
            raise DuplicateUserError(
                "Google account"
            ) from exc

        return user

    user = User(
        username=_google_username(
            db,
            email=email,
            subject=google_subject,
        ),
        email=email,
        hashed_password=hash_password(
            secrets.token_urlsafe(48)
        ),
        email_verified_at=utc_now_naive(),
        google_subject=google_subject,
    )
    db.add(user)

    try:
        db.commit()
        db.refresh(user)
    except IntegrityError as exc:
        db.rollback()
        raise DuplicateUserError(
            "email or Google account"
        ) from exc

    return user


def get_or_create_staged_google_user(
    db: Session, *, google_subject: str, email: str, email_authoritative: bool,
) -> User:
    """Use immutable provider subject; never silently link a verified account.

    Requires the dedicated staged Google session (expire_on_commit=False).
    The projection cannot read existing password hashes.
    """
    columns = (User.id, User.email, User.username, User.email_verified_at,
               User.google_subject, User.auth_epoch, User.is_active,
               User.created_at, User.updated_at)
    lookup = select(User).options(load_only(*columns, raiseload=True))
    linked = db.scalar(lookup.where(User.google_subject == google_subject))
    if linked is not None:
        if linked.email_verified_at is None:
            raise DuplicateUserError("Google account")
        return linked

    # New enrollment or a pending-account claim needs authoritative email
    # proof. Existing verified account linking needs its own authenticated flow.
    if not email_authoritative:
        raise DuplicateUserError("Google email; additional verification required")
    existing = db.scalar(lookup.where(User.email == email))
    if existing is not None:
        if (existing.email_verified_at is not None or existing.google_subject is not None
                or not existing.is_active):
            raise DuplicateUserError("Google account; sign in with your existing method")
        # Lock the still-pending account. Concurrent verification/linking must
        # not be overwritten, including a stale object in the identity map.
        user = db.scalar(lookup.where(
            User.id == existing.id, User.email_verified_at.is_(None),
            User.google_subject.is_(None), User.is_active.is_(True),
        ).with_for_update().execution_options(populate_existing=True))
        if user is None:
            raise DuplicateUserError("Google account")
        user.username = _google_username(db, email=email, subject=google_subject)
        user.hashed_password = hash_password(secrets.token_urlsafe(48))
        user.auth_epoch += 1
        user.google_subject = google_subject
        user.email_verified_at = utc_now_naive()
    else:
        user = User(
            username=_google_username(db, email=email, subject=google_subject),
            email=email, hashed_password=hash_password(secrets.token_urlsafe(48)),
            email_verified_at=utc_now_naive(), google_subject=google_subject,
        )
        db.add(user)
    try:
        db.flush()
        # Refresh just the public response and identity fields before commit.
        db.refresh(user, attribute_names=[column.key for column in columns])
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise DuplicateUserError("Google account") from exc
    return user


def authenticate_user(
    db: Session,
    email: str,
    password: str,
) -> User | None:
    normalized_email = email.strip().lower()

    # The auth runtime may read the password hash for credential proof,
    # but it has no permission to read the Google provider subject.
    user = db.scalar(
        select(User).options(load_only(
            User.id, User.email, User.username, User.hashed_password,
            User.email_verified_at, User.auth_epoch, User.is_active,
            User.created_at, User.updated_at, raiseload=True,
        )).where(User.email == normalized_email)
    )

    if user is None:
        return None

    if not verify_password(
        password,
        user.hashed_password,
    ):
        return None

    return user

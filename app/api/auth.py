from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user, get_token_payload, require_roles
from app.auth.schemas import (
    ErrorResponse,
    LoginRequest,
    RegisterRequest,
    RoleUpdateRequest,
    TokenResponse,
    UserOut,
)
from app.auth.security import create_access_token, hash_password, verify_password
from app.config import settings
from app.db.models import RevokedToken, Role, User
from app.db.session import get_db

router = APIRouter(prefix="/auth", tags=["Auth"])


def _issue_token(user: User) -> TokenResponse:
    return TokenResponse(
        access_token=create_access_token(user.id, user.role.value),
        expires_in=settings.access_token_minutes * 60,
        user=UserOut.model_validate(user),
    )


@router.post(
    "/register",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    responses={409: {"model": ErrorResponse, "description": "Email already registered"}},
    summary="Register a new user (role VIEWER)",
)
def register(body: RegisterRequest, db: Session = Depends(get_db)):
    email = body.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    user = User(
        email=email,
        full_name=body.full_name.strip(),
        password_hash=hash_password(body.password),
        role=Role.VIEWER,
    )
    db.add(user)
    db.commit()
    return user


@router.post(
    "/login",
    response_model=TokenResponse,
    responses={401: {"model": ErrorResponse, "description": "Invalid credentials"}},
    summary="Login and receive a JWT access token (valid 24 hours)",
)
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if not user or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    return _issue_token(user)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={401: {"model": ErrorResponse}},
    summary="Logout: invalidates the current token immediately",
)
def logout(payload: dict = Depends(get_token_payload), db: Session = Depends(get_db)):
    expires_at = datetime.fromtimestamp(payload["exp"], tz=timezone.utc).replace(tzinfo=None)
    db.add(RevokedToken(jti=payload["jti"], expires_at=expires_at))
    # Expired entries can no longer authenticate, so they are safe to purge.
    db.query(RevokedToken).filter(
        RevokedToken.expires_at < datetime.now(timezone.utc).replace(tzinfo=None)
    ).delete()
    db.commit()


@router.get(
    "/me",
    response_model=UserOut,
    responses={401: {"model": ErrorResponse}},
    summary="Current authenticated user",
)
def me(user: User = Depends(get_current_user)):
    return user


@router.get(
    "/users",
    response_model=list[UserOut],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
    summary="List all users (ADMIN only)",
)
def list_users(
    _: User = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_db),
):
    return db.scalars(select(User).order_by(User.id)).all()


@router.patch(
    "/users/{user_id}/role",
    response_model=UserOut,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse, "description": "Not an admin"},
        404: {"model": ErrorResponse, "description": "User not found"},
        409: {"model": ErrorResponse, "description": "Admin cannot change their own role"},
    },
    summary="Change a user's role (ADMIN only)",
)
def change_role(
    user_id: int,
    body: RoleUpdateRequest,
    admin: User = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    if target.id == admin.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "Admins cannot change their own role")
    target.role = body.role
    db.commit()
    return target

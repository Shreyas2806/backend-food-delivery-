from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import InvalidJWTError, InsufficientPermissionsError
from app.core.security import decode_access_token
from app.database import get_db
from app.models.user import User, UserRole

bearer_scheme = HTTPBearer(auto_error=False)


def token_claims(credentials: HTTPAuthorizationCredentials | None):
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise InvalidJWTError()
    return decode_access_token(credentials.credentials)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    payload = token_claims(credentials)
    from uuid import UUID
    user_id = UUID(payload["sub"])
    user = db.scalar(select(User).where(User.id == user_id))
    if user is None or not user.is_active:
        raise InvalidJWTError()
    if payload["role"] != user.role.value:
        raise InvalidJWTError()
    return user


def require_roles(*roles: UserRole):
    def dependency(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in roles:
            raise InsufficientPermissionsError()
        return current_user

    return dependency

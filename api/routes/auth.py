import os
from datetime import datetime, timedelta, timezone
from typing import Literal

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from routes.common import get_db

JWT_ALGORITHM = "HS256"
JWT_TTL_SECONDS = 1800
bearer_scheme = HTTPBearer(auto_error=False)


class AuthenticatedUser(BaseModel):
    id: int
    role: Literal["user", "admin"]


def get_jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET", "")
    if len(secret.encode("utf-8")) < 32:
        raise RuntimeError("JWT_SECRET must contain at least 32 bytes")
    return secret


def create_access_token(user_id: int, role: str) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(user_id),
            "role": role,
            "iat": now,
            "exp": now + timedelta(seconds=JWT_TTL_SECONDS),
        },
        get_jwt_secret(),
        algorithm=JWT_ALGORITHM,
    )


def unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Authentification requise ou jeton invalide",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db=Depends(get_db),
) -> AuthenticatedUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized()

    try:
        claims = jwt.decode(
            credentials.credentials,
            get_jwt_secret(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "iat", "sub", "role"]},
        )
        user_id = int(claims["sub"])
        role = claims["role"]
        if user_id < 1 or role not in ("user", "admin"):
            raise unauthorized()
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError):
        raise unauthorized() from None

    row = await db.fetchrow(
        "SELECT id, role FROM users WHERE id = $1",
        user_id,
    )
    if row is None or row["role"] != role:
        raise unauthorized()

    return AuthenticatedUser(id=row["id"], role=row["role"])


async def require_admin(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AuthenticatedUser:
    if current_user.role != "admin":
        raise HTTPException(
            status_code=403,
            detail="Accès réservé aux administrateurs",
        )
    return current_user

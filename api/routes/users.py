import asyncpg
import hashlib
import hmac
import base64
import secrets
import re
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from database import retry_database_operation
from routes.auth import (
    AuthenticatedUser,
    JWT_TTL_SECONDS,
    create_access_token,
    require_admin,
)
from routes.common import Text, get_db, get_pagination

router = APIRouter()


class Registration(BaseModel):
    name: Text = Field(min_length=1, max_length=150, pattern=r"\S")
    email: Text = Field(min_length=1, max_length=255)
    password: str = Field(min_length=8, max_length=128)


class Credentials(BaseModel):
    email: Text = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=128)


def derive_key(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=16384,
        r=8,
        p=1,
        dklen=64,
    )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = derive_key(password, salt)

    salt_encoded = base64.urlsafe_b64encode(salt).decode().rstrip("=")
    key_encoded = base64.urlsafe_b64encode(key).decode().rstrip("=")

    return f"scrypt${salt_encoded}${key_encoded}"


DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, encoded_salt, encoded_key = encoded.split("$")

        if algorithm != "scrypt":
            return False

        salt = base64.urlsafe_b64decode(
            encoded_salt + "=" * (-len(encoded_salt) % 4)
        )

        expected_key = base64.urlsafe_b64decode(
            encoded_key + "=" * (-len(encoded_key) % 4)
        )

        if len(salt) != 16 or len(expected_key) != 64:
            return False

        actual_key = derive_key(password, salt)

        return hmac.compare_digest(actual_key, expected_key)

    except (ValueError, TypeError):
        return False


def normalize_email(email: str) -> str:
    return email.strip().lower()


def is_valid_email(email: str) -> bool:
    return bool(
        re.fullmatch(
            r"[^@\s]+@[^@\s]+\.[^@\s]+",
            email,
        )
    )


@router.get("/")
async def get_users(
    current_user: AuthenticatedUser = Depends(require_admin),
    db: asyncpg.Pool = Depends(get_db),
    page: int = Query(default=1, ge=1, le=1_000_000_000),
    limit: int = Query(default=50, ge=1, le=100),
):
    pagination = get_pagination(page, limit)

    rows = await db.fetch(
        """
        SELECT id, name, email, role, created_at
        FROM users
        ORDER BY id ASC
        LIMIT $1 OFFSET $2
        """,
        pagination["limit"],
        pagination["offset"],
    )

    return [dict(row) for row in rows]


@router.post("/register", status_code=201)
async def register(
    body: Registration,
    db: asyncpg.Pool = Depends(get_db),
):
    email = normalize_email(body.email)

    if not is_valid_email(email):
        raise HTTPException(
            status_code=422,
            detail="Adresse e-mail invalide",
        )

    password_hash = hash_password(body.password)
    request_id = uuid4()

    try:
        async def register_user():
            row = await db.fetchrow(
                """
                SELECT id, name, email, role, created_at
                FROM users
                WHERE api_request_id = $1
                """,
                request_id,
            )
            if row is not None:
                return row
            return await db.fetchrow(
                """
                INSERT INTO users (name, email, password_hash, api_request_id)
                VALUES ($1, $2, $3, $4)
                RETURNING id, name, email, role, created_at
                """,
                body.name.strip(),
                email,
                password_hash,
                request_id,
            )

        row = await retry_database_operation(register_user)

        user = dict(row)
        return {
            "access_token": create_access_token(user["id"], user["role"]),
            "token_type": "bearer",
            "expires_in": JWT_TTL_SECONDS,
            "user": user,
        }

    except asyncpg.UniqueViolationError:
        raise HTTPException(
            status_code=409,
            detail="Cette adresse e-mail est déjà utilisée",
        )


@router.post("/login")
async def login(
    body: Credentials,
    db: asyncpg.Pool = Depends(get_db),
):
    email = normalize_email(body.email)

    row = await db.fetchrow(
        """
        SELECT id, name, email, role, created_at, password_hash
        FROM users
        WHERE email = $1
        """,
        email,
    )

    password_hash = (
        row["password_hash"] if row is not None else DUMMY_PASSWORD_HASH
    )
    password_valid = verify_password(body.password, password_hash)

    if row is None or not password_valid:
        raise HTTPException(
            status_code=401,
            detail="Adresse e-mail ou mot de passe invalide",
        )

    user = {
        "id": row["id"],
        "name": row["name"],
        "email": row["email"],
        "role": row["role"],
        "created_at": row["created_at"],
    }
    return {
        "access_token": create_access_token(user["id"], user["role"]),
        "token_type": "bearer",
        "expires_in": JWT_TTL_SECONDS,
        "user": user,
    }
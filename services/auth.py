"""Password hashing, cookie sessions, CSRF checks and rate limits.

The browser holds a random token in an HttpOnly cookie; the database holds only
its SHA-256 hash, so a leaked table cannot be used to sign in.
"""

import hashlib
import hmac
import os
import re
import secrets
from typing import NamedTuple
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from database import checkpoint
from database.users import UserStore

COOKIE_NAME = "tripmate_session"
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_HOURS", "168")) * 3600
# Requests per user per hour to endpoints that spend provider quotas.
HOURLY_REQUEST_LIMIT = int(os.getenv("USER_HOURLY_REQUEST_LIMIT", "30"))

MIN_PASSWORD, MAX_PASSWORD = 10, 128
_LOGIN_WINDOW = 15 * 60
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# OWASP's lower-memory scrypt setting: 16 MiB, five passes.
_SCRYPT = {"n": 2**14, "r": 8, "p": 5}


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        value = value.strip().lower()
        if len(value) > 254 or not _EMAIL.match(value):
            raise ValueError("enter a valid email address")
        return value


class NewAccount(Credentials):
    @model_validator(mode="after")
    def _strong_enough(self) -> "NewAccount":
        if not MIN_PASSWORD <= len(self.password) <= MAX_PASSWORD:
            raise ValueError(f"password must be {MIN_PASSWORD} to {MAX_PASSWORD} characters")
        if len(set(self.password)) < 5 or self.password.lower() == self.email:
            raise ValueError("password is too easy to guess")
        return self


class User(NamedTuple):
    id: int
    email: str
    csrf_token: str


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        computed = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p)
        )
        return hmac.compare_digest(computed, bytes.fromhex(digest))
    except ValueError:
        return False


# Checked when the email is unknown, so both failures take the same time.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def get_store() -> UserStore:
    pool = checkpoint.get_pool()
    if pool is None:
        raise HTTPException(503, "Sign-in is temporarily unavailable.")
    return UserStore(pool)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def client_address(request: Request) -> str:
    # The direct peer only: forwarding headers can be forged by the caller.
    return request.client.host if request.client else "unknown"


def require_same_origin(request: Request) -> None:
    """Refuse state-changing requests sent by another website."""
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(403, "Cross-site request refused.")


def require_user(request: Request, store: UserStore = Depends(get_store)) -> User:
    """The signed-in user, from the session cookie only. Changes also need the CSRF token."""
    token = request.cookies.get(COOKIE_NAME, "")
    session = store.get_session(_token_hash(token)) if token else None
    if not session:
        raise HTTPException(401, "Please log in.")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        require_same_origin(request)
        sent = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(sent.encode(), session["csrf_token"].encode()):
            raise HTTPException(403, "Your session token is missing or wrong. Reload the page.")
    return User(session["user_id"], session["email"], session["csrf_token"])


def spend_quota(
    user: User = Depends(require_user), store: UserStore = Depends(get_store)
) -> User:
    if store.count_event(f"use:{user.id}", 3600) > HOURLY_REQUEST_LIMIT:
        raise HTTPException(429, "Hourly request limit reached. Please try again later.")
    return user


def _cookie_secure(request: Request) -> bool:
    """Secure everywhere except plain-HTTP local development."""
    if os.getenv("COOKIE_SECURE", "").lower() == "false":
        return False
    return request.url.scheme == "https" or request.url.hostname not in ("localhost", "127.0.0.1")


def start_session(
    request: Request, response: Response, store: UserStore, user_id: int
) -> str:
    """Create a session with a new token, set the cookie, and return the CSRF token."""
    end_session(request, response, store)
    token, csrf_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    store.create_session(_token_hash(token), user_id, csrf_token, SESSION_TTL_SECONDS)
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=_cookie_secure(request),
        samesite="lax",
        path="/",
    )
    return csrf_token


def end_session(request: Request, response: Response, store: UserStore) -> None:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        store.delete_session(_token_hash(token))
    response.delete_cookie(COOKIE_NAME, path="/")


def register(account: NewAccount, address: str, store: UserStore) -> int:
    if os.getenv("ALLOW_REGISTRATION", "true").lower() == "false":
        raise HTTPException(403, "Registration is closed.")
    if store.count_event(f"register:{address}", 3600) > 5:
        raise HTTPException(429, "Too many new accounts from this address. Try again later.")
    user_id = store.create_user(account.email, hash_password(account.password))
    if user_id is None:
        raise HTTPException(409, "An account with this email already exists.")
    return user_id


def authenticate(credentials: Credentials, address: str, store: UserStore) -> int:
    """Return the user id, limiting attempts per address and per address-and-email."""
    pair = f"login:{address}:{credentials.email}"
    if store.count_event(f"login:{address}", _LOGIN_WINDOW) > 30 or (
        store.count_event(pair, _LOGIN_WINDOW) > 5
    ):
        raise HTTPException(429, "Too many login attempts. Try again in 15 minutes.")
    user = store.find_user(credentials.email)
    password_ok = len(credentials.password) <= MAX_PASSWORD and verify_password(
        credentials.password, user["password_hash"] if user else _DUMMY_HASH
    )
    if not (user and password_ok):
        raise HTTPException(401, "Wrong email or password.")
    store.clear_events(pair)
    return user["id"]

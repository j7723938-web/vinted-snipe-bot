"""Password hashing, JWT issuance/verification, and Fernet encryption for
secrets stored in the `app_settings` table (e.g. a Discord token changed
via the dashboard instead of `.env`)."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from cryptography.fernet import Fernet, InvalidToken

from config import get_settings

# Deliberately using the `bcrypt` package directly rather than passlib.
# passlib is unmaintained and its bcrypt backend probes an internal
# `bcrypt.__about__` attribute that recent bcrypt releases (4.1+) removed,
# which crashes hashing at runtime. bcrypt's own hashpw/checkpw API is
# small, stable, and has no such issue.
_BCRYPT_MAX_BYTES = 72  # bcrypt silently ignores/rejects anything past this


def hash_password(password: str) -> str:
    truncated = password.encode("utf-8")[:_BCRYPT_MAX_BYTES]
    return bcrypt.hashpw(truncated, bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    truncated = password.encode("utf-8")[:_BCRYPT_MAX_BYTES]
    try:
        return bcrypt.checkpw(truncated, hashed.encode("utf-8"))
    except ValueError:
        return False


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def create_access_token(*, username: str, csrf: str, expires_minutes: int | None = None) -> str:
    settings = get_settings()
    expire = datetime.now(timezone.utc) + timedelta(minutes=expires_minutes or settings.access_token_expire_minutes)
    payload = {"sub": username, "csrf": csrf, "exp": expire, "type": "access"}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict:
    settings = get_settings()
    return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])


def _fernet() -> Fernet | None:
    key = get_settings().config_encryption_key
    if not key:
        return None
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_secret(plain: str) -> str:
    """Encrypts a value for storage in `AppSetting.value`. Falls back to a
    clearly-marked plaintext prefix (instead of silently storing plaintext
    disguised as encrypted) if no CONFIG_ENCRYPTION_KEY is configured -
    strongly recommended to set one in production, see .env.example."""
    f = _fernet()
    if f is None:
        return f"plain:{plain}"
    return "enc:" + f.encrypt(plain.encode()).decode()


def decrypt_secret(value: str) -> str:
    if value.startswith("plain:"):
        return value[len("plain:"):]
    if value.startswith("enc:"):
        f = _fernet()
        if f is None:
            raise RuntimeError("Cannot decrypt stored secret: CONFIG_ENCRYPTION_KEY is not set.")
        try:
            return f.decrypt(value[len("enc:"):].encode()).decode()
        except InvalidToken as exc:
            raise RuntimeError("Failed to decrypt secret - wrong CONFIG_ENCRYPTION_KEY?") from exc
    return value

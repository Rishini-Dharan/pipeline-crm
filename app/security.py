"""Password hashing (bcrypt) and HS256 JWTs (stdlib HMAC).

The JWT code is deliberately small and dependency-free: base64url(header).base64url(payload),
HMAC-SHA256 over the first two parts. The swap-in point for a library such as PyJWT is
`create_token` / `decode_token` below — callers only see the token dicts. Access and
refresh tokens carry a `type` claim and are not interchangeable.
"""

import base64
import hashlib
import hmac
import json
import time
import uuid

import bcrypt

from app.config import get_settings

settings = get_settings()


# --- passwords ---------------------------------------------------------------

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except (ValueError, TypeError):
        return False


# --- tokens ------------------------------------------------------------------

def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64decode(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _sign(signing_input: str) -> str:
    sig = hmac.new(settings.jwt_secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    return _b64encode(sig)


def create_token(subject: str, token_type: str, expires_in_seconds: int) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    now = int(time.time())
    payload = {
        "sub": subject,
        "type": token_type,
        "iat": now,
        "exp": now + expires_in_seconds,
        "jti": uuid.uuid4().hex,
    }
    signing_input = f"{_b64encode(json.dumps(header, separators=(',', ':')).encode())}." \
        f"{_b64encode(json.dumps(payload, separators=(',', ':')).encode())}"
    return f"{signing_input}.{_sign(signing_input)}"


def decode_token(token: str, expected_type: str) -> dict | None:
    """Return the payload if signature + expiry + type all check out, else None."""
    try:
        header_b64, payload_b64, sig = token.split(".")
    except ValueError:
        return None
    signing_input = f"{header_b64}.{payload_b64}"
    if not hmac.compare_digest(_sign(signing_input), sig):
        return None
    try:
        header = json.loads(_b64decode(header_b64))
        payload = json.loads(_b64decode(payload_b64))
    except Exception:
        return None
    if header.get("alg") != "HS256" or payload.get("type") != expected_type:
        return None
    if int(payload.get("exp", 0)) < int(time.time()):
        return None
    return payload


def issue_tokens(user_id: str) -> dict:
    return {
        "access_token": create_token(user_id, "access", settings.access_token_minutes * 60),
        "refresh_token": create_token(user_id, "refresh", settings.refresh_token_days * 86400),
        "token_type": "bearer",
    }

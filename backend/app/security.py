"""Password policy, login throttling, and secret encryption."""

from __future__ import annotations

import base64
import hashlib
import threading
import time
from collections import defaultdict, deque

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, Request, status

from app.core.config import get_settings
from app.limits import reset_limit, shared_limit

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 200
_COMMON_PASSWORDS = {
    "password",
    "password1",
    "password123",
    "123456789012",
    "qwertyuiop12",
    "letmein12345",
    "welcome12345",
    "admin1234567",
    "changeme1234",
    "oneone-demo",
}


def validate_password(password: str) -> None:
    if len(password) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"Password must be at least {PASSWORD_MIN_LENGTH} characters")
    if len(password) > PASSWORD_MAX_LENGTH:
        raise ValueError(f"Password must be at most {PASSWORD_MAX_LENGTH} characters")
    if password.strip().lower() in _COMMON_PASSWORDS:
        raise ValueError("That password is too common")
    classes = sum(
        (
            any(char.islower() for char in password),
            any(char.isupper() for char in password),
            any(char.isdigit() for char in password),
            any(not char.isalnum() for char in password),
        )
    )
    if classes < 3:
        raise ValueError(
            "Password must use at least three of: lowercase, uppercase, digits, symbols"
        )


class LoginRateLimiter:
    """Shared atomic admission in production; a local window for development."""

    def __init__(self) -> None:
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, window: float) -> deque[float]:
        bucket = self._attempts[key]
        cutoff = time.monotonic() - window
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return bucket

    def check(self, key: str) -> None:
        settings = get_settings()
        if shared_limit(f"auth:{key}", settings.login_max_attempts, settings.login_window_seconds):
            return
        with self._lock:
            bucket = self._prune(key, settings.login_window_seconds)
            if len(bucket) >= settings.login_max_attempts:
                retry_after = max(
                    1,
                    int(settings.login_window_seconds - (time.monotonic() - bucket[0])),
                )
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many attempts. Try again later.",
                    headers={"Retry-After": str(retry_after)},
                )
            bucket.append(time.monotonic())

    def record_failure(self, key: str) -> None:
        # Admission is charged atomically in check(), including concurrent attempts.
        pass

    def reset(self, key: str) -> None:
        reset_limit(f"auth:{key}")
        with self._lock:
            self._attempts.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._attempts.clear()


login_limiter = LoginRateLimiter()


def client_ip(request: Request) -> str:
    # Uvicorn's trusted proxy configuration owns forwarded-header parsing.
    return request.client.host if request.client else "unknown"


def limiter_key(request: Request, email: str = "") -> str:
    return f"{client_ip(request)}:{email.strip().lower()}"


def _fernet() -> Fernet:
    settings = get_settings()
    if not settings.secret_key:
        raise RuntimeError(
            "ONEONE_SECRET_KEY is required to store integration credentials"
        )
    digest = hashlib.sha256(settings.secret_key.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(value: str) -> str:
    if not value:
        return ""
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(value: str) -> str:
    if not value:
        return ""
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise RuntimeError("Stored integration credential could not be decrypted") from exc

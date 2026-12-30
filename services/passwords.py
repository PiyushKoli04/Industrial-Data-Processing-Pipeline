"""Password hashing (Argon2id) and local password policy checks."""

from __future__ import annotations

import re
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 256

_hasher = PasswordHasher()

# Small offline blocklist of very common passwords and patterns. This is
# intentionally bundled so the app remains fully usable without network access.
COMMON_PASSWORDS = frozenset(
    {
        "1234567890",
        "12345678910",
        "0123456789",
        "0987654321",
        "1111111111",
        "0000000000",
        "1234512345",
        "password12",
        "password123",
        "password1234",
        "passw0rd123",
        "p@ssword123",
        "p@ssw0rd123",
        "password!1",
        "password1!",
        "administrator",
        "administrator1",
        "qwertyuiop",
        "qwertyuiop1",
        "qwerty12345",
        "qwerty123456",
        "asdfghjkl1",
        "zxcvbnm1234",
        "letmein1234",
        "letmein12345",
        "iloveyou123",
        "welcome1234",
        "welcome12345",
        "welcome123456",
        "changeme123",
        "changeme1234",
        "football123",
        "baseball123",
        "basketball1",
        "sunshine123",
        "princess123",
        "superman123",
        "trustno1234",
        "monkey12345",
        "dragon12345",
        "abc1234567",
        "abcd123456",
        "abcdefghij",
        "1q2w3e4r5t",
        "1qaz2wsx3edc",
        "q1w2e3r4t5",
        "documents1",
        "docusheet1",
        "docusheet123",
        "invoice1234",
        "excel123456",
        "securepass1",
        "mypassword1",
        "secret12345",
        "test1234567",
        "temppassword",
        "temporary123",
    }
)

_COMMON_PATTERNS = (
    re.compile(r"^[a-z]+\d{1,6}$", re.IGNORECASE),
    re.compile(r"^\d{6,}[a-z]+$", re.IGNORECASE),
    re.compile(r"^[a-z]{1,6}\d{1,6}[!@#$]?$", re.IGNORECASE),
)

_sequences = (
    "abcdefghijklmnopqrstuvwxyz",
    "0123456789",
    "qwertyuiop",
    "asdfghjkl",
    "zxcvbnm",
)


def _is_common(password: str) -> bool:
    lowered = password.lower()
    if lowered in COMMON_PASSWORDS:
        return True
    # Long repeated characters (e.g. "aaaaaaaaaaaa").
    if len(set(lowered)) <= 2:
        return True
    for sequence in _sequences:
        for width in (6, 8, 10):
            if len(sequence) < width:
                continue
            for start in range(0, len(sequence) - width + 1):
                chunk = sequence[start : start + width]
                if chunk in lowered or chunk[::-1] in lowered:
                    if (
                        lowered == chunk
                        or lowered == chunk + "123"
                        or len(lowered) <= width + 4
                    ):
                        return True
    for pattern in _COMMON_PATTERNS:
        if pattern.fullmatch(password):
            return True
    return False


def validate_password(
    password: str,
    *,
    email: str | None = None,
    name: str | None = None,
) -> str | None:
    """Return an error message, or ``None`` when the password is acceptable."""
    if not isinstance(password, str) or not password:
        return "Enter a password."
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
    if len(password) > MAX_PASSWORD_LENGTH:
        return f"Password must be {MAX_PASSWORD_LENGTH} characters or fewer."
    if password.strip() != password:
        return "Password cannot start or end with spaces."
    local_part = (email or "").split("@", 1)[0].strip().lower()
    if local_part and len(local_part) >= 3 and local_part in password.lower():
        return "Choose a password that does not contain your email address."
    cleaned_name = (name or "").strip().lower()
    if cleaned_name and len(cleaned_name) >= 4 and cleaned_name in password.lower():
        return "Choose a password that does not contain your name."
    if _is_common(password):
        return "That password is too common. Choose a less predictable password."
    return None


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash or not isinstance(password, str):
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError, ValueError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except (InvalidHashError, ValueError):
        return True


# Used for unknown-email login attempts so timing does not reveal whether an
# account exists.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(24))


def verify_dummy_password(password: str) -> None:
    try:
        _hasher.verify(_DUMMY_HASH, password if isinstance(password, str) else "")
    except Exception:  # noqa: BLE001 - timing equalisation only
        pass

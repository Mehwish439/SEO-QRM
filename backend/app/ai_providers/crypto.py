"""Encryption of API keys at rest (Fernet: AES-128-CBC + HMAC-SHA256).

The key is derived from ``SEO_ENCRYPTION_KEY`` when set, otherwise from the instance secret key. Losing or rotating that
secret makes stored provider keys unreadable; they then have to be entered again (``decrypt`` returns ``None``).
"""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from ..config import get_settings


def _fernet() -> Fernet:
    s = get_settings()
    material = (s.encryption_key or s.jwt_secret).encode()
    digest = hashlib.sha256(b"qrm-seo-platform/ai-credentials/v1\x00" + material).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt(token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return None

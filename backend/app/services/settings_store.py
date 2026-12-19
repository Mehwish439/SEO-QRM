"""Instance-wide integration settings stored in the database (set from the Settings page).

Secrets are write-only through the API: reads return a masked placeholder. Instance settings are stored unencrypted in the
application database - protect the database file accordingly (see SECURITY.md). Private state (OAuth tokens) is encrypted at
rest with the same Fernet key as AI provider keys; rows written before that change are still read as they are and are
encrypted the next time they are written.
"""
from __future__ import annotations

import json

from sqlalchemy.orm import Session

from ..models import Setting

SECRET_FIELDS = {"api_key", "client_secret", "access_token", "refresh_token", "tokens"}
MASK = "********"

DEFAULTS: dict[str, dict] = {
    "serp": {"provider": "none", "searxng_url": "", "google_cse_key": "", "google_cse_cx": "", "brave_key": ""},
    "pagespeed": {"api_key": ""},
    "ai": {"provider": "none", "base_url": "http://localhost:11434", "model": "llama3.1", "api_key": "", "allow_hosted_providers": True},
    "gsc": {"client_id": "", "client_secret": ""},
    # Business Profile AI reading: tokens per call (input / output), calls per build, and the provider's tokens-per-minute pace
    "ai_recommendations": {"pages": 6, "input_tokens": 4500, "output_tokens": 3500, "tokens_per_minute": 8000, "text_chars": 3500},
    "site_profile_ai": {"input_tokens": 3000, "output_tokens": 1200, "max_calls": 4, "tokens_per_minute": 6000},
}
_SECRET_KEYS = {"serp": {"google_cse_key", "brave_key"}, "pagespeed": {"api_key"}, "ai": {"api_key"}, "gsc": {"client_secret"}}


def get_setting(db: Session, key: str) -> dict:
    row = db.get(Setting, key)
    value = dict(DEFAULTS.get(key, {}))
    if row and isinstance(row.value, dict):
        value.update(row.value)
    return value


def set_setting(db: Session, key: str, value: dict) -> dict:
    current = get_setting(db, key)
    for k, v in value.items():
        if k in _SECRET_KEYS.get(key, set()) and v == MASK:
            continue  # unchanged secret echoed back by the UI
        if key in DEFAULTS and k not in DEFAULTS[key]:
            continue
        current[k] = v
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=current))
    else:
        row.value = current
    db.flush()
    return current


def masked(key: str, value: dict) -> dict:
    out = dict(value)
    for k in _SECRET_KEYS.get(key, set()):
        if out.get(k):
            out[k] = MASK
    return out


_ENC = "_enc"


def get_private(db: Session, key: str) -> dict:
    """Internal state that is never exposed through the settings API (OAuth tokens). Encrypted values that can no longer be
    decrypted (the instance secret changed) read as empty, which the integrations report as "not connected"."""
    from ..ai_providers import crypto

    row = db.get(Setting, f"_private:{key}")
    if not row or not isinstance(row.value, dict):
        return {}
    if _ENC in row.value:
        plain = crypto.decrypt(row.value.get(_ENC))
        try:
            value = json.loads(plain) if plain else {}
        except ValueError:
            value = {}
        return value if isinstance(value, dict) else {}
    return dict(row.value)  # written before encryption at rest was added


def set_private(db: Session, key: str, value: dict) -> None:
    from ..ai_providers import crypto

    stored = {_ENC: crypto.encrypt(json.dumps(value))} if value else {}
    row = db.get(Setting, f"_private:{key}")
    if row is None:
        db.add(Setting(key=f"_private:{key}", value=stored))
    else:
        row.value = stored
    db.flush()

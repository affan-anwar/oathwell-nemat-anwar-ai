import os
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.security import decrypt
from app.db.models import AiProviderConfig, AiProviderKey, AiUsage, utcnow
from app.services import platform_ai


def saved_key(db, ws: str, provider: str) -> str | None:
    row = db.scalar(select(AiProviderKey).where(AiProviderKey.workspace_id == ws, AiProviderKey.provider == provider))
    return decrypt(row.ciphertext) if row else None


def resolve_cfg(db, ws: str):
    """The Owner's saved AI selection for this workspace (with its saved keys), or None to use the server's environment defaults."""
    c = db.scalar(select(AiProviderConfig).where(AiProviderConfig.workspace_id == ws, AiProviderConfig.enabled.is_(True)))
    if not c:
        return None
    fb = {"provider": c.fallback_provider, "model": c.fallback_model} if c.fallback_enabled and c.fallback_provider and c.fallback_model else None
    keys = {}
    for p in {c.provider, (fb or {}).get("provider")} - {None}:
        k = saved_key(db, ws, p)
        if k:
            keys[p] = k
    return {"provider": c.provider, "model": c.model, "fast_model": c.fast_model, "fallback": fb, "keys": keys}


def who(cfg, usage=None):
    """(provider, model) to record for a request, taken from what actually answered."""
    u = usage or {}
    if u.get("provider"):
        return u["provider"], u.get("model", "")
    if cfg:
        return cfg["provider"], cfg["model"]
    return platform_ai.effective_provider() or "anthropic", os.getenv("LLM_MODEL", "").strip() or get_settings().llm_model


def recent_requests(db, ws: str) -> int:
    return db.scalar(select(func.count()).select_from(AiUsage).where(AiUsage.workspace_id == ws, AiUsage.created_at >= utcnow() - timedelta(seconds=60)))


_admitted: dict = defaultdict(deque)  # workspace -> when THIS process let an AI request start, within the last minute
_gate = threading.Lock()


def admit(db, ws: str):
    """Atomically decides whether one more AI request may start for this workspace. Returns None if admitted, or the limit if it must wait.
    Admissions are counted the moment they happen (so requests still in flight count), and finished calls from other processes are read from the database.
    Each API process enforces the limit exactly; with several processes a burst can reach limit x processes."""
    limit = get_settings().ai_rate_per_minute
    now = time.monotonic()
    with _gate:
        q = _admitted[ws]
        while q and now - q[0] > 60:
            q.popleft()
        if max(len(q), recent_requests(db, ws)) >= limit:
            return limit
        q.append(now)
        return None


def enforce_rate(db, ws: str) -> None:
    limit = admit(db, ws)
    if limit is not None:
        raise HTTPException(429, f"AI requests are coming too fast for this workspace (limit {limit} per minute). Try again in a minute", headers={"Retry-After": "60"})

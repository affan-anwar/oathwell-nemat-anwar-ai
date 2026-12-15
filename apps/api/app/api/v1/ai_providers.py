import os

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import current_user, require_perm
from app.core.security import decrypt, encrypt
from app.db.models import AiProviderConfig, AiProviderHealth, AiProviderKey, utcnow
from app.db.session import get_db
from app.services import llm, platform_ai, providers
from app.services.ai_config import saved_key
from app.services.audit import record

router = APIRouter(prefix="/workspaces/{ws}/ai", tags=["ai providers"])
PROV = "^(" + "|".join(providers.PROVIDERS) + ")$"
GET_KEY = {"openai": "https://platform.openai.com/api-keys", "anthropic": "https://console.anthropic.com/settings/keys", "gemini": "https://aistudio.google.com/apikey"}


class ConfigIn(BaseModel):
    provider: str = Field(pattern=PROV)
    model: str = Field(min_length=1, max_length=120)
    fast_model: str | None = Field(default=None, max_length=120)
    fallback_enabled: bool = False
    fallback_provider: str | None = Field(default=None, pattern=PROV)
    fallback_model: str | None = Field(default=None, max_length=120)


class KeyIn(BaseModel):
    api_key: str = Field(min_length=20, max_length=400, pattern=r"^\S+$")  # no spaces or line breaks


def _health(db, ws, provider):
    return db.get(AiProviderHealth, (ws, provider))


def _verified(db, ws, provider, model, label):
    h = _health(db, ws, provider)
    if not (h and h.last_ok_at and model in (h.models or [])):
        raise HTTPException(422, f"{label} model “{model}” is not verified for {providers.PROVIDERS[provider]['label']}. Connect the provider first and choose a model from the list your account can use")


def _check(db, ws, user, provider, key):
    """A real request to the provider. Stores the result per workspace. Never returns or logs the key."""
    h = _health(db, ws, provider) or AiProviderHealth(workspace_id=ws, provider=provider)
    db.add(h)
    h.last_test_at = utcnow()
    result = {"provider": provider}
    if not key:
        h.last_error = f"No API key yet. Paste one in the box, or set {providers.PROVIDERS[provider]['env']} on the server"
        result.update(ok=False, error=h.last_error)
    else:
        try:
            with llm.http_client() as c:
                models = providers.list_models(c, provider, key)
            h.last_ok_at, h.last_error, h.models = utcnow(), None, sorted(models)[:1000]
            result.update(ok=True, model_count=len(models), models=h.models[:300], suggested_model=providers.suggest_model(provider, models))
        except providers.ProviderError as e:
            h.last_error = str(e)
            result.update(ok=False, error=h.last_error)
    record(db, ws, user.id, "ai.provider_test", "ai_provider", provider, "success" if result["ok"] else "failed", {"provider": provider, "error": result.get("error")})
    return result


@router.get("/providers")
def list_providers(ws: str, db=Depends(get_db), user=Depends(current_user)):
    """Status of each provider. API keys are never returned: only where one comes from and its last 4 characters."""
    require_perm(db, user, ws, "ai.manage")
    out = []
    for key, meta in providers.PROVIDERS.items():
        h = _health(db, ws, key)
        row = db.scalar(select(AiProviderKey).where(AiProviderKey.workspace_id == ws, AiProviderKey.provider == key))
        env = bool(providers.key_for(key))
        readable = bool(row) and decrypt(row.ciphertext) is not None  # the server secret may have changed since the key was saved
        source = ("saved" if readable else "unreadable") if row else ("server" if env else None)
        out.append({"provider": key, "label": meta["label"], "env": meta["env"], "docs": meta["docs"], "get_key_url": GET_KEY[key],
                    "key_configured": source in ("saved", "server"), "key_source": source, "key_hint": f"…{row.last4}" if readable else None,
                    "problem": "The saved key can no longer be read because the server secret changed. Paste the key again" if source == "unreadable" else None,
                    "connected": bool(source in ("saved", "server") and h and h.last_ok_at and not h.last_error),  # only after a real test succeeded
                    "last_test_at": h.last_test_at if h else None, "last_ok_at": h.last_ok_at if h else None, "last_error": h.last_error if h else None,
                    "models": (h.models or [])[:300] if h and h.last_ok_at else []})
    c = db.scalar(select(AiProviderConfig).where(AiProviderConfig.workspace_id == ws))
    cfg = None if not c else {"provider": c.provider, "model": c.model, "fast_model": c.fast_model, "fallback_enabled": c.fallback_enabled,
                              "fallback_provider": c.fallback_provider, "fallback_model": c.fallback_model, "updated_at": c.updated_at}
    return {"providers": out, "config": cfg, "note": "Model IDs differ between accounts. Only models returned by the provider for your key can be selected."}


@router.post("/providers/{provider}/test")
def test_provider(ws: str, provider: str, db=Depends(get_db), user=Depends(current_user)):
    require_perm(db, user, ws, "ai.manage")
    if provider not in providers.PROVIDERS:
        raise HTTPException(404, "Unknown provider")
    result = _check(db, ws, user, provider, providers.key_for(provider, saved_key(db, ws, provider)))
    db.commit()
    return result


@router.put("/providers/{provider}/key")
def put_key(ws: str, provider: str, body: KeyIn, db=Depends(get_db), user=Depends(current_user)):
    """Paste a key. It is checked with the provider first and saved (encrypted) only if the provider accepts it.
    If the workspace has no AI selection yet, a model from the provider's own list is chosen so it works straight away."""
    require_perm(db, user, ws, "ai.manage")
    if provider not in providers.PROVIDERS:
        raise HTTPException(404, "Unknown provider")
    key = body.api_key.strip()
    result = _check(db, ws, user, provider, key)
    if not result["ok"]:
        db.commit()
        return {"saved": False, "test": result, "auto_config": None}
    row = db.scalar(select(AiProviderKey).where(AiProviderKey.workspace_id == ws, AiProviderKey.provider == provider)) or AiProviderKey(workspace_id=ws, provider=provider)
    db.add(row)
    row.ciphertext, row.last4, row.updated_by = encrypt(key), key[-4:], user.id
    auto = None
    if not db.scalar(select(AiProviderConfig).where(AiProviderConfig.workspace_id == ws)) and result.get("suggested_model"):
        db.add(AiProviderConfig(workspace_id=ws, provider=provider, model=result["suggested_model"], enabled=True, updated_by=user.id))
        auto = {"provider": provider, "model": result["suggested_model"]}
    record(db, ws, user.id, "ai.key_saved", "ai_provider", provider, detail={"provider": provider, "auto_config": bool(auto)})
    db.commit()
    return {"saved": True, "test": result, "auto_config": auto}


@router.delete("/providers/{provider}/key")
def delete_key(ws: str, provider: str, db=Depends(get_db), user=Depends(current_user)):
    require_perm(db, user, ws, "ai.manage")
    if provider not in providers.PROVIDERS:
        raise HTTPException(404, "Unknown provider")
    row = db.scalar(select(AiProviderKey).where(AiProviderKey.workspace_id == ws, AiProviderKey.provider == provider))
    if row:
        db.delete(row)
    h = _health(db, ws, provider)
    if h:
        db.delete(h)
    record(db, ws, user.id, "ai.key_removed", "ai_provider", provider, detail={"provider": provider})
    db.commit()
    return {"removed": bool(row)}


@router.put("/config")
def put_config(ws: str, body: ConfigIn, db=Depends(get_db), user=Depends(current_user)):
    require_perm(db, user, ws, "ai.manage")
    _verified(db, ws, body.provider, body.model, "Primary")
    if body.fast_model:
        _verified(db, ws, body.provider, body.fast_model, "Fast")
    if body.fallback_enabled:
        if not (body.fallback_provider and body.fallback_model):
            raise HTTPException(422, "Choose the fallback provider and model, or turn the fallback off")
        _verified(db, ws, body.fallback_provider, body.fallback_model, "Fallback")
    c = db.scalar(select(AiProviderConfig).where(AiProviderConfig.workspace_id == ws)) or AiProviderConfig(workspace_id=ws, updated_by=user.id)
    db.add(c)
    c.provider, c.model, c.fast_model, c.enabled, c.updated_by = body.provider, body.model, body.fast_model or None, True, user.id
    c.fallback_enabled = body.fallback_enabled
    c.fallback_provider, c.fallback_model = (body.fallback_provider, body.fallback_model) if body.fallback_enabled else (None, None)
    record(db, ws, user.id, "ai.config", "workspace", ws, detail={"provider": c.provider, "model": c.model, "fast_model": c.fast_model, "fallback": c.fallback_enabled})
    db.commit()
    return {"saved": True, "provider": c.provider, "model": c.model, "fast_model": c.fast_model, "fallback_enabled": c.fallback_enabled}


@router.delete("/config")
def reset_config(ws: str, db=Depends(get_db), user=Depends(current_user)):
    require_perm(db, user, ws, "ai.manage")
    c = db.scalar(select(AiProviderConfig).where(AiProviderConfig.workspace_id == ws))
    if c:
        db.delete(c)
    record(db, ws, user.id, "ai.config_reset", "workspace", ws)
    db.commit()
    return {"saved": False}


@router.get("/status")
def status(ws: str, db=Depends(get_db), user=Depends(current_user)):
    """Which provider, model and key every AI feature in this workspace uses right now. It makes no request to the provider."""
    require_perm(db, user, ws, "ai.manage")
    c = db.scalar(select(AiProviderConfig).where(AiProviderConfig.workspace_id == ws))
    if c:
        provider, model, msource = c.provider, c.model, "workspace choice"
        row = db.scalar(select(AiProviderKey).where(AiProviderKey.workspace_id == ws, AiProviderKey.provider == provider))
        ksource = "saved in the app" if row and decrypt(row.ciphertext) is not None else ("server environment" if providers.key_for(provider) else None)
    else:
        provider = platform_ai.effective_provider()
        model = os.getenv("LLM_MODEL", "").strip() or None
        msource = platform_ai.model_source(provider) if provider else None
        ksource = "server environment" if provider and providers.key_for(provider) else None
    problem = None
    if not provider:
        problem = "No AI provider is chosen. Set LLM_PROVIDER and that provider's API key on the server, or paste a key in Owner Console"
    elif not ksource:
        problem = f"No API key for {providers.PROVIDERS[provider]['label']} yet"
    return {"provider": provider, "label": providers.PROVIDERS[provider]["label"] if provider else None, "model": model, "model_source": msource, "key_source": ksource,
            "ready_to_try": problem is None, "problem": problem, "note": "This shows the configuration only. Use Test connection to prove the key works."}

"""The platform-wide AI choice taken from the server environment, so ONE key can power every feature without per-workspace setup.
A workspace Owner may still choose differently in Owner Console. Nothing here names a model: it comes from LLM_MODEL or from the provider's own list."""
import hashlib
import os
import time

from app.core.config import get_settings
from app.services import providers

_cache: dict = {}
TTL = 600


def reset() -> None:
    _cache.clear()


def effective_provider() -> str | None:
    """LLM_PROVIDER if it names a supported provider. If it is unset and exactly one provider has a key in the environment, that one."""
    p = (get_settings().llm_provider or "").strip().lower()
    if p in providers.PROVIDERS:
        return p
    with_keys = [k for k in providers.PROVIDERS if providers.key_for(k)]
    return with_keys[0] if len(with_keys) == 1 else None


def model_source(provider: str) -> str:
    if os.getenv("LLM_MODEL", "").strip():
        return "environment"
    return "default" if provider == "anthropic" else "auto-detected on first use"


def platform_model(provider: str, http_client) -> tuple[str, str]:
    """(model id, where it came from). May ask the provider for its model list once per ten minutes. Raises ProviderError with the real reason."""
    chosen = os.getenv("LLM_MODEL", "").strip()
    if chosen:
        return chosen, "environment"
    if provider == "anthropic":
        return get_settings().llm_model, "default"
    key = providers.key_for(provider)
    ck = (provider, hashlib.sha256(key.encode()).hexdigest()[:16], providers.base(provider))
    hit = _cache.get(ck)
    if hit and time.monotonic() - hit[1] < TTL:
        return hit[0], "auto-detected"
    with http_client() as c:
        models = providers.list_models(c, provider, key)
    pick = providers.suggest_model(provider, models)
    if not pick:
        raise providers.ProviderError("The provider lists no usable chat model for this key")
    _cache[ck] = (pick, time.monotonic())
    return pick, "auto-detected"

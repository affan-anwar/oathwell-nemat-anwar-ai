"""Thin adapters for the AI providers' official HTTP APIs. API keys come from the server environment only.
Nothing here has been run against a real account: tests use mock servers, and the app shows a provider as connected only after a real test succeeds."""
import os

import httpx

PROVIDERS = {
    "openai": {"label": "OpenAI", "env": "OPENAI_API_KEY", "docs": "https://platform.openai.com/docs/api-reference"},
    "anthropic": {"label": "Anthropic Claude", "env": "ANTHROPIC_API_KEY", "docs": "https://docs.anthropic.com/en/api"},
    "gemini": {"label": "Google Gemini", "env": "GEMINI_API_KEY", "docs": "https://ai.google.dev/api"},
}


class ProviderError(Exception):
    def __init__(self, message: str, usage: dict | None = None):
        super().__init__(message)
        self.usage = usage


def key_for(provider: str, saved: str | None = None) -> str:
    """A key the Owner saved in the app wins; otherwise the server environment."""
    return saved or os.getenv(PROVIDERS[provider]["env"], "")


_BASE = {"openai": ("OPENAI_BASE_URL", "https://api.openai.com"), "anthropic": ("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
         "gemini": ("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com")}


def base(provider: str) -> str:
    """Official address by default. A server operator may point it at a proxy or a test server (never a user)."""
    env, default = _BASE[provider]
    return os.getenv(env, default).rstrip("/")


def suggest_model(provider: str, models: list[str]) -> str | None:
    """A starting choice from the list the provider returned for THIS key. The Owner can change it. Nothing is hard-coded."""
    import re
    if not models:
        return None
    if provider == "anthropic":  # the provider lists newest first
        return next((m for m in models if m.startswith("claude")), models[0])
    bad = ("audio", "realtime", "image", "tts", "transcribe", "embedding", "instruct", "search", "moderation", "codex", "vision", "live", "whisper", "dall", "guard", "robotics", "computer", "learnlm", "gemma", "aqa")
    pat = r"^(gpt-|o\d)" if provider == "openai" else r"^gemini-"
    cand = [m for m in models if re.match(pat, m) and not any(b in m for b in bad)]
    if not cand:
        return None

    def score(m):
        v = re.search(r"(\d+)(?:\.(\d+))?", m)
        ver = (int(v.group(1)), int(v.group(2) or 0)) if v else (0, 0)
        dated = bool(re.search(r"\d{4}-\d{2}-\d{2}|-\d{3,4}$|preview|exp|latest", m))
        return (not dated, ver, "flash" in m, -len(m))  # stable models first, then the highest version
    return max(cand, key=score)


def _headers(provider: str, key: str) -> dict:
    if provider == "openai":
        return {"Authorization": f"Bearer {key}", "content-type": "application/json"}
    if provider == "anthropic":
        return {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    return {"x-goog-api-key": key, "content-type": "application/json"}  # the key is sent in a header, never in the URL


def _check(r: httpx.Response) -> None:
    if r.status_code == 200:
        return
    if r.status_code in (401, 403):
        raise ProviderError(f"The provider rejected the API key (HTTP {r.status_code})")
    if r.status_code == 404:
        raise ProviderError("The provider does not know this model or endpoint (HTTP 404)")
    if r.status_code == 429:
        raise ProviderError("The AI provider is rate limiting requests. Try again in a minute")
    raise ProviderError(f"AI provider returned HTTP {r.status_code}")


def _send(c: httpx.Client, method: str, url: str, **kw) -> httpx.Response:
    try:
        r = c.request(method, url, **kw)
    except httpx.RequestError as exc:
        raise ProviderError(f"Could not reach the AI provider: {type(exc).__name__}")
    _check(r)
    return r


def list_models(c: httpx.Client, provider: str, key: str) -> list[str]:
    """Asks the provider which models this key can use. This is how a model is verified before it can be selected."""
    url = base(provider) + {"openai": "/v1/models", "anthropic": "/v1/models?limit=1000", "gemini": "/v1beta/models?pageSize=1000"}[provider]
    try:
        data = _send(c, "GET", url, headers=_headers(provider, key)).json()
        if provider == "gemini":
            return [m["name"].removeprefix("models/") for m in data.get("models", [])]
        return [m["id"] for m in data.get("data", [])]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ProviderError("The provider returned a model list in an unexpected format")


def complete(c: httpx.Client, provider: str, model: str, key: str, system: str, user: str = "", max_tokens: int = 2000, messages: list[dict] | None = None):
    """One request. Returns (text, usage). `messages` is a conversation [{role: user|assistant, content}]; otherwise `user` is sent alone."""
    h = _headers(provider, key)
    turns = messages or [{"role": "user", "content": user}]
    if provider == "openai":  # Responses API
        r = _send(c, "POST", base("openai") + "/v1/responses", headers=h,
                  json={"model": model, "instructions": system, "input": (turns if messages else user), "max_output_tokens": max_tokens})
    elif provider == "anthropic":
        r = _send(c, "POST", base("anthropic") + "/v1/messages", headers=h,
                  json={"model": model, "max_tokens": max_tokens, "system": system, "messages": turns})
    else:
        r = _send(c, "POST", f"{base('gemini')}/v1beta/models/{model}:generateContent", headers=h,
                  json={"system_instruction": {"parts": [{"text": system}]}, "contents": [{"role": "model" if t["role"] == "assistant" else "user", "parts": [{"text": t["content"]}]} for t in turns],
                        "generationConfig": {"maxOutputTokens": max_tokens}})
    usage = {"input_tokens": 0, "output_tokens": 0}
    try:
        d = r.json()
        if provider == "openai":
            u = d.get("usage") or {}
            usage = {"input_tokens": int(u.get("input_tokens", 0)), "output_tokens": int(u.get("output_tokens", 0))}
            text = "".join(p.get("text", "") for it in d.get("output", []) if it.get("type") == "message" for p in it.get("content", []) if p.get("type") == "output_text")
        elif provider == "anthropic":
            u = d.get("usage") or {}
            usage = {"input_tokens": int(u.get("input_tokens", 0)), "output_tokens": int(u.get("output_tokens", 0))}
            text = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
        else:
            u = d.get("usageMetadata") or {}
            usage = {"input_tokens": int(u.get("promptTokenCount", 0)), "output_tokens": int(u.get("candidatesTokenCount", 0))}
            text = "".join(p.get("text", "") for p in (d.get("candidates") or [{}])[0].get("content", {}).get("parts", []))
        return text, usage
    except (ValueError, TypeError, AttributeError, IndexError):
        raise ProviderError("AI provider returned an unreadable answer", usage)

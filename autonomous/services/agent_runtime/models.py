"""Resolve an OpenAI-compatible endpoint from ~/.pi/agent/models.json.

The file stays the Settings → LLM store. Nothing here shells out to Pi.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from autonomous.services.setup_config import (
    find_model_entry,
    resolve_api_key,
    resolve_model_limits,
    split_model_ref,
)


@dataclass
class LlmEndpoint:
    model_ref: str
    provider: str
    model_id: str
    base_url: str
    api_key: str
    context_window: int
    max_tokens: int | None

    @property
    def chat_url(self) -> str:
        base = (self.base_url or "").rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"


def resolve_endpoint(model_ref: str) -> LlmEndpoint:
    provider, model_id = split_model_ref(model_ref)
    limits = resolve_model_limits(model_ref)
    context = int(limits.get("context_window") or 32768)
    max_tokens = limits.get("max_tokens")
    base_url = ""
    api_key = ""
    try:
        from autonomous.services.setup_config import _read_models_json

        data = _read_models_json()
    except Exception:
        data = {}
    providers = data.get("providers") if isinstance(data, dict) else None
    conf: dict[str, Any] | None = None
    if isinstance(providers, dict):
        if provider and isinstance(providers.get(provider), dict):
            conf = providers[provider]
        elif model_id:
            for name, candidate in providers.items():
                if not isinstance(candidate, dict):
                    continue
                entry = find_model_entry(data, name, model_id)
                if entry is not None:
                    provider = str(name)
                    conf = candidate
                    break
    if isinstance(conf, dict):
        base_url = str(conf.get("baseUrl") or "").strip()
        key, _source = resolve_api_key(conf.get("apiKey"))
        api_key = key or ""
    if not model_id:
        raise RuntimeError("No model id configured for this bot.")
    if not base_url:
        raise RuntimeError(
            f"No base URL for model {model_ref}. Set it in Settings → LLM "
            "(~/.pi/agent/models.json)."
        )
    return LlmEndpoint(
        model_ref=model_ref,
        provider=provider,
        model_id=model_id,
        base_url=base_url,
        api_key=api_key,
        context_window=context,
        max_tokens=int(max_tokens) if max_tokens else None,
    )

"""nexly-intel.core.llm_factory

Pluggable LLM factory for the CrewAI intent crew.

Supports both Gemini (via ``google-generativeai`` / CrewAI native ``gemini``)
and OpenAI. Reads ``LLM_PROVIDER``, ``LLM_MODEL``, ``GEMINI_API_KEY`` and
``OPENAI_API_KEY`` from the environment / ``.env`` file.

Design notes
------------
* ``build_llm()`` returns ``None`` (never raises) when the ``crewai`` package
  is missing or no usable key is configured, so the background scorer loop can
  skip cleanly instead of crashing.
* Real provider errors (auth, rate limits, timeouts) raised by the provider
  are NOT swallowed here — they are logged and allowed to surface to the
  caller, which wraps them with its own error handling.
"""

from __future__ import annotations

import logging
import os
import threading

from dotenv import load_dotenv

log = logging.getLogger("nexly_intel.llm_factory")

# Load .env once, from repo root then package root, lowest precedence last.
_LOCK = threading.Lock()
_LOADED = False

_DEFAULT_MODELS: dict[str, str] = {
    "gemini": "gemini/gemini-3.6-flash",
    "openai": "openai/gpt-4o-mini",
}


def _ensure_env_loaded() -> None:
    global _LOADED
    if _LOADED:
        return
    with _LOCK:
        if _LOADED:
            return
        for path in (
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".env"),  # repo root
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"),  # package root
        ):
            load_dotenv(dotenv_path=path, override=False)
        _LOADED = True


def provider_from_env() -> str:
    """Return normalized provider name: ``openai`` or ``gemini``."""
    _ensure_env_loaded()
    provider = (os.getenv("LLM_PROVIDER") or "gemini").strip().lower()
    return provider if provider in {"openai", "gemini"} else "gemini"


def api_key_for(provider: str | None = None) -> tuple[str, str | None]:
    """Return ``(provider, api_key)`` from env. Key may be ``None``."""
    _ensure_env_loaded()
    provider = provider or provider_from_env()
    key = os.getenv("OPENAI_API_KEY") if provider == "openai" else os.getenv("GEMINI_API_KEY")
    return provider, (key or None)


def model_for(provider: str | None = None, explicit: str | None = None) -> str:
    """Resolve the model string for a provider.

    Priority: ``explicit`` (param) -> ``LLM_MODEL`` env -> provider default.
    For OpenAI we pass CrewAI's model prefix explicitly so litellm routes it.
    """
    _ensure_env_loaded()
    provider = provider or provider_from_env()
    explicit = explicit or (os.getenv("LLM_MODEL") or "").strip()
    if explicit:
        return explicit
    return _DEFAULT_MODELS.get(provider, _DEFAULT_MODELS["gemini"])


def build_llm(explicit_model: str | None = None, temperature: float | None = None):
    """Create a CrewAI ``LLM`` handle for the configured provider.

    Returns ``None`` (and logs) when:
      * ``crewai`` is not importable, or
      * no API key is configured for the selected provider.

    ``temperature`` is optional and passed through to the provider.
    """
    try:
        from crewai import LLM
    except Exception as exc:  # pragma: no cover - import env guard
        log.warning("crewai is not installed; LLM disabled: %s", exc)
        return None

    provider, api_key = api_key_for()
    model = model_for(provider, explicit_model)

    if not api_key:
        log.warning(
            "No API key found for provider=%r (set %s); LLM disabled.",
            provider,
            "OPENAI_API_KEY" if provider == "openai" else "GEMINI_API_KEY",
        )
        return None

    kwargs = {"model": model, "api_key": api_key}
    if temperature is not None:
        kwargs["temperature"] = temperature

    try:
        llm = LLM(**kwargs)
        log.info("Built LLM provider=%s model=%s", provider, model)
        return llm
    except Exception as exc:  # provider construction errors -> log + return None
        log.error("Failed to construct LLM for provider=%s: %s", provider, exc)
        return None


def describe_config() -> dict[str, str]:
    """Return a redacted summary of the current LLM configuration."""
    provider, has_key = api_key_for()
    return {
        "provider": provider,
        "model": model_for(provider),
        "api_key_configured": str(bool(has_key)),
    }
"""Factory registry for swappable LLMProvider implementations (no silent mock fallback)."""

from __future__ import annotations

from collections.abc import Sequence

from app.agent.errors import AgentConfigError
from app.agent.providers.base import LLMProvider
from app.agent.providers.gemini import GeminiProvider
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.core.config import Settings, settings


def create_llm_provider(
    cfg: Settings | None = None,
    *,
    provider_override: str | None = None,
    model_override: str | None = None,
    mock_scripts: Sequence[MockTurnScript] = (),
) -> LLMProvider:
    """Instantiate the configured LLMProvider explicitly; never silently fall back to mock."""
    active = cfg or settings
    provider_name = (provider_override or active.llm_provider).strip().lower()
    model_id = (model_override or active.llm_model).strip() or "gemini-3.5-flash-lite"

    if provider_name == "mock":
        if active.app_env.strip().lower() == "production":
            raise AgentConfigError(
                "MockLLMProvider is disabled when APP_ENV=production.",
                code="MOCK_PROVIDER_FORBIDDEN",
            )
        return MockLLMProvider(model_id=model_id, scripts=mock_scripts)

    if provider_name == "gemini":
        return GeminiProvider(api_key=active.gemini_api_key, model_id=model_id)

    raise AgentConfigError(
        f"Unsupported LLM_PROVIDER '{provider_name}'. Supported: gemini, mock.",
        code="UNSUPPORTED_LLM_PROVIDER",
    )


__all__ = ["LLMProvider", "create_llm_provider"]

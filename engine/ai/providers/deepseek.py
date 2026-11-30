"""
DeepSeek provider adapter (OpenAI-compatible chat completions).
"""

from __future__ import annotations

from ..config import DEFAULT_PROVIDER_MODELS
from .base import OpenAICompatibleProvider


class DeepSeekProvider(OpenAICompatibleProvider):
    provider_id = "deepseek"
    api_key_env = "DEEPSEEK_API_KEY"
    default_model = DEFAULT_PROVIDER_MODELS["deepseek"]
    completions_url = "https://api.deepseek.com/chat/completions"

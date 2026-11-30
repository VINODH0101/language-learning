"""
Groq provider adapter (OpenAI-compatible chat completions).
"""

from __future__ import annotations

from ..config import DEFAULT_PROVIDER_MODELS
from .base import OpenAICompatibleProvider


class GroqProvider(OpenAICompatibleProvider):
    provider_id = "groq"
    api_key_env = "GROQ_API_KEY"
    default_model = DEFAULT_PROVIDER_MODELS["groq"]
    completions_url = "https://api.groq.com/openai/v1/chat/completions"

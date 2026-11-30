"""
Google Gemini provider adapter.

Uses the ``generativelanguage.googleapis.com`` REST endpoint with the key in
the query string. Structured output is requested via ``responseMimeType`` and
is always re-validated locally by the router/generator layer.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Tuple

from ..config import DEFAULT_PROVIDER_MODELS
from ..provider import (
    CapabilityRecord,
    FailureCategory,
    GenerationRequest,
    GenerationResult,
)
from .base import BaseHttpProvider


class GeminiProvider(BaseHttpProvider):
    provider_id = "gemini"
    api_key_env = "GEMINI_API_KEY"
    default_model = DEFAULT_PROVIDER_MODELS["gemini"]

    def _build_request(
        self, request: GenerationRequest
    ) -> Tuple[str, Dict[str, str], Dict[str, Any]]:
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key.strip()}"
        )
        prompt = request.prompt
        if request.response_schema is not None:
            prompt = (
                prompt
                + "\n\nRespond with a single JSON object that conforms to this JSON Schema:\n"
                + json.dumps(request.response_schema, ensure_ascii=False)
            )
        generation_config: Dict[str, Any] = {"temperature": request.temperature}
        if request.max_tokens:
            generation_config["maxOutputTokens"] = request.max_tokens
        if request.response_schema is not None:
            generation_config["responseMimeType"] = "application/json"
        payload: Dict[str, Any] = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": generation_config,
        }
        return url, {}, payload

    def _parse_response(
        self, response: Dict[str, Any], request: GenerationRequest
    ) -> GenerationResult:
        if not isinstance(response, dict):
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                "gemini returned non-object response envelope",
            )

        usage_meta = response.get("usageMetadata")
        usage_dict = usage_meta if isinstance(usage_meta, dict) else {}
        request_id = response.get("responseId")
        usage = self._build_usage(
            prompt_tokens=int(usage_dict.get("promptTokenCount", 0) or 0),
            completion_tokens=int(usage_dict.get("candidatesTokenCount", 0) or 0),
            request_id=request_id if isinstance(request_id, str) else None,
        )

        if "error" in response and response["error"]:
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                f"gemini error payload: {response['error']}",
                usage=usage,
            )

        candidates = response.get("candidates")
        if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                "gemini response contained no valid candidates",
                usage=usage,
            )

        content_obj = candidates[0].get("content")
        if not isinstance(content_obj, dict):
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                "gemini candidate missing content object",
                usage=usage,
            )

        parts = content_obj.get("parts")
        if not isinstance(parts, list) or not parts:
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                "gemini candidate content contained no parts",
                usage=usage,
            )

        # Support synthetic structured dicts as well as standard text parts.
        if len(parts) == 1 and isinstance(parts[0], dict) and isinstance(parts[0].get("text"), dict):
            structured_text = parts[0]["text"]
            return GenerationResult(
                provider_id=self.provider_id,
                model_id=self.model,
                content=structured_text,
                structured=True,
                raw=json.dumps(structured_text, ensure_ascii=False),
                usage=usage,
            )

        text_chunks = [
            part.get("text", "")
            for part in parts
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        text = "".join(text_chunks)
        if not text.strip():
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                "gemini response contained empty text content",
                raw=text,
                usage=usage,
            )

        return GenerationResult(
            provider_id=self.provider_id,
            model_id=self.model,
            content=text,
            raw=text,
            usage=usage,
        )

    def capability(self, model_id: str) -> CapabilityRecord:
        from ..registry import get_capability

        return get_capability(self.provider_id, model_id)

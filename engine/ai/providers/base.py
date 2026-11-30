"""
Base class for HTTP-based AI provider adapters.
"""

from __future__ import annotations

import json
import os
import time
from abc import abstractmethod
from typing import Any, Callable, Dict, Optional, Tuple

from ..config import resolve_provider_model
from ..provider import (
    AIProvider,
    CapabilityRecord,
    FailureCategory,
    GenerationRequest,
    GenerationResult,
    ProviderUsage,
)
from .http import ProviderHttpError, post_json


HttpFn = Callable[..., Dict[str, Any]]


class BaseHttpProvider(AIProvider):
    """Common plumbing for adapters that talk to an HTTP JSON API.

    ``http_fn`` is injectable for tests (defaults to :func:`post_json`).
    ``api_key`` is read from the environment when not passed explicitly and
    never stored in the database, logs, or returned to callers.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        http_fn: HttpFn = post_json,
        timeout: float = 30.0,
    ):
        self.api_key = api_key or self._read_api_key()
        self.model = resolve_provider_model(
            self.provider_id,
            explicit_model=model,
            default_override=self.default_model,
        )
        self.http_fn = http_fn
        self.timeout = timeout

    @property
    @abstractmethod
    def default_model(self) -> str:
        """Default model identifier when none is configured."""

    def _read_api_key(self) -> str:
        return os.getenv(self.api_key_env, "") or ""

    @property
    @abstractmethod
    def api_key_env(self) -> str:
        """Environment variable that holds this provider's API key."""

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_key.strip())

    @abstractmethod
    def _build_request(self, request: GenerationRequest) -> tuple[str, Dict[str, str], Dict[str, Any]]:
        """Return (url, headers, payload) for the provider's API."""

    @abstractmethod
    def _parse_response(self, response: Dict[str, Any], request: GenerationRequest) -> GenerationResult:
        """Convert an API response into a normalized GenerationResult."""

    def _redact(self, text: str) -> str:
        secret = (self.api_key or "").strip()
        if secret and secret in text:
            return text.replace(secret, "***")
        return text

    def _build_usage(
        self,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        duration_ms: int = 0,
        failure: Optional[FailureCategory] = None,
        request_id: Optional[str] = None,
    ) -> ProviderUsage:
        return ProviderUsage(
            provider_id=self.provider_id,
            model_id=self.model,
            prompt_version="default",
            request_id=request_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            duration_ms=duration_ms,
            status="failed" if failure is not None else "success",
            failure_category=failure,
        )

    def _failed_result(
        self,
        failure: FailureCategory,
        error: str,
        *,
        duration_ms: int = 0,
        raw: Optional[str] = None,
        usage: Optional[ProviderUsage] = None,
    ) -> GenerationResult:
        redacted_error = self._redact(error)
        if usage is None:
            usage = self._build_usage(duration_ms=duration_ms, failure=failure)
        else:
            usage = usage.model_copy(
                update={
                    "duration_ms": usage.duration_ms or duration_ms,
                    "status": "failed",
                    "failure_category": failure,
                }
            )
        return GenerationResult(
            provider_id=self.provider_id,
            model_id=self.model,
            content=None,
            structured=False,
            raw=raw,
            usage=usage,
            failure=failure,
            error=redacted_error,
        )

    def generate(self, request: GenerationRequest) -> GenerationResult:
        if not self.is_configured:
            return self._failed_result(
                FailureCategory.NOT_CONFIGURED,
                f"provider {self.provider_id} API key is not configured",
            )
        start = time.monotonic()
        try:
            url, headers, payload = self._build_request(request)
            response = self.http_fn(
                url=url, headers=headers, payload=payload, timeout=self.timeout
            )
            result = self._parse_response(response, request)
        except ProviderHttpError as exc:
            elapsed_ms = max(int((time.monotonic() - start) * 1000), 0)
            return self._failed_result(exc.category, str(exc), duration_ms=elapsed_ms)
        except TimeoutError as exc:
            elapsed_ms = max(int((time.monotonic() - start) * 1000), 0)
            return self._failed_result(
                FailureCategory.TIMEOUT, f"Request timed out: {exc}", duration_ms=elapsed_ms
            )
        except json.JSONDecodeError as exc:
            elapsed_ms = max(int((time.monotonic() - start) * 1000), 0)
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                f"Malformed JSON payload: {exc}",
                duration_ms=elapsed_ms,
            )
        except Exception as exc:
            elapsed_ms = max(int((time.monotonic() - start) * 1000), 0)
            return self._failed_result(
                FailureCategory.PROVIDER_UNAVAILABLE,
                f"Unexpected provider failure: {exc}",
                duration_ms=elapsed_ms,
            )

        elapsed_ms = max(int((time.monotonic() - start) * 1000), 0)
        usage = result.usage
        if usage is None:
            usage = self._build_usage(duration_ms=elapsed_ms, failure=result.failure)
        else:
            updates: Dict[str, Any] = {}
            if usage.duration_ms == 0:
                updates["duration_ms"] = elapsed_ms
            if result.failure is not None:
                updates["status"] = "failed"
                updates["failure_category"] = result.failure
            if updates:
                usage = usage.model_copy(update=updates)
        result.usage = usage
        return result

    def generate_structured(
        self, request: GenerationRequest, schema: Dict[str, Any]
    ) -> GenerationResult:
        effective_request = (
            request
            if request.response_schema is not None
            else request.model_copy(update={"response_schema": schema})
        )
        result = self.generate(effective_request)
        if result.failure is not None:
            return result

        from ..normalization import extract_task_metadata, normalize_provider_response

        content_type, target_lang, explanation_lang, cefr_level = extract_task_metadata(
            effective_request.task
        )
        normalized = normalize_provider_response(
            result.content,
            schema=schema,
            content_type=content_type,
            expected_target_language=target_lang,
            expected_explanation_language=explanation_lang,
            expected_cefr_level=cefr_level,
        )
        if not normalized.ok:
            failure = normalized.failure or FailureCategory.SCHEMA_VIOLATION
            usage = result.usage
            if usage is not None:
                usage = usage.model_copy(
                    update={"status": "failed", "failure_category": failure}
                )
            return GenerationResult(
                provider_id=result.provider_id,
                model_id=result.model_id,
                content=None,
                structured=False,
                raw=result.raw,
                usage=usage,
                failure=failure,
                error="; ".join(normalized.errors),
            )

        result.content = normalized.data
        result.structured = True
        return result

    def health_check(self) -> bool:
        if not self.is_configured:
            return False
        try:
            result = self.generate(
                GenerationRequest(
                    task=self._health_task(),
                    prompt="Respond with the single word 'ok'.",
                    max_tokens=8,
                )
            )
            return result.failure is None
        except Exception:
            return False

    def _health_task(self):
        from ..content_types import GenerationContext, GenerationTask, LanguageContext
        from ..content_types import ContentType, TaskType
        from engine.models.enums import ExplanationLanguage, Language

        return GenerationTask(
            idempotency_key="health-check",
            task_type=TaskType.GENERATE_CONTENT,
            context=GenerationContext(
                content_type=ContentType.VOCABULARY,
                language=LanguageContext(
                    target_language=Language.ENGLISH,
                    explanation_language=ExplanationLanguage.EN,
                ),
            ),
            schema_name="vocabulary",
        )

    def get_usage(self, result: GenerationResult) -> Optional[ProviderUsage]:
        return result.usage

    # Subclasses override these to expose a real capability record.
    @abstractmethod
    def capability(self, model_id: str) -> CapabilityRecord:
        ...


class OpenAICompatibleProvider(BaseHttpProvider):
    """Shared chat-completions adapter for OpenAI-compatible HTTP providers."""

    @property
    @abstractmethod
    def completions_url(self) -> str:
        """HTTPS endpoint URL for ``/chat/completions``."""

    def _build_request(
        self, request: GenerationRequest
    ) -> Tuple[str, Dict[str, str], Dict[str, Any]]:
        headers = {"Authorization": f"Bearer {self.api_key.strip()}"}
        prompt = request.prompt
        if request.response_schema is not None and "json" not in prompt.lower():
            prompt = prompt + "\n\nRespond with a valid JSON object matching the schema."
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": request.temperature,
        }
        if request.max_tokens:
            payload["max_tokens"] = request.max_tokens
        if request.response_schema is not None:
            payload["response_format"] = {"type": "json_object"}
        return self.completions_url, headers, payload

    def _parse_response(
        self, response: Dict[str, Any], request: GenerationRequest
    ) -> GenerationResult:
        if not isinstance(response, dict):
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                f"{self.provider_id} returned non-object response envelope",
            )

        usage_meta = response.get("usage")
        usage_dict = usage_meta if isinstance(usage_meta, dict) else {}
        request_id = response.get("id")
        usage = self._build_usage(
            prompt_tokens=int(usage_dict.get("prompt_tokens", 0) or 0),
            completion_tokens=int(usage_dict.get("completion_tokens", 0) or 0),
            request_id=request_id if isinstance(request_id, str) else None,
        )

        if "error" in response and response["error"]:
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                f"{self.provider_id} error payload: {response['error']}",
                usage=usage,
            )

        choices = response.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                f"{self.provider_id} response contained no valid choices",
                usage=usage,
            )

        message = choices[0].get("message")
        if not isinstance(message, dict):
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                f"{self.provider_id} response choice missing message object",
                usage=usage,
            )

        content = message.get("content")
        if isinstance(content, dict):
            if not content:
                return self._failed_result(
                    FailureCategory.INVALID_RESPONSE,
                    f"{self.provider_id} returned empty object content",
                    usage=usage,
                )
            return GenerationResult(
                provider_id=self.provider_id,
                model_id=self.model,
                content=content,
                structured=True,
                raw=json.dumps(content, ensure_ascii=False),
                usage=usage,
            )

        if not isinstance(content, str) or not content.strip():
            return self._failed_result(
                FailureCategory.INVALID_RESPONSE,
                f"{self.provider_id} returned empty message content",
                raw=content if isinstance(content, str) else None,
                usage=usage,
            )

        return GenerationResult(
            provider_id=self.provider_id,
            model_id=self.model,
            content=content,
            raw=content,
            usage=usage,
        )

    def capability(self, model_id: str) -> CapabilityRecord:
        from ..registry import get_capability

        return get_capability(self.provider_id, model_id)

"""
Lexilume — AI content & discovery contracts.

Phase 1 delivers interfaces and schemas only. Nothing here is wired to a
provider, scheduler, or database yet.
"""

from .content_types import (
    CEFR_LEVELS,
    ContentType,
    GenerationContext,
    GenerationTask,
    LanguageContext,
    TaskType,
)
from .discovery import (
    DiscoveryCategory,
    DiscoveryResource,
    DiscoverySourceAdapter,
)
from .discovery_manager import DiscoveryManager, DiscoveryResult, detect_language, enrich_resource
from .discovery_adapters import (
    FrequencyListAdapter,
    OpenLibraryDiscoveryAdapter,
    RssDiscoveryAdapter,
    TatoebaDiscoveryAdapter,
    WikidataDiscoveryAdapter,
    WikipediaDiscoveryAdapter,
    WiktionaryDiscoveryAdapter,
)
from .provider import (
    AIProvider,
    CapabilityRecord,
    FailureCategory,
    GenerationRequest,
    GenerationResult,
    ProviderConfig,
    ProviderRouter,
    ProviderUsage,
)
from .config import (
    DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET,
    DEFAULT_MAX_TOKENS_PER_REQUEST,
    DEFAULT_PROVIDER_DAILY_REQUEST_LIMIT,
    DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET,
    DEFAULT_PROVIDER_MODELS,
    PROVIDER_MODEL_ENV_VARS,
    ProviderModelConfig,
    ProviderQuotaConfig,
    resolve_provider_model,
)
from .usage_store import (
    InMemoryProviderUsageStore,
    ProviderUsageStore,
    ProviderUsageSummary,
    ReservationOutcome,
    SupabaseProviderUsageStore,
    UsageReservation,
    UsageStoreError,
)
from .registry import BUILTIN_CAPABILITIES, get_capability, resolve_configured_capability
from .router import (
    DefaultProviderRouter,
    build_default_provider_router,
    build_router_from_env,
)
from .normalization import (
    NormalizedResponse,
    extract_json_value,
    normalize_provider_response,
)
from .providers import GeminiProvider, GroqProvider, DeepSeekProvider
from .generation import ContentGenerationEngine, ContentDraft, GenerationOutcome
from .scheduling import (
    ContentSchedule,
    CoveragePlanner,
    GenerationJob,
    GenerationScheduler,
    InMemoryJobStore,
    JobStatus,
    JobStore,
    SchedulerRunReport,
    canonical_coverage_key,
)
from .supabase_store import (
    SupabaseJobStore,
    SupabasePersistenceError,
    SupabaseRestClient,
)
from .validation import (
    AIEvaluationOutcome,
    AIEvaluatorConfig,
    AIQualityEvaluator,
    ContentValidator,
    RouterBackedAIEvaluator,
    ValidationCheckResult,
    ValidationIssue,
    ValidationReport,
    ValidationSeverity,
)

__all__ = [
    "CEFR_LEVELS",
    "ContentType",
    "GenerationContext",
    "GenerationTask",
    "LanguageContext",
    "TaskType",
    "DiscoveryCategory",
    "DiscoveryResource",
    "DiscoverySourceAdapter",
    "DiscoveryManager",
    "DiscoveryResult",
    "detect_language",
    "enrich_resource",
    "FrequencyListAdapter",
    "OpenLibraryDiscoveryAdapter",
    "RssDiscoveryAdapter",
    "TatoebaDiscoveryAdapter",
    "WikidataDiscoveryAdapter",
    "WikipediaDiscoveryAdapter",
    "WiktionaryDiscoveryAdapter",
    "AIProvider",
    "CapabilityRecord",
    "FailureCategory",
    "GenerationRequest",
    "GenerationResult",
    "ProviderConfig",
    "ProviderRouter",
    "ProviderUsage",
    "DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET",
    "DEFAULT_MAX_TOKENS_PER_REQUEST",
    "DEFAULT_PROVIDER_DAILY_REQUEST_LIMIT",
    "DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET",
    "DEFAULT_PROVIDER_MODELS",
    "PROVIDER_MODEL_ENV_VARS",
    "ProviderModelConfig",
    "ProviderQuotaConfig",
    "resolve_provider_model",
    "InMemoryProviderUsageStore",
    "ProviderUsageStore",
    "ProviderUsageSummary",
    "ReservationOutcome",
    "SupabaseProviderUsageStore",
    "UsageReservation",
    "UsageStoreError",
    "BUILTIN_CAPABILITIES",
    "get_capability",
    "resolve_configured_capability",
    "DefaultProviderRouter",
    "build_default_provider_router",
    "build_router_from_env",
    "NormalizedResponse",
    "extract_json_value",
    "normalize_provider_response",
    "GeminiProvider",
    "GroqProvider",
    "DeepSeekProvider",
    "ContentGenerationEngine",
    "ContentDraft",
    "GenerationOutcome",
    "ContentSchedule",
    "CoveragePlanner",
    "GenerationJob",
    "GenerationScheduler",
    "InMemoryJobStore",
    "JobStatus",
    "JobStore",
    "SchedulerRunReport",
    "canonical_coverage_key",
    "SupabaseJobStore",
    "SupabasePersistenceError",
    "SupabaseRestClient",
    "AIEvaluationOutcome",
    "AIEvaluatorConfig",
    "AIQualityEvaluator",
    "ContentValidator",
    "RouterBackedAIEvaluator",
    "ValidationCheckResult",
    "ValidationIssue",
    "ValidationReport",
    "ValidationSeverity",
]

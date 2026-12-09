"""ModMind: zero-dependency governance, adapter, and model routing package.

The package target is Python 3.14 and the standard library only. It
consolidates the staged version 1 and version 2 adapter files and the
staged governance file into one importable layer.

Layers, from lowest to highest:

* :mod:`modmind.atomic` - atomic file writes.
* :mod:`modmind.loom` - deterministic fiber chain.
* :mod:`modmind.adapter` - SQLite event log and loom writer.
* :mod:`modmind.ledger` - atomic governance ledger.
* :mod:`modmind.governance` - propose, audit, and apply pipeline.
* :mod:`modmind.registry` - workflow and transformation index.
* :mod:`modmind.spine` - append-only events and token budgets.
* :mod:`modmind.catalog` - model and provider map.
* :mod:`modmind.keypool` - in-memory key rotation and rate limits.
* :mod:`modmind.revolver` - model selection, fan-out, and judge.
"""

from __future__ import annotations

from .adapter import DEFAULT_DB_PATH, ModMindAdapter, modmind
from .atomic import (
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    read_json,
)
from .belief import (
    BELIEF_SCHEMA_VERSION,
    BOTH,
    NO,
    OPPOSE,
    STANCES,
    SUPPORT,
    UNKNOWN,
    VERDICTS,
    YES,
    BeliefBook,
    BeliefError,
    Claim,
    Evidence,
)
from .catalog import (
    CATALOG_SCHEMA_VERSION,
    FREE,
    PAID,
    TIERS,
    CatalogError,
    DuplicateModelError,
    ModelSpec,
    ProviderCatalog,
)
from .gate import (
    DEFAULT_CRISIS_LOCK,
    CrisisLock,
    WriteGate,
    WriteGateError,
)
from .governance import (
    AuditResult,
    Decision,
    GovernanceError,
    ModMindGovernance,
    Proposal,
)
from .keypool import Key, KeyPool, KeyPoolError, NoKeyAvailable
from .leaderboard import (
    LEADERBOARD_SCHEMA_VERSION,
    Leaderboard,
    LeaderboardEntry,
    LeaderboardError,
)
from .headless import HeadlessError, HeadlessSession, embed
from .ledger import GovernanceLedger, LedgerError
from .loom import (
    DataFiber,
    DataLoom,
    Loom,
    LoomError,
    LoomIntegrityError,
)
from .policy import (
    AUDITOR,
    AUDITOR_ROLE,
    BUILDER,
    BUILDER_ROLE,
    CRO,
    CRO_ROLE,
    DEFAULT_ROLES,
    DEVILS_ADVOCATE,
    DEVILS_ADVOCATE_ROLE,
    ModelPolicy,
    NoModelSelected,
    PolicyError,
    RankedModel,
    RoleProfile,
    Selection,
)
from .registry import (
    DEFAULT_REGISTRY_PATH,
    KATA,
    KINDS,
    PIPELINE,
    PROMPT,
    TRANSFORMATION,
    WORKFLOW,
    DuplicateEntryError,
    ModMindRegistry,
    RegistryEntry,
    RegistryError,
)
from .revolver import (
    AllAttemptsFailed,
    Answer,
    NoCandidateError,
    RateLimitError,
    Revolver,
    RevolverError,
    combine,
    majority_vote,
)
from .spine import (
    DEFAULT_SPINE_PATH,
    SPINE_SCHEMA_VERSION,
    Spine,
    SpineError,
    SpineEvent,
    TokenBudget,
    TokenBudgetExceeded,
    TokenUsage,
    estimate_tokens,
)
from .telemetry import (
    OUTCOMES,
    TELEMETRY_SCHEMA_VERSION,
    Attempt,
    ModelSummary,
    Telemetry,
    TelemetryError,
)

__version__ = "2.7.0"

default_adapter = modmind

__all__ = [
    "AllAttemptsFailed",
    "Answer",
    "Attempt",
    "AuditResult",
    "AUDITOR",
    "AUDITOR_ROLE",
    "BELIEF_SCHEMA_VERSION",
    "BOTH",
    "BeliefBook",
    "BeliefError",
    "CATALOG_SCHEMA_VERSION",
    "BUILDER",
    "BUILDER_ROLE",
    "CatalogError",
    "DEFAULT_CRISIS_LOCK",
    "DEFAULT_DB_PATH",
    "DEFAULT_REGISTRY_PATH",
    "DEFAULT_SPINE_PATH",
    "DataFiber",
    "DataLoom",
    "Claim",
    "CRO",
    "CRO_ROLE",
    "DEFAULT_ROLES",
    "DEVILS_ADVOCATE",
    "DEVILS_ADVOCATE_ROLE",
    "Decision",
    "DuplicateEntryError",
    "DuplicateModelError",
    "Evidence",
    "FREE",
    "CrisisLock",
    "GovernanceError",
    "GovernanceLedger",
    "KATA",
    "KINDS",
    "Key",
    "KeyPool",
    "HeadlessError",
    "HeadlessSession",
    "KeyPoolError",
    "LEADERBOARD_SCHEMA_VERSION",
    "Leaderboard",
    "LeaderboardEntry",
    "LeaderboardError",
    "LedgerError",
    "Loom",
    "LoomError",
    "LoomIntegrityError",
    "ModelSpec",
    "ModelSummary",
    "ModMindAdapter",
    "ModMindGovernance",
    "ModelPolicy",
    "ModMindRegistry",
    "NO",
    "NoCandidateError",
    "NoKeyAvailable",
    "NoModelSelected",
    "OPPOSE",
    "OUTCOMES",
    "PAID",
    "PIPELINE",
    "PROMPT",
    "PolicyError",
    "Proposal",
    "ProviderCatalog",
    "RateLimitError",
    "RegistryEntry",
    "RankedModel",
    "RegistryError",
    "RoleProfile",
    "STANCES",
    "SUPPORT",
    "SPINE_SCHEMA_VERSION",
    "Spine",
    "SpineError",
    "SpineEvent",
    "Revolver",
    "RevolverError",
    "Selection",
    "TELEMETRY_SCHEMA_VERSION",
    "TIERS",
    "Telemetry",
    "TelemetryError",
    "TRANSFORMATION",
    "TokenBudget",
    "TokenBudgetExceeded",
    "TokenUsage",
    "UNKNOWN",
    "VERDICTS",
    "WORKFLOW",
    "WriteGate",
    "WriteGateError",
    "YES",
    "atomic_write_bytes",
    "atomic_write_json",
    "atomic_write_text",
    "combine",
    "default_adapter",
    "embed",
    "estimate_tokens",
    "majority_vote",
    "modmind",
    "read_json",
]

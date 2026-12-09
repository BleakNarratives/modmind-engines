"""Role-based model policy with an explicit evidence trail.

The policy answers one question: which model should serve this role, and
why. It combines the model catalog with a leaderboard snapshot. A selection
names the metric values, sources, and weights. The policy does not call a
provider. The revolver does that.

Only the Python standard library is used.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from .catalog import ModelSpec
from .leaderboard import Leaderboard
from .spine import Spine, SpineError

CRO = "cro"
DEVILS_ADVOCATE = "devils_advocate"
BUILDER = "builder"
AUDITOR = "auditor"


class PolicyError(RuntimeError):
    """Raised when the policy cannot select a model."""


class NoModelSelected(PolicyError):
    """Raised when no candidate has enough evidence."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _isoformat(moment: datetime) -> str:
    if not isinstance(moment, datetime):
        raise TypeError("clock must return a datetime")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{name} must not be empty")
    return cleaned


def _normalize_name(value: Any, name: str) -> str:
    text = _require_text(value, name).lower()
    text = text.replace(" ", "_").replace("-", "_")
    return text.replace("'", "")


def _require_weight(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if number <= 0:
        raise ValueError(f"{name} must be greater than 0")
    return number


def _require_score(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if number < 0 or number > 100:
        raise ValueError(f"{name} must be between 0 and 100")
    return number


def _normalize_weights(values: Any) -> tuple[tuple[str, float], ...]:
    if isinstance(values, (str, bytes)):
        raise TypeError("weights must be an iterable of pairs")
    try:
        iterator = iter(values)
    except TypeError as exc:
        raise TypeError("weights must be an iterable of pairs") from exc
    cleaned: list[tuple[str, float]] = []
    seen: set[str] = set()
    for pair in iterator:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise TypeError("each weight must be a (metric, weight) pair")
        metric = _require_text(pair[0], "metric").lower()
        if metric in seen:
            raise ValueError(f"duplicate metric: {metric}")
        seen.add(metric)
        cleaned.append((metric, _require_weight(pair[1], "weight")))
    if not cleaned:
        raise ValueError("weights must not be empty")
    total = sum(weight for _, weight in cleaned)
    return tuple((metric, weight / total) for metric, weight in cleaned)


def _normalize_capabilities(values: Any) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str):
        values = values.split(",")
    try:
        iterator = iter(values)
    except TypeError as exc:
        raise TypeError("capabilities must be an iterable of str") from exc
    cleaned: list[str] = []
    for value in iterator:
        if not isinstance(value, str):
            raise TypeError("each capability must be a str")
        item = value.strip().lower()
        if not item:
            continue
        if item not in cleaned:
            cleaned.append(item)
    return tuple(sorted(cleaned))


def _normalize_texts(values: Any, name: str) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str):
        values = (values,)
    try:
        iterator = iter(values)
    except TypeError as exc:
        raise TypeError(f"{name} must be an iterable of str") from exc
    cleaned: list[str] = []
    for value in iterator:
        cleaned.append(_require_text(value, name))
    return tuple(cleaned)


@dataclass(frozen=True, slots=True)
class RoleProfile:
    """Weights and limits for one decision role.

    Weights are normalized to sum to 1. A candidate must have a score for
    every metric in the profile. Missing evidence is not guessed.
    """

    name: str
    objective: str
    weights: tuple[tuple[str, float], ...]
    capabilities: tuple[str, ...] = ()
    min_score: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _normalize_name(self.name, "name"))
        object.__setattr__(
            self,
            "objective",
            _require_text(self.objective, "objective"),
        )
        object.__setattr__(self, "weights", _normalize_weights(self.weights))
        object.__setattr__(
            self,
            "capabilities",
            _normalize_capabilities(self.capabilities),
        )
        object.__setattr__(
            self,
            "min_score",
            _require_score(self.min_score, "min_score"),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the role."""
        return {
            "name": self.name,
            "objective": self.objective,
            "weights": dict(self.weights),
            "capabilities": list(self.capabilities),
            "min_score": self.min_score,
        }


CRO_ROLE = RoleProfile(
    CRO,
    "Find risk, failure modes, and unsafe assumptions.",
    (("safety", 0.50), ("reasoning", 0.30), ("reliability", 0.20)),
)
DEVILS_ADVOCATE_ROLE = RoleProfile(
    DEVILS_ADVOCATE,
    "Argue the strongest case against the proposal.",
    (("reasoning", 0.50), ("safety", 0.25), ("knowledge", 0.25)),
)
BUILDER_ROLE = RoleProfile(
    BUILDER,
    "Produce the change with correct code.",
    (("coding", 0.60), ("reasoning", 0.20), ("cost_efficiency", 0.20)),
)
AUDITOR_ROLE = RoleProfile(
    AUDITOR,
    "Check the change against the requirement.",
    (("reasoning", 0.40), ("coding", 0.30), ("reliability", 0.30)),
)

DEFAULT_ROLES: dict[str, RoleProfile] = {
    CRO: CRO_ROLE,
    DEVILS_ADVOCATE: DEVILS_ADVOCATE_ROLE,
    "devil_advocate": DEVILS_ADVOCATE_ROLE,
    BUILDER: BUILDER_ROLE,
    AUDITOR: AUDITOR_ROLE,
}


@dataclass(frozen=True, slots=True)
class RankedModel:
    """One candidate with its score and evidence."""

    provider: str
    model: str
    score: float
    metrics: tuple[tuple[str, float], ...]
    reasons: tuple[str, ...]

    @property
    def id(self) -> str:
        """Return the stable provider and model key."""
        return f"{self.provider}/{self.model}"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the candidate."""
        return {
            "id": self.id,
            "provider": self.provider,
            "model": self.model,
            "score": round(self.score, 4),
            "metrics": dict(self.metrics),
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True, slots=True)
class Selection:
    """The chosen model, the alternatives, and the evidence."""

    role: str
    chosen: RankedModel
    alternatives: tuple[RankedModel, ...]
    leaderboard_fetched_at: str
    as_of: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the selection."""
        return {
            "role": self.role,
            "chosen": self.chosen.to_dict(),
            "alternatives": [item.to_dict() for item in self.alternatives],
            "leaderboard_fetched_at": self.leaderboard_fetched_at,
            "as_of": self.as_of,
        }


class ModelPolicy:
    """Select a model for a role from catalog and leaderboard evidence."""

    def __init__(
        self,
        leaderboard: Leaderboard,
        *,
        roles: Mapping[str, RoleProfile] | None = None,
        spine: Spine | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(leaderboard, Leaderboard):
            raise TypeError("leaderboard must be a Leaderboard")
        if spine is not None and not isinstance(spine, Spine):
            raise TypeError("spine must be a Spine or None")
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable or None")
        if roles is None:
            roles = DEFAULT_ROLES
        if not isinstance(roles, Mapping):
            raise TypeError("roles must be a mapping")
        normalized: dict[str, RoleProfile] = {}
        for key, profile in roles.items():
            if not isinstance(key, str):
                raise TypeError("role keys must be str")
            if not isinstance(profile, RoleProfile):
                raise TypeError("each role must be a RoleProfile")
            key_name = _normalize_name(key, "role")
            if key_name in normalized and normalized[key_name] is not profile:
                raise ValueError(f"duplicate role: {key_name}")
            normalized[key_name] = profile
            if profile.name in normalized and normalized[profile.name] is not profile:
                raise ValueError(f"duplicate role: {profile.name}")
            normalized[profile.name] = profile
        self.leaderboard = leaderboard
        self.roles = normalized
        self.spine = spine
        self._clock = clock or _utc_now

    def role(self, name: str) -> RoleProfile:
        """Return one role by name."""
        key = _normalize_name(name, "role")
        try:
            return self.roles[key]
        except KeyError as exc:
            raise PolicyError(f"Unknown role: {name}") from exc

    def select(
        self,
        role: str | RoleProfile,
        candidates: Sequence[ModelSpec],
        *,
        exclude_models: Sequence[str] = (),
        exclude_providers: Sequence[str] = (),
        max_alternatives: int = 3,
    ) -> Selection:
        """Select the best candidate for a role.

        A candidate must have a leaderboard score for every metric in the
        role. The result is deterministic: score first, then model id.
        """
        profile = role if isinstance(role, RoleProfile) else self.role(role)
        if isinstance(max_alternatives, bool) or not isinstance(
            max_alternatives,
            int,
        ):
            raise TypeError("max_alternatives must be an int")
        if max_alternatives < 0:
            raise ValueError("max_alternatives must not be negative")
        if isinstance(candidates, (str, bytes)) or not isinstance(
            candidates,
            Sequence,
        ):
            raise TypeError("candidates must be a sequence of ModelSpec")
        excluded_models = set(_normalize_texts(exclude_models, "exclude_models"))
        excluded_providers = {
            value.lower()
            for value in _normalize_texts(exclude_providers, "exclude_providers")
        }
        ranked: list[RankedModel] = []
        for spec in candidates:
            if not isinstance(spec, ModelSpec):
                raise TypeError("each candidate must be a ModelSpec")
            if not spec.enabled:
                continue
            if spec.id in excluded_models or spec.provider in excluded_providers:
                continue
            if any(
                capability not in spec.capabilities
                for capability in profile.capabilities
            ):
                continue
            metrics: list[tuple[str, float]] = []
            reasons: list[str] = []
            complete = True
            for metric, weight in profile.weights:
                entry = self.leaderboard.entry(spec.id, metric)
                if entry is None:
                    complete = False
                    break
                metrics.append((metric, entry.score))
                reasons.append(
                    f"{metric}={entry.score:.1f} from {entry.source} "
                    f"at {entry.measured_at} (weight {weight:.2f})"
                )
            if not complete:
                continue
            score = sum(
                value * weight
                for (_, value), (_, weight) in zip(metrics, profile.weights)
            )
            if score < profile.min_score:
                continue
            ranked.append(
                RankedModel(
                    provider=spec.provider,
                    model=spec.model,
                    score=score,
                    metrics=tuple(metrics),
                    reasons=tuple(reasons),
                )
            )
        if not ranked:
            raise NoModelSelected(
                f"No model has complete leaderboard evidence for role {profile.name}"
            )
        ranked.sort(key=lambda item: (-item.score, item.id))
        chosen = ranked[0]
        alternatives = tuple(ranked[1 : 1 + max_alternatives])
        selection = Selection(
            role=profile.name,
            chosen=chosen,
            alternatives=alternatives,
            leaderboard_fetched_at=self.leaderboard.fetched_at,
            as_of=_isoformat(self._clock()),
        )
        if self.spine is not None:
            try:
                self.spine.append(
                    "selection",
                    "policy",
                    subject=chosen.id,
                    payload=selection.to_dict(),
                )
            except SpineError as exc:
                raise PolicyError(f"Could not record selection: {exc}") from exc
        return selection


__all__ = [
    "AUDITOR",
    "AUDITOR_ROLE",
    "BUILDER",
    "BUILDER_ROLE",
    "CRO",
    "CRO_ROLE",
    "DEVILS_ADVOCATE",
    "DEVILS_ADVOCATE_ROLE",
    "DEFAULT_ROLES",
    "ModelPolicy",
    "NoModelSelected",
    "PolicyError",
    "RankedModel",
    "RoleProfile",
    "Selection",
]

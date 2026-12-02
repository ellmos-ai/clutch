"""Domain-specific model/agent capability profiles for Clutch (Pillar 1 of 3-pillar admission).

Provides structured ``DomainCapabilityProfile`` records (strengths, weaknesses,
dependencies, recommended authority tier, quality score) and the deterministic
``check_capability_fit`` matcher consumed by higher-level admission evaluators
without duplicating trust scoring logic.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

CAPABILITY_PROFILE_SCHEMA = "ellmos.clutch.domain-capability-profile.v1"
AUTHORITY_TIERS = ("worker", "reviewer", "boss", "operator", "user_gate")


def _norm_tuple(values: Sequence[str] | None) -> tuple[str, ...]:
    if not values:
        return ()
    seen: list[str] = []
    for item in values:
        cleaned = str(item).strip()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


@dataclass(frozen=True)
class DomainCapabilityProfile:
    """Domain-specific strengths, weaknesses, and dependencies for a model or agent."""

    domain: str
    model: str
    strengths: tuple[str, ...] = ()
    weaknesses: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    min_recommended_tier: str = "worker"
    quality_score: float = 0.8
    notes: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.domain, str) or not self.domain.strip():
            raise ValueError("domain must be a non-empty string")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("model must be a non-empty string")
        if self.min_recommended_tier not in AUTHORITY_TIERS:
            raise ValueError(
                f"Ungültiger min_recommended_tier {self.min_recommended_tier!r}. "
                f"Erlaubt: {AUTHORITY_TIERS}"
            )
        if not (0.0 <= float(self.quality_score) <= 1.0):
            raise ValueError(
                f"quality_score muss zwischen 0.0 und 1.0 liegen (erhalten: {self.quality_score!r})"
            )
        object.__setattr__(self, "domain", self.domain.strip())
        object.__setattr__(self, "model", self.model.strip())
        object.__setattr__(self, "strengths", _norm_tuple(self.strengths))
        object.__setattr__(self, "weaknesses", _norm_tuple(self.weaknesses))
        object.__setattr__(self, "dependencies", _norm_tuple(self.dependencies))
        object.__setattr__(self, "quality_score", float(self.quality_score))
        object.__setattr__(self, "notes", str(self.notes or ""))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": CAPABILITY_PROFILE_SCHEMA,
            "domain": self.domain,
            "model": self.model,
            "strengths": list(self.strengths),
            "weaknesses": list(self.weaknesses),
            "dependencies": list(self.dependencies),
            "min_recommended_tier": self.min_recommended_tier,
            "quality_score": self.quality_score,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DomainCapabilityProfile:
        return cls(
            domain=str(data["domain"]),
            model=str(data["model"]),
            strengths=tuple(data.get("strengths") or ()),
            weaknesses=tuple(data.get("weaknesses") or ()),
            dependencies=tuple(data.get("dependencies") or ()),
            min_recommended_tier=str(data.get("min_recommended_tier") or "worker"),
            quality_score=float(data.get("quality_score", 0.8)),
            notes=str(data.get("notes") or ""),
        )


def check_capability_fit(
    profile: DomainCapabilityProfile,
    *,
    task_class: str | None = None,
    required_strengths: Sequence[str] = (),
    forbidden_weaknesses: Sequence[str] = (),
    required_dependencies: Sequence[str] = (),
    min_quality: float = 0.0,
    target_tier: str | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate whether ``profile`` satisfies domain task requirements."""
    norm_strengths = {s.casefold() for s in profile.strengths}
    norm_weaknesses = {w.casefold() for w in profile.weaknesses}
    norm_deps = {d.casefold() for d in profile.dependencies}

    missing_dependencies = [
        dep for dep in required_dependencies if str(dep).strip() and str(dep).strip().casefold() not in norm_deps
    ]
    missing_strengths = [
        s for s in required_strengths if str(s).strip() and str(s).strip().casefold() not in norm_strengths
    ]

    weakness_targets = list(forbidden_weaknesses)
    if task_class and str(task_class).strip():
        weakness_targets.append(str(task_class).strip())
    matched_weaknesses: list[str] = []
    for target in weakness_targets:
        t = str(target).strip()
        if t and t.casefold() in norm_weaknesses and t not in matched_weaknesses:
            matched_weaknesses.append(t)

    recommended_tier_met = True
    if target_tier is not None:
        if target_tier not in AUTHORITY_TIERS:
            recommended_tier_met = False
        else:
            recommended_tier_met = AUTHORITY_TIERS.index(target_tier) >= AUTHORITY_TIERS.index(
                profile.min_recommended_tier
            )

    reasons: list[str] = []
    if missing_dependencies:
        reasons.append("missing_dependencies")
    if matched_weaknesses:
        reasons.append("weakness_conflict")
    if missing_strengths:
        reasons.append("missing_strengths")
    if profile.quality_score < float(min_quality):
        reasons.append("insufficient_quality")
    if not recommended_tier_met:
        reasons.append("below_min_recommended_tier")

    fits = len(reasons) == 0
    return {
        "schema": CAPABILITY_PROFILE_SCHEMA,
        "fits": fits,
        "domain": profile.domain,
        "model": profile.model,
        "score": profile.quality_score,
        "min_quality": float(min_quality),
        "min_recommended_tier": profile.min_recommended_tier,
        "recommended_tier_met": recommended_tier_met,
        "missing_dependencies": missing_dependencies,
        "missing_strengths": missing_strengths,
        "matched_weaknesses": matched_weaknesses,
        "reasons": reasons,
    }

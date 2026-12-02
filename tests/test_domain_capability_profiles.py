"""TDD tests for B3.2 (T-20261122-370920224): DomainCapabilityProfile and check_capability_fit in clutch."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest


def test_domain_capability_profile_roundtrip_and_check_fit(tmp_path: Path) -> None:
    from clutch.capability_profiles import (
        CAPABILITY_PROFILE_SCHEMA,
        DomainCapabilityProfile,
        check_capability_fit,
    )
    from clutch.profile_manager import ProfileManager

    assert CAPABILITY_PROFILE_SCHEMA == "ellmos.clutch.domain-capability-profile.v1"

    profile = DomainCapabilityProfile(
        domain="public-git-ops",
        model="gemini-4-neon-high",
        strengths=("python", "security-audit", "git_release"),
        weaknesses=("ui-layout-vision",),
        dependencies=("git", "gh", "pre_push_data_gate"),
        min_recommended_tier="operator",
        quality_score=0.94,
    )
    assert DomainCapabilityProfile.from_dict(profile.to_dict()) == profile

    mgr = ProfileManager(db_path=tmp_path / "clutch.db")
    mgr.speichere_faehigkeitsprofil(profile)
    loaded = mgr.lade_faehigkeitsprofil("public-git-ops", "gemini-4-neon-high")
    assert loaded == profile
    assert len(mgr.liste_faehigkeitsprofile(domain="public-git-ops")) == 1
    assert len(mgr.liste_faehigkeitsprofile(model="gemini-4-neon-high")) == 1

    # Good fit
    fit_ok = check_capability_fit(
        loaded,
        task_class="git_release",
        required_strengths=("python",),
        required_dependencies=("git", "gh"),
        min_quality=0.9,
        target_tier="operator",
    )
    assert fit_ok["fits"] is True
    assert fit_ok["missing_dependencies"] == []
    assert fit_ok["matched_weaknesses"] == []
    assert fit_ok["recommended_tier_met"] is True

    # Missing dependency + weakness hit -> fails closed
    fit_bad = check_capability_fit(
        loaded,
        task_class="ui-layout-vision",
        required_dependencies=("git", "playwright"),
        min_quality=0.95,
        target_tier="worker",
    )
    assert fit_bad["fits"] is False
    assert fit_bad["missing_dependencies"] == ["playwright"]
    assert fit_bad["matched_weaknesses"] == ["ui-layout-vision"]
    assert fit_bad["recommended_tier_met"] is False
    assert len(fit_bad["reasons"]) >= 3

    # Missing profile in manager -> fails closed
    missing_res = mgr.pruefe_faehigkeit("unknown-domain", "unknown-model", required_dependencies=("git",))
    assert missing_res["fits"] is False
    assert "profile_not_found" in missing_res["reasons"]

    assert mgr.loesche_faehigkeitsprofil("public-git-ops", "gemini-4-neon-high") is True
    assert mgr.lade_faehigkeitsprofil("public-git-ops", "gemini-4-neon-high") is None


def test_domain_capability_profile_rejects_invalid_tier_or_quality() -> None:
    from clutch.capability_profiles import DomainCapabilityProfile

    with pytest.raises(ValueError, match="min_recommended_tier"):
        DomainCapabilityProfile(domain="dev", model="m1", min_recommended_tier="god_mode")

    with pytest.raises(ValueError, match="quality_score"):
        DomainCapabilityProfile(domain="dev", model="m1", quality_score=1.5)

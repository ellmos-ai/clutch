"""Tests for the OCEAN model-tuning-catalog.v1 -> Clutch local gear bridge."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


from clutch.getriebe import Gang, Getriebe
from clutch.local_catalog_bridge import (
    OCEAN_TUNING_SCHEMA,
    build_local_gears_from_catalog,
)


def _sample_catalog() -> dict:
    return {
        "schema": OCEAN_TUNING_SCHEMA,
        "schema_version": 1,
        "updated_at": "2026-11-27",
        "models": [
            {
                "model_id": "inkling-2-mini:latest",
                "quantization": "nvfp4",
                "backends": ["mlx", "ollama"],
                "tool_calling_verified": True,
                "confidence_tier": "measured_live",
                "clutch_gang": 3,
                "clutch_leistung": "hoch",
                "ram_tiers": [
                    {
                        "min_ram_gib": 0,
                        "supported": False,
                        "num_ctx_safe": 4096,
                        "recommended_max_tool_rounds": 15,
                    },
                    {
                        "min_ram_gib": 32,
                        "supported": True,
                        "num_ctx_safe": 16384,
                        "recommended_max_tool_rounds": 40,
                    },
                    {
                        "min_ram_gib": 64,
                        "supported": True,
                        "num_ctx_safe": 32768,
                        "recommended_max_tool_rounds": 50,
                    },
                ],
            },
            {
                "model_id": "gemma4:12b",
                "quantization": "q4_k_m",
                "backends": ["mlx", "gguf", "ollama"],
                "tool_calling_verified": True,
                "confidence_tier": "curated",
                "clutch_gang": 2,
                "clutch_leistung": "mittel",
                "ram_tiers": [
                    {
                        "min_ram_gib": 16,
                        "supported": True,
                        "num_ctx_safe": 16384,
                        "recommended_max_tool_rounds": 30,
                    }
                ],
            },
        ],
    }


def test_build_local_gears_filters_by_host_ram_tier(tmp_path: Path) -> None:
    cat_file = tmp_path / "model-tuning-catalog.v1.json"
    cat_file.write_text(json.dumps(_sample_catalog()), encoding="utf-8")

    gears_16 = build_local_gears_from_catalog(host_ram_gib=16.0, catalog_path=cat_file)
    assert "ollama-gemma4-12b" in gears_16
    assert "ollama-inkling-2-mini" not in gears_16

    gears_32 = build_local_gears_from_catalog(host_ram_gib=32.0, catalog_path=cat_file)
    assert "ollama-inkling-2-mini" in gears_32
    ink = gears_32["ollama-inkling-2-mini"]
    assert ink["num_ctx_safe"] == 16384
    assert ink["max_context"] == 16384
    assert ink["recommended_max_tool_rounds"] == 40
    assert ink["confidence_tier"] == "measured_live"
    assert ink["catalog_source"] == OCEAN_TUNING_SCHEMA


def test_getriebe_apply_local_tuning_catalog_preserves_cloud_gears() -> None:
    getriebe = Getriebe()
    before_count = len(getriebe.filter())
    added = getriebe.apply_local_tuning_catalog(
        host_ram_gib=32.0,
        catalog_data=_sample_catalog(),
    )
    assert "ollama-inkling-2-mini" in added
    assert "ollama-gemma4-12b" in added
    assert len(getriebe.filter()) >= before_count

    ink = getriebe.gang("ollama-inkling-2-mini")
    assert ink is not None
    assert ink.ist_lokal is True
    assert ink.ist_kostenlos is True
    assert ink.max_context == 16384
    assert ink.num_ctx_safe == 16384
    assert ink.recommended_max_tool_rounds == 40
    assert ink.confidence_tier == "measured_live"


def test_host_below_smallest_tier_yields_no_gear() -> None:
    """Review blocker PR #25: a model larger than the host must not appear as a supported gear."""
    cat = {
        "schema": OCEAN_TUNING_SCHEMA,
        "models": [
            {
                "model_id": "big:70b",
                "ram_tiers": [{"min_ram_gib": 48, "num_ctx_safe": 32768, "supported": True}],
            }
        ],
    }
    assert build_local_gears_from_catalog(host_ram_gib=4, catalog_data=cat) == {}
    shown = build_local_gears_from_catalog(host_ram_gib=4, catalog_data=cat, include_unsupported=True)
    assert shown["ollama-big-70b"]["schwaechen"] == ["ram_zu_knapp"]
    # the 0.5 GiB tolerance still applies at the boundary
    assert "ollama-big-70b" in build_local_gears_from_catalog(host_ram_gib=47.5, catalog_data=cat)
    assert build_local_gears_from_catalog(host_ram_gib=47.4, catalog_data=cat) == {}


def test_existing_curated_gear_is_enriched_not_replaced() -> None:
    getriebe = Getriebe()
    curated = Gang(
        name="ollama-gemma4-12b",
        provider="ollama",
        model_id="gemma4:12b",
        gang=1,
        leistung="basis",
        kosten_input_1k=0.0,
        kosten_output_1k=0.0,
        staerken=["curated_strength"],
        max_context=8192,
    )
    getriebe.registriere_gang(curated)
    result = getriebe.apply_local_tuning_catalog(host_ram_gib=32.0, catalog_data=_sample_catalog())
    assert "ollama-gemma4-12b" in result.merged and "ollama-inkling-2-mini" in result.created
    gear = getriebe.gang("ollama-gemma4-12b")
    assert gear is curated
    assert gear.staerken == ["curated_strength"] and gear.gang == 1 and gear.max_context == 8192
    assert (gear.num_ctx_safe, gear.min_ram_gib, gear.confidence_tier) == (16384, 16, "curated")


def test_curated_gear_with_other_name_but_same_model_is_enriched_not_duplicated() -> None:
    getriebe = Getriebe()
    curated = Gang(name="ollama-gemma4", provider="ollama", model_id="gemma4:12b", gang=1,
                   leistung="basis", kosten_input_1k=0.0, kosten_output_1k=0.0, max_context=8192)
    getriebe.registriere_gang(curated)
    result = getriebe.apply_local_tuning_catalog(host_ram_gib=32.0, catalog_data=_sample_catalog())
    assert "ollama-gemma4" in result.merged and result["ollama-gemma4"] is curated
    assert "ollama-gemma4-12b" not in result and getriebe.gang("ollama-gemma4-12b") is None
    assert (curated.num_ctx_safe, curated.min_ram_gib, curated.max_context) == (16384, 16, 8192)
    same_model = [g.name for g in getriebe.alle_gaenge(True) if g.model_id == "gemma4:12b"]
    assert same_model == ["ollama-gemma4"]


def test_disabled_curated_model_is_not_reintroduced_under_catalog_name(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "clutch-home"
    home.mkdir()
    (home / "user_overrides.json").write_text(
        json.dumps({"disabled_models": ["ollama-qwen3"]}), encoding="utf-8"
    )
    monkeypatch.setenv("CLUTCH_HOME", str(home))
    getriebe = Getriebe()
    model_id = getriebe.gang("ollama-qwen3", einschliesslich_deaktiviert=True).model_id
    catalog = {
        "schema": "ocean.model-tuning-catalog.v1",
        "models": [{"model_id": model_id, "ram_tiers": [{"min_ram_gib": 8, "num_ctx_safe": 4096}]}],
    }
    result = getriebe.apply_local_tuning_catalog(host_ram_gib=16.0, catalog_data=catalog)
    assert result.created == [] and result.merged == ["ollama-qwen3"]
    assert [g.name for g in getriebe.alle_gaenge() if g.model_id == model_id] == []


def test_same_model_on_another_endpoint_is_not_treated_as_twin() -> None:
    getriebe = Getriebe()
    remote = Gang(name="remote-gemma4", provider="ollama", model_id="gemma4:12b", gang=1,
                  leistung="basis", kosten_input_1k=0.0, kosten_output_1k=0.0, max_context=8192,
                  endpoint="http://bighost:11434")
    getriebe.registriere_gang(remote)
    result = getriebe.apply_local_tuning_catalog(host_ram_gib=32.0, catalog_data=_sample_catalog())
    assert "remote-gemma4" not in result.merged and "ollama-gemma4-12b" in result.created
    assert (remote.num_ctx_safe, remote.min_ram_gib) == (None, None)


def _gemma_gear(name: str, endpoint: str | None = None) -> Gang:
    return Gang(name=name, provider="ollama", model_id="gemma4:12b", gang=1, leistung="basis",
                kosten_input_1k=0.0, kosten_output_1k=0.0, max_context=8192, endpoint=endpoint)


@pytest.mark.parametrize("endpoint", [
    "http://127.0.0.1:11434", "HTTP://LocalHost:11434/", "http://[::1]:11434", None,
])
def test_loopback_spellings_of_the_local_endpoint_are_the_same_twin(endpoint) -> None:
    getriebe = Getriebe()
    curated = _gemma_gear("ollama-gemma4", endpoint)
    getriebe.registriere_gang(curated)
    result = getriebe.apply_local_tuning_catalog(host_ram_gib=32.0, catalog_data=_sample_catalog())
    assert "ollama-gemma4" in result.merged and "ollama-gemma4-12b" not in result.created
    assert curated.num_ctx_safe == 16384


def test_every_local_gear_of_the_same_model_gets_the_ram_tier() -> None:
    getriebe = Getriebe()
    first, second = _gemma_gear("gemma-a"), _gemma_gear("gemma-b")
    getriebe.registriere_gang(first)
    getriebe.registriere_gang(second)
    result = getriebe.apply_local_tuning_catalog(host_ram_gib=32.0, catalog_data=_sample_catalog())
    assert {"gemma-a", "gemma-b"} <= set(result.merged)
    assert (first.min_ram_gib, second.min_ram_gib) == (16, 16)


def test_gear_named_like_the_catalog_slug_on_another_endpoint_keeps_its_values() -> None:
    getriebe = Getriebe()
    remote = _gemma_gear("ollama-gemma4-12b", "http://bighost:11434")
    getriebe.registriere_gang(remote)
    result = getriebe.apply_local_tuning_catalog(host_ram_gib=32.0, catalog_data=_sample_catalog())
    assert "ollama-gemma4-12b" not in result.merged and "ollama-gemma4-12b" not in result.created
    assert (remote.num_ctx_safe, remote.min_ram_gib) == (None, None)
    assert any("another endpoint" in warning for warning in result.warnings)


def test_existing_gear_with_other_model_id_is_left_alone_with_warning() -> None:
    getriebe = Getriebe()
    getriebe.registriere_gang(
        Gang(name="ollama-gemma4-12b", provider="ollama", model_id="other:1b", gang=1,
             leistung="basis", kosten_input_1k=0.0, kosten_output_1k=0.0)
    )
    result = getriebe.apply_local_tuning_catalog(host_ram_gib=32.0, catalog_data=_sample_catalog())
    assert "ollama-gemma4-12b" not in result
    assert getriebe.gang("ollama-gemma4-12b").num_ctx_safe is None
    assert any("ollama-gemma4-12b" in warning for warning in result.warnings)


def test_slug_collision_keeps_first_and_warns() -> None:
    def model(mid: str) -> dict:
        return {"model_id": mid, "ram_tiers": [{"min_ram_gib": 0, "num_ctx_safe": 4096}]}

    cat = {"schema": OCEAN_TUNING_SCHEMA, "models": [model("qwen3.5:9b"), model("qwen3-5:9b")]}
    gears = build_local_gears_from_catalog(host_ram_gib=16, catalog_data=cat)
    assert list(gears) == ["ollama-qwen3-5-9b"] and gears["ollama-qwen3-5-9b"]["model_id"] == "qwen3.5:9b"
    assert len(gears.warnings) == 1 and "qwen3-5:9b" in gears.warnings[0]


def test_malformed_entry_raises_value_error() -> None:
    for bad in ({"model_id": "x:1b"}, {"model_id": "x:1b", "ram_tiers": [{"min_ram_gib": 0}]}):
        cat = {"schema": OCEAN_TUNING_SCHEMA, "models": [bad]}
        try:
            build_local_gears_from_catalog(host_ram_gib=16, catalog_data=cat)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {bad}")

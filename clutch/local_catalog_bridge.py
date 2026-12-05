"""Bridge between OCEAN's hardware-/RAM-coupled model tuning catalog and Clutch gears.

Allows Clutch to ingest curated and live-measured local Ollama model defaults
from ``ocean.model-tuning-catalog.v1`` (e.g. ``ocean-resources``) filtered to
the host's physical RAM tier, without coupling Clutch to a hard runtime
dependency on ``ocean-resources``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from clutch.getriebe import Gang, Getriebe

OCEAN_TUNING_SCHEMA = "ocean.model-tuning-catalog.v1"
_DEFAULT_ENDPOINT = "http://localhost:11434"


def _discover_catalog_path(catalog_path: Optional[Path] = None) -> Path:
    if catalog_path is not None:
        return Path(catalog_path).resolve()
    try:
        from ocean_resources.model_tuning_catalog import (  # type: ignore[import-not-found]
            DEFAULT_CATALOG_PATH,
        )

        return Path(DEFAULT_CATALOG_PATH).resolve()
    except ImportError as exc:
        raise FileNotFoundError(
            "No catalog_path provided and ocean_resources.model_tuning_catalog is not installed"
        ) from exc


def load_ocean_model_tuning_catalog(catalog_path: Optional[Path] = None) -> dict[str, Any]:
    """Load and validate an ``ocean.model-tuning-catalog.v1`` JSON catalog."""
    target = _discover_catalog_path(catalog_path)
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != OCEAN_TUNING_SCHEMA:
        raise ValueError(f"Unsupported local model tuning catalog schema in {target}")
    models = data.get("models")
    if not isinstance(models, list) or not models:
        raise ValueError(f"Local model tuning catalog contains no models: {target}")
    return data


class LocalGears(dict):
    """``dict`` of projected gears that also carries non-fatal ``warnings``."""

    def __init__(self) -> None:
        super().__init__()
        self.warnings: list[str] = []


class SyncResult(dict):
    """``dict`` of gears touched by a sync (name -> ``Gang``) plus what happened to each.

    ``created`` were new, ``merged`` already existed (curated) and only received the tuning
    fields, ``warnings`` lists non-fatal conflicts such as slug collisions.
    """

    def __init__(self) -> None:
        super().__init__()
        self.created: list[str] = []
        self.merged: list[str] = []
        self.warnings: list[str] = []


def _select_tier(tiers: list[dict[str, Any]], host_ram_gib: float) -> tuple[dict[str, Any], bool]:
    """Pick the largest tier the host can carry.

    Returns ``(tier, fits)``. ``fits`` is False when the host is below even the smallest tier
    (``min_ram_gib`` minus the 0.5 GiB tolerance): such a model must not be offered, because
    the tier's ``num_ctx_safe`` belongs to a RAM class the host does not have (Metal OOM).
    The smallest tier is still returned so callers can report what would be needed.
    """
    ordered = sorted(tiers, key=lambda item: float(item.get("min_ram_gib", 0)))
    chosen = ordered[0]
    fits = False
    for tier in ordered:
        if host_ram_gib + 0.5 >= float(tier.get("min_ram_gib", 0)):
            chosen = tier
            fits = True
    return chosen, fits


def build_local_gears_from_catalog(
    *,
    host_ram_gib: float,
    catalog_path: Optional[Path] = None,
    catalog_data: Optional[dict[str, Any]] = None,
    endpoint: str = "http://localhost:11434",
    include_unsupported: bool = False,
) -> LocalGears:
    """Project local Ollama gears for ``host_ram_gib`` from ``ocean.model-tuning-catalog.v1``.

    A model whose smallest RAM tier already exceeds the host is unsupported (``ram_zu_knapp``)
    and left out unless ``include_unsupported`` is set. Two entries that map to the same gear
    name keep the first one and add a warning to ``result.warnings``. A malformed entry raises
    ``ValueError``.
    """
    data = catalog_data if catalog_data is not None else load_ocean_model_tuning_catalog(catalog_path)
    if data.get("schema") != OCEAN_TUNING_SCHEMA:
        raise ValueError("Unsupported local model tuning catalog schema")

    checked_at = str(data.get("updated_at") or "") or None
    gears = LocalGears()
    for entry in data.get("models") or []:
        try:
            mid = str(entry["model_id"])
            tier, fits = _select_tier(entry["ram_tiers"], float(host_ram_gib))
            supported = fits and bool(tier.get("supported", True))
            if not include_unsupported and not supported:
                continue
            slug = mid.split(":", 1)[0].replace(".", "-").replace("/", "-")
            tag = mid.split(":", 1)[1] if ":" in mid else "latest"
            gear_name = f"ollama-{slug}" if tag == "latest" else f"ollama-{slug}-{tag.replace('.', '-')}"
            strengths = ["kostenlos", "lokal", "datenschutz"]
            if entry.get("tool_calling_verified"):
                strengths.append("tool_calling")
            if "mlx" in (entry.get("backends") or []):
                strengths.append("apple_silicon_mlx")
            gear = {
                "provider": "ollama",
                "model_id": mid,
                "gang": int(entry.get("clutch_gang", 2)),
                "leistung": str(entry.get("clutch_leistung", "mittel")),
                "kosten_input_1k": 0.0,
                "kosten_output_1k": 0.0,
                "staerken": strengths,
                "schwaechen": [] if supported else ["ram_zu_knapp"],
                "max_context": int(tier["num_ctx_safe"]),
                "num_ctx_safe": int(tier["num_ctx_safe"]),
                "recommended_max_tool_rounds": int(tier.get("recommended_max_tool_rounds", 25)),
                "min_ram_gib": int(tier.get("min_ram_gib", 0)),
                "confidence_tier": str(entry.get("confidence_tier", "curated")),
                "quantization": entry.get("quantization"),
                "catalog_checked_at": checked_at,
                "catalog_source": OCEAN_TUNING_SCHEMA,
                "endpoint": endpoint,
            }
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
            raise ValueError(f"Malformed local model tuning catalog entry {entry!r:.120}: {exc!r}") from exc
        if gear_name in gears:
            gears.warnings.append(
                f"gear name collision '{gear_name}': '{mid}' ignored, kept '{gears[gear_name]['model_id']}'"
            )
            continue
        gears[gear_name] = gear
    return gears


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def _endpoint_key(endpoint: Optional[str]) -> str:
    """Comparable form of an Ollama endpoint: scheme and host are case-insensitive and
    ``localhost``, ``127.0.0.1`` and ``::1`` name the same host."""
    raw = (endpoint or _DEFAULT_ENDPOINT).strip()
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return raw.rstrip("/")
    host = (parts.hostname or "").lower()
    if host in _LOOPBACK_HOSTS:
        host = "localhost"
    return f"{parts.scheme.lower()}://{host}:{port or ''}{parts.path.rstrip('/')}"


def _gears_with_same_model(getriebe: Getriebe, provider: str, model_id: str, endpoint: str) -> list[Gang]:
    # The RAM tier belongs to this host: a gear that serves the model from another endpoint is no twin.
    key = _endpoint_key(endpoint)
    return [
        gear for gear in getriebe.alle_gaenge(einschliesslich_deaktiviert=True)
        if gear.provider == provider and gear.model_id == model_id and _endpoint_key(gear.endpoint) == key
    ]


def sync_local_gears_into_getriebe(
    getriebe: Getriebe,
    *,
    host_ram_gib: float,
    catalog_path: Optional[Path] = None,
    catalog_data: Optional[dict[str, Any]] = None,
    endpoint: str = "http://localhost:11434",
    include_unsupported: bool = False,
) -> SyncResult:
    """Overlay RAM-matched local Ollama gears onto a ``Getriebe`` instance.

    Gears that do not exist yet are created via ``registriere_gang`` (user overrides apply).
    A gear that already exists (curated in ``getriebe.json``) under the same name, or under
    another name with the same provider, ``model_id`` and endpoint, is NOT replaced and not duplicated
    (``localhost``, ``127.0.0.1`` and ``::1`` count as the same endpoint; every such gear is enriched):
    only ``num_ctx_safe``, ``min_ram_gib`` and ``confidence_tier`` are filled in, all curated
    fields (strengths, availability, runners, lifecycle, costs, ...) stay untouched. If the
    existing gear points at a different ``model_id`` it is left alone and a warning is added.
    """
    from clutch.getriebe import Gang

    projected = build_local_gears_from_catalog(
        host_ram_gib=host_ram_gib,
        catalog_path=catalog_path,
        catalog_data=catalog_data,
        endpoint=endpoint,
        include_unsupported=include_unsupported,
    )
    result = SyncResult()
    result.warnings.extend(projected.warnings)
    for name, cfg in projected.items():
        existing = getriebe.gang(name, einschliesslich_deaktiviert=True)
        if existing is not None:
            if existing.model_id != cfg["model_id"]:
                result.warnings.append(
                    f"existing gear '{name}' uses '{existing.model_id}', catalog entry '{cfg['model_id']}' skipped"
                )
                continue
            if _endpoint_key(existing.endpoint) != _endpoint_key(cfg["endpoint"]):
                result.warnings.append(
                    f"existing gear '{name}' serves '{existing.model_id}' from another endpoint, "
                    "local RAM tier not applied"
                )
                continue
            targets = [existing]
        else:
            # Curated gear names do not always follow the catalog slug (``ollama-qwen3`` carries
            # ``qwen3:4b``). Reuse those gears instead of registering the same model twice, which
            # would also bring a model back that the user disabled under its curated name.
            targets = _gears_with_same_model(getriebe, cfg["provider"], cfg["model_id"], cfg["endpoint"])
        if targets:
            for target in targets:
                target.num_ctx_safe = cfg["num_ctx_safe"]
                target.min_ram_gib = cfg["min_ram_gib"]
                target.confidence_tier = cfg["confidence_tier"]
                result[target.name] = target
                result.merged.append(target.name)
            continue
        gang = Gang(
            name=name,
            provider=cfg["provider"],
            model_id=cfg["model_id"],
            gang=cfg["gang"],
            leistung=cfg["leistung"],
            kosten_input_1k=cfg["kosten_input_1k"],
            kosten_output_1k=cfg["kosten_output_1k"],
            staerken=list(cfg["staerken"]),
            schwaechen=list(cfg["schwaechen"]),
            max_context=cfg["max_context"],
            endpoint=cfg["endpoint"],
            catalog_checked_at=cfg["catalog_checked_at"],
            catalog_source=cfg["catalog_source"],
            quantization=cfg["quantization"],
            num_ctx_safe=cfg["num_ctx_safe"],
            recommended_max_tool_rounds=cfg["recommended_max_tool_rounds"],
            min_ram_gib=cfg["min_ram_gib"],
            confidence_tier=cfg["confidence_tier"],
        )
        getriebe.registriere_gang(gang)
        result[name] = gang
        result.created.append(name)
    return result

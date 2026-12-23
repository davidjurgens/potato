"""Survey Instruments Library - load standard validated questionnaires.

Access to a library of validated survey instruments
(PHQ-9, TIPI, PANAS, etc.) for use in prestudy and poststudy phases.

Usage in config.yaml:
    phases:
      poststudy:
        type: poststudy
        instrument: "phq-9"

Or multiple instruments:
    phases:
      poststudy:
        type: poststudy
        instruments:
          - "phq-9"
          - "gad-7"
"""
import json
from pathlib import Path
from typing import Dict, List, Optional

INSTRUMENTS_DIR = Path(__file__).parent / "instruments"
REGISTRY_FILE = Path(__file__).parent / "registry.json"

_registry_cache: Optional[Dict] = None
_instruments_cache: Dict[str, Dict] = {}


def get_registry() -> Dict:
    """Load the instrument registry (cached).

    Returns:
        Dict containing instrument metadata and category mappings.
    """
    global _registry_cache
    if _registry_cache is None:
        with open(REGISTRY_FILE, encoding='utf-8') as f:
            _registry_cache = json.load(f)
    return _registry_cache


def get_instrument(instrument_id: str) -> Dict:
    """Load full instrument definition by ID.

    Args:
        instrument_id: The instrument identifier (e.g., "phq-9", "tipi").

    Returns:
        Dict containing full instrument definition including questions.

    Raises:
        ValueError: If instrument_id is not found in registry.
    """
    if instrument_id not in _instruments_cache:
        registry = get_registry()
        if instrument_id not in registry["instruments"]:
            available = sorted(registry["instruments"].keys())
            raise ValueError(
                f"Unknown instrument: '{instrument_id}'. "
                f"Available instruments: {available}"
            )

        filename = registry["instruments"][instrument_id]["file"]
        with open(INSTRUMENTS_DIR / filename, encoding='utf-8') as f:
            _instruments_cache[instrument_id] = json.load(f)
    return _instruments_cache[instrument_id]


def get_instrument_questions(instrument_id: str) -> List[Dict]:
    """Get annotation scheme questions for an instrument.

    Args:
        instrument_id: The instrument identifier.

    Returns:
        List of annotation scheme dicts ready for use in phases.
    """
    return get_instrument(instrument_id)["questions"]


def list_instruments(category: Optional[str] = None) -> List[Dict]:
    """List available instruments with metadata.

    Args:
        category: Optional category filter (e.g., "personality", "mental_health").

    Returns:
        List of dicts with instrument id and metadata.
    """
    registry = get_registry()
    instruments = registry["instruments"]

    if category:
        category_ids = registry.get("categories", {}).get(category, [])
        instruments = {k: v for k, v in instruments.items() if k in category_ids}

    return [{"id": k, **v} for k, v in sorted(instruments.items())]


def get_categories() -> Dict[str, List[str]]:
    """Get all instrument categories and their instrument IDs.

    Returns:
        Dict mapping category names to lists of instrument IDs.
    """
    return get_registry().get("categories", {})


#: Terms under which reproducing an instrument needs the reader's attention.
RESTRICTED_TERMS = {
    "proprietary": "is proprietary",
    "permission_required": "is usable only with its owner's permission",
    "free_non_commercial": "is free for non-commercial use only",
    # No statement of terms was found: not a reason to assume it is open.
    "unknown": "has no established licence (no statement of terms was found)",
}


def config_instrument_ids(config: Dict) -> List[str]:
    """The instrument ids a config's phases name (`instrument:` or
    `instruments:`), in order, without duplicates."""
    phases = (config or {}).get("phases") or {}
    entries = phases if isinstance(phases, list) else [
        v for k, v in phases.items() if k not in ("order", "counterbalance")]
    out: List[str] = []
    for phase in entries:
        if not isinstance(phase, dict):
            continue
        ids = []
        if isinstance(phase.get("instrument"), str):
            ids.append(phase["instrument"])
        if isinstance(phase.get("instruments"), list):
            ids += [i for i in phase["instruments"] if isinstance(i, str)]
        for i in ids:
            if i not in out:
                out.append(i)
    return out


def licence_notes(config: Dict) -> List[str]:
    """One sentence per instrument the config uses whose licence restricts
    reproducing it, naming the terms and where they are stated.

    Advice, not an error: a study may already hold the permission. `potato
    validate` reports these as notes, which never fail `--strict`.
    """
    registry = get_registry()["instruments"]
    notes = []
    for inst_id in config_instrument_ids(config):
        if inst_id not in registry:
            continue
        inst = get_instrument(inst_id)
        lic = inst.get("licence") or {}
        terms = lic.get("terms")
        if terms in RESTRICTED_TERMS:
            notes.append(
                f"Survey instrument '{inst_id}' ({inst.get('name', inst_id)}) "
                f"{RESTRICTED_TERMS[terms]}: {lic.get('summary', '')} See {lic.get('source_url', '')}.")
    return notes


def clear_cache():
    """Clear caches (for testing)."""
    global _registry_cache, _instruments_cache
    _registry_cache = None
    _instruments_cache = {}

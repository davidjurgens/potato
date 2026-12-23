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

A published translation, where the library has one (``instrument_language``
applies to every instrument the phase names):
    phases:
      prestudy:
        type: prestudy
        instrument: "tipi"
        instrument_language: "de"

Translations are separate files, ``<id>.<language>.json``, listed under the
base instrument's ``translations`` in registry.json. Each carries its own
licence, verification and translators; question and label names, and the
scoring block, are the base instrument's, so answers are comparable across
languages.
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


#: The language every base instrument file is written in.
BASE_LANGUAGE = "en"


def available_languages(instrument_id: str) -> List[str]:
    """``en`` and the tags of the instrument's translations (``de``, ``pt-PT``)."""
    entry = get_registry()["instruments"].get(instrument_id) or {}
    return [BASE_LANGUAGE] + sorted(entry.get("translations") or {})


def resolve_language(instrument_id: str, language: Optional[str]) -> str:
    """The translation tag ``language`` selects for an instrument.

    Tags compare case-insensitively, with ``_`` read as ``-``. A tag without a
    region or script (``pt``, ``zh``) selects the instrument's one translation
    in that language (``pt-PT``, ``zh-Hans``); a tag with one (``pt-BR``) must
    match exactly, since a regional translation is a different text. None,
    ``en`` or any ``en-*`` tag is the base file.

    Raises:
        ValueError: when the instrument has no translation the tag selects, or
            more than one.
    """
    if language is None:
        return BASE_LANGUAGE
    want = str(language).strip().lower().replace("_", "-")
    # The base files are in English; en-US or en-GB asks for them.
    if want in ("", BASE_LANGUAGE) or want.startswith(BASE_LANGUAGE + "-"):
        return BASE_LANGUAGE
    tags = available_languages(instrument_id)
    exact = [t for t in tags if t.lower() == want]
    if exact:
        return exact[0]
    if "-" not in want:
        same = [t for t in tags if t.lower().split("-", 1)[0] == want]
        if len(same) == 1:
            return same[0]
        if len(same) > 1:
            raise ValueError(f"instrument '{instrument_id}' has more than one '{language}' "
                             f"translation ({', '.join(same)}); name one of them")
    raise ValueError(f"instrument '{instrument_id}' has no '{language}' translation; "
                     f"its languages are {', '.join(tags)}")


def get_instrument(instrument_id: str, language: Optional[str] = None) -> Dict:
    """Load full instrument definition by ID.

    Args:
        instrument_id: The instrument identifier (e.g., "phq-9", "tipi").
        language: A translation to load instead of the English file (see
            :func:`resolve_language`).

    Returns:
        Dict containing full instrument definition including questions.

    Raises:
        ValueError: If instrument_id is not found in registry, or it has no
            translation for ``language``.
    """
    registry = get_registry()
    if instrument_id not in registry["instruments"]:
        available = sorted(registry["instruments"].keys())
        raise ValueError(
            f"Unknown instrument: '{instrument_id}'. "
            f"Available instruments: {available}"
        )
    tag = resolve_language(instrument_id, language)
    key = instrument_id if tag == BASE_LANGUAGE else f"{instrument_id}.{tag}"
    if key not in _instruments_cache:
        entry = registry["instruments"][instrument_id]
        filename = entry["file"] if tag == BASE_LANGUAGE else entry["translations"][tag]
        with open(INSTRUMENTS_DIR / filename, encoding='utf-8') as f:
            _instruments_cache[key] = json.load(f)
    return _instruments_cache[key]


def get_instrument_questions(instrument_id: str, language: Optional[str] = None) -> List[Dict]:
    """Get annotation scheme questions for an instrument.

    Args:
        instrument_id: The instrument identifier.
        language: A translation (see :func:`resolve_language`).

    Returns:
        List of annotation scheme dicts ready for use in phases.
    """
    return get_instrument(instrument_id, language)["questions"]


def instrument_page_schemes(instrument_id: str, language: Optional[str] = None) -> List[Dict]:
    """What a phase page shows for an instrument: its instructions, as a
    display block, then its questions.

    The instructions carry part of the measure (TIPI's "rate the pair of
    traits even if one applies more strongly", the PCL-5's "keeping your worst
    event in mind ... in the past month"). A display block has no item number,
    so the scoring indices are unchanged.
    """
    inst = get_instrument(instrument_id, language)
    questions = [dict(q) for q in inst["questions"]]
    text = str(inst.get("instructions") or "").strip()
    if not text:
        return questions
    names = {q.get("name") for q in questions}
    name = instrument_id.replace("-", "_") + "_instructions"
    while name in names:
        name += "_"
    # The short name (an acronym such as "MFQ-2") reads the same in every
    # language; the full name of a translation is not always translated.
    block = {"name": name, "annotation_type": "pure_display",
             "description": inst.get("short_name") or inst.get("name") or instrument_id,
             "labels": [text], "layout": {"columns": "full"}}
    return [block] + questions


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


def config_instrument_uses(config: Dict) -> List[tuple]:
    """``(instrument_id, instrument_language or None)`` for every instrument a
    config's phases name (`instrument:` or `instruments:`), in order, without
    duplicates."""
    phases = (config or {}).get("phases") or {}
    entries = phases if isinstance(phases, list) else [
        v for k, v in phases.items() if k not in ("order", "counterbalance")]
    out: List[tuple] = []
    for phase in entries:
        if not isinstance(phase, dict):
            continue
        ids = []
        if isinstance(phase.get("instrument"), str):
            ids.append(phase["instrument"])
        if isinstance(phase.get("instruments"), list):
            ids += [i for i in phase["instruments"] if isinstance(i, str)]
        lang = phase.get("instrument_language")
        lang = lang if isinstance(lang, str) else None
        for i in ids:
            if (i, lang) not in out:
                out.append((i, lang))
    return out


def config_instrument_ids(config: Dict) -> List[str]:
    """The instrument ids a config's phases name (`instrument:` or
    `instruments:`), in order, without duplicates."""
    out: List[str] = []
    for inst_id, _lang in config_instrument_uses(config):
        if inst_id not in out:
            out.append(inst_id)
    return out


def licence_notes(config: Dict) -> List[str]:
    """One sentence per instrument the config uses whose licence restricts
    reproducing it, naming the terms and where they are stated.

    Advice, not an error: a study may already hold the permission. `potato
    validate` reports these as notes, which never fail `--strict`.
    """
    registry = get_registry()["instruments"]
    notes = []
    for inst_id, lang in config_instrument_uses(config):
        if inst_id not in registry:
            continue
        try:
            inst = get_instrument(inst_id, lang)
        except ValueError:
            continue     # config validation reports a missing translation
        # A translation has terms of its own, which can differ from the base's.
        label = inst_id if resolve_language(inst_id, lang) == BASE_LANGUAGE \
            else f"{inst_id}, {inst.get('language')} translation"
        lic = inst.get("licence") or {}
        terms = lic.get("terms")
        if terms in RESTRICTED_TERMS:
            notes.append(
                f"Survey instrument '{label}' ({inst.get('name', inst_id)}) "
                f"{RESTRICTED_TERMS[terms]}: {lic.get('summary', '')} See {lic.get('source_url', '')}.")
    return notes


def clear_cache():
    """Clear caches (for testing)."""
    global _registry_cache, _instruments_cache
    _registry_cache = None
    _instruments_cache = {}

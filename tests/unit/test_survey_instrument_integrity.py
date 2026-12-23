"""Every survey instrument's metadata is internally consistent.

The 2026-12 audit (internal/survey-audit-2026-12/) found, across the library:
DOIs pointing to the wrong paper, interpretation bands no source publishes
(some overlapping), a score range that did not follow from the coding, a
reverse key mixing trust- and distrust-worded items, catch items shown with
"(catch trial)" in their text, and no record of any instrument's licence.
These tests hold the files to the rules the fixes established. What a test
cannot check, the source wording itself, is recorded per file in
``verification``.

Item numbers in ``scoring`` count response items only: a ``pure_display``
question (a section heading such as the MFQ's Part 2 instruction) has no
number.
"""

import json
import re
from pathlib import Path

import pytest

from potato.server_utils.schemas.registry import schema_registry

DIR = Path(__file__).resolve().parents[2] / "potato" / "survey_instruments" / "instruments"
FILES = sorted(DIR.glob("*.json"))
LICENCE_TERMS = {"public_domain", "free", "free_non_commercial", "permission_required", "proprietary", "unknown"}
WORDING = {"primary", "secondary", "partial", "unverified"}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def response_items(d):
    return [q for q in d["questions"] if q["annotation_type"] != "pure_display"]


def option_count(q):
    if q.get("labels"):
        return len(q["labels"])
    return q.get("size")


def scoring_indices(scoring):
    """Every 1-based item index named anywhere in a scoring block."""
    out = []
    for key in ("reverse_items", "unscored_items", "additional_items", "keyed_true", "keyed_false"):
        out += scoring.get(key) or []
    for sub in list((scoring.get("subscales") or {}).values()) + list((scoring.get("facets") or {}).values()):
        out += sub.get("items", []) + sub.get("reverse", [])
    out += (scoring.get("total") or {}).get("items", [])
    return out


def bands(interpretation):
    spans = []
    for key in interpretation:
        m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*(?:-\s*(-?\d+(?:\.\d+)?))?\s*", key)
        assert m, f"interpretation key {key!r} is not 'N' or 'N-M'"
        lo = float(m.group(1))
        spans.append((lo, float(m.group(2)) if m.group(2) else lo, key))
    return sorted(spans)


@pytest.fixture(params=FILES, ids=lambda p: p.stem)
def instrument(request):
    return load(request.param)


def test_citation_fields(instrument):
    for key in ("reference", "reference_url", "url"):
        assert instrument.get(key), f"{instrument['id']}: no {key}"
        if key != "reference":
            assert instrument[key].startswith(("https://", "http://")), (instrument["id"], key)
    doi = re.search(r"doi\.org/(.+)$", instrument["reference_url"])
    if doi:
        assert re.fullmatch(r"10\.\d{4,9}/\S+", doi.group(1)), f"{instrument['id']}: malformed DOI"
    # An ellipsis in an author list drops authors a full citation names.
    assert "..." not in instrument["reference"], f"{instrument['id']}: truncated author list"


def test_licence_is_recorded(instrument):
    lic = instrument.get("licence")
    assert isinstance(lic, dict), f"{instrument['id']}: no licence block"
    assert lic.get("terms") in LICENCE_TERMS, (instrument["id"], lic.get("terms"))
    assert lic.get("summary") and lic.get("source_url"), instrument["id"]
    assert isinstance(lic.get("verified"), bool), instrument["id"]
    for key in ("commercial_use", "permission_required"):
        assert lic.get(key) in (True, False, None), (instrument["id"], key)
    if lic["terms"] in ("proprietary", "permission_required"):
        assert lic["permission_required"] is True, instrument["id"]


def test_wording_provenance_is_recorded(instrument):
    if "verbatim" in instrument:        # the demographic modules
        assert isinstance(instrument["verbatim"], bool)
        return
    v = instrument.get("verification")
    assert isinstance(v, dict), f"{instrument['id']}: no verification block"
    assert v.get("wording") in WORDING, (instrument["id"], v.get("wording"))
    assert v.get("source_url") and v.get("checked"), instrument["id"]


def test_items_count_counts_response_items(instrument):
    assert instrument["items_count"] == len(response_items(instrument)), instrument["id"]


def test_every_question_type_is_registered(instrument):
    supported = set(schema_registry.get_supported_types())
    for q in instrument["questions"]:
        assert q["annotation_type"] in supported, (instrument["id"], q["name"], q["annotation_type"])


def test_question_names_are_unique(instrument):
    names = [q["name"] for q in instrument["questions"]]
    assert len(names) == len(set(names)), instrument["id"]


def test_no_respondent_visible_scoring_notes(instrument):
    """A catch item labelled "(catch trial)" tells the respondent what it is."""
    for q in instrument["questions"]:
        assert "catch trial" not in q["description"].lower(), (instrument["id"], q["name"])


def test_scoring_indices_are_in_range(instrument):
    scoring = instrument.get("scoring") or {}
    n = len(response_items(instrument))
    for i in scoring_indices(scoring):
        assert isinstance(i, int) and 1 <= i <= n, (instrument["id"], i, n)


def test_labelled_likert_keeps_numeric_values(instrument):
    """A likert given the source's anchors must still store "1".."k", or every
    study that used the unlabelled version changes data format."""
    for q in instrument["questions"]:
        if q["annotation_type"] == "likert" and q.get("labels"):
            assert [l["name"] for l in q["labels"]] == [str(k) for k in range(1, q["size"] + 1)], \
                (instrument["id"], q["name"])


def test_option_values_match_the_options(instrument):
    scoring = instrument.get("scoring") or {}
    blocks = [scoring] + list((scoring.get("methods") or {}).values())
    for block in blocks:
        values = block.get("option_values")
        if values is None:
            continue
        for q in response_items(instrument):
            if q["annotation_type"] in ("radio", "likert"):
                assert option_count(q) == len(values), (instrument["id"], q["name"])


def test_range_follows_from_the_coding(instrument):
    scoring = instrument.get("scoring") or {}
    values, rng = scoring.get("option_values"), scoring.get("range")
    if not values or not isinstance(rng, list) or scoring.get("method") not in ("sum", "sum_multiply"):
        return
    skip = set(scoring.get("unscored_items") or []) | set(scoring.get("additional_items") or [])
    n = len(response_items(instrument)) - len(skip)
    factor = scoring.get("multiplier", 1)
    assert rng == [n * min(values) * factor, n * max(values) * factor], (instrument["id"], rng)


def test_interpretation_bands_are_sourced_and_well_formed(instrument):
    scoring = instrument.get("scoring") or {}
    interpretation = scoring.get("interpretation")
    if not interpretation:
        return
    assert scoring.get("interpretation_source"), \
        f"{instrument['id']}: interpretation bands need interpretation_source"
    spans = bands(interpretation)
    integer = all(lo.is_integer() and hi.is_integer() for lo, hi, _ in spans)
    for (lo1, hi1, k1), (lo2, hi2, k2) in zip(spans, spans[1:]):
        assert lo2 > hi1, f"{instrument['id']}: bands {k1} and {k2} overlap"
        if integer:
            assert lo2 == hi1 + 1, f"{instrument['id']}: gap between {k1} and {k2}"
    # A scale scored by subscales keeps its total's range under `total`.
    rng = scoring.get("range")
    if not isinstance(rng, list):
        rng = (scoring.get("total") or {}).get("range")
    if isinstance(rng, list):
        assert spans[0][0] <= rng[0] and spans[-1][1] >= rng[1], \
            f"{instrument['id']}: bands do not cover the range {rng}"


def test_reverse_and_scored_items_are_disjoint_from_unscored(instrument):
    scoring = instrument.get("scoring") or {}
    unscored = set(scoring.get("unscored_items") or [])
    assert not unscored & set(scoring.get("reverse_items") or []), instrument["id"]
    for name, sub in (scoring.get("subscales") or {}).items():
        assert not unscored & set(sub.get("items", [])), (instrument["id"], name)


def test_every_question_renders(instrument):
    for q in instrument["questions"]:
        html, _keys = schema_registry.generate(dict(q))
        assert html, (instrument["id"], q["name"])


def test_registry_matches_the_files():
    registry = json.loads((DIR.parent / "registry.json").read_text(encoding="utf-8"))["instruments"]
    for path in FILES:
        d = load(path)
        entry = registry[d["id"]]
        assert entry["items"] == d["items_count"], d["id"]
        if "translation_of" in d:
            assert entry["translations"][d["language"]] == path.name
        else:
            assert entry["file"] == path.name
    # And every file the registry names exists.
    for inst_id, entry in registry.items():
        for name in [entry["file"]] + list((entry.get("translations") or {}).values()):
            assert (DIR / name).is_file(), (inst_id, name)


TRANSLATIONS = [p for p in FILES if p.name.count(".") == 2]


@pytest.mark.parametrize("path", TRANSLATIONS, ids=lambda p: p.stem)
def test_a_translation_answers_like_its_base(path):
    """Stored answers and scoring must not depend on the language shown:
    same questions in the same order, same label names, same types, same
    scoring block. Only the wording differs."""
    t = load(path)
    base_id, lang = path.name[:-len(".json")].split(".", 1)
    assert t["translation_of"] == base_id == t["id"]
    assert t["language"] == lang
    assert isinstance(t["translators"], list)
    assert "translation_reference" in t
    base = load(DIR / f"{base_id}.json")
    assert t["items_count"] == base["items_count"]
    assert t["scoring"] == base["scoring"]
    assert [q["name"] for q in t["questions"]] == [q["name"] for q in base["questions"]]
    for tq, bq in zip(t["questions"], base["questions"]):
        assert tq["annotation_type"] == bq["annotation_type"], tq["name"]
        assert [lab["name"] for lab in tq.get("labels") or []] == \
            [lab["name"] for lab in bq.get("labels") or []], tq["name"]
        assert tq.get("size") == bq.get("size"), tq["name"]
        # Translated, not copied: an English item in a translation is a slip.
        if lang.split("-")[0] not in ("en",):
            assert tq["description"] != bq["description"], (path.name, tq["name"])


def test_mfq2_key_is_the_authors():
    """Atari et al. (2023): the six foundations cycle through the 36 items."""
    d = load(DIR / "mfq-2.json")
    subs = d["scoring"]["subscales"]
    for k, name in enumerate(["care", "equality", "proportionality", "loyalty", "authority", "purity"]):
        assert subs[name]["items"] == list(range(k + 1, 37, 6)), name
        assert not subs[name].get("reverse")


def test_pcl5_clusters_are_the_dsm5_ones():
    d = load(DIR / "pcl-5.json")
    subs = d["scoring"]["subscales"]
    got = {name: sub["items"] for name, sub in subs.items()}
    assert sorted(got.values()) == [list(range(1, 6)), [6, 7], list(range(8, 15)), list(range(15, 21))]
    assert d["scoring"]["option_values"] == [0, 1, 2, 3, 4]
    assert not d["scoring"].get("interpretation"), "the VA warns against one fixed cut-off"


def test_ipip_neo_120_follows_johnsons_numbering():
    """Johnson (2014) Table 1: the 30 facets cycle N1 E1 O1 A1 C1 N2 ... four times."""
    d = load(DIR / "ipip-neo-120.json")
    facets = d["scoring"]["facets"]
    assert len(facets) == 30 and all(len(f["items"]) == 4 for f in facets.values())
    order = [f"{dom}{k}" for k in range(1, 7) for dom in "neoac"]
    for name, f in facets.items():
        start = order.index(name.split("_")[0]) + 1
        assert f["items"] == [start, start + 30, start + 60, start + 90], name
    assert [q["description"] for q in d["questions"][:5]] == [
        "Worry about things.", "Make friends easily.", "Have a vivid imagination.",
        "Trust others.", "Complete tasks successfully."]
    domains = d["scoring"]["subscales"]
    assert sum(len(s["items"]) for s in domains.values()) == 120
    rev = {i for s in domains.values() for i in s["reverse"]}
    assert rev == {i for f in facets.values() for i in f["reverse"]}
    assert len(rev) == 55


def test_grips_is_listed_as_the_risk_scale():
    """The registry and docs called GRiPS a gratitude measure."""
    registry = json.loads((DIR.parent / "registry.json").read_text(encoding="utf-8"))["instruments"]
    assert "Risk" in registry["grips"]["name"]
    assert "ratitude" not in registry["grips"]["name"] + registry["grips"]["description"]


def test_mfq20_indices_name_the_published_items():
    """Restoring the MFQ20 form's catch items shifted item numbers: the
    question names keep the 20-item numbering, so a key written as names would
    be off by one from item 7. Each subscale index must land on the question
    the authors' 20-item key names, and the catch items on MATH and GOOD."""
    d = load(DIR / "mfq-20.json")
    items = response_items(d)
    name_at = {i: items[i - 1]["name"] for i in range(1, len(items) + 1)}
    published = {"care": [1, 6, 11, 16], "fairness": [2, 7, 12, 17], "loyalty": [3, 8, 13, 18],
                 "authority": [4, 9, 14, 19], "sanctity": [5, 10, 15, 20]}
    for sub, numbers in published.items():
        assert [name_at[i] for i in d["scoring"]["subscales"][sub]["items"]] == \
            [f"mfq20_{n}" for n in numbers], sub
    assert [name_at[i] for i in d["scoring"]["unscored_items"]] == ["mfq20_math", "mfq20_good"]


def test_mfq30_indices_name_the_published_items():
    """The MFQ30 numbering includes its catch items, and the Part 2 heading
    has no number: item 17 is still the first Part 2 statement."""
    d = load(DIR / "mfq.json")
    items = response_items(d)
    assert items[16]["name"] == "mfq_17"
    assert [items[i - 1]["name"] for i in d["scoring"]["unscored_items"]] == ["mfq_6", "mfq_22"]

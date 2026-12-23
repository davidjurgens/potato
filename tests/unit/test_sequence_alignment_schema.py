"""sequence_alignment: labelled regions on a multiple sequence alignment,
drawn by Nightingale's <nightingale-msa> (vendored esm.sh bundle, pinned)."""

import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.registry import schema_registry
from potato.server_utils.schemas.sequence_alignment import alignment_problems, check_items, parse_alignment

REPO = Path(__file__).resolve().parents[2]
VENDOR = REPO / "potato" / "static" / "vendor" / "nightingale-msa-5.12.0"
#: SHA-256 of the vendored files, pinned here (a dynamic import() cannot
#: carry an integrity attribute, so this test is the check). The bundle is esm.sh's build of
#: @nightingale-elements/nightingale-msa@5.12.0
#: (https://esm.sh/@nightingale-elements/nightingale-msa@5.12.0/es2020/nightingale-msa.bundle.mjs,
#: re-fetched identical on 2026-12-23), saved as .js. The licences are from
#: jsDelivr: the msa package's own, and those of the code the bundle carries.
SRI = {
    "nightingale-msa.bundle.js": "sha256-56Dyau88NbUu1goj/p0hvSShQCRYzv+NXXig1sMaWZ0=",
}
LICENCES = ("LICENSE", "LICENSE-lit", "LICENSE-d3", "LICENSE-lodash", "LICENSE-nightingale-new-core")


def scheme(**extra):
    base = {"annotation_type": "sequence_alignment", "name": "regions", "description": "Mark regions.",
            "region_labels": ["motif", "misaligned"]}
    base.update(extra)
    return base


def test_renders_the_stage_controls_and_hidden_answer():
    markup, keys = schema_registry.generate(scheme(color_scheme="zappo"))
    assert 'data-annotation-type="sequence_alignment"' in markup
    assert 'class="annotation-data-input"' in markup and 'name="regions"' in markup
    assert 'data-sa-action="prev"' in markup and "sa-add" in markup
    assert "&quot;colorScheme&quot;:&quot;zappo&quot;" in markup
    assert keys == []


FASTA = ">a desc\nMKT-A\nYI\n>b\nMKTTAYI\n"
STOCKHOLM = "# STOCKHOLM 1.0\n#=GF ID x\na MKT\nb MKA\n\na -AY\nb TAY\n//\n"


def test_parse_fasta_stockholm_and_lists():
    assert parse_alignment(FASTA) == ([{"name": "a", "sequence": "MKT-AYI"}, {"name": "b", "sequence": "MKTTAYI"}], [])
    assert parse_alignment(STOCKHOLM) == ([{"name": "a", "sequence": "MKT-AY"}, {"name": "b", "sequence": "MKATAY"}], [])
    assert parse_alignment([{"name": "x", "sequence": "AC"}, {"sequence": "AG"}])[0][1]["name"] == "seq2"
    assert parse_alignment("ACGT")[1] == ["neither FASTA (starting '>') nor Stockholm ('# STOCKHOLM')"]
    assert parse_alignment([{"name": "x"}])[1] == ["entry 1 is not {name, sequence}"]
    # As the page reads them: a byte-order mark is ignored; no sequence is no alignment.
    assert parse_alignment("\ufeff>a\nMK\n")[0] == [{"name": "a", "sequence": "MK"}]
    assert alignment_problems([{"name": "a", "sequence": ""}]) == ["no sequences"]
    assert parse_alignment("# STOCKHOLM 1.0\nconstructor ACD\ntoString AC-\n//\n")[0][0]["name"] == "constructor"


def test_alignment_problems():
    assert alignment_problems(FASTA) == []
    assert "different lengths" in alignment_problems(">a\nMKT\n>b\nMK\n")[0]
    assert "repeated sequence names" in alignment_problems(">a\nMK\n>a\nMK\n")[0]
    assert alignment_problems("") == ["no alignment"]


@pytest.mark.parametrize("bad,message", [
    ({"region_labels": []}, "non-empty list"),
    ({"region_labels": ["a", "a"]}, "names a label twice"),
    ({"region_labels": [{"name": "a", "color": "green"}]}, "hex colour"),
    ({"color_scheme": "rainbow"}, "color_scheme must be one of"),
    ({"alignment_field": ""}, "must be a field name"),
    ({"tile_height": 5}, "tile_height must be"),
])
def test_config_validation_refuses(bad, message):
    with pytest.raises(ConfigValidationError, match=message):
        validate_single_annotation_scheme(scheme(**bad), "annotation_schemes[0]")


def test_answered_means_a_labelled_region_or_an_unreadable_alignment():
    from potato.server_utils.annotation_values import ANSWER_KEYS
    judge = ANSWER_KEYS["sequence_alignment"]
    region = {"id": "reg-1", "rows": [0, 1], "sequences": ["a", "b"], "columns": [2, 4], "label": "motif"}
    assert judge({"regions": [region], "next_id": 2})
    assert not judge({"regions": [dict(region, label="")], "next_id": 2})
    assert judge({"regions": [], "next_id": 1, "unreadable": "no_alignment"})


def test_boot_warns_about_alignments_the_page_cannot_use():
    class Items:
        def __init__(self, rows): self.rows = rows
        def get_instance_ids(self): return list(self.rows)
        def get_item(self, iid): return SimpleNamespace(get_data=lambda: self.rows[iid])
    cfg = {"annotation_schemes": [scheme()]}
    assert check_items(cfg, Items({"1": {"alignment": FASTA}})) == []
    notes = check_items(cfg, Items({"1": {"alignment": FASTA}, "2": {"alignment": "ACGT"}}))
    assert len(notes) == 1 and "item 2" in notes[0]
    assert "no item has an alignment" in check_items(cfg, Items({"1": {"text": "x"}}))[0]


def test_the_example_validates_and_reads():
    from potato.validate_cli import validate_config_file
    ex = REPO / "examples" / "advanced" / "sequence-alignment"
    report = validate_config_file(str(ex / "config.yaml"))
    assert report.ok and not report.other_warnings and not report.unknown_keys, report.to_dict()
    for item in json.loads((ex / "data" / "alignments.json").read_text()):
        assert alignment_problems(item["alignment"]) == []


@pytest.mark.parametrize("name,sri", sorted(SRI.items()))
def test_vendored_bundle_is_pinned(name, sri):
    digest = hashlib.sha256((VENDOR / name).read_bytes()).digest()
    assert "sha256-" + base64.b64encode(digest).decode() == sri


def test_the_bundle_carries_its_licences_and_imports_nothing():
    for name in LICENCES:
        assert (VENDOR / name).stat().st_size > 300, name
    text = (VENDOR / "nightingale-msa.bundle.js").read_text()
    # Self-contained: no import statements left to resolve against a CDN.
    import re
    assert not re.search(r'^\s*import\s|from\s*["\']https?:|import\(["\']', text, re.M)

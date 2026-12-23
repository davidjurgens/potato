"""math_input: a typed math answer in a MathLive field, scored in the export.

The answer is a JSON blob ({"latex", "ascii_math"}) in a hidden input. An
answer key, from an item field or the scheme, never reaches the page, and the
export scores each answer with the cloze math rules: numbers by value within a
tolerance, anything else as normalised LaTeX.
"""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.math_input import (accepted_answers, answer_latex,
                                                     private_item_fields, score_answer)
from potato.server_utils.schemas.registry import schema_registry

REPO = Path(__file__).resolve().parents[2]
VENDOR = REPO / "potato" / "static" / "vendor" / "mathlive-0.111.4"
#: SHA-256 of the vendored files, as jsDelivr publishes them for
#: mathlive@0.111.4. Kept here so every checkout verifies them.
MATHLIVE_SRI = {
    "mathlive.min.js": "sha256-mWfvzhv5hCF0io81QXOdcAvxwL62639MB2W9USumU4g=",
    "LICENSE.txt": "sha256-PK69GGEZWcpyWrl2oATUCAF+sdcJPWybmwnFpHkOr/g=",
}


def scheme(**extra):
    return {"annotation_type": "math_input", "name": "final", "description": "Enter the value of S.", **extra}


def test_renders_the_field_host_and_the_hidden_answer():
    html, keys = schema_registry.generate(scheme(placeholder="e.g. 1/2"))
    assert 'data-annotation-type="math_input"' in html
    assert 'class="annotation-data-input"' in html and 'name="final"' in html
    assert "data-mi-host" in html and "mi-fallback" in html
    assert keys == []


def test_the_answer_key_never_reaches_the_page():
    html, _ = schema_registry.generate(scheme(answer="SECRET_KEY_42", answer_field="key"))
    assert "SECRET_KEY_42" not in html and "answer_field" not in html


def test_answer_fields_are_private():
    config = {"annotation_schemes": [scheme(answer_field="key"), {"annotation_type": "radio", "name": "r"}]}
    assert private_item_fields(config) == ["key"]
    from potato.server_utils.schemas.cloze import strip_answer_fields
    assert strip_answer_fields(config, {"id": "1", "text": "x", "key": "1/2"}) == {"id": "1", "text": "x"}


@pytest.mark.parametrize("given,key,mode,expected", [
    (r"\frac{1}{2}", "0.5", "latex", 1),
    ("0.5", "1/2", "numeric", 1),
    ("0.49", "1/2", "numeric", 0),
    (r"x^2+1", r"x^{2}+1", "latex", 1),       # MathLive writes x^2; keys are often braced
    (r"\frac12", r"\frac{1}{2}", "latex", 1),
    (r"x^2+1", r"x^2 + 1", "latex", 1),
    (r"x^2+1", r"1+x^2", "latex", 0),         # normalised LaTeX, not algebra
    ("", "1", "latex", None),                 # unanswered: a blank cell, not a 0
    ("|x|", "|x|", "latex", 1),               # | is LaTeX, not a separator
    (r"\left|x\right|", "|x|", "latex", 1),
    (r"\{x|x>0\}", r"\{x | x > 0\}", "latex", 1),
    (r"x\le3", r"x \leq 3", "latex", 1),       # aliases LaTeX draws the same
    (r"x\ne3", r"x\neq3", "latex", 1),
    (r"a\cdot b", "a*b", "latex", 0),          # not an alias: a notation choice
    (r"x^\frac12", r"x^{\frac{1}{2}}", "latex", 1),
    (r"\text{no solution}", r"\text{nosolution}", "latex", 0),
    (r"\text{no  solution}", r"\text{no solution}", "latex", 1),
])
def test_scoring(given, key, mode, expected):
    blob = json.dumps({"latex": given, "ascii_math": ""})
    assert score_answer(scheme(answer=key, scoring=mode), blob) == expected


def test_tolerance_and_several_accepted_answers():
    s = scheme(answer_field="key", scoring="numeric", tolerance=0.01)
    assert score_answer(s, {"latex": "3.141"}, {"key": "3.14159"}) == 1
    assert score_answer(s, {"latex": "3.2"}, {"key": "3.14159"}) == 0
    assert accepted_answers(scheme(answer=["1/2", "0.5"]), None) == ["1/2", "0.5"]
    # A string is one answer, whatever it contains.
    assert accepted_answers(scheme(answer="|x|"), None) == ["|x|"]
    assert accepted_answers(scheme(answer_field="k"), {"k": r"\left|x\right|"}) == [r"\left|x\right|"]
    assert accepted_answers(scheme(answer_field="k"), {"k": ["2", " 3 "]}) == ["2", "3"]


def test_no_key_means_no_score():
    assert score_answer(scheme(), {"latex": "1"}) is None
    assert score_answer(scheme(answer_field="key"), {"latex": "1"}, {"other": 1}) is None


def test_answer_latex_reads_every_stored_form():
    assert answer_latex('{"latex": " x ", "ascii_math": "x"}') == "x"
    assert answer_latex({"latex": "y"}) == "y"
    assert answer_latex("") == "" and answer_latex(None) == ""
    # An older plain-text answer that happens to parse as JSON is still text.
    assert answer_latex("3") == "3" and answer_latex("1.5") == "1.5" and answer_latex("true") == "true"
    assert score_answer(scheme(answer="3"), "3") == 1


@pytest.mark.parametrize("bad,message", [
    ({"scoring": "symbolic"}, "scoring must be one of"),
    ({"tolerance": -1}, "tolerance must be a finite number"),
    ({"tolerance": True}, "tolerance must be a finite number"),
    ({"tolerance": float("nan")}, "tolerance must be a finite number"),
    ({"tolerance": float("inf")}, "tolerance must be a finite number"),
    ({"answer": ""}, "empty answer"),
    ({"answer": ["1", " "]}, "empty answer"),
    ({"answer": "abc", "scoring": "numeric"}, "needs an answer with a value"),
    ({"virtual_keyboard": "always"}, "virtual_keyboard must be one of"),
    ({"answer_field": ""}, "answer_field must be"),
    ({"answer": {"a": 1}}, "answer must be"),
    ({"placeholder": 3}, "placeholder must be text"),
])
def test_config_validation_refuses(bad, message):
    with pytest.raises(ConfigValidationError, match=message):
        validate_single_annotation_scheme(scheme(**bad), "annotation_schemes[0]")


def test_config_validation_accepts_a_full_scheme():
    validate_single_annotation_scheme(
        scheme(answer_field="key", answer=["1/2", "0.5"], scoring="numeric", tolerance=0.001,
               placeholder="x", virtual_keyboard="off", instructions="Simplify."),
        "annotation_schemes[0]")


def test_the_export_scores_each_answer():
    from potato.export.tabular_exporter import _add_math_input_scores
    ctx = SimpleNamespace(schemas=[scheme(answer_field="key", scoring="numeric")], config={},
                          items={"i1": {"key": "1/2"}, "i2": {"key": "3"}})
    for iid, given, want in (("i1", "0.5", 1), ("i2", "4", 0)):
        row = {}
        _add_math_input_scores(row, {"instance_id": iid,
                                     "labels": {"final": {"_data": json.dumps({"latex": given})}}}, ctx)
        assert row == {"final.correct": want}


def test_an_empty_answer_is_unanswered():
    from potato.server_utils.annotation_values import ANSWER_KEYS
    judge = ANSWER_KEYS["math_input"]
    assert judge({"latex": "x"}) and not judge({"latex": "  "}) and not judge({})


@pytest.mark.parametrize("name,sri", sorted(MATHLIVE_SRI.items()))
def test_vendored_mathlive_is_the_published_file(name, sri):
    digest = hashlib.sha256((VENDOR / name).read_bytes()).digest()
    import base64
    assert "sha256-" + base64.b64encode(digest).decode() == sri


def test_mathlive_draws_with_the_vendored_katex_fonts():
    """math-input.js points MathLive at KaTeX's fonts instead of shipping a
    second copy; every font MathLive asks for must be there."""
    js = (REPO / "potato" / "static" / "math-input.js").read_text()
    assert "/static/vendor/katex-0.18.11/fonts" in js
    fonts = REPO / "potato" / "static" / "vendor" / "katex-0.18.11" / "fonts"
    for face in ("Main-Regular", "Math-Italic", "AMS-Regular", "Size1-Regular", "Size4-Regular"):
        assert (fonts / f"KaTeX_{face}.woff2").exists(), face


@pytest.mark.parametrize("compact,braced", [
    (r"\frac12", r"\frac{1}{2}"), (r"\sqrt2", r"\sqrt{2}"), (r"\sqrt[3]x", r"\sqrt[3]{x}"),
    (r"x_i^2", r"x_{i}^{2}"), (r"\frac{x+1}2", r"\frac{x+1}{2}"), (r"\frac\pi2", r"\frac{\pi}{2}"),
    (r"\frac{\frac12}{3}", r"\frac{\frac{1}{2}}{3}"), (r"x^{y^2}", r"x^{y^{2}}"),
    (r"\left(a\right)", r"\left(a\right)"), (r"\{a\}", r"\{a\}"),
])
def test_compact_latex_is_braced(compact, braced):
    from potato.server_utils.schemas.math_input import braced_latex
    assert braced_latex(compact) == braced
    assert braced_latex(braced) == braced


def test_an_emptied_answer_is_a_blank_cell():
    """Unanswered, as the required check and the docs say; a 0 would make a
    skipped item look like a wrong one."""
    for stored in ({"latex": "", "ascii_math": ""}, {"latex": "  "}, {"ascii_math": "x"}):
        assert score_answer(scheme(answer="1"), stored) is None


@pytest.mark.parametrize("deep", [
    "{" * 600 + "x" + "}" * 600,
    "\\frac{" * 8000,
    "\\frac" * 8000,
    "x^" * 8000,
])
def test_deeply_nested_answers_score_without_crashing(deep):
    from potato.server_utils.schemas.math_input import braced_latex
    out = braced_latex(deep)
    assert isinstance(out, str)
    assert score_answer(scheme(answer="1"), {"latex": deep}) == 0


def test_one_unscorable_answer_does_not_stop_the_export(monkeypatch):
    """score_columns logs and leaves the cell out; the other rows still score."""
    from potato.export import tabular_exporter
    from potato.server_utils.schemas import math_input
    ctx = SimpleNamespace(schemas=[scheme(answer="1")], config={}, items={})
    real = math_input.score_answer

    def flaky(s, value, item=None):
        if "boom" in str(value):
            raise ValueError("boom")
        return real(s, value, item)
    monkeypatch.setattr(math_input, "score_answer", flaky)
    bad = {"instance_id": "a", "labels": {"final": {"_data": json.dumps({"latex": "boom"})}}}
    good = {"instance_id": "b", "labels": {"final": {"_data": json.dumps({"latex": "1"})}}}
    assert tabular_exporter.score_columns(bad, ctx) == {}
    assert tabular_exporter.score_columns(good, ctx) == {"final.correct": 1}


def _export(fmt, tmp_path):
    from potato.export.base import ExportContext
    from potato.export.registry import export_registry
    s = scheme(answer_field="key", scoring="numeric")
    ctx = ExportContext(config={"annotation_schemes": [s]}, annotations=[
        {"instance_id": "i1", "user_id": "u", "labels": {"final": {"_data": json.dumps({"latex": "\\frac12"})}}},
        {"instance_id": "i2", "user_id": "u", "labels": {"final": {"_data": json.dumps({"latex": "4"})}}},
    ], items={"i1": {"key": "0.5"}, "i2": {"key": "3"}}, schemas=[s], output_dir=str(tmp_path))
    result = export_registry.export(fmt, ctx, str(tmp_path))
    assert result.success, result.errors
    return result


def test_jsonl_carries_the_score(tmp_path):
    _export("jsonl", tmp_path)
    rows = [json.loads(l) for l in (tmp_path / "annotations.jsonl").read_text().splitlines()]
    assert [r["scores"] for r in rows] == [{"final.correct": 1}, {"final.correct": 0}]


def test_parquet_carries_the_score(tmp_path):
    pq = pytest.importorskip("pyarrow.parquet")
    _export("parquet", tmp_path)
    table = pq.read_table(str(tmp_path / "annotations.parquet")).to_pylist()
    assert [r["final.correct"] for r in table] == [1, 0]


def test_answer_field_cannot_be_a_field_the_page_shows():
    from potato.server_utils.config_module import _reject_shown_answer_fields
    for cfg in ({"item_properties": {"text_key": "text"}},
                {"item_properties": {}, "instance_display": {"fields": [{"key": "text"}]}}):
        with pytest.raises(ConfigValidationError, match="answer field is removed"):
            _reject_shown_answer_fields(cfg, [scheme(answer_field="text")])
    _reject_shown_answer_fields({"item_properties": {"text_key": "text"}}, [scheme(answer_field="key")])


def test_an_answer_field_no_item_has_is_warned_about(caplog):
    from potato.server_utils.schemas.math_input import check_items

    class Items:
        def __init__(self, rows): self.rows = rows
        def get_instance_ids(self): return list(self.rows)
        def get_item(self, iid): return SimpleNamespace(get_data=lambda: self.rows[iid])
    cfg = {"annotation_schemes": [scheme(answer_field="key")]}
    notes = check_items(cfg, Items({"a": {"text": "x"}, "b": {"text": "y"}}))
    assert len(notes) == 1 and "no item has the answer_field 'key'" in notes[0]
    assert check_items(cfg, Items({"a": {"text": "x"}, "b": {"key": "1"}})) == []

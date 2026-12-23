"""music_score: labelled selections of notes on a score engraved by Verovio,
which is fetched with `potato vendor fetch verovio` rather than shipped."""

import html
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from potato import vendoring
from potato.server_utils.annotation_values import value_has_answer
from potato.server_utils.config_module import (ConfigValidationError, load_and_validate_config,
                                               validate_instance_display_config,
                                               validate_single_annotation_scheme)
from potato.server_utils.schemas import music_score
from potato.server_utils.schemas.registry import schema_registry
from potato.vendoring.requirements import required_bundles

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "examples" / "advanced" / "music-score"


def scheme(**extra):
    base = {"annotation_type": "music_score", "name": "analysis", "description": "Mark phrases.",
            "labels": ["phrase", {"name": "PAC", "color": "#59a14f"}]}
    base.update(extra)
    return base


@pytest.fixture
def no_verovio(monkeypatch, tmp_path):
    monkeypatch.setenv("POTATO_VENDOR_DIR", str(tmp_path / "empty"))
    assert not vendoring.is_installed("verovio")


@pytest.fixture
def verovio(monkeypatch):
    real = vendoring.is_installed
    monkeypatch.setattr(vendoring, "is_installed", lambda name: name == "verovio" or real(name))


def _config(markup):
    raw = re.search(r'data-ms-config="([^"]*)"', markup).group(1)
    return json.loads(html.unescape(raw).replace("&#123;", "{").replace("&#125;", "}"))


# ------------------------------------------------------------------ markup

def test_renders_the_stage_palette_list_and_hidden_answer(verovio):
    markup, keys = schema_registry.generate(scheme(audio_field="audio", scale=55, comment_label="Roman numerals"))
    assert keys == []
    assert 'data-annotation-type="music_score"' in markup
    assert 'class="annotation-data-input"' in markup and 'name="analysis"' in markup
    assert 'class="ms-stage" tabindex="0" role="application"' in markup
    cfg = _config(markup)
    assert cfg["toolkit"] == "/vendor-fetched/verovio-6.5.0/dist/verovio-toolkit-wasm.js"
    assert cfg["labels"][0]["name"] == "phrase" and cfg["labels"][1] == {"name": "PAC", "color": "#59a14f"}
    assert cfg["audioField"] == "audio" and cfg["scale"] == 55
    assert cfg["commentLabel"] == "Roman numerals" and cfg["allowComment"] is True


def test_without_verovio_the_page_is_told_so(no_verovio):
    markup, _ = schema_registry.generate(scheme())
    assert _config(markup)["toolkit"] is None
    assert "potato vendor fetch verovio" in _config(markup)["texts"]["not_installed"]


def test_label_names_are_escaped(verovio):
    markup, _ = schema_registry.generate(scheme(labels=['<img src=x onerror=alert(1)>'],
                                                description="<b>x</b>"))
    assert "<img" not in markup and "<b>x" not in markup


# ------------------------------------------------------------------ config

@pytest.mark.parametrize("extra,message", [
    ({"labels": []}, "labels must be a non-empty list"),
    ({"labels": ["a", "a"]}, "labels repeats a"),
    ({"labels": [{"name": ""}]}, r"labels\[0\] needs a name"),
    ({"labels": [{"name": "a", "key": "1"}]}, r"unknown key\(s\) \['key'\]"),
    ({"labels": [{"name": "a", "color": "blue-ish"}]}, "hex colour"),
    ({"scale": 5}, "scale must be a whole number from 15 to 100"),
    ({"scale": True}, "scale must be a whole number"),
    ({"allow_comment": "yes"}, "allow_comment must be true or false"),
    ({"score_field": ""}, "score_field must be a non-empty string"),
])
def test_bad_options_are_refused(extra, message):
    with pytest.raises(ConfigValidationError, match=message):
        validate_single_annotation_scheme(scheme(**extra), "annotation_schemes[0]")


def test_one_scheme_validates_whatever_this_machine_has_fetched(no_verovio):
    validate_single_annotation_scheme(scheme(), "annotation_schemes[0]")


def test_the_whole_config_names_the_fetch_command_when_verovio_is_missing(no_verovio):
    with pytest.raises(ConfigValidationError, match=r"`potato vendor fetch verovio`"):
        validate_instance_display_config({"annotation_schemes": [scheme()]})


def test_the_whole_config_passes_once_verovio_is_installed(verovio):
    validate_instance_display_config({"annotation_schemes": [scheme()]})


def test_the_example_validates_with_verovio_and_not_without(verovio, monkeypatch):
    cfg = load_and_validate_config(str(EXAMPLE / "config.yaml"), str(REPO))
    assert cfg["annotation_schemes"][0]["annotation_type"] == "music_score"
    monkeypatch.setattr(vendoring, "is_installed", lambda name: False)
    with pytest.raises(ConfigValidationError, match="verovio"):
        load_and_validate_config(str(EXAMPLE / "config.yaml"), str(REPO))


def test_fetch_for_config_finds_verovio():
    assert required_bundles({"annotation_schemes": [scheme()]}) == ["verovio"]
    assert "verovio" not in required_bundles({"annotation_schemes": [{"annotation_type": "radio"}]})


def test_the_bundle_is_pinned_to_the_registry_tarball_and_the_release_licence():
    b = vendoring.get("verovio")
    assert (b.version, b.license) == ("6.5.0", "LGPL-3.0-only")
    assert b.tarball == "https://registry.npmjs.org/verovio/-/verovio-6.5.0.tgz"
    assert b.integrity.startswith("sha512-")
    # Only the toolkit is kept: not the Humdrum build or the ES modules.
    assert b.include == ("dist/verovio-toolkit-wasm.js",)
    assert music_score.TOOLKIT in b.include
    assert {f.dest for f in b.files} == {"COPYING", "COPYING.LESSER"}
    assert all("/version-6.5.0/" in f.url and len(f.sha256) == 64 for f in b.files)


# ------------------------------------------------------------------- items

SCORES = {
    "mei": '<?xml version="1.0"?>\n<mei xmlns="http://www.music-encoding.org/ns/mei"><music/></mei>',
    "musicxml": '<?xml version="1.0"?><!DOCTYPE score-partwise><score-partwise version="4.0"/>',
    "abc": "X:1\nT:t\nK:C\nCDEF|",
    "pae": "@clef:G-2\n@keysig:xF\n@timesig:3/4\n@data:'4CDE",
    "humdrum": "**kern\n4c\n*-",
}


@pytest.mark.parametrize("fmt", sorted(SCORES))
def test_formats_are_recognised(fmt):
    assert music_score.score_format(SCORES[fmt]) == fmt


def test_problems_name_what_is_wrong():
    assert music_score.score_problems(SCORES["abc"]) == []
    assert music_score.score_problems(None) == ["no score"]
    assert music_score.score_problems({"x": 1}) == ["the score is a dict, not text"]
    assert "Humdrum" in music_score.score_problems(SCORES["humdrum"])[0]
    assert "not recognised" in music_score.score_problems("hello there")[0]


def test_every_example_score_is_a_format_verovio_reads():
    items = json.loads((EXAMPLE / "data" / "scores.json").read_text())
    assert {music_score.score_format(i["score"]) for i in items} == {"abc", "mei", "musicxml"}


def test_check_items_warns_about_missing_and_unreadable_scores():
    data = {"a": {"score": SCORES["abc"]}, "b": {"score": "nonsense"}}
    ism = SimpleNamespace(get_instance_ids=lambda: list(data),
                          get_item=lambda iid: SimpleNamespace(get_data=lambda: data[iid]))
    notes = music_score.check_items({"annotation_schemes": [scheme()]}, ism)
    assert notes == ["music_score 'analysis', item b: not recognised as MEI, MusicXML, ABC or Plaine & Easie"]
    notes = music_score.check_items({"annotation_schemes": [scheme(score_field="other")]}, ism)
    assert notes == ["music_score 'analysis': no item has a score in 'other'"]


# ----------------------------------------------------------------- answers

@pytest.mark.parametrize("blob,answered", [
    ({"annotations": [], "next_id": 1}, False),
    ({"annotations": [{"id": "mus-1", "label": "PAC", "elements": ["n1"]}]}, True),
    ({"annotations": [{"id": "mus-1", "label": "", "elements": ["n1"]}]}, False),
    ({"annotations": [{"id": "mus-1", "label": "PAC", "elements": []}]}, False),
    ({"annotations": [], "unreadable": "verovio_could_not_read"}, True),
])
def test_what_counts_as_answered(blob, answered):
    assert music_score.answered(blob) is answered
    assert value_has_answer(json.dumps(blob), "music_score", "_data") is answered

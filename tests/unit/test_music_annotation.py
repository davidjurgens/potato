"""Music annotation: chord and key symbols, music tiers, formats and scores.

Music annotation is a tiered_annotation whose tiers carry a music_role
(potato/music). These cover what the role changes: how a tier is set up and
checked, how it exports to JAMS and lab files, how JAMS, allin1 and .beats
files import, and how agreement and a model's score are measured.
"""

import json
import os
import random

import pytest

from potato.music import formats, harte, metrics
from potato.server_utils.schemas.tiered_annotation import (
    _process_tiers, _validate_tier_structure, answer_problem,
    generate_tiered_annotation_layout,
)

SCHEME = {
    "annotation_type": "tiered_annotation", "name": "music", "description": "d",
    "source_field": "audio_url",
    "tiers": [{"name": "beats", "music_role": "beat"},
              {"name": "chords", "music_role": "chord"},
              {"name": "key", "music_role": "key"},
              {"name": "sections", "music_role": "segment"}],
}


def _point(tier, t, label):
    return {"tier": tier, "start_time": t * 1000, "end_time": t * 1000, "label": label, "value": ""}


def _span(tier, s, e, label="", value=""):
    return {"tier": tier, "start_time": s * 1000, "end_time": e * 1000, "label": label,
            "value": value}


# --------------------------------------------------------------------------
# Symbols
# --------------------------------------------------------------------------

# Shared with tests/jest/tiered-music.test.js: the page and the server must
# accept exactly the same symbols.
SYMBOLS = json.load(open(os.path.join(os.path.dirname(__file__), "..", "data", "music",
                                      "symbols.json")))
VALID_CHORDS = SYMBOLS["chord_valid"]
INVALID_CHORDS = SYMBOLS["chord_invalid"]


@pytest.mark.parametrize("symbol", VALID_CHORDS)
def test_valid_chords_pass(symbol):
    assert harte.chord_problem(symbol) is None


@pytest.mark.parametrize("symbol", INVALID_CHORDS)
def test_invalid_chords_say_why(symbol):
    assert harte.chord_problem(symbol)


def test_the_chord_grammar_agrees_with_mir_eval():
    """Every chord accepted here parses in mir_eval, and the ones refused
    here that mir_eval also refuses stay refused."""
    mir_eval = pytest.importorskip("mir_eval")
    for symbol in VALID_CHORDS + harte.CHORD_SUGGESTIONS:
        mir_eval.chord.validate_chord_label(symbol)
    for symbol in ["H", "C:foo", "c:maj", "C:maj(14)", "C:#9", "C:"]:
        with pytest.raises(mir_eval.chord.InvalidChordException):
            mir_eval.chord.validate_chord_label(symbol)


@pytest.mark.parametrize("symbol,ok", [(s, True) for s in SYMBOLS["key_valid"]]
                         + [(s, False) for s in SYMBOLS["key_invalid"]])
def test_keys(symbol, ok):
    assert (harte.key_problem(symbol) is None) is ok


def test_key_shorthand_is_spelled_out():
    assert harte.normalize_key("A:min") == "A:minor"
    assert harte.normalize_key("C:maj") == "C:major"


# --------------------------------------------------------------------------
# Tiers
# --------------------------------------------------------------------------

def test_roles_fill_in_their_defaults():
    tiers = {t["name"]: t for t in _process_tiers(SCHEME["tiers"])}
    beats = tiers["beats"]
    assert beats["point"] is True and beats["click"] is True
    assert [(l["name"], l.get("key"), l.get("accent", False)) for l in beats["labels"]] == [
        ("downbeat", "d", True), ("beat", "b", False)]
    assert tiers["chords"]["value_type"] == "text" and tiers["chords"]["value_format"] == "chord"
    assert "A:min" in tiers["chords"]["suggestions"]
    assert tiers["key"]["value_format"] == "key" and "C:major" in tiers["key"]["suggestions"]
    assert "chorus" in [l["name"] for l in tiers["sections"]["labels"]]


def test_the_config_is_not_changed_by_the_defaults():
    tiers = [{"name": "beats", "music_role": "beat", "labels": []}]
    _process_tiers(tiers)
    assert tiers[0]["labels"] == []


def test_own_labels_and_keys_are_kept():
    tiers = _process_tiers([{"name": "taps", "point": True, "click": True,
                             "labels": [{"name": "onset", "key": "o", "accent": True}]}])
    assert tiers[0]["labels"][0]["key"] == "o" and tiers[0]["labels"][0]["accent"] is True


@pytest.mark.parametrize("tier,message", [
    ({"name": "b", "music_role": "beat", "point": False}, "point: true"),
    ({"name": "c", "music_role": "chord", "value_type": "label"}, "value_type: text"),
    ({"name": "c", "music_role": "chord", "point": True}, "cannot be a point tier"),
    ({"name": "c", "music_role": "chord", "suggestions": ["C:maj", "H"]}, "suggests 'H'"),
    ({"name": "x", "music_role": "tempo"}, "music_role"),
    ({"name": "s", "click": True}, "needs a point tier"),
    ({"name": "s", "labels": [{"name": "a", "key": "a"}]}, "needs a point tier"),
    ({"name": "p", "point": True, "labels": [{"name": "a", "key": " "}]}, "one character other than"),
    ({"name": "p", "point": True, "labels": [{"name": "a", "key": ","}]}, "one character other than"),
    ({"name": "p", "point": True, "labels": [{"name": "a", "key": "a"}, {"name": "b", "key": "A"}]},
     "share the key"),
    ({"name": "p", "point": True, "labels": [{"name": "a", "accent": "yes"}]}, "accent"),
])
def test_bad_settings_are_refused(tier, message):
    with pytest.raises(ValueError, match=message):
        _process_tiers([tier])


def test_a_key_places_points_on_one_tier_only():
    tiers = _process_tiers([{"name": "beats", "music_role": "beat"},
                            {"name": "onsets", "point": True, "labels": [{"name": "o", "key": "b"}]}])
    with pytest.raises(ValueError, match="places points on both"):
        _validate_tier_structure(tiers)


def test_the_page_offers_tap_keys_click_and_shift():
    html, keys = generate_tiered_annotation_layout(SCHEME)
    assert 'id="click-music"' in html and 'id="shift-music"' in html
    assert ("d", "Place a 'downbeat' point on beats at the playhead") in keys
    assert ("b", "Place a 'beat' point on beats at the playhead") in keys


def test_a_scheme_without_point_tiers_has_no_point_controls():
    html, _ = generate_tiered_annotation_layout(
        {"annotation_type": "tiered_annotation", "name": "t", "description": "d",
         "tiers": [{"name": "words", "labels": ["w"]}]})
    assert 'id="shift-t"' not in html and 'id="click-t"' not in html


def test_a_saved_chord_or_key_must_be_a_symbol():
    good = {"annotations": {"chords": [_span("chords", 0, 2, "chords", "A:min")],
                            "key": [_span("key", 0, 2, "key", "A:min")]}}
    assert answer_problem(SCHEME, json.dumps(good)) is None
    bad = {"annotations": {"chords": [_span("chords", 0, 2, "chords", "H7")]}}
    assert "Harte" in answer_problem(SCHEME, json.dumps(bad))
    bad_key = {"annotations": {"key": [_span("key", 0, 2, "key", "C:blah")]}}
    assert "not a key" in answer_problem(SCHEME, bad_key)


# --------------------------------------------------------------------------
# Formats
# --------------------------------------------------------------------------

ANSWER = {"annotations": {
    "beats": [_point("beats", 0.4, "beat"), _point("beats", 0.9, "downbeat"),
              _point("beats", 1.4, "beat"), _point("beats", 1.9, "beat"),
              _point("beats", 2.4, "downbeat")],
    "chords": [_span("chords", 0, 2, "chords", "C:maj"), _span("chords", 2, 4, "chords", "A:min")],
    "key": [_span("key", 0, 4, "key", "C:major")],
    "sections": [_span("sections", 0, 1.5, "intro"), _span("sections", 1.5, 4, "verse")],
}}


def test_beat_positions_count_from_the_downbeat():
    events = formats.tier_events(ANSWER["annotations"], _process_tiers(SCHEME["tiers"])[0])
    assert formats.beat_positions(events) == [None, 1, 2, 3, 1]


def test_jams_has_a_namespace_per_tier():
    doc = formats.to_jams(SCHEME, ANSWER, duration=4.0, annotator="ann1", title="song",
                          identifiers={"sha256": "abc"})
    by_ns = {a["namespace"]: a for a in doc["annotations"]}
    assert set(by_ns) == {"beat", "chord", "key_mode", "segment_open"}
    assert [o["value"] for o in by_ns["beat"]["data"]] == [None, 1, 2, 3, 1]
    assert [(o["time"], o["duration"], o["value"]) for o in by_ns["chord"]["data"]] == [
        (0.0, 2.0, "C:maj"), (2.0, 2.0, "A:min")]
    assert by_ns["segment_open"]["data"][1]["value"] == "verse"
    assert by_ns["beat"]["annotation_metadata"]["annotator"] == {"name": "ann1"}
    assert doc["file_metadata"]["duration"] == 4.0
    assert doc["file_metadata"]["identifiers"] == {"sha256": "abc"}


def test_jams_round_trips():
    doc = formats.to_jams(SCHEME, ANSWER)
    back, warnings = formats.from_jams(json.loads(formats.dumps(doc)),
                                       {"beat": "beats", "chord": "chords", "key": "key",
                                        "segment": "sections"})
    assert warnings == []
    again = formats.to_jams(SCHEME, {"annotations": back})
    assert again["annotations"] == doc["annotations"]


def test_jams_dense_columns_and_extra_annotations():
    doc = {"annotations": [
        {"namespace": "chord", "data": {"time": [0, 1], "duration": [1, 1], "value": ["C", "G"],
                                        "confidence": [None, None]}},
        {"namespace": "chord", "data": []},
        {"namespace": "tag_open", "data": []},
    ]}
    out, warnings = formats.from_jams(doc, {"chord": "chords"})
    assert [a["value"] for a in out["chords"]] == ["C", "G"]
    assert len(warnings) == 2


def test_lab_files():
    tiers = {t["name"]: t for t in _process_tiers(SCHEME["tiers"])}
    assert formats.to_lab(tiers["beats"], ANSWER).splitlines() == [
        "0.4\t0", "0.9\t1", "1.4\t2", "1.9\t3", "2.4\t1"]
    assert formats.to_lab(tiers["chords"], ANSWER) == "0\t2\tC:maj\n2\t4\tA:min\n"
    back = formats.from_lab(formats.to_lab(tiers["chords"], ANSWER), tiers["chords"])
    assert [(a["start_time"], a["value"]) for a in back] == [(0, "C:maj"), (2000, "A:min")]


def test_model_outputs_import():
    allin1 = {"bpm": 120, "beats": [0.5, 1.0, 1.5], "downbeats": [0.5],
              "segments": [{"start": 0, "end": 1.2, "label": "intro"},
                           {"start": 1.2, "end": 2.0, "label": "verse"}]}
    out = formats.from_allin1(allin1, {"beat": "beats", "segment": "sections"})
    assert [a["label"] for a in out["beats"]] == ["downbeat", "beat", "beat"]
    assert [a["label"] for a in out["sections"]] == ["intro", "verse"]
    beats = formats.from_beats_file("0.5\t1\n1.0\t2\n\nbad line\n1.5\t3\n", "beats")
    assert [(a["start_time"], a["label"]) for a in beats] == [
        (500.0, "downbeat"), (1000.0, "beat"), (1500.0, "beat")]


# --------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------

def test_native_beat_f_matches_mir_eval():
    mir_eval = pytest.importorskip("mir_eval")
    import numpy as np
    rng = random.Random(7)
    for _ in range(200):
        ref = sorted(rng.uniform(0, 20) for _ in range(rng.randint(1, 30)))
        est = sorted(rng.uniform(0, 20) for _ in range(rng.randint(1, 30)))
        ours = metrics.f_measure(ref, est, 0.07)["f_measure"]
        theirs = mir_eval.onset.f_measure(np.array(ref), np.array(est), window=0.07)[0]
        assert ours == pytest.approx(theirs)


def test_f_measure_edges():
    assert metrics.f_measure([], [], 0.07)["f_measure"] is None
    assert metrics.f_measure([1.0], [], 0.07)["f_measure"] == 0.0
    assert metrics.f_measure([], [1.0], 0.07)["f_measure"] == 0.0
    # One estimate cannot match two references.
    assert metrics.match_count([1.0, 1.05], [1.02], 0.07) == 1


def _events(tier, answer):
    t = {x["name"]: x for x in _process_tiers(SCHEME["tiers"])}[tier]
    return formats.tier_events(answer["annotations"], t)


def test_identical_answers_agree_fully():
    for tier, score in metrics.compare(SCHEME, ANSWER, ANSWER).items():
        if tier == "beats":
            assert score["f_measure"] == 1.0 and score["downbeat_f_measure"] == 1.0
        if tier == "sections":
            assert score["boundary_f_0.5s"] == 1.0
        if tier == "chords":
            assert score["exact"] == 1.0
        if tier == "key":
            assert score["same_key"] == 1.0


def test_scores_with_mir_eval():
    pytest.importorskip("mir_eval")
    model = {"annotations": {
        "chords": [_span("chords", 0, 2, "chords", "C:maj7"), _span("chords", 2, 4, "chords", "C:maj")],
        "key": [_span("key", 0, 4, "key", "A:minor")],
        "sections": [_span("sections", 0, 2.5, "intro"), _span("sections", 2.5, 4, "verse")],
    }}
    scores = metrics.compare(SCHEME, ANSWER, model)
    # C:maj7 reduces to C:maj under majmin; A:min against C:maj is wrong.
    assert scores["chords"]["majmin"] == pytest.approx(0.5)
    assert scores["chords"]["exact"] == 0.0
    # Relative minor: the MIREX key score gives 0.3.
    assert scores["key"]["mirex_weighted"] == pytest.approx(0.3)
    assert scores["sections"]["boundary_f_0.5s"] == pytest.approx(2 / 3)
    assert 0 < scores["sections"]["pairwise_f"] < 1


def test_without_mir_eval_the_native_scores_remain(monkeypatch):
    monkeypatch.setattr(metrics, "_mir_eval", lambda: None)
    scores = metrics.compare(SCHEME, ANSWER, ANSWER)
    assert scores["beats"]["f_measure"] == 1.0 and "install" in scores["beats"]["note"]
    assert "majmin" not in scores["chords"]


def test_edit_counts():
    model = {"annotations": {"beats": [_point("beats", 0.43, "beat"), _point("beats", 0.9, "beat"),
                                       _point("beats", 1.4, "beat"), _point("beats", 3.0, "beat")]}}
    counts = metrics.edit_counts(SCHEME, model, ANSWER)["beats"]
    # 0.43 moved to 0.4; 0.9 relabelled downbeat; 1.4 kept; 3.0 deleted;
    # 1.9 and 2.4 added.
    assert counts == {"kept": 1, "moved": 1, "relabelled": 1, "deleted": 1, "added": 2}


# --------------------------------------------------------------------------
# Exporters and importer
# --------------------------------------------------------------------------

def _context(tmp, annotations, items, config=None):
    from potato.export.base import ExportContext
    return ExportContext(config=config or {"task_dir": str(tmp)}, annotations=annotations,
                         items=items, schemas=[SCHEME], output_dir=str(tmp))


@pytest.fixture
def out_dir():
    from tests.helpers.test_utils import create_test_directory
    return create_test_directory("music_export")


def test_jams_and_lab_exports(out_dir):
    from potato.export.music_exporter import JamsExporter, MirexLabExporter
    ctx = _context(out_dir, [{"instance_id": "s1", "user_id": "ann1",
                              "labels": {"music": {"_data": json.dumps(ANSWER)}}}],
                   {"s1": {"id": "s1", "audio_url": "https://example.org/s1.wav"}})
    result = JamsExporter().export(ctx, os.path.join(out_dir, "jams"))
    assert result.success and len(result.files_written) == 1
    doc = json.load(open(result.files_written[0]))
    assert {a["namespace"] for a in doc["annotations"]} == {"beat", "chord", "key_mode", "segment_open"}
    assert doc["file_metadata"]["identifiers"] == {"potato_instance_id": "s1"}
    labs = MirexLabExporter().export(ctx, os.path.join(out_dir, "lab"))
    assert sorted(os.path.basename(p) for p in labs.files_written) == [
        "s1_ann1_beats.lab", "s1_ann1_chords.lab", "s1_ann1_key.lab", "s1_ann1_sections.lab"]


def test_jams_records_the_audio_hash(out_dir):
    import hashlib
    from potato.export.music_exporter import JamsExporter
    media = os.path.join(out_dir, "media")
    os.makedirs(media, exist_ok=True)
    with open(os.path.join(media, "s1.wav"), "wb") as f:
        f.write(b"RIFF-not-really-audio")
    config = {"task_dir": str(out_dir), "media_directory": media}
    ctx = _context(out_dir, [{"instance_id": "s1", "user_id": "a",
                              "labels": {"music": json.dumps(ANSWER)}}],
                   {"s1": {"audio_url": "s1.wav"}}, config)
    path = JamsExporter().export(ctx, os.path.join(out_dir, "jams2")).files_written[0]
    sha = json.load(open(path))["file_metadata"]["identifiers"].get("sha256")
    assert sha == hashlib.sha256(b"RIFF-not-really-audio").hexdigest()


def test_music_eval_scores_the_model_and_the_people(out_dir):
    import csv
    from potato.export.music_exporter import MusicEvalExporter
    model = {"annotations": {"beats": [_point("beats", t + 0.02, "beat") for t in (0.4, 0.9, 1.4)]}}
    other = {"annotations": {"beats": ANSWER["annotations"]["beats"][:4]}}
    ctx = _context(out_dir, [
        {"instance_id": "s1", "user_id": "ann1", "labels": {"music": {"_data": json.dumps(ANSWER)}}},
        {"instance_id": "s1", "user_id": "ann2", "labels": {"music": {"_data": json.dumps(other)}}},
    ], {"s1": {"audio_url": "x", "predictions": {"music": model}}})
    result = MusicEvalExporter().export(ctx, os.path.join(out_dir, "eval"))
    rows = list(csv.DictReader(open(os.path.join(out_dir, "eval", "music_eval.csv"))))
    beat_f = {(r["comparison"], r["reference"]): float(r["value"]) for r in rows
              if r["tier"] == "beats" and r["metric"] == "f_measure"}
    # Model: 3 of 3 estimates within 70 ms of ann1's 5 beats.
    assert beat_f[("model_vs_human", "ann1")] == pytest.approx(2 * 1 * 0.6 / 1.6)
    assert beat_f[("human_vs_human", "ann1")] == pytest.approx(2 * 1 * 0.8 / 1.8)
    summary = json.load(open(os.path.join(out_dir, "eval", "music_eval_summary.json")))
    assert summary["music"]["beats"]["model_vs_human"]["f_measure"]["n"] == 2
    edits = list(csv.DictReader(open(os.path.join(out_dir, "eval", "music_edits.csv"))))
    assert {e["annotator"] for e in edits} == {"ann1", "ann2"}
    assert result.stats["comparisons"] == len(rows)


def test_the_importer_reads_jams_allin1_and_beats(out_dir):
    from potato.importers.projects import detect, resolve, IMPORTERS
    src = os.path.join(out_dir, "src")
    os.makedirs(src, exist_ok=True)
    json.dump(formats.to_jams(SCHEME, ANSWER, duration=4.0), open(os.path.join(src, "a.jams"), "w"))
    json.dump({"beats": [0.5, 1.0], "downbeats": [0.5], "segments": []},
              open(os.path.join(src, "b.json"), "w"))
    open(os.path.join(src, "c.beats"), "w").write("0.5\t1\n1.0\t2\n")
    open(os.path.join(src, "a.wav"), "wb").write(b"x")
    json.dump({"not": "music"}, open(os.path.join(src, "other.json"), "w"))
    assert detect(src) == "music" and resolve("jams") == "music"
    result = IMPORTERS["music"].parse_path(src)
    [scheme] = result.schemes
    assert [t["music_role"] for t in scheme["tiers"]] == ["beat", "chord", "key", "segment"]
    items = {i.instance_id: i for i in result.items}
    assert set(items) == {"a", "b", "c"}
    assert items["a"].fields["audio_url"] == "/media/a.wav" and items["a"].fields["duration"] == 4.0
    assert [x["value"] for x in items["a"].predictions["music"]["annotations"]["chords"]] == [
        "C:maj", "A:min"]
    assert items["c"].predictions["music"]["annotations"]["beats"][0]["label"] == "downbeat"
    # The imported scheme passes the tier checks.
    generate_tiered_annotation_layout(dict(scheme, description="d"))


def test_config_loading_runs_the_music_checks():
    """The checks run when the config loads, not first when a page renders."""
    from potato.server_utils.config_module import (
        ConfigValidationError, validate_single_annotation_scheme)
    validate_single_annotation_scheme(dict(SCHEME), "annotation_schemes[0]")
    bad_role = dict(SCHEME, tiers=[{"name": "c", "music_role": "chord", "value_type": "label"}])
    with pytest.raises(ConfigValidationError, match="value_type: text"):
        validate_single_annotation_scheme(bad_role, "annotation_schemes[0]")
    shared_key = dict(SCHEME, tiers=[{"name": "beats", "music_role": "beat"},
                                     {"name": "onsets", "point": True,
                                      "labels": [{"name": "o", "key": "d"}]}])
    with pytest.raises(ConfigValidationError, match="places points on both"):
        validate_single_annotation_scheme(shared_key, "annotation_schemes[0]")


# --------------------------------------------------------------------------
# Review fixes (potato-skill, 2026-12-22)
# --------------------------------------------------------------------------

def test_a_padded_chord_is_refused_on_save():
    """"C " passed a stripped check, was stored as typed, then failed every
    chord scorer."""
    for value in ("C ", " C:maj", "C\n"):
        bad = {"annotations": {"chords": [_span("chords", 0, 2, "chords", value)]}}
        assert "blank characters" in answer_problem(SCHEME, bad)


def test_the_save_error_names_the_annotation():
    bad = {"annotations": {"chords": [_span("chords", 2, 4, "chords", "Cmaj7")]}}
    assert "2.00-4.00 s" in answer_problem(SCHEME, bad)


def test_a_bad_predicted_chord_is_emptied_not_kept():
    """A model's "Cmaj7" made every save of the item fail."""
    from potato.server_utils.schemas.tiered_annotation import clean_prefill
    model = {"annotations": {"chords": [_span("chords", 0, 2, "chords", "Cmaj7"),
                                        _span("chords", 2, 4, "chords", " A:min ")],
                             "beats": [_point("beats", 0.5, "beat")]}}
    cleaned, notes = clean_prefill(SCHEME, model)
    assert [a["value"] for a in cleaned["annotations"]["chords"]] == ["", "A:min"]
    assert len(notes) == 1 and "'Cmaj7'" in notes[0]
    assert answer_problem(SCHEME, cleaned) is None
    assert model["annotations"]["chords"][0]["value"] == "Cmaj7", "the input was changed"


def test_native_f_matches_mir_eval_at_the_window_edge():
    mir_eval = pytest.importorskip("mir_eval")
    import numpy as np
    assert metrics.f_measure([1.0], [1.0700000001], 0.07)["f_measure"] == 0.0
    rng = random.Random(11)
    for _ in range(2000):
        ref = sorted({round(rng.uniform(0, 5), 2) for _ in range(rng.randint(1, 8))})
        est = sorted({round(r + rng.choice((-0.07, 0.07, 0.0, 0.08)), 2) for r in ref})
        ours = metrics.f_measure(ref, est, 0.07)["f_measure"]
        theirs = mir_eval.onset.f_measure(np.array(ref), np.array(est), window=0.07)[0]
        assert ours == pytest.approx(theirs), (ref, est)


def test_exact_chord_share_is_at_most_one():
    ref = [{"time": 0.0, "duration": 2.0, "label": "chords", "value": "C"}]
    est = ref + ref
    assert metrics.chord_scores(ref, est)["exact"] == 1.0


def test_enharmonic_keys_are_the_same_key():
    ref = [{"time": 0.0, "duration": 4.0, "label": "key", "value": "Db:major"}]
    est = [{"time": 0.0, "duration": 4.0, "label": "key", "value": "C#:maj"}]
    assert metrics.key_scores(ref, est)["same_key"] == 1.0
    assert harte.key_pitch_class("Cb") == (11, "major")


def test_an_empty_annotator_tier_is_not_scored(out_dir):
    import csv
    from potato.export.music_exporter import MusicEvalExporter
    only_beats = {"annotations": {"beats": ANSWER["annotations"]["beats"]}}
    ctx = _context(out_dir, [
        {"instance_id": "s1", "user_id": "a", "labels": {"music": json.dumps(ANSWER)}},
        {"instance_id": "s1", "user_id": "b", "labels": {"music": json.dumps(only_beats)}},
    ], {"s1": {"audio_url": "x"}})
    result = MusicEvalExporter().export(ctx, os.path.join(out_dir, "eval_empty"))
    rows = list(csv.DictReader(open(os.path.join(out_dir, "eval_empty", "music_eval.csv"))))
    assert {r["tier"] for r in rows} == {"beats"}
    assert any("left that tier empty" in w for w in result.warnings)


def test_colliding_file_names_are_kept_apart(out_dir):
    from potato.export.music_exporter import JamsExporter
    ctx = _context(out_dir, [
        {"instance_id": iid, "user_id": "u", "labels": {"music": json.dumps(ANSWER)}}
        for iid in ("a/b", "a_b")], {"a/b": {}, "a_b": {}})
    result = JamsExporter().export(ctx, os.path.join(out_dir, "collide"))
    assert len(set(result.files_written)) == 2 and all(os.path.exists(p) for p in result.files_written)
    assert result.warnings


def _write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def test_the_importer_survives_bad_files(out_dir):
    from potato.importers.projects import IMPORTERS
    src = os.path.join(out_dir, "bad_src")
    os.makedirs(src, exist_ok=True)
    _write(os.path.join(src, "list.jams"), "[]")
    _write(os.path.join(src, "nan.beats"), "nan\t1\ninf\t2\n0.5\t1\n1.0\t2\n")
    result = IMPORTERS["music"].parse_path(src)
    assert [i.instance_id for i in result.items] == ["nan"]
    beats = result.items[0].predictions["music"]["annotations"]["beats"]
    assert [b["start_time"] for b in beats] == [500.0, 1000.0]
    assert any("list.jams" in w for w in result.warnings)
    json.loads(json.dumps(beats, allow_nan=False))


def test_the_importer_refuses_files_with_no_music_tiers(out_dir):
    from potato.importers.projects import IMPORTERS
    src = os.path.join(out_dir, "tempo_src")
    os.makedirs(src, exist_ok=True)
    _write(os.path.join(src, "t.jams"), json.dumps(
        {"annotations": [{"namespace": "tempo", "data": [{"time": 0, "duration": 1, "value": 120}]}]}))
    with pytest.raises(ValueError, match="no beat, chord, key or section"):
        IMPORTERS["music"].parse_path(src)


def test_files_of_one_recording_merge_with_jams_first(out_dir):
    from potato.importers.projects import IMPORTERS
    src = os.path.join(out_dir, "merge_src")
    os.makedirs(src, exist_ok=True)
    _write(os.path.join(src, "a.jams"), formats.dumps(formats.to_jams(SCHEME, ANSWER)))
    _write(os.path.join(src, "a.beats"), "9.0\t1\n")
    result = IMPORTERS["music"].parse_path(src)
    [item] = result.items
    anns = item.predictions["music"]["annotations"]
    assert len(anns["beats"]) == 5 and [c["value"] for c in anns["chords"]] == ["C:maj", "A:min"]
    assert any("a.beats" in w for w in result.warnings)


def test_file_names_stay_distinct_when_a_suffix_is_taken():
    from potato.export.music_exporter import _Names
    names = _Names()
    first = names(".jams", "a_b", "u")
    first_suffix = "a_b_u-" + __import__("hashlib").sha1("a/b\x00u".encode()).hexdigest()[:8]
    second = names(".jams", "a_b", first_suffix[len("a_b_"):])
    third = names(".jams", "a/b", "u")
    assert len({first, second, third}) == 3
    # Case-only differences are one file on macOS.
    assert names(".jams", "A", "u").lower() != names(".jams", "a", "u").lower()
    # The same item and annotator keep their name.
    assert names(".jams", "a_b", "u") == first


def test_music_eval_finds_write_back_predictions(out_dir):
    """With write-back publishing predictions and no pre_annotation block,
    the page reads model_training.writeback.field; music_eval read
    pre_annotation.field and found no model output."""
    import csv
    from potato.export.music_exporter import MusicEvalExporter
    model = {"annotations": {"beats": ANSWER["annotations"]["beats"]}}
    config = {"task_dir": str(out_dir),
              "model_training": {"enabled": True, "writeback": {"schemas": ["music"], "field": "model_out"}}}
    ctx = _context(out_dir, [{"instance_id": "s1", "user_id": "a",
                              "labels": {"music": json.dumps(ANSWER)}}],
                   {"s1": {"audio_url": "x", "model_out": {"music": model}}}, config)
    MusicEvalExporter().export(ctx, os.path.join(out_dir, "eval_wb"))
    rows = list(csv.DictReader(open(os.path.join(out_dir, "eval_wb", "music_eval.csv"))))
    assert any(r["comparison"] == "model_vs_human" for r in rows)

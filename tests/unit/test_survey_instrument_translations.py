"""Published translations of survey instruments, chosen per phase with
`instrument_language`.

A translation is its own file with its own licence and verification. The
phase names the language; an instrument without that translation is a
config error rather than a silent fallback to English, which would show a
participant a mix of languages.
"""

import pytest

from potato import survey_instruments as si
from potato.server_utils.config_module import (ConfigValidationError, _validate_phase_instruments,
                                               instrument_language_notes)


@pytest.fixture(autouse=True)
def fresh_cache():
    si.clear_cache()
    yield
    si.clear_cache()


def phases(**phase):
    return {"phases": {"order": ["pre"], "pre": {"type": "prestudy", **phase}}}


# ------------------------------------------------------------------ loader

@pytest.mark.parametrize("asked,got", [
    (None, "en"), ("en", "en"), ("en-US", "en"), ("en_GB", "en"), ("de", "de"), ("DE", "de"),
    ("pt", "pt-PT"), ("pt_pt", "pt-PT"), ("ja", "ja"),
])
def test_language_tags_resolve(asked, got):
    assert si.resolve_language("tipi", asked) == got


def test_a_region_must_match_exactly():
    with pytest.raises(ValueError, match="no 'pt-BR' translation; its languages are en, de, it, ja, pt-PT, ru"):
        si.resolve_language("tipi", "pt-BR")


def test_a_script_is_found_from_the_bare_language():
    assert si.resolve_language("who-5", "zh") == "zh-Hans"
    assert si.resolve_language("mfq-2", "ar") == "ar"


def test_an_instrument_without_translations_has_only_english():
    assert si.available_languages("phq-9") == ["en"]
    with pytest.raises(ValueError, match="no 'de' translation"):
        si.resolve_language("phq-9", "de")


def test_the_translation_is_loaded_and_cached_apart_from_the_base():
    de = si.get_instrument_questions("tipi", "de")
    en = si.get_instrument_questions("tipi")
    assert de[0]["description"].startswith("Ich sehe mich selbst als")
    assert en[0]["description"] == "I see myself as: Extraverted, enthusiastic"
    assert [q["name"] for q in de] == [q["name"] for q in en]
    assert si.get_instrument("tipi", "de")["language"] == "de"
    assert "language" not in si.get_instrument("tipi")


# ------------------------------------------------------------------ config

def test_a_phase_with_a_translation_validates():
    _validate_phase_instruments({"type": "prestudy", "instruments": ["tipi", "who-5"],
                                 "instrument_language": "ja"}, "pre")


def test_a_missing_translation_is_an_error_not_a_fallback():
    with pytest.raises(ConfigValidationError, match=r"Phase pre: instrument 'phq-9' has no 'de' translation"):
        _validate_phase_instruments({"type": "prestudy", "instruments": ["tipi", "phq-9"],
                                     "instrument_language": "de"}, "pre")


@pytest.mark.parametrize("bad", ["", 3, ["de"]])
def test_instrument_language_must_be_a_tag(bad):
    with pytest.raises(ConfigValidationError, match="instrument_language' must be a language tag"):
        _validate_phase_instruments({"type": "prestudy", "instrument": "tipi",
                                     "instrument_language": bad}, "pre")


def test_notes_offer_the_translation_that_matches_the_page():
    notes = instrument_language_notes({"ui_language": "de", **phases(instrument="tipi")})
    assert notes == ["Survey instrument 'tipi' has a de translation, and the page is in de; "
                     "set instrument_language: de on its phase to use it."]


def test_notes_name_a_page_and_questions_in_different_languages():
    notes = instrument_language_notes(phases(instrument="mfq-2", instrument_language="ar"))
    assert notes == ["Survey instrument 'mfq-2' is in ar, but the page (its buttons, and the text "
                     "direction) is in en; set ui_language: ar to match."]
    assert instrument_language_notes({"ui_language": "ar",
                                      **phases(instrument="mfq-2", instrument_language="ar")}) == []
    assert instrument_language_notes({"ui_language": {"_base": "pt"},
                                      **phases(instrument="tipi", instrument_language="pt")}) == []


def test_an_english_study_gets_no_language_notes():
    assert instrument_language_notes(phases(instruments=["tipi", "phq-9"])) == []


def test_licence_notes_read_the_translation_not_the_base():
    """TIPI is free; its Russian translation is printed in a journal article
    with no reuse terms, and WHO-5 translations are non-commercial."""
    assert si.licence_notes(phases(instrument="tipi")) == []
    notes = si.licence_notes(phases(instruments=["tipi", "who-5"], instrument_language="ru"))
    assert len(notes) == 2
    assert notes[0].startswith("Survey instrument 'tipi, ru translation'") and "no established licence" in notes[0]
    assert notes[1].startswith("Survey instrument 'who-5, ru translation'") and "non-commercial" in notes[1]


# ---------------------------------------------------------- the phase page

def test_the_page_shows_the_instructions_first_in_the_phase_language():
    """The instructions were never shown: only the questions reached the page,
    so a TIPI respondent never read "rate the pair of traits, even if one
    applies more strongly"."""
    page = si.instrument_page_schemes("tipi", "de")
    assert page[0]["annotation_type"] == "pure_display"
    assert page[0]["name"] == "tipi_instructions"
    assert page[0]["labels"] == [si.get_instrument("tipi", "de")["instructions"]]
    assert page[0]["labels"][0].startswith("Im Folgenden finden Sie")
    assert page[1:] == si.get_instrument_questions("tipi", "de")


def test_the_instructions_block_does_not_take_a_question_name():
    page = si.instrument_page_schemes("mfq")
    names = [q["name"] for q in page]
    assert len(names) == len(set(names))
    assert names[0] == "mfq_instructions" and "mfq_part2_instructions" in names


def test_the_instructions_block_spans_the_row():
    from potato.server_utils.schemas.identifier_utils import generate_layout_attributes
    block = si.instrument_page_schemes("who-5", "de")[0]
    assert block["layout"] == {"columns": "full"}
    assert 'data-grid-columns="full"' in generate_layout_attributes(block)
    # A number is still clamped, and anything else is one column.
    assert 'data-grid-columns="6"' in generate_layout_attributes({"layout": {"columns": 9}})
    assert 'data-grid-columns="1"' in generate_layout_attributes({"layout": {"columns": "wide"}})
    assert 'data-grid-columns="1"' in generate_layout_attributes({"layout": {"columns": True}})


# ------------------------------------------- through the real validators

def _project(name, phase):
    """The usual layout: top-level annotation_schemes and a survey phase."""
    from pathlib import Path

    import yaml

    from tests.helpers.test_utils import create_test_directory
    tmp_path = Path(create_test_directory(name))
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "items.json").write_text('[{"id": "1", "text": "a"}]')
    cfg = {"annotation_task_name": "t", "task_dir": ".", "output_annotation_dir": "out",
           "data_files": ["data/items.json"], "item_properties": {"id_key": "id", "text_key": "text"},
           "user_config": {"allow_all_users": True},
           "annotation_schemes": [{"annotation_type": "radio", "name": "ok", "description": "d",
                                   "labels": ["a", "b"]}],
           "phases": {"order": ["pre", "annotation"], "pre": {"type": "prestudy", **phase}}}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(cfg))
    return tmp_path, path, cfg


def test_validate_catches_a_missing_translation_beside_top_level_schemes():
    """`potato validate` said OK and `potato start` refused: the phase checks
    ran only for configs without top-level annotation_schemes."""
    from potato.server_utils.config_module import validate_yaml_structure
    from potato.validate_cli import validate_config_file
    tmp_path, path, cfg = _project("instr_lang_missing", {"instruments": ["tipi", "phq-9"], "instrument_language": "de"})
    with pytest.raises(ConfigValidationError, match="instrument 'phq-9' has no 'de' translation"):
        validate_yaml_structure(cfg, str(tmp_path), str(tmp_path))
    report = validate_config_file(str(path))
    assert any("phq-9" in e and "'de'" in e for e in report.errors), report.errors


def test_validate_catches_an_unknown_instrument_beside_top_level_schemes():
    from potato.server_utils.config_module import validate_yaml_structure
    tmp_path, _path, cfg = _project("instr_unknown", {"instrument": "no-such-scale"})
    with pytest.raises(ConfigValidationError, match="Unknown instrument 'no-such-scale'"):
        validate_yaml_structure(cfg, str(tmp_path), str(tmp_path))


def test_a_good_translation_beside_top_level_schemes_validates():
    from potato.validate_cli import validate_config_file
    _dir, path, _cfg = _project("instr_lang_ok", {"instruments": ["tipi", "who-5"], "instrument_language": "en-US"})
    assert validate_config_file(str(path)).errors == []

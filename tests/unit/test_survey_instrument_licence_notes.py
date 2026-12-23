"""A config that uses a licence-restricted survey instrument is told so.

GHQ-12 is sold by GL Assessment, the PSS needs (free) permission through
MAPI, and the WHO-5, BFI-2 and SWLS are non-commercial only. Nothing said
so: the library shipped them beside the PHQ-9 with no hint that their terms
differ. `licence_notes` names each restricted instrument a config uses;
`potato validate` reports them as notes, which never fail `--strict`, since a
study may already hold the permission.
"""

import os
import shutil

from potato.survey_instruments import config_instrument_ids, licence_notes


def config(*phases):
    return {"phases": {"order": [p[0] for p in phases], **{name: body for name, body in phases}}}


def test_restricted_instruments_are_named_with_their_terms():
    notes = licence_notes(config(("pre", {"type": "prestudy", "instrument": "ghq-12"}),
                                 ("post", {"type": "poststudy", "instruments": ["phq-9", "pss-10", "who-5"]})))
    text = " ".join(notes)
    assert len(notes) == 3
    assert "'ghq-12'" in text and "proprietary" in text and "gl-assessment" in text
    assert "'pss-10'" in text and "owner's permission" in text
    assert "'who-5'" in text and "non-commercial" in text
    assert "phq-9" not in text           # free to reproduce


def test_free_and_public_domain_terms_are_not_flagged():
    assert licence_notes(config(("pre", {"type": "prestudy", "instruments": ["phq-9", "tipi", "rse"]}))) == []


def test_unknown_terms_are_flagged_as_unestablished():
    """No statement of terms is not permission: PANAS is (c) APA."""
    notes = licence_notes(config(("pre", {"type": "prestudy", "instrument": "panas"})))
    assert len(notes) == 1 and "no established licence" in notes[0]


def test_ids_are_collected_from_list_phases_without_duplicates():
    cfg = {"phases": [{"name": "a", "instrument": "swls"}, {"name": "b", "instruments": ["swls", "gad-7"]}]}
    assert config_instrument_ids(cfg) == ["swls", "gad-7"]


def test_a_config_without_instruments_has_no_notes():
    assert licence_notes({"phases": {"order": ["annotation"], "annotation": {"type": "annotation"}}}) == []
    assert licence_notes({}) == []


def test_validate_reports_notes_and_strict_still_passes(tmp_path):
    from potato.validate_cli import validate_config_file
    src = os.path.join(os.path.dirname(__file__), "..", "..", "examples", "classification", "survey-demo")
    dest = tmp_path / "survey-demo"
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("annotation_output", "project.sqlite*"))
    report = validate_config_file(str(dest / "config.yaml"))
    assert report.ok, report.errors
    assert any("'swls'" in n for n in report.notes)
    assert any("'pss-10'" in n for n in report.notes)
    assert not [w for w in report.other_warnings if "Survey instrument" in w]


def test_notes_already_printed_are_not_repeated():
    """Deprecation notes reach a terminal on stderr; the text report must not
    print them a second time under NOTES. The JSON report keeps them all."""
    from potato.validate_cli import ValidationReport, _format_human
    report = ValidationReport(config_file="c.yaml", ok=True)
    report.notes = ["`pre_annotation` is deprecated", "Survey instrument 'swls' ..."]
    report.printed_notes = ["`pre_annotation` is deprecated"]
    text = _format_human(report)
    assert "Survey instrument 'swls'" in text
    assert "pre_annotation" not in text
    assert report.to_dict()["notes"] == report.notes

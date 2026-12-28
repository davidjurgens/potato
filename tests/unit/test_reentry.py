"""server_utils/reentry.py: what is kept when a finished annotator goes back
to annotating, and how an export marks their answers."""

import copy

from potato.server_utils.reentry import (
    after_poststudy_status, answer_fingerprint, note_poststudy_page_left,
    passed_poststudy_page, record_reentry)


def _label(schema, name, value):
    return [{"schema": schema, "name": name}, value]


def _state(**items):
    """A stored user state with these label answers, {iid: [entry, ...]}."""
    return {"instance_id_to_label_to_value": dict(items), "flow_record": {}}


class _UserState:
    """What record_reentry reads: a flow record, where the annotator is, and
    the stored form."""

    def __init__(self, stored, phase="done", page=None):
        self.stored = stored
        self.flow_record = stored["flow_record"]
        self.phase, self.page = phase, page

    def get_current_phase_and_page(self):
        return self.phase, self.page

    def to_json(self):
        return self.stored


class TestFingerprint:
    def test_the_order_entries_were_written_in_does_not_count(self):
        a, b = _label("m", "calm", "calm"), _label("topic", "x", "x")
        assert (answer_fingerprint(_state(i=[a, b]), "i")
                == answer_fingerprint(_state(i=[b, a]), "i"))

    def test_a_changed_value_does(self):
        assert (answer_fingerprint(_state(i=[_label("m", "calm", "calm")]), "i")
                != answer_fingerprint(_state(i=[_label("m", "upset", "upset")]), "i"))

    def test_the_order_inside_an_entry_does(self):
        """A polygon's points in another order are another polygon."""
        one = {"instance_id_to_span_to_value": {"i": [[{"points": [[0, 0], [1, 0], [1, 1]]}, 1]]}}
        two = {"instance_id_to_span_to_value": {"i": [[{"points": [[1, 1], [1, 0], [0, 0]]}, 1]]}}
        assert answer_fingerprint(one, "i") != answer_fingerprint(two, "i")

    def test_every_answer_store_counts(self):
        base = _state(i=[_label("m", "calm", "calm")])
        for store in ("instance_id_to_span_to_value", "instance_id_to_link_to_value",
                      "instance_id_to_event_to_value", "instance_id_to_nothing"):
            other = copy.deepcopy(base)
            other[store] = {"i": ["something"]}
            assert answer_fingerprint(other, "i") != answer_fingerprint(base, "i"), store

    def test_no_answer_has_no_fingerprint(self):
        assert answer_fingerprint(_state(), "i") is None


class TestRecordReentry:
    def test_a_study_without_post_study_pages_marks_nothing(self):
        user = _UserState(_state(first=[_label("m", "calm", "calm")]))
        record_reentry(user, [])
        assert user.flow_record["reentries"][0]["after_poststudy"] is False
        assert "answers_at_poststudy_return" not in user.flow_record
        assert after_poststudy_status(user.stored, "later") == ""

    def test_the_answers_at_the_first_return_are_the_baseline(self):
        stored = _state(first=[_label("m", "calm", "calm")])
        user = _UserState(stored)
        record_reentry(user, ["exit_survey"])
        assert passed_poststudy_page(user, "poststudy", "exit_survey")
        assert not passed_poststudy_page(user, "poststudy", "another")
        assert not passed_poststudy_page(user, "prestudy", "exit_survey")

        stored["instance_id_to_label_to_value"]["later"] = [_label("m", "calm", "calm")]
        assert after_poststudy_status(stored, "first") == "no"
        assert after_poststudy_status(stored, "later") == "new"

        # A second return does not move the baseline.
        record_reentry(user, ["exit_survey"])
        assert after_poststudy_status(stored, "later") == "new"
        assert len(user.flow_record["reentries"]) == 2
        assert user.flow_record["poststudy_pages_passed"] == ["exit_survey"]

        stored["instance_id_to_label_to_value"]["first"] = [_label("m", "upset", "upset")]
        assert after_poststudy_status(stored, "first") == "revised"

    def test_phase_page_answers_are_not_items(self):
        stored = _state(**{"__phase_page__": [_label("how", "fine", "fine")],
                           "first": [_label("m", "calm", "calm")]})
        user = _UserState(stored)
        record_reentry(user, ["exit_survey"])
        assert set(user.flow_record["answers_at_poststudy_return"]) == {"first"}

    def test_an_item_whose_answer_was_emptied_counts_as_new(self):
        """Deleting an item's last span leaves an empty store entry. Its first
        real answer after the return is new, not revised."""
        stored = _state(first=[_label("m", "calm", "calm")])
        stored["instance_id_to_span_to_value"] = {"second": {}}
        user = _UserState(stored)
        record_reentry(user, ["exit_survey"])
        assert "second" not in user.flow_record["answers_at_poststudy_return"]
        assert after_poststudy_status(stored, "second") == ""   # still no answer

        stored["instance_id_to_span_to_value"]["second"] = [[{"name": "x"}, 1]]
        assert after_poststudy_status(stored, "second") == "new"


class TestRecordedPages:
    def test_the_pages_left_are_recorded_once(self):
        user = _UserState(_state())
        assert note_poststudy_page_left(user, "poststudy", "exit_survey")
        assert not note_poststudy_page_left(user, "poststudy", "exit_survey")
        assert not note_poststudy_page_left(user, "annotation", "page")
        assert not note_poststudy_page_left(user, "poststudy", None)
        assert user.flow_record["poststudy_pages_seen"] == ["exit_survey"]

    def test_recorded_pages_win_over_the_inferred_ones(self):
        """A page added to the config after they finished was never seen,
        so it is shown to them when they finish again."""
        user = _UserState(_state(first=[_label("m", "calm", "calm")]))
        note_poststudy_page_left(user, "poststudy", "exit_survey")
        record_reentry(user, ["exit_survey", "added_later"])
        assert user.flow_record["poststudy_pages_passed"] == ["exit_survey"]

    def test_a_state_without_recorded_pages_uses_the_inferred_ones(self):
        user = _UserState(_state(first=[_label("m", "calm", "calm")]))
        record_reentry(user, ["exit_survey"])
        assert user.flow_record["poststudy_pages_passed"] == ["exit_survey"]

    def test_going_back_from_a_post_study_page_marks_but_does_not_pass(self):
        """Back out of the post-study pages: they will go through them
        again, and what they answer meanwhile is marked."""
        stored = _state(first=[_label("m", "calm", "calm")])
        user = _UserState(stored, phase="poststudy", page="exit_survey")
        record_reentry(user, ["ignored"], finished=False)
        assert "poststudy_pages_passed" not in user.flow_record
        assert user.flow_record["reentries"][0]["from"] == "poststudy"
        assert user.flow_record["reentries"][0]["after_poststudy"] is True
        stored["instance_id_to_label_to_value"]["first"] = [_label("m", "upset", "upset")]
        assert after_poststudy_status(stored, "first") == "revised"


class TestCalibrationRecall:
    """calibration._recall moves the phase itself, not through rework.reopen."""

    def _recall(self, phase, page=None):
        from unittest.mock import MagicMock
        from potato.calibration import _recall
        from potato.phase import UserPhase
        from potato.user_state_management import InMemoryUserState
        user = InMemoryUserState("ann")
        user.advance_to_phase(phase, page)
        usm = MagicMock()
        usm.get_user_state.return_value = user
        usm.poststudy_pages_shown.return_value = ["exit_survey"]
        _recall(usm, "ann")
        assert user.get_phase() == UserPhase.TRAINING
        return user

    def test_a_finished_annotator_does_not_see_the_pages_again(self):
        from potato.phase import UserPhase
        rec = self._recall(UserPhase.DONE).flow_record
        assert rec["poststudy_pages_passed"] == ["exit_survey"]
        assert isinstance(rec["answers_at_poststudy_return"], dict)

    def test_one_recalled_from_a_post_study_page_goes_through_them_again(self):
        from potato.phase import UserPhase
        rec = self._recall(UserPhase.POSTSTUDY, "exit_survey").flow_record
        assert "poststudy_pages_passed" not in rec
        assert rec["reentries"][0]["after_poststudy"] is True

    def test_an_annotator_still_annotating_is_not_a_return(self):
        from potato.phase import UserPhase
        assert "reentries" not in self._recall(UserPhase.ANNOTATION).flow_record


class TestSpanTables:
    """Spans join back to the annotation rows on instance_id and user_id, so
    the span tables carry the mark too."""

    ANN = [{"instance_id": "i", "user_id": "ann", "_after_poststudy": "new",
            "spans": {"ents": [{"start": 0, "end": 1, "name": "X", "text": "h"}]}},
           {"instance_id": "j", "user_id": "bob",
            "spans": {"ents": [{"start": 0, "end": 1, "name": "X", "text": "h"}]}}]

    def test_parquet(self):
        from potato.export.parquet_exporter import ParquetExporter
        rows = ParquetExporter()._build_span_rows(self.ANN)
        assert [r["after_poststudy"] for r in rows] == ["new", ""]

    def test_huggingface(self):
        from potato.export.huggingface_exporter import HuggingFaceExporter
        rows = HuggingFaceExporter()._build_span_rows(self.ANN)
        assert [r["after_poststudy"] for r in rows] == ["new", ""]

    def test_no_column_when_nobody_came_back(self):
        from potato.export.parquet_exporter import ParquetExporter
        rows = ParquetExporter()._build_span_rows(self.ANN[1:])
        assert "after_poststudy" not in rows[0]

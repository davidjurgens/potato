"""
Drawn regions under a codebook-backed image_annotation scheme are codings.

The scheme saves every region as one JSON value under a `_data` label, so
the codebook's link tracking (counts, merge, split, rename) read the label
name `_data` and never saw the codes drawn. These pin the region labels
being read, and a rename reaching inside the JSON.
"""

import json

from potato.codebook.saved_labels import _rename_in_state, saved_code_names
from potato.item_state_management import Label

REGIONS = [{"id": "r1", "type": "bbox", "label": "deer", "coordinates": {"x": 0.1}},
           {"id": "r2", "type": "bbox", "label": "fox", "coordinates": {"x": 0.5}}]


class _State:
    def __init__(self, labels):
        self.labels = labels

    def get_label_annotations(self, iid):
        return self.labels

    def get_span_annotations(self, iid):
        return {}


def test_region_labels_are_the_saved_codes():
    state = _State({Label("boxes", "_data"): json.dumps(REGIONS)})
    assert saved_code_names(state, "p1", {"boxes"}) == {"deer", "fox"}


def test_other_schemes_and_plain_labels_are_unchanged():
    state = _State({Label("boxes", "_data"): json.dumps(REGIONS),
                    Label("themes", "cost"): "cost"})
    assert saved_code_names(state, "p1", {"themes"}) == {"cost"}


def test_a_rename_rewrites_the_region_label():
    state = _State({Label("boxes", "_data"): json.dumps(REGIONS)})
    assert _rename_in_state(state, "p1", {"boxes"}, "deer", "white-tailed deer")
    saved = json.loads(state.labels[Label("boxes", "_data")])
    assert [r["label"] for r in saved] == ["white-tailed deer", "fox"]
    assert saved[0]["coordinates"] == {"x": 0.1}
    assert not _rename_in_state(state, "p1", {"boxes"}, "deer", "x")

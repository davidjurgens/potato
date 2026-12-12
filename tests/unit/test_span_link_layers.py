"""
A span_link between spans of two span schemes (layers).

The link UI already lets an annotator link an entity in one span scheme to a
claim in another. Agreement kept only spans of the link scheme's
``span_schema``, so every cross-layer link lost an end and dropped out of
the score. ``span_schemas`` declares the extra layers; such links are then
scored like any other. An undeclared layer is still ignored.
"""

from unittest.mock import patch

import pytest

from potato.item_state_management import SpanAnnotation, SpanLink
from potato.server_utils.iaa.links import gather_links, link_report


class _State:
    def __init__(self, spans, links):
        self._spans, self._links = spans, links

    def get_span_annotations(self, iid):
        return {s: s.name for s in self._spans}

    def get_link_annotations(self, iid):
        return {l.get_id(): l for l in self._links}

    def get_event_annotations(self, iid):
        return {}


def _coder(suffix):
    person = SpanAnnotation("entities", "PER", "PER", 0, 5, id=f"p{suffix}")
    claim = SpanAnnotation("claims", "CLAIM", "CLAIM", 10, 30, id=f"c{suffix}")
    link = SpanLink("rel", "asserts", [f"p{suffix}", f"c{suffix}"], direction="directed",
                    id=f"l{suffix}")
    return _State([person, claim], [link])


SCHEME = {"name": "rel", "annotation_type": "span_link", "span_schema": "entities",
          "link_types": [{"name": "asserts", "directed": True}]}


def _rows(scheme):
    with patch("potato.server_utils.iaa.dispatcher._saved_item", return_value=True):
        return gather_links(["i1"], {"a": _coder("a"), "b": _coder("b")}, scheme, "relation")


def test_a_declared_layer_keeps_cross_layer_links():
    rows = _rows(dict(SCHEME, span_schemas=["claims"]))
    assert rows["i1"]["a"]["links"] and rows["i1"]["b"]["links"]
    report = link_report(rows, "relation")
    assert report["link_f1"] == pytest.approx(1.0)


def test_without_the_declaration_the_link_has_no_far_end():
    rows = _rows(SCHEME)
    assert not rows.get("i1", {}).get("a", {}).get("links")


def test_span_schemas_must_name_span_schemes():
    from potato.server_utils.config_module import (ConfigValidationError,
                                                   _validate_span_link_layers)
    base = {"annotation_schemes": [
        {"name": "entities", "annotation_type": "span"},
        {"name": "claims", "annotation_type": "span"},
        {"name": "mood", "annotation_type": "radio"},
        dict(SCHEME, span_schemas=["claims"])]}
    _validate_span_link_layers(base)
    for bad, says in ((["mood"], "a radio scheme"), (["nope"], "not schemes in this config"),
                      ("claims", "must be a list"), ([1], "must be a list"),
                      ([], "is empty")):
        cfg = {"annotation_schemes": base["annotation_schemes"][:3]
               + [dict(SCHEME, span_schemas=bad)]}
        with pytest.raises(ConfigValidationError, match=says):
            _validate_span_link_layers(cfg)

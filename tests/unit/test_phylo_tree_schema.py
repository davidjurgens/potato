"""phylo_tree: label the branches of a Newick tree.

phylotree.js draws it (vendored with underscore, pinned below); the answer is
one JSON blob with the labels and the tree written out with them.
"""

import base64
import hashlib
import html as html_mod
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.phylo_tree import check_items, label_list
from potato.server_utils.schemas.registry import schema_registry

REPO = Path(__file__).resolve().parents[2]
VENDOR = REPO / "potato" / "static" / "vendor"
#: SHA-256 of the vendored files, as jsDelivr publishes them.
SRI = {
    "phylotree-2.7.0/phylotree.min.js": "sha256-mY6kZ2+i2ag9BvQqZ0HWY3EPaZlXhMZiwTByq/hoMIE=",
    "phylotree-2.7.0/phylotree.css": "sha256-OMGYTWHSt3pK8AhnFhc18bkINhqrWz0+srfAkIi1Jdg=",
    "phylotree-2.7.0/phylotree-menus.css": "sha256-mEbxUGwCIa8WHKvs2+VrtZaEMzqdyslH+bquyhs5CMc=",
    "phylotree-2.7.0/LICENSE": "sha256-h45oMf2a4kev6hw5uNIe6kfVSGfTJ1Cxu4tDBREVR/s=",
    "underscore-1.13.9/underscore-umd-min.js": "sha256-UwtAlViMe6GWrAlvttt5shTwJ/1z4RD6kd4pFjMK1J0=",
    "underscore-1.13.9/LICENSE": "sha256-kpBftU9dFoon5tXcfCGXAgrdEYQr5McGidCEuuO/43o=",
}


def scheme(**extra):
    base = {"annotation_type": "phylo_tree", "name": "branches", "description": "Label the branches.",
            "branch_labels": ["Foreground", "Background"]}
    base.update(extra)
    return base


def config_of(markup):
    raw = markup.split('data-pt-config="', 1)[1].split('"', 1)[0]
    return json.loads(html_mod.unescape(raw).replace("&#123;", "{").replace("&#125;", "}"))


def test_renders_the_stage_list_and_hidden_answer():
    markup, keys = schema_registry.generate(scheme(tree_layout="radial", show_branch_lengths=False))
    assert 'data-annotation-type="phylo_tree"' in markup
    assert 'class="annotation-data-input"' in markup and 'name="branches"' in markup
    cfg = config_of(markup)
    assert [l["name"] for l in cfg["labels"]] == ["Foreground", "Background"]
    assert cfg["radial"] is True and cfg["branchLengths"] is False and cfg["treeField"] == "tree"
    assert keys == []


def test_labels_get_colours():
    labels = label_list(["a", {"name": "b", "color": "#123456"}])
    assert labels[0]["color"].startswith("#") and labels[1]["color"] == "#123456"


@pytest.mark.parametrize("bad,message", [
    ({"branch_labels": []}, "non-empty list"),
    ({"branch_labels": ["A", "A"]}, "names a label twice"),
    ({"branch_labels": ["Fore ground"]}, "cannot contain spaces"),
    ({"branch_labels": ["Fg{1}"]}, "cannot contain spaces"),
    ({"branch_labels": ["a:b"]}, "cannot contain spaces"),
    ({"branch_labels": [{"name": "A", "colour": "red"}]}, "unknown key"),
    ({"tree_layout": "circular"}, "tree_layout must be one of"),
    ({"align_tips": "yes"}, "true or false"),
    ({"tree_field": ""}, "must be a field name"),
    ({"height": 100}, "height must be"),
])
def test_config_validation_refuses(bad, message):
    with pytest.raises(ConfigValidationError, match=message):
        validate_single_annotation_scheme(scheme(**bad), "annotation_schemes[0]")


def test_branch_labels_are_required():
    s = scheme()
    s.pop("branch_labels")
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme(s, "annotation_schemes[0]")


class Items:
    def __init__(self, rows):
        self.rows = rows

    def get_instance_ids(self):
        return list(self.rows)

    def get_item(self, iid):
        return SimpleNamespace(get_data=lambda: self.rows[iid])


def test_a_tree_field_no_item_fills_is_warned_about():
    cfg = {"annotation_schemes": [scheme()]}
    notes = check_items(cfg, Items({"a": {"text": "x"}}))
    assert len(notes) == 1 and "no item has a Newick string in 'tree'" in notes[0]
    assert check_items(cfg, Items({"a": {"tree": "(A,B);"}})) == []


def test_boot_names_trees_the_page_will_refuse_or_change():
    cfg = {"annotation_schemes": [scheme()]}
    notes = " | ".join(check_items(cfg, Items({
        "one": {"tree": "(A:0.1);"}, "bad": {"tree": "((A,B);"}, "dup": {"tree": "((A,A),(B,C));"},
        "nhx": {"tree": "(A[&&NHX:S=x],B);"}, "ok": {"tree": "(A,B);"}})))
    for part in ("item one: fewer than two tips", "item bad: could not be read: unbalanced",
                 "item dup: repeated tip names (A)", "item nhx: [...] comments"):
        assert part in notes, (part, notes)
    assert "item ok" not in notes


@pytest.mark.parametrize("newick,tips", [
    ("((A:1,A:1):1,(B:1,B:1):1,C:1);", ["A", "A", "B", "B", "C"]),
    ("('Homo sapiens':1,'O''Brien','x,y'):0;", ["Homo sapiens", "O'Brien", "x,y"]),
    ("((A{Foreground}:1,B)95:1,C)root;", ["A", "B", "C"]),
    ("(A[&&NHX:S=x]:1,B[comment, with (parens)]);", ["A", "B"]),
    ("(A,B,(C,D,E));", ["A", "B", "C", "D", "E"]),
])
def test_tip_names(newick, tips):
    from potato.server_utils.schemas.phylo_tree import tip_names
    assert tip_names(newick) == tips


@pytest.mark.parametrize("bad", ["((A,B);", "(A,B));", "('A,B);", "(A,B);(C,D);"])
def test_tip_names_refuses_what_is_not_newick(bad):
    from potato.server_utils.schemas.phylo_tree import tip_names
    with pytest.raises(ValueError):
        tip_names(bad)


def test_answered_means_a_labelled_branch_or_a_tree_that_could_not_be_shown():
    """A tree the page cannot draw records why; a required item can then be
    passed instead of trapping the annotator."""
    from potato.server_utils.annotation_values import ANSWER_KEYS
    judge = ANSWER_KEYS["phylo_tree"]
    assert judge({"branches": {"A": "Foreground"}, "tagged_newick": "(A{Foreground},B);"})
    assert not judge({"branches": {}, "tagged_newick": "(A,B);"})
    assert judge({"branches": {}, "tagged_newick": "", "unreadable": "too_small"})


def test_label_colours_must_be_hex():
    with pytest.raises(ConfigValidationError, match="hex colour"):
        validate_single_annotation_scheme(scheme(branch_labels=[{"name": "F", "color": "notacolor"}]),
                                          "annotation_schemes[0]")


def test_the_example_validates():
    from potato.validate_cli import validate_config_file
    report = validate_config_file(str(REPO / "examples" / "advanced" / "phylo-tree-selection" / "config.yaml"))
    assert report.ok and not report.other_warnings and not report.unknown_keys, report.to_dict()


@pytest.mark.parametrize("name,sri", sorted(SRI.items()))
def test_vendored_files_are_the_published_ones(name, sri):
    digest = hashlib.sha256((VENDOR / name).read_bytes()).digest()
    assert "sha256-" + base64.b64encode(digest).decode() == sri

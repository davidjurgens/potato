"""A volume_annotation scheme may take its labels from label_lut alone: the
table is read into ``labels`` at load (media/label_luts.apply_label_luts), so
the server accepts it. The published JSON Schema required ``labels`` and
refused the same config in editors and in validators built on the schema."""

import pytest


def _items():
    from potato.server_utils.config_schema import build_config_schema
    return build_config_schema()["properties"]["annotation_schemes"]


def test_the_json_schema_accepts_a_label_table_in_place_of_labels():
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft7Validator(_items())
    base = {"annotation_type": "volume_annotation", "name": "seg", "description": "?"}
    assert validator.is_valid([dict(base, label_lut="data/dseg.tsv")])
    assert validator.is_valid([dict(base, labels=["Lesion"])])
    assert not validator.is_valid([base])


def test_the_server_reads_the_table_into_labels():
    import os
    from potato.media.label_luts import apply_label_luts
    from tests.helpers.test_utils import cleanup_test_directory, create_test_directory
    folder = create_test_directory("volume_label_lut_schema")
    with open(os.path.join(folder, "dseg.tsv"), "w") as handle:
        handle.write("index\tname\tabbreviation\tcolor\n3\tLesion\tL\t#ff0000\n7\tBone\tB\t#00ff00\n")
    config = {"annotation_schemes": [{"annotation_type": "volume_annotation",
                                      "name": "seg", "description": "?",
                                      "label_lut": "dseg.tsv"}]}
    try:
        apply_label_luts(config, folder)
    finally:
        cleanup_test_directory(folder)
    labels = config["annotation_schemes"][0]["labels"]
    assert [(l["name"], l["value"]) for l in labels] == [("Lesion", 3), ("Bone", 7)]

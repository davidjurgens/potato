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


class TestToolsThatReadTheYamlThemselves:
    """`potato export` and `preview` read the YAML file, not the server's
    loaded config. The export used to apply taxonomy_file only, so a
    label_lut scheme exported its labels as 1, 2, ... (position) in the
    volume_nifti label table and the bids_dseg dseg.tsv, while the viewer and
    the label-map prefill used the table's 3 and 7."""

    @pytest.fixture
    def config_path(self):
        import os
        from tests.helpers.test_utils import create_test_directory
        folder = create_test_directory("volume_label_lut_export")
        with open(os.path.join(folder, "dseg.tsv"), "w") as handle:
            handle.write("index\tname\tcolor\n3\tLesion\t#e6553a\n7\tBone\t#3a8ee6\n"
                         "9\tBody\t#8bc34a\n")
        with open(os.path.join(folder, "data.jsonl"), "w") as handle:
            handle.write('{"id": "1", "text": "scan", "volume": "scan.nii.gz"}\n')
        path = os.path.join(folder, "config.yaml")
        with open(path, "w") as handle:
            handle.write(
                "annotation_task_name: lut export\ntask_dir: .\n"
                "output_annotation_dir: annotation_output\ndata_files: [data.jsonl]\n"
                "item_properties: {id_key: id, text_key: text}\n"
                "annotation_schemes:\n"
                "  - annotation_type: volume_annotation\n    name: seg\n"
                "    description: Outline\n    source_field: volume\n"
                "    labels:\n      - {name: Lesion, color: '#e6553a'}\n"
                "      - {name: Bone, color: '#3a8ee6'}\n"
                "    label_lut: dseg.tsv\n    label_lut_values: [3, 7]\n")
        return path

    def test_the_export_uses_the_tables_values(self, config_path):
        from potato.export.cli import build_export_context
        from potato.server_utils.schemas.volume_annotation import label_values
        context = build_export_context(config_path)
        scheme = next(s for s in context.schemas if s["name"] == "seg")
        assert label_values(scheme) == {"Lesion": 3, "Bone": 7}

    def test_the_preview_uses_the_tables_values(self, config_path):
        from potato.preview_cli import load_config
        from potato.server_utils.schemas.volume_annotation import label_values
        scheme = load_config(config_path)["annotation_schemes"][0]
        assert label_values(scheme) == {"Lesion": 3, "Bone": 7}

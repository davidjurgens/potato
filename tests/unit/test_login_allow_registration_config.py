"""login.allow_registration must be a real boolean.

/register reads it with `is True`, so a quoted "true" in YAML would leave
registration refused on a crowd study with a message about study links and
nothing pointing at the config.
"""

import json

import pytest

from potato.server_utils.config_module import (
    ConfigValidationError, validate_yaml_structure)


def _config(tmp_path, login):
    data = tmp_path / "data.json"
    data.write_text(json.dumps({"id": "1", "text": "x"}) + "\n")
    return {
        "item_properties": {"id_key": "id", "text_key": "text"},
        "data_files": [str(data)],
        "task_dir": str(tmp_path),
        "output_annotation_dir": "output",
        "annotation_task_name": "Test",
        "annotation_schemes": [{"annotation_type": "radio", "name": "s",
                                "description": "d", "labels": ["a", "b"]}],
        "login": login,
    }


@pytest.mark.parametrize("value", ["true", "yes", 1, None])
def test_a_non_boolean_is_refused(tmp_path, value):
    cfg = _config(tmp_path, {"type": "url_direct", "allow_registration": value})
    with pytest.raises(ConfigValidationError, match="login.allow_registration"):
        validate_yaml_structure(cfg, str(tmp_path), str(tmp_path))


@pytest.mark.parametrize("value", [True, False])
def test_a_boolean_is_accepted(tmp_path, value):
    cfg = _config(tmp_path, {"type": "url_direct", "allow_registration": value})
    validate_yaml_structure(cfg, str(tmp_path), str(tmp_path))


def test_leaving_it_out_is_accepted(tmp_path):
    validate_yaml_structure(_config(tmp_path, {"type": "url_direct"}),
                            str(tmp_path), str(tmp_path))

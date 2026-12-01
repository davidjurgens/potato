"""`validate_data` on the stdio server reads data files inside --root only.

The config path was confined to the root, but the data_files it named were
not, so a config could point the tool at any csv on the machine and read its
columns and id values back.
"""

import os
import time

from potato.mcp_server import tools_local
from tests.helpers.test_utils import create_test_directory


def _project():
    base = create_test_directory(f"mcp_validate_data_{time.time_ns()}")
    root = os.path.join(base, "project")
    outside = os.path.join(base, "outside")
    os.makedirs(os.path.join(root, "data"))
    os.makedirs(outside)
    with open(os.path.join(root, "data", "items.csv"), "w") as f:
        f.write("id,text\n1,a\n2,b\n")
    with open(os.path.join(outside, "secret.csv"), "w") as f:
        f.write("ssn,text\n123-45-6789,x\n123-45-6789,y\n")
    return root, outside


def _config(root, data_files):
    path = os.path.join(root, "config.yaml")
    with open(path, "w") as f:
        f.write("annotation_task_name: t\ntask_dir: .\n"
                "item_properties: {id_key: ssn, text_key: text}\n"
                f"data_files: {data_files}\n")
    return path


def test_a_data_file_outside_the_root_is_not_read():
    root, outside = _project()
    for name in (os.path.join(outside, "secret.csv"), "../outside/secret.csv"):
        report = tools_local.validate_data(_config(root, [name]), root=root)
        text = str(report)
        assert "123-45-6789" not in text
        assert "ssn" not in str(report["files"][0].get("fields", ""))
        assert "not found" in report["files"][0]["error"]


def test_a_data_file_inside_the_root_is_read():
    root, _ = _project()
    report = tools_local.validate_data(_config(root, ["data/items.csv"]), root=root)
    assert "error" not in report["files"][0], report


def test_without_a_root_the_cli_reads_what_the_config_names():
    root, outside = _project()
    report = tools_local.validate_data(_config(root, [os.path.join(outside, "secret.csv")]))
    assert "error" not in report["files"][0]

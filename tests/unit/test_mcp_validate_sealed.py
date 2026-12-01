"""`validate_config` over /mcp checks a stranger's YAML beside a live study.

The study server's environment holds its admin key and provider keys, and its
disk holds other studies' configs. A config sent to the HTTP validator must
learn nothing about either: a ${VAR} stays as written, and the report is the
same whether or not the files the config names exist.
"""

import json
import os
import shutil

import pytest

from potato.mcp_server import tools_local

SECRET = "sealed-probe-7f3a9c"
HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.join(HERE, "..", "output", "sealed_validate_probe")

BASE = """annotation_task_name: t
output_annotation_dir: out
item_properties: {id_key: id, text_key: text}
annotation_schemes:
  - {annotation_type: radio, name: x, description: y, labels: [a, b]}
"""

ENV_CASES = {
    "integer field": 'data_files: [x.json]\nalert_time_each_instance: "${PROBE_SECRET}"',
    "enum field": 'data_files: [x.json]\nassignment_strategy: "${PROBE_SECRET}"',
    "path field": 'data_files: [x.json]\nheader_logo: "${PROBE_SECRET}"',
    "data file": 'data_files: ["${PROBE_SECRET}"]',
    "admin key": 'data_files: [x.json]\nadmin_api_key: "${PROBE_SECRET}"',
    "ai block": ('data_files: [x.json]\nai_support: {enabled: true, endpoint_type: '
                 '"${PROBE_SECRET}", ai_config: {model: m, api_key: "${PROBE_SECRET}"}}'),
}


def _path_cases(root):
    return {
        "task_dir": f"task_dir: {root}\ndata_files: [a.json]",
        "absolute data file": f"data_files: [{root}/a.json]",
        "traversing data file": "data_files: [../../a.json]",
        "ai_config_file": (f"data_files: [x.json]\nai_support: {{enabled: true, "
                           f"endpoint_type: ollama, ai_config_file: {root}/a.yaml, "
                           f"ai_config: {{model: m}}}}"),
        "header_logo": f"data_files: [x.json]\nheader_logo: {root}/a.png",
        "keyword file": f"data_files: [x.json]\nkeyword_highlights_file: {root}/a.txt",
        "font": f"data_files: [x.json]\ntext_as_image: {{enabled: true, font_path: {root}/a.ttf}}",
        "env_file": f"data_files: [x.json]\nenv_file: {root}/a.env",
        "gold file": f"data_files: [x.json]\ngold_standards_file: {root}/a.json",
        "gold items": f"data_files: [x.json]\ngold_standards: {{items_file: {root}/a.json}}",
        "attention items": (f"data_files: [x.json]\nattention_checks: {{enabled: true, "
                            f"items_file: {root}/a.json}}"),
        "user config": f"data_files: [x.json]\nauthentication: {{user_config_path: {root}/a.json}}",
        "phase page": (f"data_files: [x.json]\nphases: {{order: [consent, annotation], "
                       f"consent: {{type: consent, file: {root}/a.json}}, "
                       f"annotation: {{type: annotation}}}}"),
        "training data": (f"data_files: [x.json]\ntraining: {{enabled: true, "
                          f"data_file: {root}/a.json}}"),
        "solo gold": f"data_files: [x.json]\nsolo_mode: {{enabled: true, gold: {{file: {root}/a.json}}}}",
        "site_dir": f"data_files: [x.json]\nsite_dir: {root}",
        "select label file": (f"data_files: [x.json]\nannotation_schemes:\n"
                              f"  - {{annotation_type: select, name: s, description: d, "
                              f"labels: {root}/a.txt}}"),
        "relative phase page": ("data_files: [x.json]\nphases: {order: [consent, annotation], "
                                "consent: {type: consent, file: setup.py}, "
                                "annotation: {type: annotation}}"),
        "data directory": f"data_directory: {root}",
        "taxonomy file": (f"data_files: [x.json]\nannotation_schemes:\n"
                          f"  - {{annotation_type: hierarchical_multiselect, name: h, "
                          f"description: d, taxonomy_file: {root}/a.yaml}}"),
        "data directory glob": f"data_files: [x.json]\nphases: {{order: [consent, annotation], consent: {{type: consent, file: '{root}/*.json'}}, annotation: {{type: annotation}}}}",
                "output dir": f"data_files: [x.json]\noutput_annotation_dir: {root}",
    }


@pytest.fixture
def probe_dir():
    root = os.path.realpath(TARGET)
    os.makedirs(root, exist_ok=True)
    for name, body in {"a.json": '[{"id": "LEAKED_CONTENT", "text": "x"}]',
                       "a.yaml": "endpoint_type: LEAKED_CONTENT\nmodel: LEAKED_CONTENT\n",
                       "a.env": "LEAKED_VAR=LEAKED_CONTENT\n",
                       "a.txt": "LEAKED_CONTENT", "a.png": "x", "a.ttf": "x"}.items():
        with open(os.path.join(root, name), "w") as f:
            f.write(body)
    yield root
    shutil.rmtree(root, ignore_errors=True)


def _sealed(yaml_text):
    return json.dumps(tools_local.validate_config(yaml_text=yaml_text, sealed=True))


class TestTheEnvironmentStaysSealed:
    @pytest.mark.parametrize("case", sorted(ENV_CASES))
    def test_a_var_reference_is_never_expanded(self, case, monkeypatch):
        monkeypatch.setenv("PROBE_SECRET", SECRET)
        out = _sealed(BASE + ENV_CASES[case] + "\n")
        assert SECRET not in out

    def test_the_unsealed_validator_does_expand_it(self, monkeypatch):
        # The local stdio tool reads the operator's own config, where
        # expansion is the point. It also shows the probe above can see a leak.
        monkeypatch.setenv("PROBE_SECRET", SECRET)
        out = json.dumps(tools_local.validate_config(
            yaml_text=BASE + ENV_CASES["integer field"] + "\n"))
        assert SECRET in out

    def test_a_key_in_the_environment_changes_nothing(self, monkeypatch):
        config = BASE + ("data_files: [x.json]\nai_support: {enabled: true, "
                         "endpoint_type: openai, ai_config: {model: m}}\n")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        without = _sealed(config)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-probe")
        assert _sealed(config) == without

    def test_an_env_file_is_not_loaded(self, probe_dir):
        _sealed(BASE + f"data_files: [x.json]\nenv_file: {probe_dir}/a.env\n"
                f"credentials: {{env_file: {probe_dir}/a.env}}\n")
        assert "LEAKED_VAR" not in os.environ


class TestTheDiskStaysUnseen:
    @pytest.mark.parametrize("case", sorted(_path_cases("R")))
    def test_the_report_is_the_same_whether_the_file_exists(self, case, probe_dir):
        present = _sealed(BASE + _path_cases(probe_dir)[case] + "\n")
        missing_root = probe_dir + "-missing"
        absent = _sealed(BASE + _path_cases(missing_root)[case] + "\n")
        assert "LEAKED_CONTENT" not in present
        assert present.replace(probe_dir, "R") == absent.replace(missing_root, "R")

    def test_no_file_outside_the_config_is_opened(self, probe_dir):
        import sys

        opened = []

        def hook(event, args):
            if event == "open" and args and isinstance(args[0], str) \
                    and probe_dir in args[0]:
                opened.append(args[0])

        sys.addaudithook(hook)
        for text in _path_cases(probe_dir).values():
            _sealed(BASE + text + "\n")
        assert opened == []

    def test_the_scratch_directory_is_removed_and_not_named(self, tmp_path):
        import tempfile

        before = set(os.listdir(tempfile.gettempdir()))
        out = _sealed(BASE + "data_files: [x.json]\n")
        after = set(os.listdir(tempfile.gettempdir()))
        assert not [d for d in after - before if d.startswith("potato-validate-")]
        assert "potato-validate-" not in out
        # Messages that resolve a path name the scratch directory as
        # <config dir>; none of a valid config's do.
        refused = _sealed(BASE + "data_files: [/abs/elsewhere.json]\n")
        assert "potato-validate-" not in refused

    def test_a_refused_path_is_echoed_as_written(self):
        import tempfile

        out = _sealed(BASE + "data_files: [/etc/localtime, ../../x.json]\n")
        assert "zoneinfo" not in out
        assert tempfile.gettempdir() not in out
        assert os.path.realpath(tempfile.gettempdir()) not in out
        assert "/etc/localtime" in out or "../../x.json" in out

    def test_a_path_is_refused_when_sealed(self):
        out = tools_local.validate_config(path="config.yaml", sealed=True)
        assert "yaml_text" in out["error"]


class TestTheParserIsBounded:
    def test_an_alias_bomb_is_refused_before_it_expands(self):
        import time

        levels = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
        for i in range(1, 12):
            levels.append(f"a{i}: &a{i} [" + ", ".join([f"*a{i - 1}"] * 10) + "]")
        bomb = BASE + "data_files: [x.json]\n" + "\n".join(levels) + "\n"
        started = time.monotonic()
        out = tools_local.validate_config(yaml_text=bomb, sealed=True)
        assert time.monotonic() - started < 2
        assert out["ok"] is False
        assert "aliases" in out["errors"][0]

    @pytest.mark.parametrize("text", [
        "annotation_task_name: " + "[" * 5000 + "]" * 5000,
        "annotation_task_name: " + "[" * 100000,
        "annotation_task_name: " + "{a: " * 3000 + "}" * 3000,
        # A quote inside a plain scalar opens nothing in YAML; a scanner that
        # thought it did stopped counting at it.
        "k1: a-'b\nannotation_task_name: " + "[" * 5000 + "]" * 5000 + "\n",
        'k1: a-"b\nannotation_task_name: ' + "[" * 5000 + "]" * 5000 + "\n",
        "k1: a:'b\nannotation_task_name: " + "[" * 5000 + "]" * 5000 + "\n",
        "k1: a,'b\nannotation_task_name: " + "[" * 5000 + "]" * 5000 + "\n",
        "k1: a-'b\nannotation_task_name: " + "[" * 200000 + "]" * 200000 + "\n",
        # Nor is a # inside a quoted string a comment.
        'k1: ["x #", ' + "[" * 5000 + "]" * 5000 + "]\n",
        # A closer inside quotes at every level talks a character count down;
        # the parse events still see the depth.
        "annotation_task_name: " + '["]", ' * 70000 + "]" * 70000,
        "annotation_task_name: " + "[']', " * 70000 + "]" * 70000,
        "annotation_task_name: " + '{"}": ' * 70000 + "}" * 70000,
    ])
    def test_deep_flow_nesting_is_refused_at_once(self, text):
        import time

        started = time.monotonic()
        out = tools_local.validate_config(yaml_text=text, sealed=True)
        assert time.monotonic() - started < 1
        assert out["ok"] is False
        # Refused by the depth check, not by running out of stack.
        assert "levels deep" in out["errors"][0]

    def test_deep_block_nesting_is_a_refusal_not_a_crash(self):
        # Nested block sequences: 40 KB, deep enough to exhaust the stack.
        text = BASE + "data_files: [x.json]\nz:\n" + "- " * 20000 + "x\n"
        out = tools_local.validate_config(yaml_text=text, sealed=True)
        assert out["ok"] is False
        assert "levels deep" in out["errors"][0]

    def test_ordinary_brackets_in_strings_pass(self):
        text = BASE + ('data_files: [x.json]\ndescription: "Pick [A] or [B] {or both}"\n'
                       "# a note [like this]\n")
        out = tools_local.validate_config(yaml_text=text, sealed=True)
        assert "deep" not in json.dumps(out)

    def test_an_anchor_alone_is_refused(self):
        out = tools_local.validate_config(
            yaml_text=BASE + "data_files: &d [x.json]\n", sealed=True)
        assert "anchors" in out["errors"][0]

    def test_an_oversized_config_is_refused(self):
        big = BASE + "data_files: [x.json]\n#" + "x" * (tools_local.MAX_REMOTE_YAML_BYTES + 1)
        out = tools_local.validate_config(yaml_text=big, sealed=True)
        assert "KB" in out["errors"][0]

    def test_a_plain_config_still_validates(self):
        out = tools_local.validate_config(yaml_text=BASE + "data_files: [x.json]\n",
                                          sealed=True)
        assert "anchors" not in json.dumps(out)


class TestAnOrdinaryConfigPasses:
    """Sealed validation runs in an empty scratch directory, so no data path
    in the config exists there. Each one was "not found", and almost no real
    config came back ok."""

    @pytest.mark.parametrize("data", [
        "data_files: [data/items.json]\n",
        "data_files: [{path: data/items.csv, encoding: utf-8}]\n",
        "data_directory: data/incoming\n",
    ])
    def test_a_config_with_data_comes_back_ok(self, data):
        out = tools_local.validate_config(yaml_text=BASE + data, sealed=True)
        assert out["ok"] is True, out
        assert "not found" not in json.dumps(out)

    def test_a_traversing_data_path_is_still_refused(self):
        out = tools_local.validate_config(
            yaml_text=BASE + "data_files: [../../etc/passwd]\n", sealed=True)
        assert out["ok"] is False

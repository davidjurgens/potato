"""
A credential written into the config file is warned about at load (S5),
the same test the deploy preflight refuses a deploy over (D006). A ${VAR}
reference is the fix and must not warn.
"""

import logging
import textwrap

from potato.server_utils.config_module import warn_on_literal_secrets


def test_literal_credentials_warn(caplog):
    config = {
        "ai_support": {"ai_config": {"api_key": "sk-abcdefghijklmnopqrstuv"}},
        "authentication": {"providers": {"google": {"client_secret": "GOCSPX-abcdefghijklmnop"}}},
        "trace_ingestion": {"api_key": "${TRACE_KEY}"},
        "short": {"token": "abc"},
    }
    with caplog.at_level(logging.WARNING):
        found = warn_on_literal_secrets(config)
    assert found == ["ai_support.ai_config.api_key",
                     "authentication.providers.google.client_secret"]
    text = caplog.text
    assert "api_key: ${API_KEY}" in text and "D006" in text
    assert "trace_ingestion" not in text


def test_potato_validate_reports_it(tmp_path):
    from potato.validate_cli import validate_config_file
    (tmp_path / "data.json").write_text('{"id": "1", "text": "x"}\n')
    cfg = tmp_path / "config.yaml"
    cfg.write_text(textwrap.dedent("""
        annotation_task_name: t
        task_dir: .
        output_annotation_dir: out/
        data_files: [data.json]
        item_properties: {id_key: id, text_key: text}
        trace_ingestion:
          enabled: false
          api_key: sk-abcdefghijklmnopqrstuvwxyz0123
        annotation_schemes:
        - {annotation_type: radio, name: q, description: q, labels: [a, b]}
    """))
    report = validate_config_file(str(cfg))
    assert any("trace_ingestion.api_key" in w and "literal credential" in w
               for w in report.other_warnings), report.other_warnings


def test_obvious_placeholders_are_not_reported(caplog):
    config = {"admin_api_key": "demo-admin-key-12345",
              "crowdsourcing": {"sona": {"credit_token": "replace-with-your-credit-token"}},
              "trace_ingestion": {"api_key": "sk-abcdefghijklmnopqrstuv"}}
    with caplog.at_level(logging.WARNING):
        assert warn_on_literal_secrets(config) == ["trace_ingestion.api_key"]


def test_no_shipped_example_warns():
    import glob
    import yaml
    noisy = []
    for path in glob.glob("examples/**/config.yaml", recursive=True):
        try:
            config = yaml.safe_load(open(path))
        except Exception:  # noqa: BLE001
            continue
        if isinstance(config, dict) and warn_on_literal_secrets(config):
            noisy.append(path)
    assert noisy == []


def test_the_hint_for_a_list_item_names_the_key_not_the_index(caplog):
    with caplog.at_level(logging.WARNING):
        warn_on_literal_secrets({"sinks": {"api_key": ["sk-abcdefghijklmnopqrstuv"]}})
    assert "api_key: ${API_KEY}" in caplog.text and "api_key[0]:" not in caplog.text


def test_audit_log_path_stays_in_the_task_dir(tmp_path):
    from potato.server_utils.admin_audit import log_path
    cfg = {"task_dir": str(tmp_path), "output_annotation_dir": str(tmp_path / "out")}
    assert log_path(cfg) == str(tmp_path / "out" / "admin_audit.jsonl")
    assert log_path(dict(cfg, admin_audit_log="logs/a.jsonl")) == str(
        (tmp_path / "logs" / "a.jsonl").resolve())
    assert log_path(dict(cfg, admin_audit_log="../../x.jsonl")) == str(
        tmp_path / "out" / "admin_audit.jsonl")
    assert log_path(dict(cfg, admin_audit_log=False)) is None

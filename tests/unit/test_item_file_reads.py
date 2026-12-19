"""Which files an item's fields may make the server read (potato/server_utils/item_files.py).

Values on items from outside senders (trace webhook, Langfuse, MCP) are never
read as paths. Admin data reads only inside task_dir / media_directory and
never credentials, the user database, the config file, annotation output or
dotfiles. The end-to-end case through the webhook is
tests/server/test_trace_item_file_reads.py.
"""

import json
import os

import pytest

from potato.server_utils import item_files
from potato.server_utils.item_files import (UNTRUSTED_KEY, mark_untrusted, reading_item,
                                            resolve_item_file)
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory


@pytest.fixture
def project():
    root = create_test_directory("item_file_reads")
    task = os.path.join(root, "task")
    for rel, text in {
        "code/ok.py": "print('ok')\n",
        "media/clip.srt": "1\n00:00:00,000 --> 00:00:01,000\nhello there\n",
        "admin_api_key.txt": "SECRET-ADMIN-KEY\n",
        "user_config.json": '{"user": "x"}\n',
        "config.yaml": "secret_key: s\n",
        ".env": "TOKEN=1\n",
        "output/annotations.json": "{}\n",
        "data/users.json": "{}\n",
    }.items():
        path = os.path.join(task, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
    outside = os.path.join(root, "outside.py")
    with open(outside, "w") as f:
        f.write("x = 1\n")
    config = {"task_dir": task, "media_directory": "media",
              "__config_file__": os.path.join(task, "config.yaml"),
              "output_annotation_dir": os.path.join(task, "output"),
              "authentication": {"user_config_path": os.path.join(task, "data/users.json")}}
    item_files._warned.clear()
    yield config, task, outside
    cleanup_test_directory(root)


class TestAdminData:
    def test_files_inside_the_project_are_read(self, project):
        config, task, _ = project
        assert resolve_item_file(config, "code/ok.py") == os.path.realpath(
            os.path.join(task, "code/ok.py"))
        assert resolve_item_file(config, os.path.join(task, "code/ok.py"))
        assert resolve_item_file(config, os.path.join(task, "media/clip.srt"))

    @pytest.mark.parametrize("value", [
        "admin_api_key.txt", "user_config.json", "config.yaml", ".env",
        "output/annotations.json", "data/users.json",
    ])
    def test_server_files_are_refused(self, project, value, caplog):
        config, _, _ = project
        assert resolve_item_file(config, value) is None
        assert "refusing to read" in caplog.text

    def test_paths_outside_the_project_are_refused(self, project):
        config, _, outside = project
        assert resolve_item_file(config, outside) is None
        assert resolve_item_file(config, "../outside.py") is None
        assert resolve_item_file(config, "/etc/hosts") is None

    def test_an_admin_symlink_to_a_file_elsewhere_is_read(self, project):
        """The documented way to use files outside the project (macOS, Linux)."""
        config, task, outside = project
        os.symlink(outside, os.path.join(task, "code/link.py"))
        os.symlink(os.path.dirname(outside), os.path.join(task, "media/corpus"))
        assert resolve_item_file(config, "code/link.py") == os.path.realpath(outside)
        assert resolve_item_file(config, "media/corpus/outside.py") == os.path.realpath(outside)
        # ".." is normalised before the check, so it still cannot climb out.
        assert resolve_item_file(config, "code/../../outside.py") is None

    def test_a_symlink_to_a_server_file_is_refused(self, project):
        config, task, _ = project
        os.symlink(os.path.join(task, "admin_api_key.txt"), os.path.join(task, "code/notes.py"))
        os.symlink(os.path.join(task, "output"), os.path.join(task, "media/out"))
        assert resolve_item_file(config, "code/notes.py") is None
        assert resolve_item_file(config, "media/out/annotations.json") is None

    def test_a_symlink_is_not_read_for_an_untrusted_item(self, project):
        config, task, outside = project
        os.symlink(outside, os.path.join(task, "code/link.py"))
        with reading_item({UNTRUSTED_KEY: "trace_ingestion"}):
            assert resolve_item_file(config, "code/link.py") is None


class TestUntrustedItems:
    def test_no_path_is_read_while_an_untrusted_item_renders(self, project):
        config, _, _ = project
        with reading_item(mark_untrusted({"patch": "code/ok.py"}, "trace_ingestion")):
            assert resolve_item_file(config, "code/ok.py") is None
        assert resolve_item_file(config, "code/ok.py")      # trusted again after

    def test_an_inner_unmarked_record_does_not_lift_the_refusal(self, project):
        config, _, _ = project
        with reading_item({UNTRUSTED_KEY: "mcp:bot"}):
            with reading_item({"text": "an unmarked nested record"}):
                assert resolve_item_file(config, "code/ok.py") is None

    def test_code_display_shows_the_value_as_text(self, project, monkeypatch):
        from potato.server_utils.instance_display import InstanceDisplayRenderer
        config, _, _ = project
        config = dict(config, instance_display={"fields": [{"key": "patch", "type": "code"}]})
        renderer = InstanceDisplayRenderer(config)
        trusted = renderer.render({"id": "a", "patch": "code/ok.py"})
        untrusted = renderer.render(mark_untrusted({"id": "b", "patch": "code/ok.py"},
                                                   "trace_ingestion"))
        assert "print" in trusted
        assert "print" not in untrusted and "code/ok.py" in untrusted

    def test_code_display_refuses_the_config_file_for_admin_data(self, project):
        from potato.server_utils.instance_display import InstanceDisplayRenderer
        config, _, _ = project
        config = dict(config, instance_display={"fields": [{"key": "patch", "type": "code"}]})
        html = InstanceDisplayRenderer(config).render({"id": "a", "patch": "config.yaml"})
        assert "secret_key" not in html


class TestTranscripts:
    def _index(self, record, task):
        from potato.server_utils.transcripts.binding import build_index
        return build_index(record, [{"field": "t"}], base_dir=task)

    def test_sidecar_is_read_for_admin_data_only(self, project, monkeypatch):
        config, task, _ = project
        monkeypatch.setattr("potato.server_utils.config_module.config", config)
        assert "hello there" in json.dumps(self._index({"t": "media/clip.srt"}, task))
        marked = mark_untrusted({"t": "media/clip.srt"}, "trace_ingestion")
        assert "hello there" not in json.dumps(self._index(marked, task))

    def test_admin_api_key_is_never_a_transcript(self, project, monkeypatch):
        from potato.server_utils.transcripts.loader import read_transcript_file
        config, task, _ = project
        monkeypatch.setattr("potato.server_utils.config_module.config", config)
        assert read_transcript_file("admin_api_key.txt", task, project_dir=task) is None
        assert read_transcript_file("media/clip.srt", task, project_dir=task)


class TestMarking:
    def test_a_payload_cannot_clear_the_mark(self, monkeypatch, tmp_path):
        from potato import routes_trace_ingestion as rti
        added = {}

        class ISM:
            def has_item(self, _):
                return False

            def add_item(self, iid, data):
                added[iid] = data

        monkeypatch.setattr("potato.item_state_management.get_item_state_manager", lambda: ISM())
        monkeypatch.setattr(rti, "_traces_dir", lambda: str(tmp_path))
        monkeypatch.setattr("potato.server_utils.runtime_items.record_runtime_item",
                            lambda *a, **k: None)
        from flask import Flask
        app = Flask(__name__)
        app.config["trace_ingestion"] = {"notify_annotators": False}
        with app.app_context():
            assert rti._inject_trace({"id": "webhook_t", "patch": "x.py", UNTRUSTED_KEY: ""})
        assert added["webhook_t"][UNTRUSTED_KEY] == "trace_ingestion"

    def test_journal_replay_marks_items_written_before_the_fix(self, tmp_path):
        from potato.server_utils.runtime_items import JOURNAL_NAME, load_runtime_items
        with open(tmp_path / JOURNAL_NAME, "w") as f:
            for iid, source in (("webhook_a", "trace_ingestion"), ("m1", "mcp:bot"),
                                ("pair1", "active_pairs")):
                f.write(json.dumps({"id": iid, "source": source,
                                    "data": {"id": iid, "patch": "x.py"}}) + "\n")
        added = {}

        class ISM:
            def has_item(self, _):
                return False

            def add_item(self, iid, data):
                added[iid] = data

        load_runtime_items({"output_annotation_dir": str(tmp_path)}, ISM())
        assert added["webhook_a"][UNTRUSTED_KEY] == "trace_ingestion"
        assert added["m1"][UNTRUSTED_KEY] == "mcp:bot"
        assert UNTRUSTED_KEY not in added["pair1"]        # derived from admin data

    def test_mcp_added_items_are_marked(self, monkeypatch):
        from flask import Flask
        from potato.mcp_server import live_handlers
        from potato.mcp_server.principal import Principal
        added = {}

        class ISM:
            def has_item(self, _):
                return False

            def add_item(self, iid, data):
                added[iid] = data

        app = Flask(__name__)
        app.config["mcp_task_config"] = {"annotation_schemes": [], "mcp": {"enabled": True}}
        monkeypatch.setattr(live_handlers, "_ism", lambda: ISM())
        monkeypatch.setattr(live_handlers, "audit", lambda *a, **k: None)
        monkeypatch.setattr("potato.server_utils.runtime_items.record_runtime_item",
                            lambda *a, **k: None)
        with app.app_context():
            live_handlers.add_items(Principal(name="bot", role="admin", machine_id="bot"),
                                    {"items": [{"id": "n1", "patch": "x.py"}]})
        assert added["n1"][UNTRUSTED_KEY] == "mcp:bot"


class TestReviewBypasses:
    """Bypasses found in review of the first version of resolve_item_file."""

    def test_dotdot_after_a_symlink_cannot_leave_its_target(self, project, tmp_path):
        config, task, outside = project
        root = os.path.dirname(outside)
        sub = os.path.join(root, "ext", "sub")
        os.makedirs(sub)
        with open(os.path.join(root, "ext", "secret.py"), "w") as f:
            f.write("s = 1\n")
        os.symlink(sub, os.path.join(task, "media", "ext"))
        # The kernel resolves the link before "..": this is root/ext/secret.py.
        assert resolve_item_file(config, "media/ext/../secret.py") is None
        assert resolve_item_file(config, "media/ext/../../outside.py") is None

    @pytest.mark.parametrize("value", ["ADMIN_API_KEY.TXT", "Admin_Api_Key.txt",
                                       "CONFIG.YAML", "Output/annotations.json",
                                       "DATA/Users.json"])
    def test_case_variants_of_server_files_are_refused(self, project, value):
        config, task, _ = project
        if not os.path.exists(os.path.join(task, value)):
            pytest.skip("case-sensitive file system: the variant names no file")
        assert resolve_item_file(config, value) is None

    def test_hard_link_to_the_config_is_refused(self, project):
        config, task, _ = project
        os.link(os.path.join(task, "config.yaml"), os.path.join(task, "code/copy.yaml"))
        assert resolve_item_file(config, "code/copy.yaml") is None

    def test_hidden_directories_are_refused_anywhere_in_the_path(self, project, tmp_path):
        config, task, outside = project
        os.makedirs(os.path.join(task, ".git"))
        with open(os.path.join(task, ".git", "config"), "w") as f:
            f.write("[remote]\n")
        home = os.path.join(os.path.dirname(outside), "home")
        os.makedirs(os.path.join(home, ".ssh"))
        with open(os.path.join(home, ".ssh", "id_rsa.py"), "w") as f:
            f.write("key\n")
        os.symlink(home, os.path.join(task, "media", "homelink"))
        os.symlink(os.path.join(home, ".ssh"), os.path.join(task, "media", "keys"))
        assert resolve_item_file(config, ".git/config") is None
        assert resolve_item_file(config, "media/homelink/.ssh/id_rsa.py") is None
        assert resolve_item_file(config, "media/keys/id_rsa.py") is None   # hidden once resolved

    @pytest.mark.parametrize("name", ["project.sqlite", "project.sqlite-wal", "mcp_tokens.json"])
    def test_server_databases_and_tokens_are_refused(self, project, name):
        config, task, _ = project
        with open(os.path.join(task, "media", name), "w") as f:
            f.write("x")
        assert resolve_item_file(config, f"media/{name}") is None


class TestMediaRoute:
    """/media/ with media_directory "." served the project's own server files."""

    @pytest.mark.parametrize("value", ["admin_api_key.txt", "user_config.json", "config.yaml",
                                       "output/annotations.json", "data/users.json"])
    def test_media_directory_dot_refuses_server_files(self, project, value):
        from potato.media.paths import resolve_media_path
        config, task, _ = project
        config = dict(config, media_directory=".")
        assert resolve_media_path(config, value) == (None, None)
        assert resolve_media_path(config, "code/ok.py")[1]           # ordinary files still serve

    def test_case_variant_is_refused_on_media(self, project):
        from potato.media.paths import resolve_media_path
        config, task, _ = project
        if not os.path.exists(os.path.join(task, "ADMIN_API_KEY.TXT")):
            pytest.skip("case-sensitive file system")
        assert resolve_media_path(dict(config, media_directory="."), "ADMIN_API_KEY.TXT") == (None, None)


def test_critique_fallback_refuses_server_files(project):
    from potato.ai.critique_service import CritiqueError, load_image
    pytest.importorskip("PIL")
    config, task, _ = project
    with pytest.raises(CritiqueError, match="outside the project"):
        load_image("admin_api_key.txt", config)


def test_a_project_under_a_hidden_directory_reads_its_own_files():
    """CI checks out under ~/.cache: dot directories above the project are
    where it lives, not something an item names."""
    root = create_test_directory("item_files_hidden_parent")
    try:
        task = os.path.join(root, ".cache", "task")
        os.makedirs(os.path.join(task, "code"))
        with open(os.path.join(task, "code", "ok.py"), "w") as f:
            f.write("x = 1\n")
        elsewhere = os.path.join(root, ".cache", "shared.py")
        with open(elsewhere, "w") as f:
            f.write("y = 2\n")
        os.symlink(elsewhere, os.path.join(task, "code", "link.py"))
        config = {"task_dir": task, "media_directory": "media"}
        assert resolve_item_file(config, "code/ok.py")
        assert resolve_item_file(config, os.path.join(task, "code", "ok.py"))
        assert resolve_item_file(config, "code/link.py") == os.path.realpath(elsewhere)
        assert resolve_item_file(config, ".git/config") is None
    finally:
        cleanup_test_directory(root)


def test_url_and_live_source_rows_are_marked_and_rereads_are_not_conflicts(caplog):
    """A URL or live source's rows are someone else's content, and the
    overlap re-read of a live source is routine, not a conflicting row."""
    import logging
    from types import SimpleNamespace
    from potato.data_sources.manager import DataSourceManager

    added = {}

    class ISM:
        def has_item(self, iid):
            return iid in added

        def get_item(self, iid):
            return SimpleNamespace(get_data=lambda: added[iid])

        def add_item(self, iid, data):
            added[iid] = data

    mgr = DataSourceManager.__new__(DataSourceManager)
    mgr._id_key = "id"
    mgr._item_state_manager = ISM()
    mgr._prepare_displayed_text = lambda item: None
    mgr._sources = {
        "db": SimpleNamespace(_config=SimpleNamespace(source_type=SimpleNamespace(value="database"))),
        "local": SimpleNamespace(_config=SimpleNamespace(source_type=SimpleNamespace(value="file"))),
    }
    assert mgr.ingest_item({"id": "r1", "patch": "x.py"}, "db") == "added"
    assert mgr.ingest_item({"id": "r2", "patch": "x.py"}, "local") == "added"
    assert added["r1"][UNTRUSTED_KEY] == "data_source:database"
    assert UNTRUSTED_KEY not in added["r2"]
    with caplog.at_level(logging.ERROR):
        assert mgr.ingest_item({"id": "r1", "patch": "x.py"}, "db") == "duplicate"
    assert "different content" not in caplog.text

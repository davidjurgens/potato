"""The coding agent's workspace never holds the study's own files.

GHSA-5hhj-jc99-47w9 (reported 2026-12-08): `live_coding_agent.working_dir`
defaulted to ".", the task directory, and the container and bubblewrap
backends copied it whole into the sandbox. An annotator could replay an edited
`Read` of `admin_api_key.txt` or another annotator's `user_state.json` and get
it back in the trace. Fixed by refusing such a working directory (at boot and
when a session starts) and by never copying Potato's runtime files.
"""

import os
from unittest.mock import patch

import pytest

from potato.sandbox.base import SandboxError
from potato.sandbox.settings import SandboxSettings, working_dir_problem


def _study(tmp_path):
    task = tmp_path / "study"
    (task / "annotation_output" / "alice").mkdir(parents=True)
    (task / "annotation_output" / "alice" / "user_state.json").write_text('{"alice": "private"}')
    (task / "admin_api_key.txt").write_text("ADMIN-KEY")
    (task / "config.yaml").write_text("ai_config: {api_key: sk-secret}\n")
    (task / "workspace").mkdir()
    (task / "workspace" / "app.py").write_text("print('hi')\n")
    return task, {"task_dir": str(task), "output_annotation_dir": str(task / "annotation_output"),
                  "__config_file__": str(task / "config.yaml")}


@pytest.mark.parametrize("working_dir, fragment", [
    (".", "is the task directory"),
    ("..", "is the task directory or contains it"),
    ("annotation_output", "overlaps the annotation output"),
    ("annotation_output/alice", "overlaps the annotation output"),
])
def test_a_workspace_holding_the_study_is_refused(tmp_path, monkeypatch, working_dir, fragment):
    task, config = _study(tmp_path)
    monkeypatch.chdir(task)                         # Potato chdirs into the task dir
    assert fragment in working_dir_problem(working_dir, config)


def test_a_workspace_holding_the_config_file_is_refused(tmp_path):
    task, config = _study(tmp_path)
    config["__config_file__"] = str(task / "workspace" / "config.yaml")
    assert "config file" in working_dir_problem(str(task / "workspace"), config)


def test_a_project_folder_is_allowed(tmp_path, monkeypatch):
    task, config = _study(tmp_path)
    monkeypatch.chdir(task)
    assert working_dir_problem("./workspace", config) is None
    assert working_dir_problem(str(tmp_path / "elsewhere"), config) is None


def test_a_symlink_to_the_task_dir_is_refused(tmp_path):
    task, config = _study(tmp_path)
    link = tmp_path / "innocent"
    link.symlink_to(task)
    assert "task directory" in working_dir_problem(str(link), config)


def test_the_server_will_not_boot_with_the_default_working_dir(tmp_path, monkeypatch):
    from potato.flask_server import _preflight_coding_agent_sandbox
    task, config = _study(tmp_path)
    monkeypatch.chdir(task)
    config["live_coding_agent"] = {"sandbox_mode": "trusted",
                                   "acknowledge_untrusted_code_execution": True}
    with pytest.raises(RuntimeError, match="admin_api_key.txt"):
        _preflight_coding_agent_sandbox(config)


def test_a_session_will_not_start_on_the_task_dir(tmp_path, monkeypatch):
    from potato.coding_agent_runner import CodingAgentConfig, CodingAgentRunner
    task, config = _study(tmp_path)
    monkeypatch.chdir(task)
    cfg = CodingAgentConfig.from_config({"live_coding_agent": {"sandbox_mode": "container"}})
    runner = CodingAgentRunner("s1", cfg)
    with patch("potato.server_utils.config_module.config", config), \
            patch("potato.coding_agent_runner.create_backend") as create:
        with pytest.raises(SandboxError, match="task directory"):
            runner.start("read the key")
    create.assert_not_called()                      # nothing was copied


@pytest.mark.parametrize("backend", ["container", "bubblewrap"])
def test_runtime_files_are_never_copied_into_a_workspace(tmp_path, backend):
    # A project folder that happens to hold Potato-named files (a copied
    # study, an old checkout): the copy leaves them out.
    project = tmp_path / "project"
    (project / "annotation_output" / "bob").mkdir(parents=True)
    (project / "annotation_output" / "bob" / "user_state.json").write_text("{}")
    for name in ("admin_api_key.txt", "project.sqlite", "project.sqlite-wal", "mcp_tokens.json",
                 ".mcp_state_key", "session_revocations.json", "app.py"):
        (project / name).write_text("x")
    (project / ".potato").mkdir()
    (project / "live_sessions").mkdir()
    (project / "live_coding_sessions").mkdir()
    settings = SandboxSettings(mode=backend, sandbox_root=str(tmp_path / "boxes"))
    if backend == "container":
        from potato.sandbox.container import ContainerBackend
        workspace = ContainerBackend(str(project), settings)._prepare_workspace("sess12345678")
    else:
        from potato.sandbox import bubblewrap
        box = bubblewrap.BubblewrapBackend(str(project), settings)
        # create() checks for bwrap, then copies; nothing runs until a tool call.
        with patch.object(bubblewrap.BubblewrapBackend, "preflight", return_value=None):
            workspace = box.create("sess12345678")
    assert sorted(os.listdir(workspace)) == ["app.py"]


@pytest.mark.parametrize("backend", ["container", "bubblewrap"])
def test_links_out_of_the_project_are_not_followed(tmp_path, backend):
    # potato-skill review, 2026-12-08: the copy follows links, so a link in
    # the project to the study's files carried them into the sandbox.
    task, _config = _study(tmp_path)
    project = task / "workspace"
    (project / "README").symlink_to(task / "admin_api_key.txt")
    (project / "notes").symlink_to(task / "annotation_output")
    (project / "src").mkdir()
    (project / "src" / "main.py").write_text("x")
    (project / "alias.py").symlink_to(project / "src" / "main.py")   # inside: kept
    settings = SandboxSettings(mode=backend, sandbox_root=str(tmp_path / "boxes"))
    if backend == "container":
        from potato.sandbox.container import ContainerBackend
        workspace = ContainerBackend(str(project), settings)._prepare_workspace("sess12345678")
    else:
        from potato.sandbox import bubblewrap
        with patch.object(bubblewrap.BubblewrapBackend, "preflight", return_value=None):
            workspace = bubblewrap.BubblewrapBackend(str(project), settings).create("sess12345678")
    assert sorted(os.listdir(workspace)) == ["alias.py", "app.py", "src"]
    assert open(os.path.join(workspace, "alias.py")).read() == "x"

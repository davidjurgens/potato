"""Guards for the canonical Docker image.

None of these need a Docker daemon. The entrypoint is POSIX sh, so its logic
runs under /bin/sh directly, and the Dockerfile and .dockerignore are read as
text. That matters because the properties worth guarding here are the ones a
green build would not catch: an image that publishes a researcher's annotation
output or admin key, and a multi-worker start that silently drops annotations.

The one thing left uncovered is whether the image actually builds and serves,
which the publish workflow's smoke test does on real hardware.
"""

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DOCKERFILE = os.path.join(REPO_ROOT, "Dockerfile")
ENTRYPOINT = os.path.join(REPO_ROOT, "docker-entrypoint.sh")
DOCKERIGNORE = os.path.join(REPO_ROOT, ".dockerignore")
WORKFLOW = os.path.join(REPO_ROOT, ".github", "workflows", "docker-publish.yml")


@pytest.fixture(scope="module")
def dockerfile():
    with open(DOCKERFILE) as handle:
        return handle.read()


@pytest.fixture(scope="module")
def dockerignore_entries():
    entries = []
    with open(DOCKERIGNORE) as handle:
        for line in handle:
            line = line.strip()
            if line and not line.startswith("#"):
                entries.append(line)
    return entries


# touch lives here; gunicorn lives in the virtualenv. Pinning PATH keeps a test
# that must not start a server from starting one on a machine that has it.
SYSTEM_PATH_ONLY = {"PATH": "/usr/bin:/bin"}


def run_entrypoint(args=(), env=None, cwd=None):
    """Execute the entrypoint under /bin/sh with a controlled environment."""
    environment = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    environment.update(env or {})
    return subprocess.run(
        ["/bin/sh", ENTRYPOINT, *args],
        env=environment, cwd=cwd or REPO_ROOT,
        capture_output=True, text=True, timeout=30,
    )


class TestEntrypointWorkerGuard:
    """Two workers means duplicate assignment and silently lost annotations.

    Potato holds the item pool, the assignment queue and per-user state in
    memory per process, and rewrites user_state.json in full on every save. This
    guard is the only thing standing between a deploy and that data loss, so it
    is asserted on the artifact rather than assumed from the source.
    """

    def test_refuses_to_start_with_multiple_workers(self, tmp_path):
        (tmp_path / "config.yaml").write_text("task_dir: .\n")
        result = run_entrypoint(env={"GUNICORN_WORKERS": "4"}, cwd=str(tmp_path))
        assert result.returncode == 1
        assert "per-process" in result.stderr

    def test_the_override_is_documented_in_the_error(self, tmp_path):
        (tmp_path / "config.yaml").write_text("task_dir: .\n")
        result = run_entrypoint(env={"GUNICORN_WORKERS": "2"}, cwd=str(tmp_path))
        assert "POTATO_ALLOW_MULTIWORKER=1" in result.stderr

    def test_explicit_override_gets_past_the_guard(self, tmp_path):
        """Someone who insists should reach the config check, not the guard."""
        result = run_entrypoint(
            env={"GUNICORN_WORKERS": "4", "POTATO_ALLOW_MULTIWORKER": "1"},
            cwd=str(tmp_path))
        assert "per-process" not in result.stderr
        assert "config file not found" in result.stderr

    def test_one_worker_is_the_default(self, dockerfile):
        assert "GUNICORN_WORKERS=1" in dockerfile


class TestEntrypointConfigCheck:
    def test_missing_config_names_the_mount(self, tmp_path):
        result = run_entrypoint(cwd=str(tmp_path))
        assert result.returncode == 1
        assert "config file not found" in result.stderr
        # The overwhelmingly common cause is a wrong -v argument.
        assert "/app" in result.stderr

    def test_missing_config_lists_what_is_there(self, tmp_path):
        (tmp_path / "config.yml").write_text("")     # .yml, not .yaml
        result = run_entrypoint(cwd=str(tmp_path))
        assert "config.yml" in result.stderr

    def test_potato_config_selects_the_file(self, tmp_path):
        (tmp_path / "other.yaml").write_text("task_dir: .\n")
        result = run_entrypoint(env={"POTATO_CONFIG": "missing.yaml"},
                                cwd=str(tmp_path))
        assert "missing.yaml" in result.stderr


@pytest.mark.skipif(os.geteuid() == 0,
                    reason="root writes to read-only directories anyway")
class TestEntrypointWriteProbe:
    """An unwritable /app is the most likely first failure of the whole image.

    Potato writes annotation output, potato.log and its SQLite databases into
    the project directory. A bind mount carries the host's ownership, and the
    container's uid matches it only by coincidence — so this fires on any
    directory created by root (which is every DigitalOcean droplet before the
    fix) and on any host account whose uid is not 1000 (which is every GitHub
    runner). Docker Desktop ignores ownership on bind mounts, so it passes on a
    Mac and fails on Linux.

    Without the probe the symptom is a PermissionError thirty frames into a
    gunicorn worker traceback, printed after the process has given up.
    """

    @pytest.fixture
    def unwritable_project(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        (project / "config.yaml").write_text("task_dir: .\n")
        project.chmod(stat.S_IRUSR | stat.S_IXUSR)
        yield str(project)
        project.chmod(stat.S_IRWXU)

    def test_refuses_rather_than_failing_inside_gunicorn(self, unwritable_project):
        result = run_entrypoint(cwd=unwritable_project)
        assert result.returncode == 1
        assert "not writable by uid" in result.stderr

    def test_names_both_ways_out(self, unwritable_project):
        result = run_entrypoint(cwd=unwritable_project)
        assert "chown -R 1000:1000" in result.stderr
        assert "--user" in result.stderr

    def test_says_why_the_directory_has_to_be_writable(self, unwritable_project):
        """Otherwise the reader assumes a read-only project would be fine."""
        assert "annotation output" in run_entrypoint(cwd=unwritable_project).stderr

    def test_the_override_exists_for_a_deliberate_read_only_mount(
            self, unwritable_project):
        """For a project whose writable paths are mounted separately."""
        result = run_entrypoint(env={"POTATO_ALLOW_READONLY_APP": "1"},
                                cwd=unwritable_project)
        assert "not writable by uid" not in result.stderr

    def test_the_refusal_does_not_point_at_data(self, unwritable_project):
        """It said to write everything under /data, which the path check
        refuses: output_annotation_dir must be inside the project."""
        stderr = run_entrypoint(cwd=unwritable_project).stderr
        assert "/data" not in stderr and "POTATO_ALLOW_READONLY_APP" in stderr

    def test_a_writable_project_passes_the_probe(self, tmp_path):
        (tmp_path / "config.yaml").write_text("task_dir: .\n")
        result = run_entrypoint(env=SYSTEM_PATH_ONLY, cwd=str(tmp_path))
        assert "not writable by uid" not in result.stderr
        # Reaching the banner means the probe passed and the exec was next.
        assert "Starting Potato" in result.stdout

    def test_the_probe_leaves_nothing_behind(self, tmp_path):
        (tmp_path / "config.yaml").write_text("task_dir: .\n")
        run_entrypoint(env=SYSTEM_PATH_ONLY, cwd=str(tmp_path))
        assert [p.name for p in tmp_path.iterdir()] == ["config.yaml"]

    def test_a_command_override_skips_the_probe(self, unwritable_project):
        """`docker run potato potato validate x.yaml` needs no writable mount."""
        result = run_entrypoint(["echo", "hi"], cwd=unwritable_project)
        assert result.returncode == 0
        assert result.stdout.strip() == "hi"

    def test_the_probe_is_not_a_special_builtin_redirect(self):
        """`: > file` is fatal in dash when the redirect fails.

        POSIX makes a redirection error on a special built-in exit the shell,
        so the message this check exists to print never gets reached. The first
        version of the check had exactly that bug.
        """
        with open(ENTRYPOINT) as handle:
            source = handle.read()
        assert "touch " in source
        assert ": > " not in source


class TestEntrypointBundleFetch:
    """Image-only hosts receive the project as a tarball fetched at start.

    Render shipped without this: the provider set POTATO_BUNDLE_URL and nothing
    read it, so the service booted the bare image and exited at the config
    check. These run the real entrypoint against a file:// URL.
    """

    # sha256sum is /sbin on macOS and /usr/bin on Debian; gunicorn is absent,
    # so a successful fetch ends in exec failing rather than a running server.
    PATH = {"PATH": "/usr/bin:/bin:/sbin:/usr/sbin"}

    @staticmethod
    def _bundle(tmp_path, files, keep=("annotation_output", "project.sqlite")):
        import hashlib
        import tarfile
        src = tmp_path / "src"
        src.mkdir()
        for name, body in files.items():
            target = src / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body)
        (src / ".potato-keep").write_text("\n".join(keep) + "\n")
        archive = tmp_path / "bundle.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for entry in sorted(src.iterdir()):
                tar.add(entry, arcname=entry.name)
        sha = hashlib.sha256(archive.read_bytes()).hexdigest()
        return f"file://{archive}", sha

    def _run(self, app, url, sha=None, **extra):
        env = dict(self.PATH, POTATO_BUNDLE_URL=url, **extra)
        if sha:
            env["POTATO_BUNDLE_SHA256"] = sha
        return run_entrypoint(env=env, cwd=str(app))

    def test_fetched_config_gets_past_the_config_check(self, tmp_path):
        url, sha = self._bundle(tmp_path, {"config.yaml": "task_dir: .\n"})
        app = tmp_path / "app"
        app.mkdir()
        result = self._run(app, url, sha)
        assert "config file not found" not in result.stderr
        assert (app / "config.yaml").read_text() == "task_dir: .\n"
        assert (app / ".potato-bundle-sha").read_text().strip() == sha
        assert not (app / ".potato-staging").exists()

    def test_a_fetch_failed_variable_in_the_environment_is_ignored(self, tmp_path):
        url, sha = self._bundle(tmp_path, {"config.yaml": "task_dir: .\n"})
        app = tmp_path / "app"
        app.mkdir()
        result = self._run(app, url, sha, fetch_failed="1")
        assert "could not download" not in result.stderr
        assert (app / "config.yaml").read_text() == "task_dir: .\n"

    def test_checksum_mismatch_refuses_and_writes_nothing(self, tmp_path):
        url, _sha = self._bundle(tmp_path, {"config.yaml": "task_dir: .\n"})
        app = tmp_path / "app"
        app.mkdir()
        result = self._run(app, url, "0" * 64)
        assert result.returncode == 1
        assert "checksum mismatch" in result.stderr
        assert not (app / "config.yaml").exists()

    def test_unreachable_url_says_so(self, tmp_path):
        app = tmp_path / "app"
        app.mkdir()
        result = self._run(app, f"file://{tmp_path}/missing.tar.gz")
        assert result.returncode == 1
        assert "could not download" in result.stderr

    @staticmethod
    def _curl_that_reports_success(tmp_path):
        """A curl that exits 0 and writes nothing, as macOS 27's curl does
        after a failed transfer when --retry is given."""
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "curl"
        fake.write_text("#!/bin/sh\necho 'curl: (22) 404' >&2\nexit 0\n")
        fake.chmod(0o755)
        return {"PATH": f"{bin_dir}:{TestEntrypointBundleFetch.PATH['PATH']}"}

    def test_failed_download_is_caught_when_curl_exits_0(self, tmp_path):
        app = tmp_path / "app"
        app.mkdir()
        env = dict(self._curl_that_reports_success(tmp_path),
                   POTATO_BUNDLE_URL="https://example.invalid/bundle.tar.gz")
        result = run_entrypoint(env=env, cwd=str(app))
        assert result.returncode == 1
        assert "could not download" in result.stderr

    def test_a_stale_tarball_is_never_installed(self, tmp_path):
        # A start that died between download and extraction left its tarball.
        url, _sha = self._bundle(tmp_path, {"config.yaml": "task_dir: .\n# old\n"})
        app = tmp_path / "app"
        app.mkdir()
        (app / ".potato-staging.tar.gz").write_bytes(
            (tmp_path / "bundle.tar.gz").read_bytes())
        env = dict(self._curl_that_reports_success(tmp_path),
                   POTATO_BUNDLE_URL="https://example.invalid/bundle.tar.gz")
        result = run_entrypoint(env=env, cwd=str(app))
        assert result.returncode == 1
        assert "could not download" in result.stderr
        assert not (app / "config.yaml").exists()

    def test_an_update_never_replaces_collected_data(self, tmp_path):
        url, sha = self._bundle(tmp_path, {
            "config.yaml": "task_dir: .\n# v2\n",
            "annotation_output/.gitkeep": "",
            "project.sqlite": "empty from the bundle",
        })
        app = tmp_path / "app"
        (app / "annotation_output" / "alice").mkdir(parents=True)
        (app / "annotation_output" / "alice" / "user_state.json").write_text("{}")
        (app / "project.sqlite").write_text("real data")
        (app / "config.yaml").write_text("task_dir: .\n# v1\n")
        self._run(app, url, sha)
        assert "# v2" in (app / "config.yaml").read_text()
        assert (app / "annotation_output" / "alice" / "user_state.json").exists()
        assert (app / "project.sqlite").read_text() == "real data"

    def test_a_matching_marker_skips_the_download(self, tmp_path):
        app = tmp_path / "app"
        app.mkdir()
        (app / "config.yaml").write_text("task_dir: .\n")
        (app / ".potato-bundle-sha").write_text("abc\n")
        # The URL does not exist; reaching it would fail the start.
        result = self._run(app, f"file://{tmp_path}/missing.tar.gz", "abc")
        assert "already in place" in result.stdout
        assert "could not download" not in result.stderr

    def test_bundle_token_is_sent_as_a_bearer_header(self, tmp_path):
        """A private HF Dataset serves the bundle only with the token."""
        import http.server
        import threading

        _url, _sha = self._bundle(tmp_path, {"config.yaml": "task_dir: .\n"})
        payload = (tmp_path / "bundle.tar.gz").read_bytes()
        seen = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen["auth"] = self.headers.get("Authorization")
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        app = tmp_path / "app"
        app.mkdir()
        try:
            self._run(app, f"http://127.0.0.1:{server.server_port}/b.tar.gz",
                      POTATO_BUNDLE_TOKEN="hf_secret")
        finally:
            thread.join(timeout=10)
            server.server_close()
        assert seen.get("auth") == "Bearer hf_secret"
        assert (app / "config.yaml").exists()


class TestEntrypointCommandOverride:
    def test_arguments_replace_the_server(self, tmp_path):
        result = run_entrypoint(["echo", "hello"], cwd=str(tmp_path))
        assert result.returncode == 0
        assert result.stdout.strip() == "hello"

    def test_override_does_not_require_a_config(self, tmp_path):
        """`docker run potato sh` must work in an empty directory."""
        result = run_entrypoint(["true"], cwd=str(tmp_path))
        assert result.returncode == 0


class TestDockerfile:
    def test_installs_from_setup_py_not_requirements(self, dockerfile):
        """requirements.txt is a development superset: pytest, selenium, docs.

        Installing it would put the whole test toolchain in a published image.
        """
        instructions = "\n".join(line for line in dockerfile.splitlines()
                                 if not line.lstrip().startswith("#"))
        assert "requirements.txt" not in instructions
        assert re.search(r"pip install [\"']?\.", instructions)

    def test_copies_only_what_the_install_needs(self, dockerfile):
        copied = re.findall(r"^COPY (?!--from)(.+)$", dockerfile, re.M)
        sources = []
        for line in copied:
            parts = line.split()
            sources.extend(parts[:-1])
        allowed = {"setup.py", "MANIFEST.in", "README.md", "potato/",
                   "docker-entrypoint.sh"}
        assert set(sources) <= allowed, (
            f"Dockerfile copies {set(sources) - allowed} into the image. Every "
            "added path is published to ghcr.io — check it holds no data or "
            "credentials before allowing it here.")

    def test_runs_as_a_non_root_user(self, dockerfile):
        assert re.search(r"^USER potato", dockerfile, re.M)
        # HuggingFace Spaces requires uid 1000 specifically.
        assert "-u 1000" in dockerfile

    def test_user_switch_precedes_the_entrypoint(self, dockerfile):
        """A USER after ENTRYPOINT would still run the server as root."""
        assert dockerfile.index("USER potato") < dockerfile.index("ENTRYPOINT")

    def test_ships_sqlite3_for_safe_pulls(self, dockerfile):
        """`deploy pull` snapshots WAL databases with `sqlite3 .backup`.

        Without the binary the pull silently falls back to copying the file,
        which yields a corrupt or stale database.
        """
        runtime = dockerfile[dockerfile.index("AS runtime"):]
        assert "sqlite3" in runtime

    def test_healthcheck_uses_the_unauthenticated_probe(self, dockerfile):
        assert "HEALTHCHECK" in dockerfile
        assert "/health" in dockerfile
        assert "/admin/health" not in dockerfile, (
            "/admin/health needs an API key; a HEALTHCHECK cannot supply one")

    def test_extras_are_a_build_arg(self, dockerfile):
        assert "ARG POTATO_EXTRAS" in dockerfile

    def test_is_multi_stage(self, dockerfile):
        """Keeps build-essential out of the published image."""
        assert dockerfile.count("FROM python:3.11-slim") == 2
        assert "COPY --from=builder" in dockerfile


class TestDockerignore:
    @pytest.mark.parametrize("path", [
        "annotation_output",     # real annotator records
        "admin_api_key.txt",     # a live credential
        "*.sqlite",              # the project database
        ".potato",               # deploy secret store
        ".git",
        "internal",              # untracked, not for publication
        "demo",
    ])
    def test_excludes_data_and_secrets(self, path, dockerignore_entries):
        assert path in dockerignore_entries, (
            f"'{path}' is not in .dockerignore; it would enter the build context "
            "and could be published to ghcr.io")

    @pytest.mark.parametrize("path", ["potato/models", "examples", "tests", "docs"])
    def test_excludes_bulk_that_the_image_does_not_need(self, path,
                                                        dockerignore_entries):
        assert path in dockerignore_entries

    def test_keeps_what_the_install_needs(self, dockerignore_entries):
        """An over-broad ignore breaks the build in a way that is hard to read."""
        for needed in ("setup.py", "MANIFEST.in", "README.md", "potato",
                       "docker-entrypoint.sh"):
            assert needed not in dockerignore_entries


class TestPublishWorkflow:
    @pytest.fixture(scope="class")
    def workflow(self):
        with open(WORKFLOW) as handle:
            return yaml.safe_load(handle)

    def test_is_valid_yaml_with_a_build_job(self, workflow):
        assert "build" in workflow["jobs"]

    def test_builds_both_architectures(self, workflow):
        text = open(WORKFLOW).read()
        assert "linux/amd64" in text and "linux/arm64" in text

    def test_pull_requests_do_not_push(self, workflow):
        steps = workflow["jobs"]["build"]["steps"]
        push_step = next(s for s in steps if s.get("name") == "Build and push")
        assert "pull_request" in str(push_step["with"]["push"])

    def test_publishes_a_core_and_an_all_variant(self, workflow):
        variants = workflow["jobs"]["build"]["strategy"]["matrix"]["include"]
        assert {v["extras"] for v in variants} == {"", "all"}

    def _tag_rules(self, workflow):
        steps = workflow["jobs"]["build"]["steps"]
        meta = next(s for s in steps if s.get("name") == "Compute tags")
        return [line.strip() for line in meta["with"]["tags"].splitlines() if line.strip()]

    def test_the_version_tag_is_pushed_only_by_a_release_tag(self, workflow):
        """Master pushes used to push <version> too: 86c7f56a overwrote :2.9.4
        and 7d5f819b overwrote :2.10.0 with unreleased code."""
        version_rule = next(r for r in self._tag_rules(workflow)
                            if "steps.version.outputs.version" in r)
        assert "enable=${{ startsWith(github.ref, 'refs/tags/v') }}" in version_rule

    def test_latest_comes_only_from_the_default_branch(self, workflow):
        latest_rule = next(r for r in self._tag_rules(workflow) if "value=latest" in r)
        assert "is_default_branch" in latest_rule

    def test_a_newer_branch_run_cancels_an_older_one(self, workflow):
        """Two master runs overlapped and the older finished last, so :latest
        went back to 7d5f819b after 6b281231 was pushed."""
        concurrency = workflow["concurrency"]
        assert "github.ref" in concurrency["group"]
        assert "!startsWith(github.ref, 'refs/tags/')" in concurrency["cancel-in-progress"]

    @pytest.mark.parametrize("ref_type,ref_name,ok", [
        ("tag", "v9.9.9", True),
        ("tag", "v9.9.8", False),
        ("branch", "master", True),
    ])
    def test_a_release_tag_must_match_setup_py(self, workflow, tmp_path,
                                               ref_type, ref_name, ok):
        steps = workflow["jobs"]["build"]["steps"]
        script = next(s for s in steps if s.get("id") == "version")["run"]
        (tmp_path / "setup.py").write_text("setup(version='9.9.9')\n")
        result = subprocess.run(
            ["bash", "-e", "-c", script], cwd=tmp_path, capture_output=True, text=True,
            env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(tmp_path / "out"),
                 "GITHUB_REF_TYPE": ref_type, "GITHUB_REF_NAME": ref_name})
        assert (result.returncode == 0) is ok, result.stdout + result.stderr

    def test_refusal_checks_do_not_pipe_docker_into_grep(self, workflow):
        """Under `set -o pipefail` that pattern inverts its own result.

        Both refusal checks expect the container to exit non-zero. Piped into
        grep, the pipeline reports the failing `docker run` even when grep
        matched, so a guard that fired correctly reads as one that did not.
        That is exactly how the multi-worker check failed once the ownership
        fix let the smoke test reach it.
        """
        steps = workflow["jobs"]["build"]["steps"]
        script = next(s["run"] for s in steps
                      if "Smoke test" in s.get("name", ""))
        assert "pipefail" in script, "the assumption behind this test changed"
        offenders = [line.strip() for line in script.splitlines()
                     if "docker run" in line and "| grep" in line]
        assert not offenders, (
            f"docker run piped into grep under pipefail: {offenders}. Capture "
            "the output first: out=$(docker run ... 2>&1 || true)")

    def test_both_container_refusals_are_asserted(self, workflow):
        """A published image that cannot diagnose its own misuse is worse than
        one that fails loudly, because the symptom lands on the researcher."""
        steps = workflow["jobs"]["build"]["steps"]
        script = next(s["run"] for s in steps
                      if "Smoke test" in s.get("name", ""))
        assert "per-process" in script
        assert "not writable by uid" in script

    def test_the_smoke_project_is_given_to_the_container_user(self, workflow):
        """The checkout belongs to the runner account, not to uid 1000, so a
        bind mount of it straight from $PWD cannot be written to."""
        steps = workflow["jobs"]["build"]["steps"]
        script = next(s["run"] for s in steps
                      if "Smoke test" in s.get("name", ""))
        assert "chown -R 1000:1000" in script

    def test_smoke_tests_before_anyone_depends_on_the_tag(self, workflow):
        """The push used to run first, so a broken image reached the tag and
        the smoke test only reported it afterwards. Two runs published images
        that could not boot before this was reordered."""
        steps = workflow["jobs"]["build"]["steps"]
        names = [s.get("name", "") for s in steps]
        smoke = next(i for i, n in enumerate(names) if "Smoke test" in n)
        push = next(i for i, n in enumerate(names) if n == "Build and push")
        assert smoke < push, (
            "the image is pushed before it is tested, so `latest` can point at "
            "an image that does not boot")

    def test_the_tested_image_is_the_one_that_gets_pushed(self, workflow):
        """A test build with different build-args would prove nothing."""
        steps = workflow["jobs"]["build"]["steps"]
        test_build = next(s for s in steps if s.get("name") == "Build for testing")
        push = next(s for s in steps if s.get("name") == "Build and push")
        assert test_build["with"]["build-args"] == push["with"]["build-args"]
        assert test_build["with"]["context"] == push["with"]["context"]
        # Same cache scope, so the push reuses the exact layers just tested
        # rather than rebuilding amd64 from scratch.
        assert test_build["with"]["cache-to"] == push["with"]["cache-to"]

    def test_the_test_build_is_loadable_and_not_pushed(self, workflow):
        """buildx cannot load a multi-platform image, and a test build that
        pushed would defeat the point of testing first."""
        steps = workflow["jobs"]["build"]["steps"]
        test_build = next(s for s in steps if s.get("name") == "Build for testing")
        assert test_build["with"]["load"] is True
        assert "push" not in test_build["with"]
        assert test_build["with"]["platforms"] == "linux/amd64"

    def test_pull_requests_are_smoke_tested_too(self, workflow):
        """Nothing is pushed on a PR, so the test can run unconditionally —
        which is the only way a broken Dockerfile fails in review."""
        steps = workflow["jobs"]["build"]["steps"]
        smoke = next(s for s in steps if "Smoke test" in s.get("name", ""))
        assert "if" not in smoke, (
            "the smoke test is skipped on pull requests, so a broken image is "
            "found only after merge")

    def test_the_image_name_matches_what_the_provider_pulls(self):
        from potato.deploy.providers.local import DEFAULT_IMAGE
        assert DEFAULT_IMAGE.startswith("ghcr.io/"), DEFAULT_IMAGE
        # The workflow publishes ghcr.io/<owner>/<repo>; the provider default
        # must name the same image or `deploy up` pulls something that is not
        # there.
        # The tag is the installed version, which the workflow publishes from
        # each v* tag; `latest` ran whatever release was newest on the day.
        from potato import __version__
        assert DEFAULT_IMAGE.endswith(f":{__version__}")
        assert "steps.version.outputs.version" in open(WORKFLOW).read()


# Read by path, not imported: once create_app() has loaded the module as
# `routes`, importing it again as `potato.routes` re-runs its @app.route
# decorators and Flask refuses the duplicate endpoints.
_ROUTES_SOURCE = Path(__file__).resolve().parents[2] / "potato" / "routes.py"


class TestHealthEndpoint:
    """The probe the container, the load balancer and `deploy up` all poll."""

    def test_route_is_registered_unauthenticated(self):
        source = _ROUTES_SOURCE.read_text()
        assert 'app.add_url_rule("/health", "health", health' in source, (
            "the /health route must be registered in configure_routes; a "
            "module-level @app.route alone 404s on the live server")

    def test_reports_nothing_beyond_liveness(self):
        """It is reachable without a session, so its body is public."""
        source = _ROUTES_SOURCE.read_text()
        start = source.index('def health():')
        body = source[start:source.index('@app.route("/admin/health"', start)]
        for leak in ("annotation_task_name", "config.get", "task_name",
                     "get_annotations", "users"):
            assert leak not in body, f"/health exposes {leak} without auth"

    def test_the_session_guard_lets_it_through(self):
        import potato.flask_server as flask_server
        source = open(flask_server.__file__).read()
        assert "'/health'" in source


class TestGunicornControlSocket:
    """gunicorn 26 opens a control socket under $HOME/.gunicorn/. Run with a
    host uid that has no passwd entry, HOME is / and every boot logged
    "Control server error: Permission denied: '/.gunicorn'"."""

    def _fake_gunicorn(self, tmp_path, help_text):
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        record = tmp_path / "argv"
        script = bin_dir / "gunicorn"
        script.write_text(
            "#!/bin/sh\n"
            f'if [ "$1" = "--help" ]; then echo "{help_text}"; exit 0; fi\n'
            f'echo "$@" > "{record}"\n')
        script.chmod(0o755)
        project = tmp_path / "project"
        project.mkdir()
        (project / "config.yaml").write_text("task_dir: .\n")
        result = run_entrypoint(env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
                                cwd=str(project))
        assert result.returncode == 0, result.stderr
        return record.read_text().split()

    def test_disabled_when_gunicorn_supports_it(self, tmp_path):
        argv = self._fake_gunicorn(tmp_path, "  --no-control-socket   Disable control socket.")
        assert argv[0] == "--no-control-socket"

    def test_not_passed_to_a_gunicorn_without_the_flag(self, tmp_path):
        """gunicorn before 26 refuses an unknown flag and would not start."""
        argv = self._fake_gunicorn(tmp_path, "  --bind ADDRESS")
        assert "--no-control-socket" not in argv
        assert argv[0] == "--bind"

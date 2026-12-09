"""
``potato transcripts vad``: speech regions written into a data file, for a
video scheme's ``speech_activity_key`` lane.

The backends are replaced here (faster-whisper and sherpa-onnx are optional
extras); what is tested is the merging, the backend choice and fallback, and
what the command writes. The real Silero path was run by hand on synthesized
speech (2 s silence, then speech): it found [[1.916, 4.58]], and the
diarization fallback [[1.955, 4.52]].
"""

import json
import os
import subprocess
import sys

import pytest

from potato import transcript_cli
from potato.server_utils.transcripts import vad
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory


@pytest.fixture
def workdir():
    path = create_test_directory("transcript_vad")
    yield path
    cleanup_test_directory(path)


def test_merge_regions_sorts_joins_and_rounds():
    assert vad.merge_regions([(5, 6), (1, 2.00049), (1.9, 3), (4, 4)]) == [[1, 3], [5, 6]]
    assert vad.merge_regions([(1, 2), (2.2, 3)], gap=0.25) == [[1, 3]]
    assert vad.merge_regions([]) == []


def test_auto_uses_silero_when_it_imports(monkeypatch):
    monkeypatch.setattr(vad, "silero_available", lambda: True)
    monkeypatch.setattr(vad, "silero_regions", lambda path, **o: [[1.0, 2.0]])
    monkeypatch.setattr(vad, "diarization_regions",
                        lambda path, **o: pytest.fail("diarization should not run"))
    assert vad.speech_regions("x.wav") == ([[1.0, 2.0]], "silero")


def test_auto_falls_back_to_diarization(monkeypatch):
    monkeypatch.setattr(vad, "silero_available", lambda: False)
    monkeypatch.setattr(vad, "diarization_regions", lambda path, **o: [[0.5, 1.5]])
    assert vad.speech_regions("x.wav") == ([[0.5, 1.5]], "diarization")


def test_diarization_turns_are_merged_whoever_spoke(monkeypatch):
    from potato.server_utils.transcripts import diarize
    monkeypatch.setattr(diarize, "is_available", lambda: True)
    monkeypatch.setattr(diarize, "diarize_file", lambda path, **o: [
        {"start": 0.0, "end": 2.0, "speaker": "A"}, {"start": 1.5, "end": 3.0, "speaker": "B"},
        {"start": 5.0, "end": 6.0, "speaker": "A"}])
    assert vad.diarization_regions("x.wav") == [[0.0, 3.0], [5.0, 6.0]]


def test_no_backend_says_what_to_install(monkeypatch):
    from potato.server_utils.transcripts import diarize
    monkeypatch.setattr(vad, "silero_available", lambda: False)
    monkeypatch.setattr(diarize, "is_available", lambda: False)
    with pytest.raises(vad.VadError, match="potato-annotation\\[transcribe\\]"):
        vad.speech_regions("x.wav")
    with pytest.raises(vad.VadError, match="backend must be"):
        vad.speech_regions("x.wav", backend="webrtc")


def _data(workdir, items, name="data.json"):
    path = os.path.join(workdir, name)
    with open(path, "w") as fh:
        if name.endswith(".jsonl"):
            fh.write("\n".join(json.dumps(i) for i in items) + "\n")
        else:
            json.dump(items, fh)
    return path


def _media(workdir, name="clip.mp4"):
    os.makedirs(os.path.join(workdir, "media"), exist_ok=True)
    path = os.path.join(workdir, "media", name)
    open(path, "wb").close()
    return path


class TestCommand:
    @pytest.fixture(autouse=True)
    def fake_backend(self, monkeypatch):
        self.calls = []

        def regions(path, backend="auto", **options):
            self.calls.append((os.path.basename(path), backend, options))
            return [[1.0, 2.5], [4.0, 6.0]], "silero"
        monkeypatch.setattr(vad, "speech_regions", regions)
        monkeypatch.setattr(vad, "silero_available", lambda: True)

    def test_writes_the_field_and_skips_what_it_cannot_read(self, workdir, capsys):
        _media(workdir)
        data = _data(workdir, [{"id": "a", "video_url": "/media/clip.mp4"},
                               {"id": "b", "video_url": "https://cdn.example.org/b.mp4"},
                               {"id": "c", "text": "no media here"}])
        assert transcript_cli.main(["vad", data, "--field", "speech",
                                    "--min-silence-ms", "500",
                                    "--no-fetch-remote"]) == 0
        items = json.load(open(data))
        assert items[0]["speech"] == [[1.0, 2.5], [4.0, 6.0]]
        assert "speech" not in items[1] and "speech" not in items[2]
        assert self.calls == [("clip.mp4", "auto", {"threshold": 0.5, "min_speech_ms": 250,
                                                     "min_silence_ms": 500, "pad_ms": 100})]
        out = capsys.readouterr().out
        assert "2 region(s)" in out and "SKIPPED" in out
        assert "speech_activity_key: speech" in out

    def test_jsonl_stays_jsonl_and_output_can_go_elsewhere(self, workdir):
        _media(workdir)
        data = _data(workdir, [{"id": "a", "video": "media/clip.mp4"}], "data.jsonl")
        out = os.path.join(workdir, "out.jsonl")
        assert transcript_cli.main(["vad", data, "-o", out]) == 0
        assert json.loads(open(out).read().splitlines()[0])["speech_activity"] == \
            [[1.0, 2.5], [4.0, 6.0]]
        assert "speech_activity" not in open(data).read()

    def test_media_dir_finds_files_by_name(self, workdir):
        _media(workdir, "talk.wav")
        data = _data(workdir, [{"id": "a", "audio_url": "/somewhere/else/talk.wav"}])
        assert transcript_cli.main(["vad", data, "--media-dir",
                                    os.path.join(workdir, "media")]) == 0
        assert json.load(open(data))[0]["speech_activity"]

    def test_existing_regions_are_kept_unless_overwrite(self, workdir):
        _media(workdir)
        data = _data(workdir, [{"id": "a", "video_url": "/media/clip.mp4",
                                "speech_activity": [[0, 1]]}])
        transcript_cli.main(["vad", data])
        assert json.load(open(data))[0]["speech_activity"] == [[0, 1]]
        assert self.calls == []
        transcript_cli.main(["vad", data, "--overwrite"])
        assert json.load(open(data))[0]["speech_activity"] == [[1.0, 2.5], [4.0, 6.0]]

    def test_dry_run_writes_nothing(self, workdir):
        _media(workdir)
        data = _data(workdir, [{"id": "a", "video_url": "/media/clip.mp4"}])
        before = open(data).read()
        assert transcript_cli.main(["vad", data, "--dry-run"]) == 0
        assert open(data).read() == before

    def test_a_failed_file_is_reported_and_fails_the_run(self, workdir, monkeypatch):
        _media(workdir)
        data = _data(workdir, [{"id": "a", "video_url": "/media/clip.mp4"}])

        def broken(path, **o):
            raise vad.VadError("Could not read audio")
        monkeypatch.setattr(vad, "speech_regions", broken)
        assert transcript_cli.main(["vad", data]) == 1


class _FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        for i in range(0, len(self.body), chunk_size):
            yield self.body[i:i + chunk_size]


class TestFetchRemote:
    @pytest.fixture(autouse=True)
    def fake_network(self, monkeypatch):
        from potato.server_utils import url_guard
        self.seen = []
        self.fetched = []

        def regions(path, backend="auto", **options):
            self.seen.append((os.path.basename(path), os.path.exists(path)))
            return [[0.5, 1.0]], "silero"
        monkeypatch.setattr(vad, "speech_regions", regions)
        monkeypatch.setattr(vad, "silero_available", lambda: True)
        monkeypatch.setattr(url_guard, "fetch", lambda url, **kw: (
            self.fetched.append(url) or _FakeResponse(b"x" * 3000)))

    def test_a_url_is_fetched_analysed_and_the_copy_deleted(self, workdir, capsys):
        data = _data(workdir, [{"id": "a", "video_url": "https://commons.example/clip.webm"}])
        assert transcript_cli.main(["vad", data, "--fetch-remote"]) == 0
        items = json.load(open(data))
        assert items[0]["speech_activity"] == [[0.5, 1.0]]
        assert items[0]["video_url"] == "https://commons.example/clip.webm"
        assert self.fetched == ["https://commons.example/clip.webm"]
        assert self.seen == [("media.webm", True)]

    def test_a_url_with_no_file_name_fails_that_item_only(self, workdir, capsys):
        data = _data(workdir, [{"id": "a", "video_url": "https://h.example/.."},
                               {"id": "b", "video_url": "https://h.example/b.mp4"}])
        transcript_cli.main(["vad", data, "--fetch-remote"])
        items = json.load(open(data))
        # "/.." has no extension: saved as "media" and analysed, not a crash.
        assert [s for s, _ in self.seen] == ["media", "media.mp4"]
        assert items[1]["speech_activity"] == [[0.5, 1.0]]

    def test_a_disk_error_is_a_failed_item_not_a_crash(self, workdir, capsys, monkeypatch):
        import builtins
        real_open = builtins.open

        def full_disk(path, mode="r", *a, **k):
            if "potato-vad-" in str(path) and "w" in mode:
                raise OSError(28, "No space left on device")
            return real_open(path, mode, *a, **k)
        data = _data(workdir, [{"id": "a", "video_url": "https://h.example/a.wav"}])
        monkeypatch.setattr(builtins, "open", full_disk)
        code = transcript_cli.main(["vad", data, "--fetch-remote", "--dry-run"])
        monkeypatch.setattr(builtins, "open", real_open)
        assert code == 1
        assert "could not save the download" in capsys.readouterr().out

    def test_hotlinked_media_is_fetched_by_default(self, workdir):
        data = _data(workdir, [{"id": "a", "audio_url": "https://commons.example/a.ogg"}])
        assert transcript_cli.main(["vad", data]) == 0
        assert self.fetched == ["https://commons.example/a.ogg"]
        assert json.load(open(data))[0]["speech_activity"] == [[0.5, 1.0]]

    def test_private_and_metadata_hosts_are_refused(self, workdir, capsys, monkeypatch):
        """A data file can name any URL, and fetching is on by default."""
        from potato.server_utils import url_guard
        monkeypatch.undo()          # the real guard, no network needed to refuse
        monkeypatch.setattr(vad, "speech_regions",
                            lambda path, **o: ([[0.5, 1.0]], "silero"))
        monkeypatch.setattr(vad, "silero_available", lambda: True)
        data = _data(workdir, [
            {"id": "a", "video_url": "http://127.0.0.1:8000/x.mp4"},
            {"id": "b", "video_url": "http://169.254.169.254/latest/meta-data"},
            {"id": "c", "video_url": "http://192.168.1.5/clip.webm"}])
        assert transcript_cli.main(["vad", data]) == 1
        out = capsys.readouterr().out
        assert out.count("FAILED (refused") == 3
        assert "--allow-private-hosts" in out
        assert all("speech_activity" not in i for i in json.load(open(data)))
        assert url_guard.fetch is not None

    def test_a_declared_size_over_the_cap_names_the_size_option(self, workdir, capsys,
                                                                monkeypatch):
        from potato.server_utils import url_guard

        def too_big(url, **kw):
            raise url_guard.URLNotAllowed("response is 999999999 bytes, over the "
                                          "524288000 byte limit")
        monkeypatch.setattr(url_guard, "fetch", too_big)
        data = _data(workdir, [{"id": "a", "video_url": "https://cdn.example.org/a.mp4"}])
        assert transcript_cli.main(["vad", data]) == 1
        out = capsys.readouterr().out
        assert "--max-download-mb" in out and "--allow-private-hosts" not in out

    def test_allow_private_hosts_skips_the_guard(self, workdir, monkeypatch):
        import requests
        got = []
        monkeypatch.setattr(requests, "get", lambda url, **kw: (
            got.append(url) or _FakeResponse(b"x" * 10)))
        data = _data(workdir, [{"id": "a", "video_url": "http://192.168.1.5/clip.webm"}])
        assert transcript_cli.main(["vad", data, "--allow-private-hosts"]) == 0
        assert got == ["http://192.168.1.5/clip.webm"] and self.fetched == []

    def test_no_fetch_remote_skips_urls_with_a_hint(self, workdir, capsys):
        data = _data(workdir, [{"id": "a", "video_url": "https://commons.example/clip.webm"}])
        assert transcript_cli.main(["vad", data, "--no-fetch-remote"]) == 0
        assert self.fetched == []
        assert "--no-fetch-remote" in capsys.readouterr().out

    def test_a_file_over_the_cap_fails_that_item(self, workdir, capsys, monkeypatch):
        from potato.server_utils import url_guard
        monkeypatch.setattr(url_guard, "fetch",
                            lambda url, **kw: _FakeResponse(b"x" * (2 << 20)))
        data = _data(workdir, [{"id": "a", "video_url": "https://commons.example/big.webm"}])
        assert transcript_cli.main(["vad", data, "--fetch-remote",
                                    "--max-download-mb", "1"]) == 1
        assert "larger than --max-download-mb" in capsys.readouterr().out
        assert self.seen == []


def test_silero_backend_refused_without_faster_whisper(workdir, monkeypatch, capsys):
    monkeypatch.setattr(vad, "silero_available", lambda: False)
    data = _data(workdir, [{"id": "a"}])
    assert transcript_cli.main(["vad", data, "--backend", "silero"]) == 1
    assert "faster-whisper" in capsys.readouterr().err


def test_importing_the_cli_loads_no_audio_stack():
    """The command is on the `potato` entry point; nothing heavy at import."""
    code = ("import sys, potato.transcript_cli, potato.server_utils.transcripts.vad; "
            "print(any(m.split('.')[0] in ('faster_whisper', 'sherpa_onnx', 'ctranslate2', "
            "'onnxruntime') for m in sys.modules))")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            cwd=os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
    assert result.stdout.strip() == "False", result.stderr


class TestVadOptionsAcrossVersions:
    """faster-whisper 1.2 names the speech threshold ``threshold``; 1.0 and 1.1,
    which setup.py allows, name it ``onset``. Passing ``threshold`` to 1.1
    raised TypeError (found driving segment proposals, 2026-12-09)."""

    def test_new_signature(self):
        from potato.server_utils.transcripts.vad import vad_option_kwargs

        class New:
            def __init__(self, threshold=0.5, min_speech_duration_ms=0,
                         min_silence_duration_ms=2000, speech_pad_ms=400):
                pass

        kw = vad_option_kwargs(New, 0.6, 250, 300, 100)
        assert kw["threshold"] == 0.6 and "onset" not in kw
        New(**kw)

    def test_old_signature(self):
        from potato.server_utils.transcripts.vad import vad_option_kwargs

        class Old:
            def __init__(self, onset=0.5, offset=0.35, min_speech_duration_ms=0,
                         max_speech_duration_s=float("inf"), min_silence_duration_ms=2000,
                         speech_pad_ms=400):
                pass

        kw = vad_option_kwargs(Old, 0.6, 250, 300, 100)
        assert kw["onset"] == 0.6 and "threshold" not in kw
        Old(**kw)

"""Files the server reads or writes because of item data stay inside the rules.

A sweep for the kind of file-access flaw outside reports keep finding. Each
test here failed before its fix:

- the listening-test audio route read any file under task_dir, the admin key
  included, and ignored the outside-sender mark (trace webhook items);
- the time-series signal resolver had the same task_dir fallback;
- the AI video helper fell back to the raw value when the media resolver
  refused it, so OpenCV/FFmpeg opened any file or rtsp:// URL;
- rows from Google Sheets, Drive, Dropbox and Hugging Face were trusted as the
  admin's own files;
- credential files the config names (SAML key, a data source's service
  account) and ingested traces were not server files;
- publish's bundle_media copied any file an item named;
- the KITTI and Cityscapes exporters wrote outside the export folder;
- the user roster was written with the umask;
- the embedders handed URLs of any scheme to FFmpeg;
- the microscopy fallback ignored the outside-sender mark;
- a recordings folder name had no owner, so a name with a colliding hash
  shared it;
- runtime asset routes served the admin key from an assets_dir of ".".
"""

import glob
import json
import os
import stat
import types
from unittest import mock

import pytest

from potato.server_utils.item_files import mark_untrusted, reading_item, resolve_item_file
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

SECRET = "SECRET-ADMIN-KEY"


@pytest.fixture
def task():
    root = create_test_directory("file_access_hardening")
    task_dir = os.path.join(root, "task")
    for sub in ("media", "clips", "data", "credentials", "saml", "ingested_traces",
                "annotation_output"):
        os.makedirs(os.path.join(task_dir, sub))
    files = {
        "admin_api_key.txt": SECRET,
        "clips/a.wav": "RIFF....WAVEfmt ",
        "media/m.wav": "RIFF....WAVEfmt ",
        "data/sig.csv": "t,v\n0,1\n1,2\n",
        "credentials/sa.json": '{"private_key": "PK"}',
        "saml/sp.key": "-----BEGIN PRIVATE KEY-----",
        "ingested_traces/t1.json": '{"secret": 1}',
        "annotation_output/out.csv": "t,v\n0,9\n",
    }
    for rel, text in files.items():
        with open(os.path.join(task_dir, rel), "w") as f:
            f.write(text)
    yield root, task_dir
    cleanup_test_directory(root)


class _Item:
    def __init__(self, data):
        self._data = data

    def get_data(self):
        return self._data


# -- listening test audio ------------------------------------------------

def _listen(task_dir, data):
    from flask import Flask
    from potato.listening import routes as lr
    cfg = {"task_dir": task_dir, "media_directory": "media",
           "annotation_schemes": [{"name": "lt", "annotation_type": "listening_test",
                                   "method": "acr"}]}
    app = Flask(__name__)
    app.secret_key = "x"
    lr.register_listening_routes(app, cfg)
    lr._config = cfg

    class ISM:
        def get_item(self, iid):
            return _Item(data)
    with mock.patch("potato.server_utils.item_access.refusal_for", return_value=None), \
            mock.patch("potato.item_state_management.get_item_state_manager",
                       return_value=ISM()):
        client = app.test_client()
        with client.session_transaction() as s:
            s["username"] = "annotator1"
        return client.get("/api/listening/audio/lt/t1/s1")


def test_listening_audio_never_serves_a_server_file(task):
    _root, task_dir = task
    r = _listen(task_dir, {"id": "t1", "stimuli": "admin_api_key.txt"})
    assert r.status_code == 404 and SECRET.encode() not in r.data


def test_listening_audio_reads_no_task_file_for_an_outside_item(task):
    _root, task_dir = task
    trusted = _listen(task_dir, {"id": "t1", "stimuli": "clips/a.wav"})
    assert trusted.status_code == 200            # the admin's own layout still works
    outside = _listen(task_dir, mark_untrusted({"id": "t1", "stimuli": "clips/a.wav"},
                                               "trace_ingestion"))
    assert outside.status_code == 404


# -- time-series signals -------------------------------------------------

def test_signal_files_follow_the_item_file_rules(task):
    from potato.science.signal_store import resolve_signal_path
    from potato.science.signals import SignalError
    _root, task_dir = task
    cfg = {"task_dir": task_dir, "media_directory": "media",
           "output_annotation_dir": "annotation_output"}
    assert resolve_signal_path(cfg, "data/sig.csv").endswith("sig.csv")
    with pytest.raises(SignalError):
        resolve_signal_path(cfg, "annotation_output/out.csv")
    with reading_item(mark_untrusted({}, "trace_ingestion")):
        with pytest.raises(SignalError):
            resolve_signal_path(cfg, "data/sig.csv")


# -- AI video help -------------------------------------------------------

@pytest.mark.parametrize("value", [
    "OUTSIDE",                                  # an absolute path outside media/
    "../../../../etc/hosts.mp4",
    "rtsp://127.0.0.1:9/x.mp4",
    "ftp://127.0.0.1/x.mp4",
])
def test_ai_video_help_opens_only_media_files_and_http(task, monkeypatch, value):
    from potato.ai import ai_cache
    root, task_dir = task
    if value == "OUTSIDE":
        value = os.path.join(root, "private.mp4")
        with open(value, "wb") as f:
            f.write(b"\0" * 16)
    monkeypatch.setattr(ai_cache, "config", {"task_dir": task_dir, "media_directory": "media"})
    opened = []

    class Endpoint:
        def query_with_image(self, *a, **k):
            return {}

        def extract_video_frames(self, path, **k):
            opened.append(path)
            return []

        def get_video_metadata(self, path):
            opened.append(path)
            return {}

    mgr = ai_cache.AiCacheManager.__new__(ai_cache.AiCacheManager)
    mgr._get_visual_endpoint = lambda: Endpoint()
    monkeypatch.setattr(ai_cache, "_resolve_item", lambda iid: _Item({"id": "t1", "video": value}))
    monkeypatch.setattr(ai_cache, "_get_scheme_field",
                        lambda aid, f, default=None: {"annotation_type": "video_annotation"}.get(f, default))
    result = mgr.generate_video_annotation("t1", 0, "scene_detection")
    assert opened == []
    assert "error" in result


# -- data source rows ----------------------------------------------------

@pytest.mark.parametrize("stype", ["google_sheets", "google_drive", "dropbox", "huggingface",
                                   "url", "s3"])
def test_rows_from_any_remote_source_are_outside_content(stype):
    from potato.data_sources.manager import DataSourceManager
    added = {}
    mgr = DataSourceManager.__new__(DataSourceManager)
    mgr._sources = {"src": types.SimpleNamespace(
        _config=types.SimpleNamespace(source_type=types.SimpleNamespace(value=stype)))}

    class ISM:
        def has_item(self, iid):
            return False

        def get_item(self, iid):
            return None

        def add_item(self, iid, item):
            added[iid] = item
    mgr._item_state_manager = ISM()
    mgr._prepare_displayed_text = lambda item: None
    mgr._id_key = "id"
    mgr.ingest_item({"id": "r1", "code": "credentials/sa.json"}, "src")
    assert added["r1"].get("_potato_untrusted_source") == f"data_source:{stype}"


def test_rows_from_a_local_file_source_stay_the_admins():
    from potato.data_sources.manager import DataSourceManager
    added = {}
    mgr = DataSourceManager.__new__(DataSourceManager)
    mgr._sources = {"src": types.SimpleNamespace(
        _config=types.SimpleNamespace(source_type=types.SimpleNamespace(value="file")))}
    mgr._item_state_manager = types.SimpleNamespace(
        has_item=lambda iid: False, get_item=lambda iid: None,
        add_item=lambda iid, item: added.update({iid: item}))
    mgr._prepare_displayed_text = lambda item: None
    mgr._id_key = "id"
    mgr.ingest_item({"id": "r1"}, "src")
    assert "_potato_untrusted_source" not in added["r1"]


# -- config-named credential files ---------------------------------------

def test_credential_files_the_config_names_are_server_files(task):
    from potato.media.paths import resolve_media_path
    _root, task_dir = task
    cfg = {"task_dir": task_dir, "media_directory": ".",
           "data_sources": [{"type": "google_sheets", "credentials_file": "credentials/sa.json"}],
           "authentication": {"sso": {"saml": {"sp_key_file": "saml/sp.key"}}}}
    for rel in ("credentials/sa.json", "saml/sp.key", "ingested_traces/t1.json"):
        assert resolve_item_file(cfg, rel) is None, rel
        assert resolve_media_path(cfg, rel) == (None, None), rel
    assert resolve_item_file(cfg, "data/sig.csv")          # ordinary data still reads


def test_tls_keys_and_expanded_credential_paths_are_server_files(task, monkeypatch):
    _root, task_dir = task
    with open(os.path.join(task_dir, "server.key"), "w") as f:
        f.write("-----BEGIN PRIVATE KEY-----")
    monkeypatch.setenv("POTATO_TEST_PROJ", task_dir)
    cfg = {"task_dir": task_dir, "media_directory": "media", "ssl_key": "server.key",
           "data_sources": [{"type": "gcs",
                             "credentials_file": "${POTATO_TEST_PROJ}/credentials/sa.json"}]}
    assert resolve_item_file(cfg, "server.key") is None
    assert resolve_item_file(cfg, "credentials/sa.json") is None


# -- publish bundle_media -------------------------------------------------

def test_publish_bundles_only_project_media(task):
    from potato.publish.preprocessing import _collect_media
    root, task_dir = task
    outside = os.path.join(root, "outside")
    os.makedirs(outside)
    with open(os.path.join(outside, "private.png"), "wb") as f:
        f.write(b"\x89PNG")
    with open(os.path.join(task_dir, "media", "ok.png"), "wb") as f:
        f.write(b"\x89PNG")
    cfg = {"task_dir": ".", "media_directory": "media",
           "__config_file__": os.path.join(task_dir, "config.yaml")}
    items = {
        "t1": {"id": "t1", "image": "../outside/private.png"},
        "t2": {"id": "t2", "image": os.path.join(outside, "private.png")},
        "t3": mark_untrusted({"id": "t3", "image": "../outside/private.png"}, "trace_ingestion"),
        "t4": {"id": "t4", "image": "/media/ok.png"},
    }
    warnings = []
    found = _collect_media(types.SimpleNamespace(config=cfg, items=items), warnings)
    assert [os.path.basename(p) for p in found] == ["ok.png"]
    assert all(os.path.realpath(p).startswith(os.path.realpath(task_dir)) for p in found)


# -- KITTI and Cityscapes -------------------------------------------------

@pytest.mark.parametrize("exporter", ["kitti", "cityscapes"])
def test_an_item_id_cannot_name_a_file_outside_the_export(task, exporter):
    from potato.export.base import ExportContext
    from potato.export.cityscapes_exporter import CityscapesExporter
    from potato.export.kitti_exporter import KITTIExporter
    root, _task_dir = task
    cls = {"kitti": KITTIExporter, "cityscapes": CityscapesExporter}[exporter]
    out = os.path.join(root, "exp", "a", "export_out")
    iid = "../../ESCAPED"
    scheme = {"annotation_type": "image_annotation", "name": "img", "tools": ["bbox"],
              "labels": ["car"]}
    config = {"annotation_schemes": [scheme],
              "item_properties": {"id_key": "id", "text_key": "image_url"}}
    items = {iid: {"id": iid, "image_url": "https://cdn.example/imgs/", "width": 100,
                   "height": 100}}
    ann = {"instance_id": iid, "user_id": "u1", "labels": {}, "spans": {},
           "image_annotations": {"img": [{"type": "bbox", "label": "car", "coordinates":
                                          {"x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2}}]}}
    ctx = ExportContext(config=config, annotations=[ann], items=items, schemas=[scheme],
                        output_dir=out)
    result = cls().export(ctx, out, {})
    escaped = glob.glob(os.path.join(root, "**", "ESCAPED*"), recursive=True)
    assert [p for p in escaped if not os.path.realpath(p).startswith(os.path.realpath(out))] == []
    assert result.files_written
    assert all(os.path.realpath(p).startswith(os.path.realpath(out)) for p in result.files_written)


# -- the user roster ------------------------------------------------------

def test_the_roster_is_private_and_replaced_whole(task):
    from potato.authentication import UserAuthenticator
    _root, task_dir = task
    path = os.path.join(task_dir, "user_config.json")
    auth = UserAuthenticator.__new__(UserAuthenticator)
    auth.userlist = ["ann"]
    auth.users = {"ann": {"username": "ann"}}
    auth._stored_password = lambda k: "pbkdf2$hash"
    old = os.umask(0o022)
    try:
        auth._write_roster(path)
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    with open(path) as f:
        assert json.loads(f.readline())["password"] == "pbkdf2$hash"
    assert [n for n in os.listdir(task_dir) if n.startswith(".user_config.")] == []


# -- embedders -----------------------------------------------------------

def test_embedders_read_only_files_inside_the_media_root(task):
    from potato.embedders.audio import AudioEmbeddingBackend
    _root, task_dir = task
    media = os.path.join(task_dir, "media")
    emb = AudioEmbeddingBackend(media_root=media)
    for ref in ("rtsp://127.0.0.1:9/x.wav", "ftp://h/x.wav", "tcp://127.0.0.1:9",
                "http://example.com/a.wav", os.path.join(task_dir, "admin_api_key.txt"),
                "/media/../data/sig.csv", "../annotation_output/out.csv", "/etc/hosts",
                os.path.join(task_dir, "clips", "a.wav")):
        assert emb.local_media(ref) is None, ref
    assert emb.local_media("m.wav").endswith("m.wav")
    assert emb.local_media("/media/m.wav").endswith("m.wav")
    assert emb.local_media(os.path.join(media, "m.wav")).endswith("m.wav")


def test_embedders_without_a_media_root_follow_the_project_rules(task):
    from potato.embedders.audio import AudioEmbeddingBackend
    _root, task_dir = task
    emb = AudioEmbeddingBackend()
    with mock.patch("potato.server_utils.config_module.config",
                    {"task_dir": task_dir, "media_directory": "media",
                     "output_annotation_dir": "annotation_output"}):
        assert emb.local_media("/media/m.wav").endswith("m.wav")
        assert emb.local_media("clips/a.wav").endswith("a.wav")
        for ref in ("admin_api_key.txt", "annotation_output/out.csv", "/etc/hosts",
                    "rtsp://127.0.0.1:9/x.wav"):
            assert emb.local_media(ref) is None, ref


# -- microscopy fallback --------------------------------------------------

def test_microscopy_reads_task_files_only_for_the_admins_items(task):
    from potato.science.microscopy_routes import resolve_item_path
    _root, task_dir = task
    cfg = {"task_dir": task_dir, "media_directory": "media"}
    assert resolve_item_path(cfg, "data/sig.csv")
    with reading_item(mark_untrusted({}, "trace_ingestion")):
        assert resolve_item_path(cfg, "data/sig.csv") is None


# -- recordings folders ---------------------------------------------------

def test_a_colliding_name_cannot_use_anothers_recordings_folder(task, monkeypatch):
    from potato import recordings
    _root, task_dir = task
    cfg = {"task_dir": task_dir, "output_annotation_dir": "annotation_output"}
    # Stand-in for a 40-bit hash collision between two names that clean alike.
    monkeypatch.setattr(recordings, "annotator_dir", lambda u: "alice_0123456789")
    rel = recordings.store_take(cfg, "alice", "i1", "rec", b"RIFF0000WAVE", "audio/wav")
    assert recordings.folder_owner(cfg, "alice") is True
    assert recordings.folder_owner(cfg, "alice.") is False
    with pytest.raises(PermissionError):
        recordings.store_take(cfg, "alice.", "i1", "rec", b"RIFF0000WAVE", "audio/wav")
    assert recordings.resolve(cfg, rel)
    assert recordings.resolve(cfg, "alice_0123456789/.owner") is None


# -- runtime assets -------------------------------------------------------

def test_runtime_assets_never_serve_server_files(task):
    from flask import Flask
    from werkzeug.exceptions import NotFound
    from potato.runtimes import routes as rr
    _root, task_dir = task
    app = Flask(__name__)
    cfg = {"task_dir": task_dir, "media_directory": "media",
           "output_annotation_dir": "annotation_output"}
    with app.test_request_context(), mock.patch.object(rr, "_registered_config", cfg), \
            mock.patch("potato.server_utils.config_module.config", {}):
        for rel in ("admin_api_key.txt", "annotation_output/out.csv"):
            with pytest.raises(NotFound):
                rr._safe_file(task_dir, rel, (".txt", ".json", ".csv"))
        assert rr._safe_file(task_dir, "data/sig.csv", (".csv",))


# -- volume prefill --------------------------------------------------------

def test_prefill_checks_the_seg_file_against_the_callers_items(task):
    """?seg= names a DICOM SEG whose masks the route returns; it is checked
    like ?volume=, ?rtstruct= and ?labelmap= against the caller's items."""
    from flask import Flask
    from potato.server_utils import media_item_access as mia
    _root, task_dir = task
    media = os.path.realpath(os.path.join(task_dir, "media"))
    app = Flask(__name__)
    app.secret_key = "x"
    app.add_url_rule("/prefill", endpoint="media_volume_prefill", view_func=lambda: "masks")
    app.before_request(mia.media_item_gate)
    owners = {os.path.join(media, "mine.nii"): {"mine"},
              os.path.join(media, "theirs_seg.dcm"): {"theirs"}}
    with mock.patch("potato.server_utils.config_module.config",
                    {"task_dir": task_dir, "media_directory": "media"}), \
            mock.patch.object(mia, "_current_index", return_value={}), \
            mock.patch.object(mia, "_holders", side_effect=lambda idx, p, roots: owners.get(p, set())), \
            mock.patch.object(mia, "may_read_one_of", side_effect=lambda u, h: "mine" in h), \
            mock.patch.object(mia, "_elevated", return_value=False):
        client = app.test_client()
        with client.session_transaction() as s:
            s["username"] = "ann"
        assert client.get("/prefill?schema=v&volume=mine.nii").status_code == 200
        r = client.get("/prefill?schema=v&volume=mine.nii&seg=theirs_seg.dcm")
        assert r.status_code == 403


def test_an_embedder_media_root_under_a_dot_directory_is_not_hidden(task):
    """A checkout under ~/.cache (CI's clean checkout is one) holds its media
    there; the dot directory is where the project is, not a hidden folder
    the reference names."""
    from potato.embedders.audio import AudioEmbeddingBackend
    root, _task_dir = task
    media = os.path.join(root, ".cache", "proj", "media")
    os.makedirs(media)
    with open(os.path.join(media, "m.wav"), "w") as f:
        f.write("RIFF")
    other = os.path.join(root, "elsewhere")
    os.makedirs(other)
    with mock.patch("potato.server_utils.config_module.config",
                    {"task_dir": other, "media_directory": "media"}):
        emb = AudioEmbeddingBackend(media_root=media)
        assert emb.local_media("m.wav").endswith("m.wav")

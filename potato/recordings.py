"""Audio that annotators record (the ``record_audio`` scheme).

The page records with MediaRecorder (static/record-audio.js) and uploads each
take here. A take is stored as a file under
``{output_annotation_dir}/recordings/{annotator}/`` and the scheme's answer is
a small JSON object naming the file (``{"file", "duration", "mime",
"takes"}``), saved through ``/updateinstance`` like any other answer.

Recordings are personal data, so a file is served only to the annotator who
made it and to admins. To have other people rate them, ``potato recordings
export`` copies them into another task's directory as items
(:func:`export_recordings`).

Routes (blueprint ``recordings``):

- ``POST /recordings/api/upload``: multipart ``instance_id``, ``schema``,
  ``audio`` and ``duration``; stores a take and returns its answer.
- ``GET  /recordings/file/<annotator dir>/<file>``: the audio itself.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import re
import shutil
import sys
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Largest take accepted. Five minutes of 64 kbit/s Opus is about 2.4 MB.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024

#: Container types the page may send, and the extension each is stored under.
MIME_EXTENSIONS = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "m4a",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")

#: Takes kept per annotator, item and scheme. The oldest is deleted when a
#: new one arrives; the answer always names the newest.
KEEP_TAKES = 3


def _looks_like(data: bytes, mime: str) -> bool:
    """Whether the bytes start the way the declared container does."""
    if mime == "audio/webm":
        return data[:4] == b"\x1a\x45\xdf\xa3"
    if mime == "audio/ogg":
        return data[:4] == b"OggS"
    if mime == "audio/mp4":
        return data[4:8] == b"ftyp"
    if mime == "audio/mpeg":
        return data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)
    if mime in ("audio/wav", "audio/x-wav"):
        return data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    return False


def annotator_dir(username: str) -> str:
    """A directory name for an annotator: readable, and unique per name."""
    digest = hashlib.sha256(str(username).encode("utf-8")).hexdigest()[:10]
    readable = _SAFE.sub("_", str(username)).strip("._")[:40] or "annotator"
    return f"{readable}_{digest}"


#: Written in each annotator's folder on its first take: the exact username.
#: annotator_dir() keeps 40 bits of a hash after the readable part, so a
#: second name that cleans to the same readable part ("alice." for "alice")
#: and is searched for a matching hash would share the folder; the marker
#: keeps the folder its first owner's. Never served: resolve() refuses dot
#: names.
OWNER_FILE = ".owner"


def folder_owner(config: Dict[str, Any], username: str) -> Optional[bool]:
    """True when ``username``'s folder is marked as theirs, False when it is
    marked as someone else's, None when it has no marker (yet)."""
    marker = os.path.join(recordings_root(config), annotator_dir(username), OWNER_FILE)
    try:
        with open(marker, "r", encoding="utf-8") as handle:
            return handle.read() == str(username)
    except FileNotFoundError:
        return None
    except OSError:
        return False


def _claim_folder(config: Dict[str, Any], username: str, target_dir: str) -> None:
    """Mark ``target_dir`` as ``username``'s, or raise PermissionError if
    another annotator's marker is already there."""
    marker = os.path.join(target_dir, OWNER_FILE)
    try:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if folder_owner(config, username) is False:
            raise PermissionError("this recordings folder belongs to another annotator")
        return
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(str(username))


def recordings_root(config: Dict[str, Any]) -> str:
    out = config.get("output_annotation_dir") or "annotation_output"
    if not os.path.isabs(out):
        out = os.path.join(config.get("task_dir") or ".", out)
    return os.path.join(os.path.abspath(out), "recordings")


def _base_mime(mime: str) -> str:
    return (mime or "").split(";", 1)[0].strip().lower()


def _take_prefix(instance_id: str, schema: str) -> str:
    # The hash keeps two ids that clean to the same text apart.
    digest = hashlib.sha256(f"{instance_id}\0{schema}".encode("utf-8")).hexdigest()[:8]
    return (f"{_SAFE.sub('_', str(instance_id))[:60]}__{_SAFE.sub('_', schema)[:40]}"
            f"__{digest}__")


def existing_takes(config: Dict[str, Any], username: str, instance_id: str,
                   schema: str) -> List[str]:
    """This annotator's stored takes for the item and scheme, oldest first."""
    folder = os.path.join(recordings_root(config), annotator_dir(username))
    if not os.path.isdir(folder):
        return []
    prefix = _take_prefix(instance_id, schema)
    return sorted(name for name in os.listdir(folder) if name.startswith(prefix))


def store_take(config: Dict[str, Any], username: str, instance_id: str, schema: str,
               data: bytes, mime: str) -> str:
    """Write one take and delete takes past ``KEEP_TAKES``; returns the new
    take's path relative to the recordings root."""
    extension = MIME_EXTENSIONS[_base_mime(mime)]
    folder = annotator_dir(username)
    now = time.time_ns()
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now / 1e9)) + f"{now // 1000 % 1000000:06d}"
    name = f"{_take_prefix(instance_id, schema)}{stamp}.{extension}"
    target_dir = os.path.join(recordings_root(config), folder)
    os.makedirs(target_dir, exist_ok=True)
    _claim_folder(config, username, target_dir)
    with open(os.path.join(target_dir, name), "wb") as handle:
        handle.write(data)
    for old in existing_takes(config, username, instance_id, schema)[:-KEEP_TAKES]:
        try:
            os.remove(os.path.join(target_dir, old))
        except OSError:
            logger.warning("Could not delete an old take %s", old)
    return f"{folder}/{name}"


def resolve(config: Dict[str, Any], relative: str) -> Optional[str]:
    """The absolute path of a stored take, or None when *relative* does not
    name a file inside the recordings root."""
    if not isinstance(relative, str) or not relative or "\\" in relative:
        return None
    parts = relative.split("/")
    if len(parts) != 2 or any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        return None
    root = recordings_root(config)
    path = os.path.realpath(os.path.join(root, *parts))
    if not path.startswith(os.path.realpath(root) + os.sep) or not os.path.isfile(path):
        return None
    return path


def answer_problem(value: Any, username: str) -> Optional[str]:
    """Why a saved record_audio answer cannot be stored, or None. It must be
    the JSON the upload returned, naming a take in the annotator's own folder."""
    answer = parse_answer(value)
    if answer is None:
        return "a record_audio answer must be the JSON the upload returned"
    if answer["file"].split("/", 1)[0] != annotator_dir(username):
        return "a record_audio answer must name one of the annotator's own recordings"
    duration = answer.get("duration")
    if duration is not None and (not isinstance(duration, (int, float)) or isinstance(duration, bool)
                                 or not math.isfinite(duration) or duration < 0):
        return "a record_audio answer's duration must be a positive number"
    return None


def parse_answer(value: Any) -> Optional[Dict[str, Any]]:
    """The stored answer of a record_audio scheme, or None."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) and isinstance(value.get("file"), str) else None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def _make_blueprint():
    from flask import Blueprint, abort, jsonify, request, send_file, session

    from potato.server_utils.origin_check import same_origin_required

    bp = Blueprint("recordings", __name__, url_prefix="/recordings")

    def _config():
        from potato.server_utils.config_module import config
        return config

    def _scheme(name, username):
        from potato.server_utils.schema_exclusivity import _find_scheme
        scheme = _find_scheme(name, username)
        return scheme if isinstance(scheme, dict) and scheme.get("annotation_type") == "record_audio" else None

    @bp.route("/api/upload", methods=["POST"])
    @same_origin_required
    def upload():
        """Store one take of a record_audio scheme and return its answer."""
        if "username" not in session:
            return jsonify({"error": "Authentication required"}), 401
        username = session["username"]
        instance_id = request.form.get("instance_id", "")
        schema = request.form.get("schema", "")
        audio = request.files.get("audio")
        if not instance_id or audio is None:
            return jsonify({"error": "instance_id, schema and an audio file are required"}), 400
        scheme = _scheme(schema, username)
        if scheme is None:
            return jsonify({"error": f"'{schema}' is not a record_audio scheme"}), 400
        from potato.item_state_management import get_item_state_manager
        if not get_item_state_manager().has_item(instance_id):
            return jsonify({"error": f"No item {instance_id!r} in this study"}), 404
        # A take is an answer on the item: only the caller's own items.
        from potato.server_utils.item_access import refusal_for
        refused = refusal_for(username, instance_id, write=True)
        if refused is not None:
            return refused
        mime = _base_mime(audio.mimetype or request.form.get("mime", ""))
        if mime not in MIME_EXTENSIONS:
            return jsonify({"error": f"recordings must be audio ({', '.join(sorted(MIME_EXTENSIONS))})"}), 415
        data = audio.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            return jsonify({"error": "The recording is too large"}), 413
        if not data:
            return jsonify({"error": "The recording is empty"}), 400
        if not _looks_like(data, mime):
            return jsonify({"error": f"The file is not {mime} audio"}), 415
        try:
            duration = round(float(request.form.get("duration", "")), 2)
        except ValueError:
            duration = float("nan")
        if not math.isfinite(duration) or duration <= 0:
            return jsonify({"error": "duration must be a positive number of seconds"}), 400
        limit = scheme.get("max_seconds", 60)
        if isinstance(limit, (int, float)) and duration > limit + 2:
            return jsonify({"error": f"The recording is longer than {limit} seconds"}), 400
        shortest = scheme.get("min_seconds") or 0
        if duration < shortest:
            return jsonify({"error": f"The recording is shorter than {shortest} seconds"}), 400
        if scheme.get("allow_rerecord") is False and existing_takes(
                _config(), username, instance_id, schema):
            return jsonify({"error": "This scheme does not allow recording again"}), 409
        try:
            takes = min(10000, max(1, int(request.form.get("takes", "1"))))
        except ValueError:
            takes = 1
        try:
            relative = store_take(_config(), username, instance_id, schema, data, mime)
        except PermissionError:
            logger.warning("Recording upload by %r refused: its folder name is "
                           "marked as another annotator's", username)
            return jsonify({"error": "This recording could not be stored"}), 409
        logger.info("Stored a recording for %s on %s (%s, %.1fs)", schema, instance_id, mime, duration)
        return jsonify({"file": relative, "duration": duration, "mime": mime, "takes": takes,
                        "url": f"/recordings/file/{relative}"})

    @bp.route("/file/<path:relative>", methods=["GET"])
    def serve(relative):
        """A stored recording, to the annotator who made it or an admin."""
        if "username" not in session:
            abort(401)
        username = session["username"]
        own = (relative.split("/", 1)[0] == annotator_dir(username)
               and folder_owner(_config(), username) is not False)
        if not own:
            from potato.admin import admin_dashboard
            if not admin_dashboard.check_admin_access():
                abort(403)
        path = resolve(_config(), relative)
        if path is None:
            abort(404)
        extension = path.rsplit(".", 1)[-1]
        mime = next((m for m, e in MIME_EXTENSIONS.items() if e == extension), "application/octet-stream")
        response = send_file(path, mimetype=mime, conditional=True)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    return bp


recordings_bp = _make_blueprint()


# ---------------------------------------------------------------------------
# Export: recordings as items for another task
# ---------------------------------------------------------------------------

def collect_recordings(config: Dict[str, Any], user_states: Iterable[Any]
                       ) -> List[Dict[str, Any]]:
    """Every stored recording: ``{annotator, instance_id, schema, file, path,
    duration, mime, takes}`` for each answer whose file exists and lies in
    that annotator's own directory."""
    names = {s.get("name") for s in config.get("annotation_schemes") or []
             if isinstance(s, dict) and s.get("annotation_type") == "record_audio"}
    rows = []
    for state in user_states:
        username = state.get_user_id()
        folder = annotator_dir(username)
        store = getattr(state, "instance_id_to_label_to_value", {}) or {}
        for instance_id, labels in store.items():
            for label, value in (labels or {}).items():
                if label.get_schema() not in names:
                    continue
                answer = parse_answer(value)
                if not answer or answer["file"].split("/", 1)[0] != folder:
                    continue
                path = resolve(config, answer["file"])
                if path is None:
                    continue
                rows.append({"annotator": username, "instance_id": str(instance_id),
                             "schema": label.get_schema(), "file": answer["file"], "path": path,
                             "duration": answer.get("duration"), "mime": answer.get("mime"),
                             "takes": answer.get("takes")})
    rows.sort(key=lambda r: (r["instance_id"], r["schema"], r["annotator"]))
    return rows


def export_recordings(config: Dict[str, Any], user_states: Iterable[Any], dest: str,
                      *, anonymize: bool = True, item_text: Optional[Dict[str, str]] = None
                      ) -> Tuple[str, int]:
    """Copy every recording into ``dest/media/recordings/`` and write
    ``dest/recordings.jsonl`` with one item per recording. Returns the data
    file's path and the number of items.

    Each item has ``id``, ``audio`` (``/media/recordings/<file>``, served
    when the receiving task sets ``media_directory: media``), ``source_id``,
    ``schema``, ``duration``, ``prompt`` (the source item's text, when known)
    and ``recorded_by``: a stable pseudonym (``speaker_1`` ...), or the
    username with ``anonymize=False``. A rater sees no username either way
    unless the receiving task displays that field.
    """
    rows = collect_recordings(config, user_states)
    media = os.path.join(dest, "media", "recordings")
    os.makedirs(media, exist_ok=True)
    speakers: Dict[str, str] = {}
    data_path = os.path.join(dest, "recordings.jsonl")
    with open(data_path, "w", encoding="utf-8") as out:
        for row in rows:
            speaker = speakers.setdefault(row["annotator"], f"speaker_{len(speakers) + 1}")
            digest = hashlib.sha256(row["file"].encode("utf-8")).hexdigest()[:12]
            extension = row["path"].rsplit(".", 1)[-1]
            name = f"rec_{digest}.{extension}"
            shutil.copyfile(row["path"], os.path.join(media, name))
            item = {
                "id": f"rec_{digest}",
                "audio": f"/media/recordings/{name}",
                "source_id": row["instance_id"],
                "schema": row["schema"],
                "recorded_by": speaker if anonymize else row["annotator"],
                "duration": row["duration"],
            }
            if item_text and row["instance_id"] in item_text:
                item["prompt"] = item_text[row["instance_id"]]
            out.write(json.dumps(item, ensure_ascii=False) + "\n")
    return data_path, len(rows)


def _load_user_states(config: Dict[str, Any]) -> List[Any]:
    """Every annotator's saved state under the output directory."""
    from potato.user_state_management import InMemoryUserState
    output = os.path.dirname(recordings_root(config))
    states = []
    if not os.path.isdir(output):
        return states
    for name in sorted(os.listdir(output)):
        user_dir = os.path.join(output, name)
        if os.path.isfile(os.path.join(user_dir, "user_state.json")):
            try:
                states.append(InMemoryUserState.load(user_dir))
            except Exception as exc:  # a damaged file should not stop the export
                logger.warning("Could not read %s: %s", user_dir, exc)
    return states


def _item_text(config: Dict[str, Any], config_dir: str) -> Dict[str, str]:
    """Item id -> text, from the config's data files, for the ``prompt`` field."""
    props = config.get("item_properties") or {}
    id_key, text_key = props.get("id_key", "id"), props.get("text_key", "text")
    out: Dict[str, str] = {}
    for entry in config.get("data_files") or []:
        path = entry.get("path") if isinstance(entry, dict) else entry
        if not isinstance(path, str):
            continue
        for base in (config_dir, config.get("task_dir") or "."):
            candidate = path if os.path.isabs(path) else os.path.join(base, path)
            if os.path.isfile(candidate):
                break
        else:
            continue
        try:
            with open(candidate, encoding="utf-8") as handle:
                text = handle.read()
            records = (json.loads(text) if candidate.endswith(".json")
                       else [json.loads(line) for line in text.splitlines() if line.strip()])
        except (OSError, ValueError):
            continue
        for record in records if isinstance(records, list) else []:
            if isinstance(record, dict) and id_key in record:
                out[str(record[id_key])] = str(record.get(text_key, ""))
    return out


def main(argv: Optional[List[str]] = None) -> int:
    """``potato recordings export <config> --to <dir>``"""
    parser = argparse.ArgumentParser(
        prog="potato recordings",
        description="Work with the audio annotators recorded in a record_audio scheme.")
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export", help="copy the recordings into another task as items to rate")
    export.add_argument("config_file")
    export.add_argument("--to", required=True, dest="dest",
                        help="the receiving task's directory; gets recordings.jsonl and media/recordings/")
    export.add_argument("--names", action="store_true",
                        help="put the recording annotator's username in recorded_by "
                             "(the default is a pseudonym, speaker_1, speaker_2, ...)")
    args = parser.parse_args(argv)

    import yaml
    with open(args.config_file, encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}
    states = _load_user_states(config)
    path, count = export_recordings(config, states, args.dest, anonymize=not args.names,
                                    item_text=_item_text(config, os.path.dirname(
                                        os.path.abspath(args.config_file))))
    print(f"Wrote {count} recording item(s) to {path}")
    if not count:
        print("No recordings found. Check that the config's output_annotation_dir is the "
              "one the study wrote to.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

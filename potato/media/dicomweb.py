"""
DICOMweb: volumes fetched from a PACS or a DICOMweb server instead of disk.

An item names a series on a server the config lists::

    {"id": "case_017", "volume": "dicomweb://pacs/studies/1.2.840.../series/1.2.840..."}

    dicomweb:
      servers:
        pacs:
          url: https://pacs.example.org/dicom-web
          token_env: PACS_TOKEN          # sent as a bearer token, when set

The server fetches the series with WADO-RS the first time someone opens the
item, keeps it under ``<task_dir>/.potato/dicomweb/`` (outside the media
directory, so /media never serves it, and outside the output directory, so
no backup copies it), and reads it like a series on disk: the same tag filter, the same refusals. The browser never talks to
the PACS and never sees a header.

Server names and URLs come only from the config: an item can name a server
and a series, never a URL, so item data cannot point Potato at another host.
A series no item names is refused (see media_item_access), so a signed-in
annotator cannot use Potato to read the rest of the archive.

``potato dicomweb list`` (QIDO-RS) writes items for a study's or a search's
series, and ``potato dicomweb push`` (STOW-RS) sends exported DICOM SEG and
SR files back.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

#: The URL path prefix the volume routes use for a DICOMweb series
#: (``dicomweb://pacs/...`` is sent as ``_dicomweb/pacs/...``).
ROUTE_PREFIX = "_dicomweb/"
SCHEME = "dicomweb://"
#: The most bytes one series fetch may bring in.
MAX_FETCH_BYTES = 2 * 1024 ** 3
TIMEOUT = 60
_UID = re.compile(r"^[0-9]+(\.[0-9]+)*$")
_locks: Dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


class DicomWebError(Exception):
    """A DICOMweb reference or fetch that failed; the message says why."""


def is_ref(value: Any) -> bool:
    return isinstance(value, str) and (value.startswith(SCHEME) or value.startswith(ROUTE_PREFIX))


def parse_ref(value: str) -> Tuple[str, str, str]:
    """``(server, study, series)`` from ``dicomweb://server/studies/S/series/R``
    (or the ``_dicomweb/`` route form)."""
    rest = value[len(SCHEME):] if value.startswith(SCHEME) else value[len(ROUTE_PREFIX):]
    parts = rest.strip("/").split("/")
    if len(parts) != 5 or parts[1] != "studies" or parts[3] != "series":
        raise DicomWebError("a DICOMweb volume is dicomweb://<server>/studies/<UID>/series/<UID>")
    server, study, series = parts[0], parts[2], parts[4]
    if not re.match(r"^[A-Za-z0-9_-]{1,64}$", server):
        raise DicomWebError(f"'{server}' is not a server name")
    for uid in (study, series):
        if len(uid) > 64 or not _UID.match(uid):
            raise DicomWebError(f"'{uid}' is not a DICOM UID")
    return server, study, series


def canonical_ref(value: str) -> str:
    server, study, series = parse_ref(value)
    return f"{SCHEME}{server}/studies/{study}/series/{series}"


def servers(config: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    block = ((config or {}).get("dicomweb") or {}).get("servers") or {}
    out = {}
    for name, item in block.items() if isinstance(block, dict) else []:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            continue
        url = item["url"].rstrip("/")
        if not url.startswith(("http://", "https://")):
            continue
        token = os.environ.get(str(item.get("token_env") or "")) if item.get("token_env") else ""
        out[str(name)] = {"url": url, "token": token or ""}
    return out


def _server(config, name: str) -> Dict[str, str]:
    found = servers(config).get(name)
    if not found:
        raise DicomWebError(f"no DICOMweb server '{name}' in the config (dicomweb.servers)")
    return found


def _headers(server: Dict[str, str], accept: str) -> Dict[str, str]:
    headers = {"Accept": accept}
    if server["token"]:
        headers["Authorization"] = f"Bearer {server['token']}"
    return headers


def cache_dir(config: Dict[str, Any]) -> Path:
    """Where fetched series are kept: ``dicomweb.cache_dir``, else
    ``<task_dir>/.potato/dicomweb``. Not in the output directory, which the
    data archive and the S3 and Hugging Face backups copy: these are the
    PACS's own files, patient headers and all. (The archive and both sinks
    also skip ``.potato`` and ``.dicomweb`` wherever they find them.)"""
    block = (config or {}).get("dicomweb") or {}
    if isinstance(block, dict) and block.get("cache_dir"):
        return Path(str(block["cache_dir"]))
    return Path((config or {}).get("task_dir") or ".") / ".potato" / "dicomweb"


def split_multipart(body: bytes, content_type: str) -> List[bytes]:
    """The parts of a multipart/related body, without their headers."""
    match = re.search(r'boundary="?([^";]+)"?', content_type or "")
    if not match:
        raise DicomWebError("the server's answer is not multipart (no boundary)")
    delimiter = b"--" + match.group(1).encode("ascii")
    parts = []
    for chunk in body.split(delimiter)[1:]:
        if chunk.startswith(b"--"):
            break                                   # the closing delimiter
        head, sep, payload = chunk.partition(b"\r\n\r\n")
        if not sep:
            continue
        if payload.endswith(b"\r\n"):
            payload = payload[:-2]
        parts.append(payload)
    return parts


def fetch_series(config: Dict[str, Any], ref: str, session=None) -> Path:
    """The series' directory in the cache, fetched with WADO-RS when absent."""
    import requests
    server_name, study, series = parse_ref(ref)
    server = _server(config, server_name)
    key = hashlib.sha256(f"{server_name}|{study}|{series}".encode()).hexdigest()[:32]
    target = cache_dir(config) / key
    done = target / ".complete"
    if done.exists():
        return target
    with _locks_lock:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        if done.exists():
            return target
        session = session or requests.Session()
        url = f"{server['url']}/studies/{study}/series/{series}"
        try:
            response = session.get(url, headers=_headers(
                server, 'multipart/related; type="application/dicom"'),
                timeout=TIMEOUT, stream=True, allow_redirects=False)
        except requests.RequestException as exc:
            raise DicomWebError(f"could not reach DICOMweb server '{server_name}': "
                                f"{type(exc).__name__}") from None
        if response.status_code in (401, 403):
            raise DicomWebError(f"DICOMweb server '{server_name}' refused the credentials")
        if response.status_code == 404:
            raise DicomWebError("the DICOMweb server has no such series")
        if not 200 <= response.status_code < 300:
            raise DicomWebError(f"DICOMweb server '{server_name}' answered HTTP "
                                f"{response.status_code}")
        body, size = bytearray(), 0
        for chunk in response.iter_content(1024 * 1024):
            size += len(chunk)
            if size > MAX_FETCH_BYTES:
                raise DicomWebError("the series is larger than Potato fetches "
                                    f"({MAX_FETCH_BYTES // 1024 ** 3} GB)")
            body.extend(chunk)
        # Split the bytearray as it is: a bytes() copy would double the peak.
        parts = split_multipart(body, response.headers.get("Content-Type", ""))
        del body
        if not parts:
            raise DicomWebError("the DICOMweb server sent no instances")
        partial = target.with_name(target.name + ".partial")
        shutil.rmtree(partial, ignore_errors=True)
        partial.mkdir(parents=True)
        for n, payload in enumerate(parts):
            (partial / f"{n:05d}.dcm").write_bytes(payload)
        shutil.rmtree(target, ignore_errors=True)
        partial.rename(target)
        done.write_text(canonical_ref(ref), encoding="utf-8")
    return target


# -- QIDO-RS listing and STOW-RS push -----------------------------------------

def list_series(config: Dict[str, Any], server_name: str, study: Optional[str] = None,
                modality: Optional[str] = None, session=None) -> List[Dict[str, Any]]:
    """Items (``id``, ``volume``, ``text``) for each series QIDO-RS finds.

    The text is the modality and instance count only: series descriptions
    and patient attributes can identify someone, and items are shown to
    annotators.
    """
    import requests
    server = _server(config, server_name)
    if study is not None and not _UID.match(study):
        raise DicomWebError(f"'{study}' is not a DICOM UID")
    url = f"{server['url']}/studies/{study}/series" if study else f"{server['url']}/series"
    params = {"Modality": modality} if modality else {}
    session = session or requests.Session()
    response = session.get(url, params=params, headers=_headers(server, "application/dicom+json"),
                           timeout=TIMEOUT, allow_redirects=False)
    if response.status_code == 204:
        return []
    if not 200 <= response.status_code < 300:
        raise DicomWebError(f"QIDO-RS answered HTTP {response.status_code}")

    def value(record, tag):
        found = (record.get(tag) or {}).get("Value") or []
        return found[0] if found else None
    items = []
    for record in response.json():
        study_uid = value(record, "0020000D") or study
        series_uid = value(record, "0020000E")
        if not study_uid or not series_uid:
            continue
        count = value(record, "00201209")
        mod = value(record, "00080060") or ""
        items.append({"id": series_uid,
                      "volume": f"{SCHEME}{server_name}/studies/{study_uid}/series/{series_uid}",
                      "text": " ".join(str(v) for v in (mod, f"{count} images" if count else "")
                                       if v)})
    return items


def push(config: Dict[str, Any], server_name: str, files: Iterable[str], session=None) -> int:
    """STOW-RS: send DICOM files (exported SEG and SR) to a server. Returns
    the number stored."""
    import requests
    server = _server(config, server_name)
    paths = [Path(f) for f in files]
    if not paths:
        return 0
    boundary = "potato-stow-" + hashlib.sha256(os.urandom(16)).hexdigest()[:16]
    body = bytearray()
    for path in paths:
        body += f"--{boundary}\r\nContent-Type: application/dicom\r\n\r\n".encode()
        body += path.read_bytes() + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    headers = _headers(server, "application/dicom+json")
    headers["Content-Type"] = f'multipart/related; type="application/dicom"; boundary={boundary}'
    session = session or requests.Session()
    response = session.post(f"{server['url']}/studies", data=bytes(body), headers=headers,
                            timeout=TIMEOUT, allow_redirects=False)
    if not 200 <= response.status_code < 300:
        raise DicomWebError(f"STOW-RS answered HTTP {response.status_code}")
    return len(paths)


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    import yaml
    parser = argparse.ArgumentParser(prog="potato dicomweb",
                                     description="List series on, or push files to, a DICOMweb "
                                                 "server named in a config's dicomweb.servers.")
    sub = parser.add_subparsers(dest="command", required=True)
    ls = sub.add_parser("list", help="write items (JSON lines) for the series QIDO-RS finds")
    ls.add_argument("config")
    ls.add_argument("--server", required=True)
    ls.add_argument("--study", help="a study UID; all series when not given")
    ls.add_argument("--modality", help="only series of this modality (CT, MR, ...)")
    ps = sub.add_parser("push", help="send DICOM files (exported SEG and SR) with STOW-RS")
    ps.add_argument("config")
    ps.add_argument("--server", required=True)
    ps.add_argument("files", nargs="+")
    args = parser.parse_args(argv)
    with open(args.config, encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}
    try:
        if args.command == "list":
            for item in list_series(config, args.server, args.study, args.modality):
                print(json.dumps(item))
        else:
            print(f"Stored {push(config, args.server, args.files)} file(s).")
    except DicomWebError as exc:
        print(f"potato dicomweb: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

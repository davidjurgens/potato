"""Files an item names, and which of them the server will read for display.

Some displays read a file when a field holds a path rather than content:
``code``, ``document``, ``spreadsheet`` and server-extracted ``pdf`` fields go
through the format handlers, and transcript fields read sidecar files. The
path comes from item data, so two rules apply to every such read.

**Items that arrived at runtime from outside are never read as paths.** A
trace posted to the ingestion webhook, pulled from Langfuse, or added through
MCP carries whatever keys its sender chose, and the webhook copies them all
onto the item so ``instance_display`` can name them. Before this, a trace with
``"patch": "user_config.json"`` had the server read that file and show it to
the annotator. Those items are marked with :data:`UNTRUSTED_KEY` when they are
added, and while one renders, :func:`resolve_item_file` refuses every path, so
the value is shown as the text it is.

**Every other item reads only inside the project.** A path must sit under
``task_dir`` or ``media_directory``, either as written or after symlinks are
resolved, so an admin's own symlink to a file elsewhere works. Whatever it
resolves to must not be the admin API key, the user database, the config file,
the annotation output directory, or a dotfile. Admin data naming such a file
is refused with a warning.
"""

from __future__ import annotations

import contextvars
import logging
import os
import re
from contextlib import contextmanager
from typing import Any, Iterator, Optional

logger = logging.getLogger(__name__)

#: Set by the server on an item it took from an outside sender. Written after
#: the sender's own keys, so a payload cannot set or clear it.
UNTRUSTED_KEY = "_potato_untrusted_source"

#: Outside senders whose items may name no media at all, not even a
#: ``/media/`` file or a URL: only what they send inline (a ``data:`` image).
#: A request to ``potato serve-model`` is from anyone holding its token.
STRICT_UNTRUSTED_SOURCES = ("serve-model",)

#: Runtime-item journal sources whose items are untrusted (see runtime_items).
UNTRUSTED_JOURNAL_SOURCES = ("trace_ingestion",)
UNTRUSTED_JOURNAL_PREFIXES = ("mcp:",)

#: File names that are never read for display or served, wherever they sit.
#: Compared case-insensitively (macOS and Windows file systems ignore case).
SENSITIVE_NAMES = frozenset({
    "admin_api_key.txt", "user_config.json", "mcp_tokens.json", "mcp_audit.jsonl",
    "session_revocations.json",
})
#: Suffixes of server databases (project.sqlite and its WAL files).
SENSITIVE_SUFFIXES = (".sqlite", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal")

#: Config keys that name a credential file wherever they sit in the config:
#: the SAML service-provider key (``sp_key_file``), a data source's
#: ``credentials_file``, a renamed MCP ``tokens_file``, and the like. Those
#: files usually live in the project folder, so a display field, a /media/
#: request with ``media_directory: "."``, or a shared sheet's cell could name
#: them like any other file there.
_SECRET_FILE_KEY = re.compile(
    r"(?:^|_)(?:key|keys|credential|credentials|secret|secrets|token|tokens|"
    r"private|password|passwords|cert)_(?:file|path)$"
    # The TLS key and certificate (top-level ssl_key / ssl_cert).
    r"|^(?:ssl|tls)_(?:key|cert)(?:_file|_path)?$")

#: Folders under task_dir that hold other people's content as the server
#: received it: traces posted to the ingestion webhook.
SENSITIVE_TASK_SUBDIRS = ("ingested_traces",)

_current_source: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "potato_untrusted_item_source", default=None)

_warned: set = set()
_WARNED_LIMIT = 256


def mark_untrusted(item_data: dict, source: str) -> dict:
    """Mark ``item_data`` (in place) as taken from an outside ``source``."""
    item_data[UNTRUSTED_KEY] = str(source or "runtime")
    return item_data


def untrusted_source(record: Any) -> Optional[str]:
    """The outside source ``record`` came from, or ``None`` for admin data."""
    if isinstance(record, dict):
        value = record.get(UNTRUSTED_KEY)
        if value:
            return str(value)
    return None


def journal_source_is_untrusted(source: Any) -> bool:
    text = str(source or "")
    return text in UNTRUSTED_JOURNAL_SOURCES or text.startswith(UNTRUSTED_JOURNAL_PREFIXES)


@contextmanager
def reading_item(record: Any) -> Iterator[None]:
    """While rendering ``record``, refuse file reads if it is untrusted.

    Nested renders keep the stricter setting: an untrusted outer item is not
    made trusted by an inner record that lacks the mark.
    """
    source = untrusted_source(record) or _current_source.get()
    token = _current_source.set(source)
    try:
        yield
    finally:
        _current_source.reset(token)


def current_untrusted_source() -> Optional[str]:
    return _current_source.get()


def _warn_once(key: str, message: str, *args) -> None:
    if key in _warned:
        return
    if len(_warned) < _WARNED_LIMIT:
        _warned.add(key)
    logger.warning(message, *args)


def _real(path: Optional[str]) -> Optional[str]:
    if not path or not isinstance(path, str):
        return None
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return None


def _inside(path: str, root: Optional[str]) -> bool:
    return bool(root) and (path == root or path.startswith(root.rstrip(os.sep) + os.sep))


def _identity(path: Optional[str]):
    """``(st_dev, st_ino)`` of ``path``, or ``None``. Compared instead of
    strings, so case variants and hard links name the same file."""
    if not path:
        return None
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    return (st.st_dev, st.st_ino)


def _config(config: Any) -> Any:
    if config is not None:
        return config
    try:
        from potato.server_utils.config_module import config as global_config
        return global_config
    except Exception:  # noqa: BLE001 - no config loaded: no project files are sensitive
        return {}


def _task_root(config: Any) -> Optional[str]:
    return _real(config.get("task_dir") or ".")


def _output_dir(config: Any) -> Optional[str]:
    output = config.get("output_annotation_dir")
    if not output:
        return None
    return output if os.path.isabs(output) else os.path.join(config.get("task_dir") or ".", output)


def _hidden_below(path: str, roots) -> bool:
    """Whether ``path`` has a component starting with "." beyond where the
    project lives: below the root it sits in, or, for a file outside every
    root (reached by an admin's symlink), below the deepest directory it
    shares with a root. Dot directories above the project (a checkout under
    ~/.cache) are where the project is, not something it names."""
    path = os.path.abspath(path)
    base = None
    for root in roots:
        if not root:
            continue
        try:
            common = os.path.commonpath([path, os.path.abspath(root)])
        except ValueError:          # different drives on Windows
            continue
        if base is None or len(common) > len(base):
            base = common
    rest = os.path.relpath(path, base) if base else path
    return any(part.startswith(".") and part not in (".", "..")
               for part in rest.split(os.sep))


def _named_secret_files(config: Any, depth: int = 0):
    """Every value in ``config`` under a key :data:`_SECRET_FILE_KEY`
    matches, relative values taken from ``task_dir``."""
    if depth > 8:
        return
    if isinstance(config, dict):
        items = config.items()
    elif isinstance(config, (list, tuple)):
        items = ((None, v) for v in config)
    else:
        return
    for key, value in items:
        if isinstance(key, str) and isinstance(value, str) and value \
                and _SECRET_FILE_KEY.search(key.lower()):
            yield value
        elif isinstance(value, (dict, list, tuple)):
            yield from _named_secret_files(value, depth + 1)


def is_sensitive_file(path: str, config: Any = None, extra_roots=()) -> bool:
    """Whether ``path`` is a server file never shown to annotators: credentials,
    the user database, the config file, the annotation output, a server
    database, or anything hidden. Files are compared by identity (device and
    inode), not by spelling."""
    config = _config(config)
    real = _real(path)
    if not real:
        return True
    name = os.path.basename(real).casefold()
    if name in SENSITIVE_NAMES or name.endswith(SENSITIVE_SUFFIXES):
        return True
    roots = [_task_root(config)] + [_real(r) for r in extra_roots if r]
    try:
        from potato.media.paths import media_root
        roots.append(_real(media_root(config)))
    except Exception:  # noqa: BLE001
        pass
    # ``extra_roots``: directories the caller reads from besides the project's
    # (an image_root), so a dot directory above them is not mistaken for one
    # the reference names.
    if _hidden_below(real, roots):
        return True
    ident = _identity(real)
    if ident is None:
        return False          # nothing there to leak; the caller reports "not found"
    auth = config.get("authentication") or {}
    task_dir = config.get("task_dir") or "."
    named_files = [config.get("__config_file__"),
                   auth.get("user_config_path") if isinstance(auth, dict) else None]
    # As the loaders read them: ${VAR} and ~ expanded, a relative value taken
    # from task_dir or from the working directory the server runs in.
    for value in _named_secret_files(config):
        value = os.path.expanduser(os.path.expandvars(value))
        if os.path.isabs(value):
            named_files.append(value)
        else:
            named_files += [os.path.join(task_dir, value), os.path.abspath(value)]
    for named in named_files:
        if named and _identity(named) == ident:
            return True
    folders = {_identity(_output_dir(config))}
    folders.update(_identity(os.path.join(task_dir, d)) for d in SENSITIVE_TASK_SUBDIRS)
    folders.discard(None)
    if folders:
        current = real
        while True:
            if _identity(current) in folders:
                return True
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
    return False


def resolve_item_file(config: Any, value: str, context: str = "display") -> Optional[str]:
    """The file an item's ``value`` names, or ``None`` if it must not be read.

    A relative path is tried against ``task_dir`` and then the working
    directory (the format handlers used to read it from there). It is read
    when it sits under ``task_dir`` or ``media_directory`` after symlinks are
    resolved, or, for a value with no ``..`` component, as written: that is
    how an admin's own symlink to files elsewhere works. A value with a
    hidden (".") component, and any target :func:`is_sensitive_file` names,
    is refused. Existence is not required; a missing file fails in the caller.
    """
    config = _config(config)
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()

    source = current_untrusted_source()
    if source:
        _warn_once(f"untrusted:{source}:{context}",
                   "%s: not reading %r as a file; the item came from %s, and values "
                   "from outside senders are shown as text", context, raw[:200], source)
        return None

    from potato.media.paths import media_root
    task_dir = config.get("task_dir") or "."
    media_dir = config.get("media_directory") or "media"
    media_lexical = media_dir if os.path.isabs(media_dir) else os.path.join(task_dir, media_dir)
    lexical_roots = [os.path.abspath(r) for r in (task_dir, media_lexical)]
    real_roots = [r for r in (_task_root(config), _real(media_root(config))) if r]

    parts = raw.replace("\\", "/").split("/")
    as_written = os.path.abspath(raw if os.path.isabs(raw) else os.path.join(task_dir, raw))
    if _hidden_below(as_written, lexical_roots):
        _warn_once(f"hidden:{raw}", "%s: refusing to read %s; hidden files and folders "
                   "are never read", context, raw)
        return None
    climbs = ".." in parts

    candidates = [raw] if os.path.isabs(raw) else [os.path.join(task_dir, raw), raw]
    pairs = [(os.path.abspath(c), _real(c)) for c in candidates]
    pairs = [(lex, real) for lex, real in pairs if real]
    chosen = next((p for p in pairs if os.path.exists(p[1])), pairs[0] if pairs else None)
    if chosen is None:
        return None
    lexical, real = chosen
    # The as-written check is only sound without "..": the kernel resolves a
    # symlink before applying the "..", so media/link/../x leaves the link's
    # target directory, while the text normalises to media/x.
    contained = any(_inside(real, r) for r in real_roots) or (
        not climbs and any(_inside(lexical, r) for r in lexical_roots))
    if not contained:
        _warn_once(f"outside:{real}",
                   "%s: refusing to read %s, which is outside task_dir and "
                   "media_directory. Move the file under one of them, or link to it "
                   "from there.", context, raw)
        return None
    if is_sensitive_file(real, config):
        _warn_once(f"sensitive:{real}",
                   "%s: refusing to read %s; it is a server file (credentials, users, "
                   "config, databases or annotation output) and is never shown to "
                   "annotators", context, raw)
        return None
    return real

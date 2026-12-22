"""
Beat, chord, key and section annotations as a music annotation project.

Input is one file or a folder of them, each with its audio beside it under the
same stem (``song01.jams`` + ``song01.wav``), copied into the project's
``media/``. Three kinds of file are read:

- ``.jams``: JAMS annotations (a dataset's reference annotations, or a model's
  output saved as JAMS). The beat, beat_position, chord, chord_harte,
  key_mode, segment_open, segment_salami_* and segment_tut namespaces are
  read; the first annotation of each kind is imported.
- ``.json`` written by the All-In-One Music Structure Analyzer (``allin1``):
  beats, downbeats and functional section labels.
- ``.beats``: one beat per line, ``time`` or ``time<TAB>position`` with 1 on a
  downbeat, as Beat This! and madmom's beat trackers write them.

The project has one ``tiered_annotation`` scheme, ``music``, with a tier per
kind of annotation the files hold: ``beats`` (music_role beat), ``chords``
(chord), ``key`` (key) and ``sections`` (segment). Each file's annotations are
pre-annotations, recorded as coming from the file, so annotators correct them
and the ``music_eval`` export scores the source against the corrections.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import _dh
from .base import ProjectImportResult, ProjectItem

MEDIA_EXTENSIONS = (".wav", ".flac", ".mp3", ".ogg", ".m4a", ".aac")
SCHEME_NAME = "music"
TIERS = {"beat": "beats", "chord": "chords", "key": "key", "segment": "sections"}
ORDER = ("beat", "chord", "key", "segment")
#: Which file wins a tier when two files describe one recording.
PRIORITY = ("jams", "allin1", "beats")


def _kind(path: Path) -> Optional[str]:
    suffix = path.suffix.lower()
    if suffix == ".jams":
        return "jams"
    if suffix == ".beats":
        return "beats"
    if suffix == ".json":
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        if isinstance(doc, dict) and isinstance(doc.get("beats"), list) \
                and ("segments" in doc or "downbeats" in doc):
            return "allin1"
    return None


class MusicImporter:
    format_name = "music"
    description = "Music annotations (JAMS, allin1 JSON, .beats) for correction"
    file_extensions = [".jams", ".json", ".beats"]

    def _files(self, path: Path) -> List[Path]:
        if path.is_dir():
            return sorted(p for p in path.iterdir() if _kind(p))
        return [path] if _kind(path) else []

    def detect_path(self, path: Path) -> bool:
        return bool(self._files(Path(path)))

    def parse_path(self, path: Path, options: Optional[dict] = None) -> ProjectImportResult:
        from potato.music import formats
        from potato.server_utils.schemas.tiered_annotation import clean_prefill
        path = Path(path)
        files = self._files(path)
        if not files:
            raise ValueError(f"no .jams, .beats or allin1 .json files at {path}")
        root = path if path.is_dir() else path.parent
        result = ProjectImportResult(source_format=self.description, text_key="text")
        # Files of one recording (song01.jams, song01.beats) make one item:
        # JAMS first, then allin1, then .beats, and a tier an earlier file
        # filled is not overwritten by a later one.
        by_stem: Dict[str, Dict[str, Any]] = {}
        files = sorted(files, key=lambda f: (f.stem, PRIORITY.index(_kind(f))))
        for f in files:
            if path.is_dir() and not _dh.within(f, [root]):
                result.warn(f"{f.name} links to a file outside the input folder; left out")
                result.skipped["files outside the input folder"] += 1
                continue
            kind = _kind(f)
            try:
                if kind == "jams":
                    doc = json.loads(f.read_text(encoding="utf-8"))
                    tiers, warnings = formats.from_jams(doc, TIERS)
                    for w in warnings:
                        result.warn(f"{f.name}: {w}")
                    duration = (doc.get("file_metadata") or {}).get("duration")
                elif kind == "allin1":
                    tiers = formats.from_allin1(json.loads(f.read_text(encoding="utf-8")),
                                                {"beat": TIERS["beat"], "segment": TIERS["segment"]})
                    duration = None
                else:
                    tiers = {TIERS["beat"]: formats.from_beats_file(
                        f.read_text(encoding="utf-8"), TIERS["beat"])}
                    duration = None
            except (OSError, ValueError, UnicodeDecodeError, AttributeError, TypeError) as exc:
                result.warn(f"{f.name} could not be read ({exc}); left out")
                result.skipped["unreadable files"] += 1
                continue
            entry = by_stem.setdefault(f.stem, {"files": [], "tiers": {}, "duration": None})
            entry["files"].append(f)
            for tier, anns in tiers.items():
                if tier in entry["tiers"]:
                    result.warn(f"{f.name}: {entry['files'][0].name} already gave {tier!r} for "
                                f"{f.stem}; this file's {tier} left out")
                    continue
                entry["tiers"][tier] = anns
            if entry["duration"] is None and duration is not None:
                entry["duration"] = duration
        roles = [role for role in ORDER
                 if any(entry["tiers"].get(TIERS[role]) for entry in by_stem.values())]
        if not by_stem:
            raise ValueError(f"no readable music annotation files at {path}")
        if not roles:
            raise ValueError(f"no beat, chord, key or section annotations in the files at {path}")

        result.schemes = [{
            "annotation_type": "tiered_annotation",
            "name": SCHEME_NAME,
            "description": "Check and correct the beats, chords, key and sections.",
            "source_field": "audio_url",
            "media_type": "audio",
            "tiers": [{"name": TIERS[role], "music_role": role} for role in roles],
        }]
        for stem, entry in by_stem.items():
            first = entry["files"][0]
            fields: Dict[str, Any] = {"text": first.name,
                                      "source_file": ", ".join(f.name for f in entry["files"])}
            media = next((first.with_suffix(ext) for ext in MEDIA_EXTENSIONS
                          if first.with_suffix(ext).exists()), None)
            if media is not None and not _dh.within(media, [root]):
                result.warn(f"{media.name} links to a file outside the input folder; not copied")
                result.skipped["files outside the input folder"] += 1
                media = None
            if media is not None:
                rel = f"media/{media.name}"
                result.media_files[rel] = str(media)
                fields["audio_url"] = f"/{rel}"
            else:
                result.warn(f"{first.name}: no audio file named {stem}.* beside it")
                fields["audio_url"] = ""
            try:
                if entry["duration"] is not None and float(entry["duration"]) > 0:
                    fields["duration"] = float(entry["duration"])
            except (TypeError, ValueError):
                pass
            answer, notes = clean_prefill(result.schemes[0], {"annotations": entry["tiers"]})
            for note in notes:
                result.warn(f"{stem}: {note}")
            item = ProjectItem(instance_id=stem, fields=fields)
            item.predictions[SCHEME_NAME] = answer
            item.prediction_sources[SCHEME_NAME] = {
                "model": "imported " + ", ".join(f"{_kind(f)} ({f.name})" for f in entry["files"])}
            result.items.append(item)
        return result

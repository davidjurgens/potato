"""
Turn a :class:`~potato.importers.text.base.TextImportResult` into a runnable
Potato project.

The CV side does the same job inside ``potato/importers/cli.py``. This lives in
its own module rather than beside it because the two produce different
projects -- an ``image_annotation`` scheme over image URLs versus a ``span``
scheme over text -- and the only thing they would actually share is the
directory layout.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Dict, List, Optional

import yaml

from potato.server_utils.config_schema import SCHEMA_URL

from .base import TextImportResult

logger = logging.getLogger(__name__)

SCHEMA_MODELINE = f"# yaml-language-server: $schema={SCHEMA_URL}"

#: The pre-annotation field the generated config reads. Matching the CV
#: importer's choice keeps one convention across both halves.
PREDICTION_FIELD = "predictions"


def username_map(result: TextImportResult) -> Dict[str, str]:
    """Source name -> Potato username for every coder and memo author.

    safe_username folds characters a login cannot hold, so "Ann Lee" and
    "Ann_Lee" would become one account holding two people's work; a later
    name that collides gets a numeric suffix instead."""
    from potato.importers.projects.writer import safe_username
    raw = set()
    for document in result.documents:
        raw.update(s.annotator for s in document.spans if s.annotator)
        for by_coder in document.label_coders.values():
            raw.update(by_coder)
    raw.update(m["author"] for m in result.memos if m.get("author"))
    out: Dict[str, str] = {}
    taken: set = set()
    for name in sorted(raw):
        base = safe_username(name)
        candidate, n = base, 2
        while candidate in taken:
            candidate, n = f"{base}_{n}", n + 1
        message = (f"'{name}' would have shared the username '{base}' with "
                   f"another coder; it is '{candidate}'.")
        if candidate != base and message not in result.warnings:
            result.warnings.append(message)
        taken.add(candidate)
        out[name] = candidate
    return out


def _coders(result: TextImportResult) -> List[str]:
    """Potato usernames of everyone the source credits with a coding."""
    names = username_map(result)
    coders = set()
    for document in result.documents:
        coders.update(names[s.annotator] for s in document.spans if s.annotator)
        for by_coder in document.label_coders.values():
            coders.update(names[c] for c in by_coder)
    return sorted(coders)


def build_config(schema_name: str, result: TextImportResult,
                 data_file: str, task_name: str,
                 keep_annotators: bool = False) -> dict:
    """Generate a runnable config for an imported text project."""
    schemes: List[dict] = []

    if result.labels:
        schemes.append({
            "annotation_type": "span",
            "name": schema_name,
            "description": "Correct the imported spans",
            "labels": [dict(label) for label in result.labels],
        })

    # Document-level schemes the importer derived (doccano categories, Prodigy
    # verdicts). Appended after the span scheme so the text-level task reads
    # first, which is the order the source tools present them in.
    schemes.extend(dict(scheme) for scheme in result.document_schemes)

    extra: Dict[str, object] = {}
    if result.qda:
        # A qualitative project arrives ready for QDA Mode: the codes become
        # the project codebook (seeded with the source's tree, colours and
        # descriptions), memos and cases are on.
        for scheme in schemes:
            if scheme.get("annotation_type") in ("span", "multiselect"):
                scheme["codebook"] = True
        extra["qda_mode"] = {"enabled": True}
        if result.case_key:
            # The importer wrote each item's case into this field; the
            # server's auto-detect builds the cases from it at start.
            extra["cases"] = {"enabled": True, "key": result.case_key,
                              "auto_detect": True,
                              "attributes": list(result.case_attributes)}
    coders = _coders(result) if keep_annotators else []
    if coders:
        # The coders have no Potato passwords; see projects/writer.py, which
        # makes the same choice for Label Studio and Argilla imports.
        extra["require_password"] = False
        extra["user_config"] = {"allow_all_users": False, "users": coders}

    config = {
        "port": 8000,
        "annotation_task_name": task_name,
        "task_dir": ".",
        "output_annotation_dir": "annotation_output/",
        "data_files": [data_file],
        "item_properties": {
            "id_key": "id",
            "text_key": "text",
        },
        "user_config": {
            "allow_all_users": True,
            "users": [],
        },
        "site_dir": "default",
        # Imported codings arrive as pre-annotations: every annotator sees them
        # as a starting point and their corrections replace them on save. They
        # are deliberately NOT written into anyone's user_state, which would
        # make imported work indistinguishable from human work and fabricate
        # agreement between annotators who never opened the item.
        "pre_annotation": {
            "enabled": True,
            "field": PREDICTION_FIELD,
            "allow_modification": True,
        },
    }
    config.update(extra)
    config["annotation_schemes"] = schemes
    return config


def write_data_file(path: Path, result: TextImportResult,
                    schema_name: str, keep_annotators: bool = False) -> None:
    """Write the items. Codings go in as pre-annotations, except, with
    ``keep_annotators``, those the source credits to a coder: they are
    written as that coder's saved work instead (see write_coder_states)."""
    from potato.importers._common import assert_unique_ids
    assert_unique_ids(d.instance_id for d in result.documents)
    with path.open("w", encoding="utf-8") as handle:
        for document in result.documents:
            # Extra fields first, the item's own last: a source field named
            # "id" or "text" must never replace them.
            row: Dict[str, object] = dict(document.extra)
            row["id"] = document.instance_id
            row["text"] = document.text

            predictions: Dict[str, object] = {}
            spans = [s for s in document.spans
                     if not (keep_annotators and s.annotator)]
            if spans:
                predictions[schema_name] = [
                    span.as_client_span(schema_name) for span in spans
                ]
            for scheme_name, value in document.labels.items():
                if keep_annotators and document.label_coders.get(scheme_name):
                    continue
                predictions[scheme_name] = value
            if predictions:
                row[PREDICTION_FIELD] = predictions

            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_coder_states(result: TextImportResult, output: Path,
                       schema_name: str, task_name: str) -> List[str]:
    """One user_state.json per coder the source credits, holding their own
    spans and whole-document codes, plus the roster entries that let them
    sign in. Real people's work, not fabricated: this is the text-import
    half of --keep-annotators."""
    from potato.importers.projects.writer import append_roster
    names = username_map(result)
    by_user: Dict[str, Dict[str, Dict[str, list]]] = {}
    for document in result.documents:
        for span in document.spans:
            if not span.annotator:
                continue
            user = names[span.annotator]
            entry = by_user.setdefault(user, {}).setdefault(
                document.instance_id, {"spans": [], "labels": []})
            entry["spans"].append([span.as_client_span(schema_name), "1"])
        for scheme_name, coders in document.label_coders.items():
            for coder, labels in coders.items():
                user = names[coder]
                entry = by_user.setdefault(user, {}).setdefault(
                    document.instance_id, {"spans": [], "labels": []})
                entry["labels"].extend(
                    [{"schema": scheme_name, "name": str(label)}, str(label)]
                    for label in labels)

    order = [d.instance_id for d in result.documents]
    written = []
    for user, items in sorted(by_user.items()):
        state = {
            "user_id": user,
            "max_assignments": -1,
            "instance_id_ordering": [iid for iid in order if iid in items],
            "current_instance_index": 0,
            "current_phase_and_page": ["annotation", task_name],
            "completed_phase_and_pages": [],
            "instance_id_to_label_to_value": {
                iid: e["labels"] for iid, e in items.items() if e["labels"]},
            "instance_id_to_span_to_value": {
                iid: e["spans"] for iid, e in items.items() if e["spans"]},
            "phase_to_page_to_label_to_value": {},
            "phase_to_page_to_span_to_value": {},
        }
        user_dir = output / "annotation_output" / user
        user_dir.mkdir(parents=True, exist_ok=True)
        path = user_dir / "user_state.json"
        path.write_text(json.dumps(state, indent=2, ensure_ascii=False),
                        encoding="utf-8")
        written.append(str(path))
    if by_user:
        written.append(append_roster(output, sorted(by_user)))
    return written


def _seeded_code_ids(labels: List[dict], project: str) -> Dict[str, str]:
    """Label name -> the id the codebook seed will give it
    (schema_bridge.deterministic_code_id over the parent chain)."""
    from potato.codebook.schema_bridge import deterministic_code_id
    from potato.codebook.store import ROOT
    parent_of = {l["name"]: l.get("parent") or "" for l in labels if l.get("name")}
    ids: Dict[str, str] = {}

    def resolve(name: str, depth: int = 0) -> str:
        if name in ids:
            return ids[name]
        parent = parent_of.get(name, "")
        parent_id = ROOT if not parent or parent not in parent_of or depth > 50 \
            else resolve(parent, depth + 1)
        ids[name] = deterministic_code_id(project, parent_id, name)
        return ids[name]

    for name in parent_of:
        resolve(name)
    return ids


def write_memos(result: TextImportResult, output: Path,
                task_name: str) -> int:
    """Write the source's notes as shared memos in the project database.
    Returns how many were written."""
    if not result.memos:
        return 0
    from potato.memos.service import create_memo
    names = username_map(result)
    code_ids = _seeded_code_ids(result.labels, task_name)
    written = 0
    for memo in result.memos:
        try:
            author = names.get(memo.get("author"), "import") if memo.get("author") else "import"
            if memo.get("code"):
                # About a code. The codebook is seeded from these labels at
                # server start, with ids derived from project, parent and
                # name, so the memo can name the id before the code exists.
                create_memo(str(output), project=task_name,
                            code_id=code_ids[memo["code"]], body=memo["body"],
                            created_by=author, visibility="shared")
            else:
                create_memo(
                    str(output), project=task_name,
                    instance_id=memo["instance_id"], body=memo["body"],
                    created_by=author, anchor=memo.get("anchor"), visibility="shared")
            written += 1
        except Exception as exc:  # noqa: BLE001 - one bad note is not the import
            result.warnings.append(
                f"A note on '{memo.get('instance_id')}' could not be written: {exc}")
    return written


def write_project(result: TextImportResult, output_dir: str, schema_name: str,
                  source: str, config_only: bool = False,
                  stem: Optional[str] = None,
                  keep_annotators: bool = False) -> List[str]:
    """
    Write the data file, config and README, and for a QDA source its memos
    (and, with ``keep_annotators``, each coder's saved work). Returns the
    paths written.
    """
    output = Path(output_dir)
    (output / "data").mkdir(parents=True, exist_ok=True)

    stem = stem or Path(source).stem or "imported"
    data_rel = os.path.join("data", f"{stem}.json")
    written: List[str] = []
    task_name = f"{stem} (imported)"

    if not config_only:
        data_path = output / data_rel
        write_data_file(data_path, result, schema_name,
                        keep_annotators=keep_annotators)
        written.append(str(data_path))
        if keep_annotators:
            written.extend(write_coder_states(result, output, schema_name, task_name))
        if write_memos(result, output, task_name):
            written.append(str(output / "project.sqlite"))

    config_path = output / "config.yaml"
    config = build_config(schema_name, result, data_rel, task_name,
                          keep_annotators=keep_annotators)
    with config_path.open("w", encoding="utf-8") as handle:
        # The modeline first: it is what switches on live validation in an
        # editor and tells a coding agent where the contract is.
        handle.write(SCHEMA_MODELINE + "\n")
        yaml.safe_dump(config, handle, sort_keys=False, default_flow_style=False,
                       allow_unicode=True)
    written.append(str(config_path))

    readme_path = output / "README.md"
    if readme_path.exists():
        logger.info("README.md already exists; leaving it alone")
    else:
        _write_readme(readme_path, result, source, schema_name)
        written.append(str(readme_path))

    return written


_QDA_README = """## Qualitative projects (REFI-QDA)

- A `.qdpx` import turns on QDA Mode and backs the code schemes with the
  project codebook, which is seeded from the imported codes, their tree,
  colours and descriptions.
- Notes attached to a source, a selection or a coding are memos (shared) on
  that item or passage. Cases and their variables are item fields
  (`case_id` and one field per variable), from which Potato builds the cases
  when the server starts.
- With `--keep-annotators`, each coder's codings are that coder's saved
  work, so agreement can be computed straight away; otherwise they are
  pre-annotations.

"""


def _write_readme(path: Path, result: TextImportResult, source: str,
                  schema_name: str) -> None:
    stats = result.stats
    qda_section = _QDA_README if result.qda else ""
    path.write_text(f"""# Imported text annotation project

Generated by `potato import` from `{Path(source).name}`.

- **Documents:** {stats.get('num_documents', 0)}
- **Spans:** {stats.get('num_spans', 0)}
- **Codes:** {stats.get('num_codes', 0)}

## Run it

```bash
potato start config.yaml -p 8000
```

## Notes

- Imported codings are *pre-annotations*. Every annotator sees them as a
  starting point, and they are only stored once someone saves -- so an item
  nobody opened exports as empty rather than as agreement that never happened.
- Offsets are 0-based Unicode code points with an exclusive end, and the text
  in `data/` is what they index. Where the source format could not record
  spacing exactly (CoNLL, in particular), the stored text is the reconstruction
  the offsets refer to.

{qda_section}## Export back out

```bash
python -m potato.export -c config.yaml -f qdpx -o ./export/
python -m potato.export -c config.yaml -f conll_2003 -o ./export/
```
""", encoding="utf-8")

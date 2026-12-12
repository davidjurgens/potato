"""
REFI-QDA ``.qdpx`` importer.

``.qdpx`` is how qualitative researchers move a project between NVivo,
ATLAS.ti, MAXQDA, Quirkos, Dedoose and QDA Miner. Potato had no mention of it
anywhere, which meant a researcher with a coded project had no way in --
the memos, the codebook and the cross-tabs we already have were unreachable to
anyone who had already started work somewhere else.

Container
---------
A ``.qdpx`` is a ZIP holding ``project.qde`` (the REFI-QDA XML) and a
``sources/`` folder whose members are named by GUID. Text sources are UTF-8
``.txt`` files referenced as ``internal://<guid>.txt``, or inlined in a
``<PlainTextContent>`` element -- the spec allows exactly one of the two.

The offset convention
---------------------
This is the part that silently corrupts a project if you get it wrong. REFI-QDA
1.5 §10.2 is explicit:

    Selections in a text file are defined by the first and the last character
    (Unicode codepoint) in the file. The first codepoint in the file has the
    number 0 (zero).

So positions are **0-based Unicode code points** -- the same unit Python
indexes strings in, which means no UTF-16 conversion is needed -- but
``endPosition`` names *the last character*, making it **inclusive**, where
Potato's ``end`` is exclusive. Import therefore adds one and export subtracts
one.

Exporting tools have not all read that paragraph the same way, and a file
written with an exclusive end loses its final character on import. Rather than
leave that to a flag nobody knows to set, :meth:`QDPXImporter.parse_path`
measures both readings against the source text and reports which one fits --
see :func:`_infer_end_convention`.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .base import BaseTextImporter, ImportedDocument, ImportedSpan, TextImportResult

logger = logging.getLogger(__name__)

#: The project-exchange namespace. Files in the wild are inconsistent about
#: declaring it, so every lookup goes through `_tag` rather than assuming.
QDA_NS = "urn:QDA-XML:project:1.0"

#: Name of the XML document inside the archive. The spec fixes it, but a few
#: exporters have shipped it capitalized, so lookup is case-insensitive.
PROJECT_MEMBER = "project.qde"

#: The multiselect question that holds codes applied to a whole source.
DOCUMENT_CODES_SCHEME = "document_codes"

_NS_STRIP = re.compile(r"^\{[^}]*\}")


def _tag(element: ET.Element) -> str:
    """The element's local name, with any namespace stripped."""
    return _NS_STRIP.sub("", element.tag)


_VALUE_TAGS = ("TextValue", "BooleanValue", "IntegerValue", "FloatValue",
               "DateValue", "DateTimeValue")


#: Item fields the generated project owns. A variable with one of these
#: names is renamed: an "id" variable used to replace the item's id, and a
#: "text" variable the text every offset indexes.
RESERVED_FIELDS = {"id", "text", "predictions", "case_id", "annotator"}


def variable_field(name: str) -> str:
    """The item field a REFI variable is written to."""
    return f"variable_{name}" if name in RESERVED_FIELDS else name


def _variable_values(holder: ET.Element, variables: Dict[str, str]):
    """``(variable name, value as text)`` for each ``<VariableValue>``
    directly under ``holder``."""
    for vv in holder:
        if _tag(vv) != "VariableValue":
            continue
        ref = next((c for c in vv if _tag(c) == "VariableRef"), None)
        name = variables.get(ref.get("targetGUID") if ref is not None else "")
        value = next((c.text for c in vv if _tag(c) in _VALUE_TAGS), None)
        if name and value is not None and value.strip():
            yield name, value.strip()


def _find(parent: ET.Element, name: str) -> Optional[ET.Element]:
    for child in parent:
        if _tag(child) == name:
            return child
    return None


def _findall(parent: ET.Element, name: str) -> List[ET.Element]:
    return [child for child in parent if _tag(child) == name]


def _infer_end_convention(pairs: List[Tuple[int, int, str, str]]) -> str:
    """
    Decide whether ``endPosition`` was written inclusively or exclusively.

    ``pairs`` is ``(start, end, selection_name, source_text)``. Many tools set
    a selection's ``name`` to the quoted text itself, which gives a ground
    truth to check against: whichever reading reproduces more names is the one
    the file used.

    Returns ``"inclusive"`` (the spec's own reading, and the default when
    there is nothing to measure), ``"exclusive"``, or ``"unknown"`` when the
    evidence is tied.
    """
    inclusive_hits = exclusive_hits = 0
    for start, end, name, text in pairs:
        if not name or start < 0:
            continue
        if text[start:end + 1] == name:
            inclusive_hits += 1
        if text[start:end] == name:
            exclusive_hits += 1

    if inclusive_hits == exclusive_hits:
        return "unknown"
    return "inclusive" if inclusive_hits > exclusive_hits else "exclusive"


class QDPXImporter(BaseTextImporter):
    format_name = "qdpx"
    description = ("REFI-QDA project exchange (.qdpx) from NVivo, ATLAS.ti, "
                   "MAXQDA, Quirkos and others")
    file_extensions = [".qdpx", ".qde"]

    def detect_path(self, path: Path) -> bool:
        path = Path(path)
        if not path.is_file():
            return False
        suffix = path.suffix.lower()
        if suffix == ".qde":
            return True
        if suffix not in (".qdpx", ".zip"):
            return False
        try:
            with zipfile.ZipFile(path) as archive:
                return any(name.lower().endswith(PROJECT_MEMBER)
                           for name in archive.namelist())
        except (zipfile.BadZipFile, OSError):
            return False

    def parse_path(self, path: Path,
                   options: Optional[dict] = None) -> TextImportResult:
        options = options or {}
        path = Path(path)
        if not path.is_file():
            raise ValueError(f"{path} is not a file")

        root, sources = self._open(path)
        if _tag(root) != "Project":
            raise ValueError(
                f"{path} does not hold a REFI-QDA <Project>; its root element "
                f"is <{_tag(root)}>")

        result = TextImportResult()
        codes, code_by_guid = self._read_codebook(root, result.warnings)
        result.labels = codes

        users = self._read_users(root)
        result.annotators = sorted(users.values())

        sources_element = _find(root, "Sources")
        text_sources = _findall(sources_element, "TextSource") if sources_element is not None else []
        # Named whenever any are present, not only when nothing else is: a
        # project of 40 transcripts and 12 interview recordings used to import
        # the transcripts and say nothing about the recordings.
        skipped = {kind: len(_findall(sources_element, kind)) if sources_element is not None else 0
                   for kind in ("PictureSource", "PDFSource", "AudioSource", "VideoSource")}
        skipped = {kind: n for kind, n in skipped.items() if n}
        if skipped:
            listed = ", ".join(f"{n} <{kind}>" for kind, n in skipped.items())
            result.warnings.append(
                f"Not imported: {listed}. Only text sources are imported; "
                f"picture, PDF, audio and video sources and their codings are skipped.")
        if not text_sources:
            result.warnings.append("The project has no <TextSource>, so nothing was imported.")

        # Read every source's text first: the end-position convention is a
        # property of the FILE, not of one selection, so it has to be decided
        # across all of them before any span is built.
        loaded: List[Tuple[ET.Element, str, str]] = []
        for element in text_sources:
            name = element.get("name") or element.get("guid") or "source"
            text = self._read_source_text(element, sources, result.warnings)
            if text is None:
                continue
            loaded.append((element, name, text))

        convention = self._decide_convention(loaded, options, result.warnings)
        inclusive = convention != "exclusive"

        result.qda = True
        notes = self._read_notes(root, sources, users, result.warnings)
        variables = self._read_variables(root, result.warnings)
        noted: set = set()
        doc_by_guid: Dict[str, ImportedDocument] = {}
        selection_source: Dict[str, str] = {}
        for element, name, text in loaded:
            document = self._build_document(
                element, name, text, code_by_guid, users, inclusive,
                result.warnings, notes=notes, variables=variables,
                memos=result.memos, noted=noted,
                selection_source=selection_source)
            result.documents.append(document)
            guid = element.get("guid")
            if guid and guid in doc_by_guid:
                result.warnings.append(
                    f"Two sources share the guid {guid}; references to it "
                    f"(cases) go to the first, '{doc_by_guid[guid].instance_id}'.")
            elif guid:
                doc_by_guid[guid] = document

        self._read_cases(root, variables, doc_by_guid, selection_source, result)
        self._read_code_notes(root, code_by_guid, notes, noted, result)
        self._count_unplaced_notes(root, notes, noted, result)

        used = {code for document in result.documents
                for code in document.labels.get(DOCUMENT_CODES_SCHEME, [])}
        if used:
            result.document_schemes.append({
                "annotation_type": "multiselect",
                "name": DOCUMENT_CODES_SCHEME,
                "description": "Codes applied to the whole document",
                "labels": [dict(code) for code in codes if code["name"] in used],
            })

        result.verify()
        result.summarize(
            num_sources=len(text_sources),
            end_position=convention,
            num_memos=len(result.memos),
            num_cases=len({d.extra.get(result.case_key) for d in result.documents
                           if result.case_key and d.extra.get(result.case_key)}),
        )
        return result

    # -------------------------------------------------------------- internals

    @staticmethod
    def _open(path: Path) -> Tuple[ET.Element, Dict[str, bytes]]:
        """Return the parsed project element and the archive's source members."""
        if path.suffix.lower() == ".qde":
            # A bare .qde has no sources folder, so any source referenced as
            # internal:// is simply absent -- reported per source, not here.
            return ET.parse(path).getroot(), {}

        sources: Dict[str, bytes] = {}
        with zipfile.ZipFile(path) as archive:
            project_name = next(
                (n for n in archive.namelist()
                 if n.lower().endswith(PROJECT_MEMBER)), None)
            if project_name is None:
                raise ValueError(
                    f"{path} is a ZIP but contains no {PROJECT_MEMBER}")
            root = ET.fromstring(archive.read(project_name))
            for member in archive.namelist():
                if member.lower().endswith("/") or member == project_name:
                    continue
                sources[Path(member).name] = archive.read(member)
        return root, sources

    @staticmethod
    def _read_users(root: ET.Element) -> Dict[str, str]:
        users_element = _find(root, "Users")
        if users_element is None:
            return {}
        users = {}
        for user in _findall(users_element, "User"):
            guid = user.get("guid")
            if guid:
                users[guid] = user.get("name") or user.get("id") or guid
        return users

    @staticmethod
    def _read_codebook(root: ET.Element,
                       warnings: Optional[List[str]] = None) -> Tuple[List[dict], Dict[str, dict]]:
        """
        Flatten the code tree, keeping each code's parent.

        REFI-QDA nests ``<Code>`` inside ``<Code>`` to any depth. Potato's span
        labels are flat, so the hierarchy is carried on each label as
        ``parent`` -- which is what the codebook exporter reads, so a nested
        codebook survives a round trip even though the span schema itself is
        flat.
        """
        warnings = warnings if warnings is not None else []
        codebook = _find(root, "CodeBook")
        codes_element = _find(codebook, "Codes") if codebook is not None else None
        if codes_element is None:
            return [], {}

        flat: List[dict] = []
        by_guid: Dict[str, dict] = {}
        used: set = set()

        def walk(element: ET.Element, parent: str) -> None:
            for code in _findall(element, "Code"):
                name = code.get("name") or ""
                if not name:
                    continue
                if name in used:
                    # Potato's labels are names, so two codes called "Other"
                    # under different parents would be one label (and one
                    # parent for both sets of children). Qualify the second
                    # by its parent, as flatten_subcodes names a path.
                    qualified = f"{parent} > {name}" if parent else name
                    n = 2
                    while qualified in used:
                        qualified = f"{parent} > {name} ({n})" if parent else f"{name} ({n})"
                        n += 1
                    warnings.append(
                        f"Two codes are named '{name}'; the one under "
                        f"'{parent or 'the top level'}' was imported as '{qualified}'.")
                    name = qualified
                used.add(name)
                description = _find(code, "Description")
                entry = {"name": name}
                if parent:
                    entry["parent"] = parent
                if description is not None and (description.text or "").strip():
                    entry["description"] = description.text.strip()
                    # The span page shows `tooltip`; `description` alone was
                    # kept and never displayed.
                    entry["tooltip"] = entry["description"]
                colour = code.get("color")
                if colour:
                    entry["color"] = colour
                flat.append(entry)
                guid = code.get("guid")
                if guid:
                    by_guid[guid] = entry
                walk(code, name)

        walk(codes_element, "")
        return flat, by_guid

    @staticmethod
    def _read_source_text(element: ET.Element, sources: Dict[str, bytes],
                          warnings: List[str]) -> Optional[str]:
        """
        Read a TextSource's plain text, from wherever the spec allows it.

        §9.1.2: exactly one of ``plainTextPath`` and ``<PlainTextContent>`` is
        filled, and the encoding must be UTF-8.
        """
        name = element.get("name") or element.get("guid") or "source"

        inline = _find(element, "PlainTextContent")
        if inline is not None and inline.text is not None:
            return inline.text

        plain_path = element.get("plainTextPath") or ""
        if not plain_path:
            warnings.append(
                f"'{name}' has neither plainTextPath nor PlainTextContent, so "
                f"there is no text for its selections to point into; skipped")
            return None

        member = Path(plain_path.split("://", 1)[-1]).name
        payload = sources.get(member)
        if payload is None:
            warnings.append(
                f"'{name}' points at {plain_path}, which is not in the "
                f"archive; skipped")
            return None

        try:
            return payload.decode("utf-8")
        except UnicodeDecodeError:
            # The spec requires UTF-8, but a project exported from a
            # Windows-codepage tool will not be, and failing the whole import
            # over one source helps nobody.
            warnings.append(
                f"'{name}' is not valid UTF-8, which REFI-QDA requires. "
                f"Undecodable bytes were replaced, so its offsets may shift.")
            return payload.decode("utf-8", errors="replace")

    def _decide_convention(self, loaded: List[Tuple[ET.Element, str, str]],
                           options: dict, warnings: List[str]) -> str:
        forced = options.get("qdpx_end_position")
        if forced in ("inclusive", "exclusive"):
            return forced

        evidence: List[Tuple[int, int, str, str]] = []
        for element, _name, text in loaded:
            for selection in _findall(element, "PlainTextSelection"):
                try:
                    start = int(selection.get("startPosition", -1))
                    end = int(selection.get("endPosition", -1))
                except (TypeError, ValueError):
                    continue
                evidence.append((start, end, selection.get("name") or "", text))

        verdict = _infer_end_convention(evidence)
        if verdict == "exclusive":
            warnings.append(
                "This file writes endPosition EXCLUSIVELY, which contradicts "
                "REFI-QDA 1.5 §10.2 ('the first and the last character'). The "
                "offsets were read as written; pass qdpx_end_position to "
                "override.")
            return "exclusive"
        if verdict == "unknown":
            logger.debug("No quoted selection names to check endPosition "
                         "against; using the spec's inclusive reading")
        return "inclusive"

    @staticmethod
    def _build_document(element: ET.Element, name: str, text: str,
                        code_by_guid: Dict[str, dict], users: Dict[str, str],
                        inclusive: bool,
                        warnings: List[str], *,
                        notes: Optional[Dict[str, dict]] = None,
                        variables: Optional[Dict[str, str]] = None,
                        memos: Optional[List[dict]] = None,
                        noted: Optional[set] = None,
                        selection_source: Optional[Dict[str, str]] = None,
                        ) -> ImportedDocument:
        spans: List[ImportedSpan] = []
        notes = notes or {}
        memos = memos if memos is not None else []
        noted = noted if noted is not None else set()

        def attach(holder: ET.Element, anchor: Optional[dict]) -> None:
            """A memo for every note `holder` refers to."""
            for ref in _findall(holder, "NoteRef"):
                note = notes.get(ref.get("targetGUID") or "")
                if note is None:
                    continue
                noted.add(ref.get("targetGUID"))
                memos.append({"instance_id": name, "body": note["body"],
                              "author": note["author"], "anchor": anchor})

        for selection in _findall(element, "PlainTextSelection"):
            try:
                start = int(selection.get("startPosition"))
                raw_end = int(selection.get("endPosition"))
            except (TypeError, ValueError):
                warnings.append(
                    f"'{name}': a PlainTextSelection has no usable "
                    f"startPosition/endPosition; skipped")
                continue

            end = raw_end + 1 if inclusive else raw_end
            if not 0 <= start < end <= len(text):
                warnings.append(
                    f"'{name}': selection [{start},{end}) does not fit the "
                    f"{len(text)}-character source; skipped")
                continue

            if selection_source is not None and selection.get("guid"):
                selection_source[selection.get("guid")] = name
            anchor = {"start": start, "end": end}
            attach(selection, anchor)
            for coding in _findall(selection, "Coding"):
                attach(coding, anchor)

            annotator = users.get(selection.get("creatingUser") or "")
            codings = _findall(selection, "Coding")
            if not codings:
                # An uncoded selection is a highlight, not an annotation. A
                # note on it is kept as a memo on that passage; otherwise
                # say so rather than leaving a silent count gap.
                if not _findall(selection, "NoteRef"):
                    warnings.append(
                        f"'{name}': selection [{start},{end}) carries no code and "
                        f"was not imported as a span")
                continue

            for coding in codings:
                reference = _find(coding, "CodeRef")
                target = reference.get("targetGUID") if reference is not None else None
                code = code_by_guid.get(target or "")
                if code is None:
                    warnings.append(
                        f"'{name}': a coding points at code {target}, which is "
                        f"not in the codebook; skipped")
                    continue
                spans.append(ImportedSpan(
                    start=start, end=end, label=code["name"],
                    text=text[start:end], annotator=annotator,
                ))

        document = ImportedDocument(instance_id=name, text=text, spans=spans)

        description = _find(element, "Description")
        if description is not None and (description.text or "").strip():
            document.extra["description"] = description.text.strip()

        # Codings hung directly off the source apply to the whole document.
        whole_document = []
        by_coder: Dict[str, List[str]] = {}
        for coding in _findall(element, "Coding"):
            reference = _find(coding, "CodeRef")
            target = reference.get("targetGUID") if reference is not None else None
            code = code_by_guid.get(target or "")
            if code is not None:
                whole_document.append(code["name"])
                coder = users.get(coding.get("creatingUser") or "")
                if coder:
                    names = by_coder.setdefault(coder, [])
                    if code["name"] not in names:
                        names.append(code["name"])
            attach(coding, None)
        if whole_document:
            # A question of its own, so the codes reach the page and the
            # exports; as an extra field they were carried and read by nothing.
            document.labels[DOCUMENT_CODES_SCHEME] = list(dict.fromkeys(whole_document))
            if by_coder:
                document.label_coders[DOCUMENT_CODES_SCHEME] = by_coder

        attach(element, None)

        # Source-level variables become item fields, which the crosstab and
        # the coded-segments filter read.
        for name_, value in _variable_values(element, variables or {}):
            document.extra.setdefault(name_, value)

        return document

    # ------------------------------------------------------ notes and cases

    @staticmethod
    def _read_notes(root: ET.Element, sources: Dict[str, bytes],
                    users: Dict[str, str], warnings: List[str]) -> Dict[str, dict]:
        """``guid -> {body, author}`` for every ``<Note>``. A note is a text
        source of its own: inline ``PlainTextContent`` or a file in the
        archive. Its name, when it has one, heads the memo."""
        notes_element = _find(root, "Notes")
        if notes_element is None:
            return {}
        out: Dict[str, dict] = {}
        for note in _findall(notes_element, "Note"):
            guid = note.get("guid")
            if not guid:
                continue
            body = QDPXImporter._read_source_text(note, sources, warnings) or ""
            title = (note.get("name") or "").strip()
            if title and not body.startswith(title):
                body = f"{title}\n\n{body}" if body else title
            if not body.strip():
                continue
            out[guid] = {"body": body.strip(),
                         "author": users.get(note.get("creatingUser") or "")}
        return out

    @staticmethod
    def _read_variables(root: ET.Element,
                        warnings: Optional[List[str]] = None) -> Dict[str, str]:
        """``guid -> item field`` for each variable (see variable_field)."""
        element = _find(root, "Variables")
        if element is None:
            return {}
        out = {}
        for v in _findall(element, "Variable"):
            guid, name = v.get("guid"), v.get("name")
            if not guid or not name:
                continue
            field = variable_field(name)
            if field != name and warnings is not None:
                warnings.append(
                    f"Variable '{name}' has a name Potato uses for its own item "
                    f"field; it was imported as '{field}'.")
            out[guid] = field
        return out

    @staticmethod
    def _read_cases(root: ET.Element, variables: Dict[str, str],
                    doc_by_guid: Dict[str, ImportedDocument],
                    selection_source: Dict[str, str],
                    result: TextImportResult) -> None:
        """Cases become an item field, ``case_id``, naming each source's
        case; the case's variables become item fields too. Potato's case
        auto-detection builds the cases from those fields at server start.
        A source can sit in only one Potato case; a second membership is
        counted and left out."""
        cases_element = _find(root, "Cases")
        if cases_element is None:
            return
        doc_by_name = {d.instance_id: d for d in result.documents}
        key = "case_id"
        case_vars: List[str] = []
        for case in _findall(cases_element, "Case"):
            case_name = case.get("name") or case.get("guid")
            if not case_name:
                continue
            members: List[ImportedDocument] = []
            for ref in _findall(case, "SourceRef"):
                doc = doc_by_guid.get(ref.get("targetGUID") or "")
                if doc is not None and doc not in members:
                    members.append(doc)
            for ref in _findall(case, "SelectionRef"):
                doc = doc_by_name.get(selection_source.get(ref.get("targetGUID") or "", ""))
                if doc is not None and doc not in members:
                    members.append(doc)
            if _findall(case, "CodeRef"):
                result.skipped["codes applied to a case"] = (
                    result.skipped.get("codes applied to a case", 0)
                    + len(_findall(case, "CodeRef")))
            if not members:
                result.skipped["cases with no text source"] = (
                    result.skipped.get("cases with no text source", 0) + 1)
                continue
            values = list(_variable_values(case, variables))
            for var_name, _ in values:
                if var_name not in case_vars:
                    case_vars.append(var_name)
            for doc in members:
                if doc.extra.get(key) not in (None, case_name):
                    result.skipped["second case memberships"] = (
                        result.skipped.get("second case memberships", 0) + 1)
                    continue
                doc.extra[key] = case_name
                for var_name, value in values:
                    doc.extra.setdefault(var_name, value)
        if any(d.extra.get(key) for d in result.documents):
            result.case_key = key
            result.case_attributes = case_vars

    @staticmethod
    def _read_code_notes(root: ET.Element, code_by_guid: Dict[str, dict],
                         notes: Dict[str, dict], noted: set,
                         result: TextImportResult) -> None:
        """Notes on a code become memos about that code (``"code"`` names
        the imported label; the project writer turns it into the code's id)."""
        codebook = _find(root, "CodeBook")
        if codebook is None:
            return
        for element in codebook.iter():
            if _tag(element) != "Code":
                continue
            entry = code_by_guid.get(element.get("guid") or "")
            if entry is None:
                continue
            for ref in _findall(element, "NoteRef"):
                note = notes.get(ref.get("targetGUID") or "")
                if note is None:
                    continue
                noted.add(ref.get("targetGUID"))
                result.memos.append({"code": entry["name"], "instance_id": None,
                                     "body": note["body"], "author": note["author"],
                                     "anchor": None})

    @staticmethod
    def _count_unplaced_notes(root: ET.Element, notes: Dict[str, dict],
                              noted: set, result: TextImportResult) -> None:
        """Notes on the project have nowhere to go yet."""
        on_project = len(_findall(root, "NoteRef"))
        if on_project:
            result.skipped["notes on the project"] = on_project
        loose = len([g for g in notes if g not in noted]) - on_project
        if loose > 0:
            result.skipped["notes attached to nothing"] = loose
        if result.skipped:
            listed = ", ".join(f"{n} {what}" for what, n in sorted(result.skipped.items()))
            result.warnings.append(f"Not imported: {listed}.")

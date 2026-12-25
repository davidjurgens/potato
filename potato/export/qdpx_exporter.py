"""
REFI-QDA ``.qdpx`` exporter.

The counterpart to :mod:`potato.importers.text.qdpx_importer`. ``.qdpx`` is how
a qualitative project moves between NVivo, ATLAS.ti, MAXQDA, Quirkos and QDA
Miner, so writing it is what lets a Potato project be handed to a colleague who
uses one of those -- or archived in a form that outlives this tool.

Layout
------
A ZIP holding ``project.qde`` (REFI-QDA XML, namespace
``urn:QDA-XML:project:1.0``) and ``sources/<guid>.txt``, one UTF-8 text file
per annotated item, exactly as §8.3 requires.

Offsets
-------
``endPosition`` names the *last character* (REFI-QDA 1.5 §10.2), so it is
written as ``end - 1`` against Potato's exclusive end. See the importer's
module docstring for the full quotation and for why the reading is checked
rather than assumed on the way back in.

``flatten_subcodes``
--------------------
Not optional polish. REFI-QDA nests ``<Code>`` inside ``<Code>`` to any depth
and Potato's hierarchical schemas do too, but ATLAS.ti supports a single level
of subcode -- so a three-deep codebook exported faithfully is a codebook
ATLAS.ti mangles on import, with no warning to the researcher. Passing
``flatten_subcodes`` re-parents every code to its top-level ancestor and names
it ``Parent > Child > Grandchild``, which loses the tree but keeps the
identity of every code legible.
"""

from __future__ import annotations

import logging
import os
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from typing import Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult
from .codebook_exporter import CODEBOOK_SCHEMA_TYPES, CodebookExporter

logger = logging.getLogger(__name__)

QDA_NS = "urn:QDA-XML:project:1.0"

#: Schema types whose labels become REFI-QDA codes. Reusing the codebook
#: exporter's set rather than restating it means a schema that starts counting
#: as codeable does so in both places at once.
CODEABLE = CODEBOOK_SCHEMA_TYPES

#: Separator used by ``flatten_subcodes``. ``>`` is what ATLAS.ti and MAXQDA
#: both display for a code path, so a flattened name reads naturally there.
PATH_SEPARATOR = " > "


#: Characters XML 1.0 allows (§2.2). A project.qde holding anything else
#: does not parse, however successfully it was written.
_XML_INVALID = re.compile(
    "[^\u0009\u000A\u000D\u0020-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")


def _strip_invalid_xml(root: ET.Element) -> int:
    """Remove characters XML 1.0 forbids from every text and attribute in
    the tree; returns how many were removed. Source text files are left
    alone, so selection offsets still index the original text."""
    removed = 0

    def clean(value):
        nonlocal removed
        if not value:
            return value
        cleaned, n = _XML_INVALID.subn("", value)
        removed += n
        return cleaned

    for element in root.iter():
        element.text = clean(element.text)
        element.tail = clean(element.tail)
        for key, value in list(element.attrib.items()):
            element.set(key, clean(value))
    return removed


def _deterministic_guid(*parts: str) -> str:
    """
    A stable GUID derived from what it names.

    REFI-QDA requires a GUID on every code, source and selection.
    ``uuid.uuid4()`` would satisfy the schema while making two exports of an
    unchanged project differ in every line, which destroys the ability to diff
    an export -- the cheapest way there is to see what an edit actually did.
    """
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "potato:qdpx:" + "|".join(parts)))


#: CSS named colours a config is likely to use. REFI-QDA's colour type is hex
#: (``#RGB`` or ``#RRGGBB``); a name passed through raw is an invalid
#: attribute.
_NAMED_COLOURS = {
    "black": "000000", "white": "FFFFFF", "red": "FF0000", "green": "008000",
    "blue": "0000FF", "yellow": "FFFF00", "orange": "FFA500",
    "purple": "800080", "pink": "FFC0CB", "brown": "A52A2A", "gray": "808080",
    "grey": "808080", "cyan": "00FFFF", "magenta": "FF00FF", "lime": "00FF00",
    "maroon": "800000", "navy": "000080", "olive": "808000", "teal": "008080",
    "silver": "C0C0C0", "aqua": "00FFFF", "fuchsia": "FF00FF",
    "gold": "FFD700", "indigo": "4B0082", "violet": "EE82EE",
    "coral": "FF7F50", "salmon": "FA8072", "crimson": "DC143C",
    "turquoise": "40E0D0", "lightblue": "ADD8E6", "lightgreen": "90EE90",
    "darkgreen": "006400", "darkblue": "00008B", "darkred": "8B0000",
}


def _refi_colour(value) -> Optional[str]:
    """A Potato colour as ``#RRGGBB`` (valid REFI-QDA hex), or None when it cannot be
    read. Configs hold hex (``#abc``, ``#aabbcc``, ``#aabbccdd``),
    ``rgb()``/``rgba()``, the ``(r, g, b)`` tuple form span colours use, a
    list of channels, or a CSS name. Alpha is dropped: the format has none.
    """
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        channels = list(value)
    else:
        text = str(value).strip().lower()
        if not text:
            return None
        if text.startswith("#"):
            digits = text[1:]
            if len(digits) in (3, 4) and all(c in "0123456789abcdef" for c in digits):
                return "#" + "".join(c * 2 for c in digits[:3]).upper()
            if len(digits) in (6, 8) and all(c in "0123456789abcdef" for c in digits):
                return "#" + digits[:6].upper()
            return None
        if text in _NAMED_COLOURS:
            return "#" + _NAMED_COLOURS[text]
        if text.startswith(("rgb(", "rgba(")) or text.startswith("("):
            inner = text[text.index("(") + 1:].rstrip(")")
            channels = [part.strip() for part in inner.split(",")]
        else:
            return None
    if len(channels) not in (3, 4):
        return None
    try:
        rgb = [int(round(float(str(c).rstrip("%")))) for c in channels[:3]]
    except (TypeError, ValueError):
        return None
    if any(c < 0 or c > 255 for c in rgb):
        return None
    return "#" + "".join(f"{c:02X}" for c in rgb)


class QDPXExporter(BaseExporter):
    format_name = "qdpx"
    description = ("REFI-QDA project exchange (.qdpx) for NVivo, ATLAS.ti, "
                   "MAXQDA, Quirkos and QDA Miner")
    file_extensions = [".qdpx"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not any(s.get("annotation_type") in CODEABLE for s in context.schemas):
            return False, ("No codeable schema (span/radio/multiselect/...) in "
                           "config, so there is no codebook to export")
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        options = options or {}
        # `--option key=value` delivers strings, and bool("false") is True.
        flatten = str(options.get("flatten_subcodes", False)).strip().lower() in (
            "1", "true", "yes", "on")
        warnings: List[str] = []

        os.makedirs(output_path, exist_ok=True)
        project_name = context.config.get("annotation_task_name", "Potato project")
        out_file = os.path.join(output_path, f"{_safe_stem(project_name)}.qdpx")

        codes, code_guid, code_elements = self._build_codes(context, flatten, warnings)
        include_private = str(options.get("include_private_memos", False)).strip().lower() in (
            "1", "true", "yes", "on")
        memos_by_item = self._load_memos(context, include_private, warnings)
        memo_authors = [m.get("created_by") for ms in memos_by_item.values()
                        for m in ms if m.get("created_by")]
        users, user_guid = self._build_users(context, memo_authors)

        root = ET.Element(f"{{{QDA_NS}}}Project", {
            "name": project_name,
            "origin": "Potato",
        })
        if users:
            root.append(users)
        root.append(codes)

        sources_element = ET.SubElement(root, f"{{{QDA_NS}}}Sources")
        payloads: Dict[str, str] = {}
        num_selections = 0
        notes_element = ET.Element(f"{{{QDA_NS}}}Notes")
        source_guids: Dict[str, List[str]] = {}

        for instance_id, sources in self._iter_sources(context, warnings):
            memo_slots = self._assign_memos(memos_by_item.get(instance_id, []), sources,
                                            warnings, instance_id)
            # One TextSource per field that carries codings: the item's text,
            # plus any other field a multi-span page marked up. Spans used to
            # be written against the text_key text whatever field they were
            # drawn on, so their offsets pointed at the wrong words.
            for index, (field, text, is_main) in enumerate(sources):
                if is_main:
                    guid = _deterministic_guid("source", instance_id)
                    name = instance_id
                else:
                    guid = _deterministic_guid("source", instance_id, field)
                    name = f"{instance_id} / {field}"
                member = f"{guid}.txt"
                payloads[member] = text

                source = ET.SubElement(
                    sources_element, f"{{{QDA_NS}}}TextSource", {
                        "guid": guid,
                        "name": name,
                        # internal:// is the naming scheme §8.3 fixes for
                        # embedded files. A bare filename here is read as an
                        # external path and the importing tool then asks the
                        # user to locate a file already inside the archive.
                        "plainTextPath": f"internal://{member}",
                    })
                num_selections += self._write_selections(
                    source, context, instance_id, text, code_guid, user_guid,
                    warnings, field=field,
                    # Whole-item codes go on the item's own source, or on
                    # the first one when the item has no main text.
                    document_codings=(index == 0))
                source_guids.setdefault(instance_id, []).append(guid)
                self._write_notes(source, notes_element, memo_slots[index],
                                  text, user_guid=user_guid)

        # The XSD orders the project's children: Users, CodeBook, Variables,
        # Cases, Sources, Notes.
        variables, cases = self._build_cases(context, source_guids)
        position = list(root).index(sources_element)
        for element in (cases, variables):
            if element is not None:
                root.insert(position, element)
        self._write_code_notes(context, notes_element, code_elements,
                               include_private, user_guid)
        if len(notes_element):
            root.append(notes_element)

        removed = _strip_invalid_xml(root)
        if removed:
            warnings.append(
                f"{removed} control character(s) that XML cannot hold were "
                f"removed from code names, quotations and memo text. The "
                f"source text files keep them, so offsets are unchanged.")

        self._write_archive(out_file, root, payloads)

        logger.info("QDPX exported to %s: %d source(s), %d selection(s)",
                    out_file, len(payloads), num_selections)
        return ExportResult(
            success=True,
            format_name=self.format_name,
            files_written=[out_file],
            warnings=warnings,
            stats={
                "num_sources": len(payloads),
                "num_selections": num_selections,
                "num_codes": len(code_elements),
                "num_notes": len(notes_element),
                "num_cases": len(cases) if cases is not None else 0,
                "flattened": flatten,
            },
        )

    # -------------------------------------------------------------- internals

    @staticmethod
    def _build_codes(context: ExportContext, flatten: bool,
                     warnings: List[str]) -> Tuple[ET.Element, Dict[str, str],
                                                   Dict[str, ET.Element]]:
        """
        Build ``<CodeBook><Codes>`` and a ``code name -> guid`` index.

        The tree is walked through ``CodebookExporter._codebook_rows``, which
        already knows how each schema type nests and reads a ``codebook: true``
        scheme from the project codebook, so the two exporters cannot disagree
        about what the codebook contains.
        """
        codebook = ET.Element(f"{{{QDA_NS}}}CodeBook")
        codes_element = ET.SubElement(codebook, f"{{{QDA_NS}}}Codes")

        # A definition written at /codebook lives in the codebook, not the
        # config; the CSV export already fell back to it and this one did not.
        definitions = CodebookExporter._codebook_definitions(context)

        # key -> (name, parent key, description, colour), in declaration
        # order. A codebook row's key is its code id: the codebook allows the
        # same name under two parents, and keying by name merged them, so the
        # second code (and the memos about it) were lost or landed on the
        # first. Other schemes have no ids, and their key is the name.
        entries: Dict[str, Tuple[str, str, str, str]] = {}
        seen_names = set()
        for scheme in context.schemas:
            if scheme.get("annotation_type") not in CODEABLE:
                continue
            for row in CodebookExporter._codebook_rows(context, scheme):
                name = row.get("code") or ""
                if not name:
                    continue
                if row.get("id"):
                    key, parent_key = "id:" + row["id"], (
                        "id:" + row["parent_id"] if row.get("parent_id") else "")
                else:
                    if name in seen_names:
                        continue
                    key, parent_key = name, row.get("parent") or ""
                if key in entries:
                    continue
                seen_names.add(name)
                entries[key] = (name, parent_key,
                                row.get("description") or definitions.get(name, ""),
                                row.get("color") or "")

        guid_by_name: Dict[str, str] = {}
        element_by_name: Dict[str, ET.Element] = {}
        element_by_key: Dict[str, ET.Element] = {}
        used_guids = set()
        depth_warned = False

        def path_of(key: str) -> str:
            parts = [entries.get(key, (key,))[0]]
            seen = {key}
            parent = entries.get(key, ("", "", "", ""))[1]
            while parent and parent not in seen:
                parts.append(entries.get(parent, (parent,))[0])
                seen.add(parent)
                parent = entries.get(parent, ("", "", "", ""))[1]
            return PATH_SEPARATOR.join(reversed(parts))

        def depth_of(key: str) -> int:
            return path_of(key).count(PATH_SEPARATOR)

        duplicated = sorted({n for n in (e[0] for e in entries.values())
                             if sum(1 for e in entries.values() if e[0] == n) > 1})
        if duplicated:
            warnings.append(
                f"{len(duplicated)} code name(s) are used by more than one code "
                f"({', '.join(duplicated[:5])}). A coding records only the name, so "
                f"codings of that name are written to the first such code; memos "
                f"stay with their own code.")

        for key, (name, parent, description, colour) in entries.items():
            if flatten:
                display = path_of(key)
                container = codes_element
            else:
                display = name
                container = element_by_key.get(parent, codes_element)
                if parent and parent not in element_by_key:
                    # A child declared before its parent, which the schema
                    # config allows. Hanging it off the root keeps the code
                    # rather than dropping it, and the name still says where
                    # it belongs.
                    display = path_of(key)
                if not depth_warned and depth_of(key) >= 2:
                    warnings.append(
                        "This codebook nests more than one level deep. "
                        "ATLAS.ti supports a single level of subcode and will "
                        "flatten or drop the rest on import -- pass "
                        "flatten_subcodes to control how that happens.")
                    depth_warned = True

            guid = _deterministic_guid("code", display)
            if guid in used_guids:
                # Same display name in two places: seed from the full path.
                guid = _deterministic_guid("code", path_of(key))
            used_guids.add(guid)
            guid_by_name.setdefault(name, guid)
            element = ET.SubElement(container, f"{{{QDA_NS}}}Code", {
                "guid": guid,
                "name": display,
                # Required by the schema. Every code Potato exports is one an
                # annotator can apply, so it is always true.
                "isCodable": "true",
            })
            if colour:
                refi = _refi_colour(colour)
                if refi:
                    element.set("color", refi)
                else:
                    warnings.append(
                        f"Code '{name}' has colour {colour!r}, which is not "
                        f"a colour REFI-QDA can carry; it was left off")
            if description:
                ET.SubElement(element, f"{{{QDA_NS}}}Description").text = description
            element_by_name.setdefault(name, element)
            element_by_key[key] = element

        return codebook, guid_by_name, element_by_key

    @staticmethod
    def _build_users(context: ExportContext,
                     extra: Optional[List[str]] = None) -> Tuple[Optional[ET.Element],
                                                                 Dict[str, str]]:
        names = []
        for annotation in context.annotations:
            user = annotation.get("user_id")
            if user and user not in names:
                names.append(user)
        for user in extra or []:
            if user and user not in names:
                names.append(user)
        if not names:
            return None, {}

        element = ET.Element(f"{{{QDA_NS}}}Users")
        guids = {}
        for user in names:
            guid = _deterministic_guid("user", user)
            guids[user] = guid
            ET.SubElement(element, f"{{{QDA_NS}}}User",
                          {"guid": guid, "name": user, "id": user})
        return element, guids

    @staticmethod
    def _main_text(context: ExportContext, item: dict) -> Tuple[str, object]:
        """``(field, value)`` for an item's main text: ``text_key``, then the
        usual fallbacks."""
        text_key = context.config.get("item_properties", {}).get("text_key", "text")
        if item.get(text_key) is not None:
            return text_key, item.get(text_key)
        for alternative in ("text", "sentence", "content"):
            if alternative in item:
                return alternative, item[alternative]
        return text_key, None

    @staticmethod
    def _iter_sources(context: ExportContext, warnings: List[str]):
        """Yield ``(instance_id, [(field, text, is_main), ...])`` for every
        item with text to export. The main text comes first; after it, each
        other field a span on this item names in ``target_field``."""
        text_key = context.config.get("item_properties", {}).get("text_key", "text")
        annotated = {a.get("instance_id") for a in context.annotations}

        span_fields: Dict[str, List[str]] = {}
        for annotation in context.annotations:
            fields = span_fields.setdefault(annotation.get("instance_id"), [])
            for span_list in (annotation.get("spans") or {}).values():
                for span in span_list or []:
                    field = span.get("target_field") if isinstance(span, dict) else None
                    if field and field not in fields:
                        fields.append(field)

        for instance_id, item in context.items.items():
            if not isinstance(item, dict):
                continue
            main_field, value = QDPXExporter._main_text(context, item)
            if isinstance(value, list):
                value = " ".join(str(part) for part in value)
            sources = []
            if isinstance(value, str) and value:
                sources.append((main_field, value, True))
            for field in span_fields.get(instance_id, []):
                if field == main_field or field == text_key:
                    continue
                # The exact string the span offsets index (a dialogue field
                # is measured against its rendered turns).
                text = context._span_anchor_text(item, field)
                if isinstance(text, str) and text:
                    sources.append((field, text, False))
                else:
                    warnings.append(
                        f"{instance_id}: spans name field '{field}', which "
                        f"has no text, so they were not exported")
            if not sources:
                if instance_id in annotated:
                    warnings.append(
                        f"{instance_id} has annotations but no text under "
                        f"'{text_key}', so its codings have nothing to attach "
                        f"to and were not exported")
                continue
            yield instance_id, sources

    @staticmethod
    def _write_selections(source: ET.Element, context: ExportContext,
                          instance_id: str, text: str,
                          code_guid: Dict[str, str], user_guid: Dict[str, str],
                          warnings: List[str], *, field: str,
                          document_codings: bool = True) -> int:
        """Write the codings for one source: the spans drawn on ``field``
        (a span with no ``target_field`` belongs to the main text), plus the
        item's whole-document codes when ``document_codings``."""
        written = 0
        main_field = QDPXExporter._main_text(
            context, context.items.get(instance_id) or {})[0]
        # The XSD puts every PlainTextSelection before the source's own
        # Codings; interleaving them, as a project with spans and whole-item
        # codes did, made the file fail validation.
        source_codings: List[ET.Element] = []
        schemes = {s.get("name"): s for s in context.schemas}
        for annotation in context.annotations:
            if annotation.get("instance_id") != instance_id:
                continue
            user = annotation.get("user_id") or ""

            for schema_name, span_list in (annotation.get("spans") or {}).items():
                for span in span_list or []:
                    if (span.get("target_field") or main_field) != field:
                        continue
                    start = int(span.get("start", 0))
                    end = int(span.get("end", 0))
                    label = span.get("name") or span.get("label") or ""
                    if end <= start or end > len(text):
                        warnings.append(
                            f"{instance_id}: span [{start},{end}) does not fit "
                            f"its {len(text)}-character text; skipped")
                        continue
                    guid = code_guid.get(label)
                    if guid is None:
                        warnings.append(
                            f"{instance_id}: span label '{label}' is not in "
                            f"the codebook, so no CodeRef could be written")
                        continue

                    selection = ET.SubElement(
                        source, f"{{{QDA_NS}}}PlainTextSelection", {
                            "guid": _deterministic_guid(
                                "selection", instance_id, user, schema_name,
                                label, str(start), str(end),
                                *([] if field == main_field else [field])),
                            # Tools display this, and it is also the only
                            # ground truth an importer has for checking which
                            # end-position convention a file used.
                            "name": text[start:end],
                            "startPosition": str(start),
                            # REFI-QDA 1.5 §10.2: the LAST character, not one
                            # past it.
                            "endPosition": str(end - 1),
                        })
                    if user and user in user_guid:
                        selection.set("creatingUser", user_guid[user])
                    ET.SubElement(
                        selection, f"{{{QDA_NS}}}Coding",
                        {"guid": _deterministic_guid(
                            "coding", instance_id, user, label,
                            str(start), str(end),
                            *([] if field == main_field else [field]))},
                    ).append(ET.Element(f"{{{QDA_NS}}}CodeRef",
                                        {"targetGUID": guid}))
                    written += 1

            # Document-level labels become codings on the source itself, which
            # is how REFI-QDA expresses "this code applies to the whole thing".
            if not document_codings:
                continue
            for schema_name, payload in (annotation.get("labels") or {}).items():
                for label in _label_names(payload, schemes.get(schema_name)):
                    guid = code_guid.get(label)
                    if guid is None:
                        continue
                    coding = ET.Element(
                        f"{{{QDA_NS}}}Coding",
                        {"guid": _deterministic_guid(
                            "doc-coding", instance_id, user, schema_name,
                            label)})
                    # Without it the coder of a whole-item code was lost.
                    if user and user in user_guid:
                        coding.set("creatingUser", user_guid[user])
                    ET.SubElement(coding, f"{{{QDA_NS}}}CodeRef",
                                  {"targetGUID": guid})
                    source_codings.append(coding)
        source.extend(source_codings)
        return written

    # ---------------------------------------------------- memos and cases

    @staticmethod
    def _project_db(context: ExportContext) -> Tuple[Optional[str], str]:
        """(task_dir, project) when the project database exists. Never
        creates it: an export only reads."""
        task_dir = context.config.get("task_dir", ".")
        project = context.config.get("annotation_task_name") or "default"
        if not os.path.exists(os.path.join(task_dir, "project.sqlite")):
            return None, project
        return task_dir, project

    @classmethod
    def _load_memos(cls, context: ExportContext, include_private: bool,
                    warnings: List[str]) -> Dict[str, List[dict]]:
        """Memo threads per item, as ``{root fields..., "replies": [...]}``.
        Private and personal notes stay out unless asked for: a .qdpx is
        made to be handed to someone else."""
        task_dir, project = cls._project_db(context)
        if task_dir is None:
            return {}
        try:
            from potato.memos import store as memo_store
        except Exception:  # noqa: BLE001
            return {}
        out: Dict[str, List[dict]] = {}
        withheld = 0
        for instance_id in context.items:
            try:
                memos = memo_store.list_for_instance(task_dir, project, instance_id)
            except Exception:  # noqa: BLE001 - no memo table: no memos
                return {}
            roots = [dict(m, replies=[]) for m in memos if not m.get("parent_id")]
            by_id = {m["id"]: m for m in roots}
            for m in memos:
                parent = by_id.get(m.get("parent_id")) if m.get("parent_id") else None
                if parent is not None:
                    parent["replies"].append(m)
            kept = []
            for m in roots:
                if m.get("visibility") in ("private", "personal") and not include_private:
                    withheld += 1
                    continue
                kept.append(m)
            if kept:
                out[instance_id] = kept
        if withheld:
            warnings.append(
                f"{withheld} private or personal memo(s) were left out; pass "
                f"include_private_memos=true to include them.")
        return out

    @classmethod
    def _write_code_notes(cls, context: ExportContext, notes: ET.Element,
                          code_elements: Dict[str, ET.Element],
                          include_private: bool, user_guid: Dict[str, str]) -> None:
        """Memos about a code become Notes referenced from that ``<Code>``
        (CodeType: Description, NoteRef*, Code*)."""
        task_dir, project = cls._project_db(context)
        if task_dir is None:
            return
        try:
            from potato.codebook.codebook import Codebook
            from potato.memos import store as memo_store
            ids = Codebook.load(task_dir, project).label_to_id()
        except Exception:  # noqa: BLE001 - no codebook or memo tables
            return
        for key, element in code_elements.items():
            # A codebook code's key is its id; another scheme's is a label
            # name, which may also be a codebook code.
            code_id = key[3:] if key.startswith("id:") else ids.get(key)
            if not code_id:
                continue
            try:
                memos = memo_store.list_for_code(task_dir, project, code_id)
            except Exception:  # noqa: BLE001
                return
            roots = [dict(m, replies=[r for r in memos if r.get("parent_id") == m["id"]])
                     for m in memos if not m.get("parent_id")]
            refs = []
            for memo in roots:
                if memo.get("visibility") in ("private", "personal") and not include_private:
                    continue
                note_guid = _deterministic_guid("note", str(memo["id"]))
                body = cls._note_body(memo)
                note = ET.SubElement(notes, f"{{{QDA_NS}}}Note", {
                    "guid": note_guid, "name": (body.splitlines()[0] if body else "Memo")[:80]})
                if memo.get("created_by") in user_guid:
                    note.set("creatingUser", user_guid[memo["created_by"]])
                ET.SubElement(note, f"{{{QDA_NS}}}PlainTextContent").text = body
                refs.append(ET.Element(f"{{{QDA_NS}}}NoteRef", {"targetGUID": note_guid}))
            if refs:
                children = list(element)
                at = 1 if children and children[0].tag.endswith("}Description") else 0
                for offset, ref in enumerate(refs):
                    element.insert(at + offset, ref)

    @staticmethod
    def _note_body(memo: dict) -> str:
        parts = [memo.get("body") or ""]
        for reply in memo.get("replies") or []:
            parts.append(f"{reply.get('created_by') or 'someone'} replied: "
                         f"{reply.get('body') or ''}")
        return "\n\n".join(p for p in parts if p)

    @staticmethod
    def _assign_memos(memos: List[dict], sources: list,
                      warnings: Optional[List[str]] = None,
                      instance_id: str = "") -> List[List[dict]]:
        """Which of the item's sources each memo goes on. A passage memo
        goes on the source for its field (no field: the item's main text);
        a memo on the whole item, or on a field that was not exported, goes
        on the first source, the latter losing its passage. Image-region
        memos have no text to point at and are left out."""
        slots: List[List[dict]] = [[] for _ in sources]
        if not sources:
            return slots
        fields = [f for f, _, _ in sources]
        main = fields[0] if sources[0][2] else None
        for memo in memos:
            anchor = memo.get("anchor")
            if anchor and "shape" in anchor:
                continue
            if not anchor:
                slots[0].append(memo)
                continue
            field = anchor.get("field") or main
            if field in fields:
                slots[fields.index(field)].append(memo)
            else:
                slots[0].append(dict(memo, anchor=None))
                if warnings is not None:
                    warnings.append(
                        f"{instance_id}: a memo on field '{field}' was exported "
                        f"on the item as a whole, since that field has no "
                        f"codings and so no source of its own.")
        return slots

    @classmethod
    def _write_notes(cls, source: ET.Element, notes: ET.Element,
                     memos: List[dict], text: str, *,
                     user_guid: Dict[str, str]) -> None:
        """Each memo becomes a ``<Note>``, referenced from the source (a memo
        on the whole item) or from an uncoded ``<PlainTextSelection>`` over
        its passage. The XSD orders a source's children: selections,
        codings, then note references."""
        selections: List[ET.Element] = []
        refs: List[ET.Element] = []
        for memo in memos:
            anchor = memo.get("anchor")
            note_guid = _deterministic_guid("note", str(memo["id"]))
            body = cls._note_body(memo)
            note = ET.SubElement(notes, f"{{{QDA_NS}}}Note", {
                "guid": note_guid,
                "name": (body.splitlines()[0] if body else "Memo")[:80],
            })
            author = memo.get("created_by")
            if author in user_guid:
                note.set("creatingUser", user_guid[author])
            ET.SubElement(note, f"{{{QDA_NS}}}PlainTextContent").text = body
            ref = ET.Element(f"{{{QDA_NS}}}NoteRef", {"targetGUID": note_guid})
            try:
                start, end = int(anchor["start"]), int(anchor["end"])
            except (KeyError, TypeError, ValueError):
                refs.append(ref)
                continue
            if not 0 <= start < end <= len(text):
                refs.append(ref)
                continue
            selection = ET.Element(f"{{{QDA_NS}}}PlainTextSelection", {
                "guid": _deterministic_guid("memo-selection", str(memo["id"])),
                "name": text[start:end],
                "startPosition": str(start),
                "endPosition": str(end - 1),
            })
            selection.append(ref)
            selections.append(selection)
        if selections:
            children = list(source)
            first_coding = next((i for i, c in enumerate(children)
                                 if c.tag.endswith("}Coding")), len(children))
            for offset, selection in enumerate(selections):
                source.insert(first_coding + offset, selection)
        source.extend(refs)

    @classmethod
    def _build_cases(cls, context: ExportContext,
                     source_guids: Dict[str, List[str]]):
        """``(<Variables>, <Cases>)`` from the project's cases, or Nones.
        Every case attribute is a Text variable: Potato stores them as
        strings."""
        task_dir, project = cls._project_db(context)
        if task_dir is None:
            return None, None
        try:
            from potato.cases import store as case_store
            rows = case_store.list_cases(task_dir, project)
        except Exception:  # noqa: BLE001 - no case tables: no cases
            return None, None
        cases = []
        keys: List[str] = []
        for row in rows:
            members = [g for iid in case_store.instances_for_case(task_dir, row["id"])
                       for g in source_guids.get(iid, [])]
            attrs = case_store.attributes(task_dir, row["id"]) or {}
            if not members and not attrs:
                continue
            for key in attrs:
                if key not in keys:
                    keys.append(key)
            cases.append((row, members, attrs))
        if not cases:
            return None, None

        variables = ET.Element(f"{{{QDA_NS}}}Variables")
        var_guid = {}
        for key in keys:
            var_guid[key] = _deterministic_guid("variable", key)
            ET.SubElement(variables, f"{{{QDA_NS}}}Variable", {
                "guid": var_guid[key], "name": key, "typeOfVariable": "Text"})

        cases_element = ET.Element(f"{{{QDA_NS}}}Cases")
        for row, members, attrs in cases:
            case = ET.SubElement(cases_element, f"{{{QDA_NS}}}Case", {
                "guid": _deterministic_guid("case", str(row["name"])),
                "name": str(row["name"])})
            # CaseType: Description, CodeRef, VariableValue, SourceRef.
            for key, value in attrs.items():
                if value is None or value == "":
                    continue
                vv = ET.SubElement(case, f"{{{QDA_NS}}}VariableValue")
                ET.SubElement(vv, f"{{{QDA_NS}}}VariableRef", {"targetGUID": var_guid[key]})
                ET.SubElement(vv, f"{{{QDA_NS}}}TextValue").text = str(value)
            for guid in members:
                ET.SubElement(case, f"{{{QDA_NS}}}SourceRef", {"targetGUID": guid})
        return (variables if keys else None), cases_element

    @staticmethod
    def _write_archive(out_file: str, root: ET.Element,
                       payloads: Dict[str, str]) -> None:
        ET.register_namespace("", QDA_NS)
        xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)

        with zipfile.ZipFile(out_file, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("project.qde", xml)
            for member, text in payloads.items():
                # §9.1.2 requires UTF-8 for plain text sources, and the
                # offsets in project.qde are code-point positions into exactly
                # these bytes.
                archive.writestr(f"sources/{member}", text.encode("utf-8"))


def _label_names(payload, scheme=None) -> List[str]:
    """The label names in one schema's stored value, whatever shape it is in.

    A packed type keeps its answer in the value: hierarchical_multiselect
    stores ``{"selected_labels": "A,B"}``, which read by name was one code
    called ``selected_labels``.
    """
    if scheme:
        from potato.server_utils.iaa.dispatcher import packed_answer
        packed = packed_answer(scheme, payload)
        if packed is not None:
            return packed
    if isinstance(payload, dict):
        return [name for name, value in payload.items() if value]
    if isinstance(payload, list):
        return [str(entry) for entry in payload]
    if payload in (None, ""):
        return []
    return [str(payload)]


def _safe_stem(name: str) -> str:
    from potato.server_utils.unicode_names import is_name_char
    cleaned = "".join(c if c in "-_ " or is_name_char(c) else "_" for c in name)
    return cleaned.strip().replace(" ", "_") or "project"

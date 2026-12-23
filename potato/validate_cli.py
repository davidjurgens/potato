"""
Config file validator CLI.

Usage:
    python -m potato.validate_cli <config.yaml>
    python -m potato.validate_cli <config.yaml> --strict
    python -m potato.validate_cli <config.yaml> --json

Checks performed:
    1. YAML parses cleanly
    2. All required top-level keys present (item_properties, data_files,
       task_dir, output_annotation_dir, annotation_task_name)
    3. Deep structural validation (annotation_schemes, phases, auth, etc.)
       via config_module.validate_yaml_structure()
    4. Unrecognized keys at any nesting level via validate_unknown_keys()

Exit codes:
    0 — all checks passed
    1 — fatal errors found (invalid YAML, missing required fields,
        structural errors), or any warning when --strict was passed

In default mode warnings are reported but do not fail the exit code.
Use --strict to treat them as fatal (useful for CI).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import dataclass, field
from typing import List, Optional

import yaml

from potato.server_utils.config_module import (
    ConfigValidationError,
    ConfigSecurityError,
    normalize_config_before_validation,
    validate_file_paths,
    validate_yaml_structure,
    warn_about_unreadable_optional_files,
)


@dataclass
class ValidationReport:
    config_file: str
    ok: bool
    errors: List[str] = field(default_factory=list)
    unknown_keys: List[str] = field(default_factory=list)
    other_warnings: List[str] = field(default_factory=list)
    #: Deprecation notes (pre_annotation, icl_labeling, judge_calibration ...).
    #: Advice, not warnings: they never fail --strict. The CLI also prints
    #: them to stderr, but only once per process and only to a terminal, so an
    #: agent reading this report over MCP never saw them.
    notes: List[str] = field(default_factory=list)
    #: Warnings matched by `validation.acknowledge`. Shown, never fatal.
    acknowledged: List[str] = field(default_factory=list)
    #: Notes the CLI already printed to the terminal (deprecations), so the
    #: text report does not repeat them. Not part of the JSON report.
    printed_notes: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "config_file": self.config_file,
            "ok": self.ok,
            "errors": self.errors,
            "unknown_keys": self.unknown_keys,
            "other_warnings": self.other_warnings,
            "notes": self.notes,
            "acknowledged": self.acknowledged,
        }


class _WarningCollector(logging.Handler):
    """Captures WARNING-level records from config_module.

    `validate_unknown_keys()` logs unrecognized keys as WARNINGs on the
    `potato.server_utils.config_module` logger rather than raising. We
    install this handler around the validation call to collect them.
    """

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.unknown_keys: List[str] = []
        self.other_warnings: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        # validate_unknown_keys emits this exact prefix
        if "Unrecognized config key" in msg:
            self.unknown_keys.append(msg)
        else:
            self.other_warnings.append(msg)


def validate_config_file(config_file: str, sealed: bool = False) -> ValidationReport:
    """Validate a single config file and return a structured report.

    `sealed` is for a config sent by someone other than the operator (the
    `validate_config` tool over /mcp): ${VAR} references stay as written, no
    file the config names outside its own directory is opened, and `task_dir`
    is pinned to the config's directory. The caller puts the config alone in
    an empty directory, so a remote caller learns nothing about the server's
    environment or disk.
    """
    if not sealed:
        return _validate_config_file(config_file, sealed=False)
    from potato.data_sources.credentials import sealed_environment
    with sealed_environment(root=os.path.dirname(os.path.abspath(config_file))):
        return _validate_config_file(config_file, sealed=True)


def _validate_config_file(config_file: str, sealed: bool) -> ValidationReport:
    report = ValidationReport(config_file=config_file, ok=True)

    # Existence and readability
    if not os.path.isfile(config_file):
        report.ok = False
        report.errors.append(f"Config file not found: {config_file}")
        return report

    # YAML parse
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            config_data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        report.ok = False
        report.errors.append(f"YAML parse error: {e}")
        return report
    except OSError as e:
        report.ok = False
        report.errors.append(f"Could not read file: {e}")
        return report

    if config_data is None:
        report.ok = False
        report.errors.append("Config file is empty")
        return report

    if not isinstance(config_data, dict):
        report.ok = False
        report.errors.append(
            f"Config root must be a YAML mapping (got {type(config_data).__name__})"
        )
        return report

    if sealed and config_data.get("task_dir") not in (None, ".", "./"):
        report.notes.append(
            "task_dir was checked as '.': this validator runs beside a live "
            "study and does not look at directories on its disk.")
        config_data["task_dir"] = "."

    # Capture unknown-key warnings while running the full validator
    logger = logging.getLogger("potato.server_utils.config_module")
    collector = _WarningCollector()
    # Save and override propagation so the handler actually sees records
    prior_level = logger.level
    prior_propagate = logger.propagate
    logger.addHandler(collector)
    logger.setLevel(logging.WARNING)
    logger.propagate = False

    config_file_dir = os.path.dirname(os.path.abspath(config_file))
    try:
        # Same pre-validation pass the server runs, so validate does not report
        # errors a running server would not have (unexpanded ${ENV_VAR}s,
        # a defaulted task_dir).
        # The server turns YAML's boolean keys (a bare `on:`) back into the
        # words they were written as before anything reads the config; doing
        # less here crashed the unknown-key check on a config the server runs.
        from potato.server_utils.config_module import _restore_yaml_boolean_keys
        config_data = _restore_yaml_boolean_keys(config_data, config_file)
        config_data = normalize_config_before_validation(config_data, config_file_dir)
        validate_yaml_structure(
            config_data,
            project_dir=config_file_dir,
            config_file_dir=config_file_dir,
        )
        # The path checks the server runs at boot. They lived only on the boot
        # path, so `validate` reported "OK -- no issues found" for a config
        # naming a header_logo that does not exist, which then refused to
        # start. A preflight that passes a config the server rejects is worse
        # than no preflight.
        validate_file_paths(config_data, config_file_dir, config_file_dir)
        _check_coding_agent_workspace(config_data, config_file)
    except (ConfigValidationError, ConfigSecurityError) as e:
        report.ok = False
        # A block validated as a whole (labeling_engine) carries its own list
        # of problems; one bullet each, not its heading as a bullet.
        items = getattr(e, "errors", None) or getattr(e.__cause__, "errors", None)
        if isinstance(items, list) and items:
            report.errors.extend(str(x) for x in items)
        else:
            report.errors.append(str(e))
    except Exception as e:
        # Surface unexpected errors but do not crash the CLI
        report.ok = False
        report.errors.append(f"Unexpected validation error ({type(e).__name__}): {e}")
    finally:
        logger.removeHandler(collector)
        logger.setLevel(prior_level)
        logger.propagate = prior_propagate

    report.unknown_keys = collector.unknown_keys
    report.other_warnings = collector.other_warnings
    try:
        from potato.labeling_engine.config.translate import deprecation_warnings
        if isinstance(config_data, dict):
            deprecations = deprecation_warnings(config_data)
            report.notes.extend(deprecations)
            report.printed_notes.extend(deprecations)
    except Exception as e:  # noqa: BLE001 - advice must not fail the run
        report.notes.append(f"Could not check for deprecated keys ({type(e).__name__}): {e}")
    # Survey instruments whose licence restricts reproducing them. Advice: the
    # study may already hold the permission, so these never fail --strict.
    try:
        from potato.survey_instruments import licence_notes
        from potato.server_utils.config_module import instrument_language_notes
        if isinstance(config_data, dict):
            report.notes.extend(licence_notes(config_data))
            report.notes.extend(instrument_language_notes(config_data))
    except Exception as e:  # noqa: BLE001 - advice must not fail the run
        report.notes.append(f"Could not check survey instrument licences ({type(e).__name__}): {e}")
    # Optional files the server merely shrugs off. Not fatal here either --
    # but named, so `--strict` can refuse them and a human can see them.
    try:
        report.other_warnings.extend(
            warn_about_unreadable_optional_files(config_data, config_file_dir))
    except Exception as e:  # noqa: BLE001 - a warning pass must not fail the run
        report.other_warnings.append(
            f"Could not check optional file paths ({type(e).__name__}): {e}")
    _apply_acknowledgements(report, config_data)
    return report


def _check_coding_agent_workspace(config_data: dict, config_file: str) -> None:
    """Refuse the coding agent workspace `potato start` would refuse.

    Boot checks ``live_coding_agent.working_dir`` only when it registers the
    live coding agent display (flask_server._preflight_coding_agent_sandbox),
    after it has changed into task_dir, so `validate` passed a working_dir of
    ``.`` that start then refused. Paths resolve the way they do at boot:
    task_dir against the config file's folder, working_dir against task_dir.
    """
    display = config_data.get("instance_display")
    fields = display.get("fields") if isinstance(display, dict) else None
    if not isinstance(fields, list) or not any(
            isinstance(f, dict) and f.get("type") == "live_coding_agent" for f in fields):
        return
    from potato.sandbox.settings import working_dir_problem

    config_file = os.path.abspath(config_file)
    task_dir = str(config_data.get("task_dir") or ".")
    if not os.path.isabs(task_dir):
        task_dir = os.path.normpath(os.path.join(os.path.dirname(config_file), task_dir))
    block = config_data.get("live_coding_agent")
    working_dir = str((block.get("working_dir") if isinstance(block, dict) else None) or ".")
    if not os.path.isabs(working_dir):
        working_dir = os.path.normpath(os.path.join(task_dir, working_dir))
    problem = working_dir_problem(
        working_dir, dict(config_data, task_dir=task_dir, __config_file__=config_file))
    if problem:
        raise ConfigValidationError(problem)


#: Shorter entries could match nearly any warning ("scheme", "engine") and
#: silence problems nobody meant to accept.
MIN_ACKNOWLEDGEMENT_LENGTH = 12


def _apply_acknowledgements(report: ValidationReport, config_data) -> None:
    """Move warnings named in `validation.acknowledge` out of the fatal lists.

    Some warnings are expected for a given study: under
    `assignment_strategy: engine` a free-text scheme is always reported,
    because the engine cannot label it. `--strict` fails on every warning, so
    an agent could not tell "expected here" from "fix this". Matching is by
    substring of the warning text. An entry that is too short, or that
    matches nothing, is reported as a warning of its own.
    """
    block = config_data.get("validation") if isinstance(config_data, dict) else None
    entries = block.get("acknowledge") if isinstance(block, dict) else None
    if not entries:
        return
    if not isinstance(entries, list):
        report.other_warnings.append(
            "validation.acknowledge must be a list of warning texts; it was ignored.")
        return

    usable = []
    for entry in entries:
        text = str(entry).strip()
        if len(text) < MIN_ACKNOWLEDGEMENT_LENGTH:
            report.other_warnings.append(
                f"validation.acknowledge entry '{text}' is shorter than "
                f"{MIN_ACKNOWLEDGEMENT_LENGTH} characters, so it could match "
                "warnings you did not mean to accept; it was ignored. Quote more "
                "of the warning.")
        else:
            usable.append(text)

    matched = set()
    for name in ("unknown_keys", "other_warnings"):
        kept = []
        for warning in getattr(report, name):
            hit = next((e for e in usable if e in warning), None)
            if hit is None:
                kept.append(warning)
            else:
                matched.add(hit)
                report.acknowledged.append(warning)
        setattr(report, name, kept)

    for entry in usable:
        if entry not in matched:
            report.other_warnings.append(
                f"validation.acknowledge entry '{entry}' matches no warning. "
                "Remove it, or it will hide a different problem later.")


def _format_human(report: ValidationReport, strict: bool = False) -> str:
    lines = []
    lines.append(f"Config: {report.config_file}")
    if report.errors:
        lines.append("")
        lines.append("ERRORS:")
        for e in report.errors:
            lines.append(f"  - {e}")
    if report.unknown_keys:
        lines.append("")
        lines.append("UNKNOWN KEYS:")
        for w in report.unknown_keys:
            lines.append(f"  - {w}")
    if report.other_warnings:
        lines.append("")
        lines.append("OTHER WARNINGS:")
        for w in report.other_warnings:
            lines.append(f"  - {w}")
    shown_notes = [n for n in report.notes if n not in report.printed_notes]
    if shown_notes:
        lines.append("")
        lines.append("NOTES (advice; never fails --strict):")
        for n in shown_notes:
            lines.append(f"  - {n}")
    if report.acknowledged:
        lines.append("")
        lines.append("ACKNOWLEDGED (validation.acknowledge; not counted):")
        for w in report.acknowledged:
            lines.append(f"  - {w}")
    lines.append("")
    if report.ok and not report.unknown_keys and not report.other_warnings:
        lines.append("OK — no issues found.")
    elif report.ok and strict:
        # --strict makes warnings fatal, and the exit code says so, so the
        # summary must not say "OK". It used to, alongside advice to re-run
        # with the flag that was already set.
        counts = []
        if report.unknown_keys:
            counts.append(f"{len(report.unknown_keys)} unrecognized key(s)")
        if report.other_warnings:
            counts.append(f"{len(report.other_warnings)} warning(s)")
        lines.append(
            f"FAILED — {' and '.join(counts)}; --strict treats these as errors."
        )
    elif report.ok:
        # A valid config with warnings still exits 0, so it must not say FAILED.
        counts = []
        if report.unknown_keys:
            counts.append(f"{len(report.unknown_keys)} unknown-key warning(s)")
        if report.other_warnings:
            counts.append(f"{len(report.other_warnings)} warning(s)")
        summary = f"OK with {' and '.join(counts)}."
        if not strict:
            # Under --strict this advice contradicts the command that produced
            # it, and the warnings are already errors, so there is nothing to
            # re-run.
            summary += " Re-run with --strict to fail on warnings."
        lines.append(summary)
    else:
        lines.append(f"FAILED — {len(report.errors)} error(s).")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="potato.validate_cli",
        description=(
            "Validate a Potato YAML config file: checks required keys, "
            "deep structural constraints, and unrecognized keys."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exit codes:\n"
            "  0 — all checks passed\n"
            "  1 — fatal errors (invalid YAML, missing required fields,\n"
            "      structural errors, or unknown keys with --strict)\n"
        ),
    )
    parser.add_argument("config_file", help="Path to YAML config file")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat unknown keys as fatal (exit 1 instead of just warning)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="emit_json",
        help="Emit JSON report on stdout instead of human-readable text",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Only emit output if there are errors or (in --strict) warnings",
    )
    args = parser.parse_args(argv)

    report = validate_config_file(args.config_file)

    # Under --strict, EVERY warning is fatal, not only unknown keys. The
    # warnings config_module emits are the ones that silently disable a
    # feature: a missing `ai_config_file` turns ai_support off and says so at
    # WARNING, so `validate --strict` used to exit 0 on a study whose entire
    # subject was AI assistance, with the AI off.
    fatal = not report.ok or (
        args.strict and bool(report.unknown_keys or report.other_warnings))

    if args.emit_json:
        print(json.dumps(report.to_dict(), indent=2))
    elif not args.quiet or fatal or report.unknown_keys or report.other_warnings:
        print(_format_human(report, strict=args.strict))

    return 1 if fatal else 0


if __name__ == "__main__":
    sys.exit(main())

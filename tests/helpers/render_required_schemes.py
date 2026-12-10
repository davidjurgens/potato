"""Render every registered annotation type as a required scheme; print JSON.

Used by tests/jest/required-coverage.test.js, which runs the real browser
required check on each blank form. For each type it takes the first scheme of
that type found in examples/ (a realistic config), forced to `required: true`,
and falls back to a minimal scheme when no example renders. Output:
`{type: {"name": scheme_name, "html": str|null, "source": path|"minimal"}}`.
"""
import copy
import glob
import json
import logging
import os
import sys

import yaml

logging.disable(logging.CRITICAL)

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

from potato.server_utils.schemas.registry import schema_registry  # noqa: E402


def _example_schemes():
    found = {}
    for path in sorted(glob.glob(os.path.join(REPO, "examples", "**", "config.yaml"),
                                 recursive=True)):
        try:
            with open(path, encoding="utf-8") as fh:
                cfg = yaml.safe_load(fh)
        except Exception:
            continue
        for scheme in (cfg or {}).get("annotation_schemes") or []:
            if isinstance(scheme, dict) and scheme.get("annotation_type"):
                found.setdefault(scheme["annotation_type"], []).append(
                    (os.path.relpath(path, REPO), scheme))
    return found


#: Fallback schemes for types with required keys beyond labels and no example.
MINIMAL_EXTRAS = {
    "bdm": {"max": 10},
    "price_list": {"preset": "holt_laury"},
    "list_experiment": {"items": ["a", "b"], "sensitive_item": "s",
                        "treatment": {"factor": "f", "level": "t"}},
}


def _render(scheme):
    scheme = copy.deepcopy(scheme)
    scheme.pop("label_requirement", None)
    scheme["required"] = True
    scheme["annotation_id"] = 0
    try:
        html, _ = schema_registry.generate(scheme)
    except Exception:
        return None
    if not html or "Error Generating Annotation Form" in html:
        return None
    return html


def main():
    examples = _example_schemes()
    out = {}
    for kind in sorted(schema_registry.get_supported_types()):
        result = None
        for path, scheme in examples.get(kind, []):
            html = _render(scheme)
            if html:
                result = {"name": scheme.get("name"), "html": html, "source": path}
                break
        if result is None:
            minimal = {"annotation_type": kind, "name": f"req_{kind}",
                       "description": "Q", "labels": ["a", "b", "c"],
                       **MINIMAL_EXTRAS.get(kind, {})}
            result = {"name": minimal["name"], "html": _render(minimal), "source": "minimal"}
        out[kind] = result
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()

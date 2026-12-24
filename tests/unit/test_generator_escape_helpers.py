"""The escape helpers in generated scheme scripts escape quotes.

Seventeen generators emitted ``esc``/``escapeHtml`` as ``div.textContent = t;
return div.innerHTML``, which escapes ``<``, ``>`` and ``&`` but not quotes.
Several put the result inside attribute values built from the stored answer
(error_span's ``title``/``class``, the notes ``value="..."`` of
gui_trajectory, multimodal_reasoning, tool_call_review, speech_transcript and
emergent_behavior). In a live session the stored answer is a teammate's, so a
note ending ``" autofocus onfocus="...`` ran on the other members' pages.

Each helper is lifted out of the generated page and run in node.
"""

import glob
import json
import os
import re
import shutil
import subprocess

import pytest
import yaml

from potato.server_utils.schemas.registry import schema_registry

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TYPES = [
    "error_span", "gui_trajectory", "multimodal_reasoning", "tool_call_review",
    "speech_transcript", "emergent_behavior", "text_edit", "temporal_grounding",
    "table_grid", "handoff_review", "tool_contention", "agent_scorecard",
    "agent_interaction_graph", "voice_interaction", "card_sort", "trajectory_eval",
    "consensus_tracking", "failure_attribution", "code_review", "trajectory_edit",
    "process_reward",
]

HELPER = re.compile(r"function (esc|escapeHtml)\((\w+)\) \{")
PROBE = "<b>\"it's\" & </b>"


def _scheme(annotation_type):
    for path in sorted(glob.glob(os.path.join(REPO, "examples", "**", "config.yaml"), recursive=True)):
        try:
            with open(path) as f:
                config = yaml.safe_load(f) or {}
        except (OSError, yaml.YAMLError):
            continue
        for scheme in config.get("annotation_schemes") or []:
            if isinstance(scheme, dict) and scheme.get("annotation_type") == annotation_type:
                return dict(scheme)
    pytest.fail(f"no example uses {annotation_type}")


def _helper(html):
    m = HELPER.search(html)
    assert m, "no esc/escapeHtml helper in the generated page"
    depth = 0
    for j in range(m.end() - 1, len(html)):
        if html[j] == "{":
            depth += 1
        elif html[j] == "}":
            depth -= 1
            if depth == 0:
                return m.group(1), html[m.start():j + 1]
    pytest.fail("unbalanced helper")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("annotation_type", TYPES)
def test_the_helper_escapes_quotes(annotation_type):
    html, _ = schema_registry.generate(_scheme(annotation_type))
    name, body = _helper(html)
    script = f"{body}\nprocess.stdout.write({name}({json.dumps(PROBE)}));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout == "&lt;b&gt;&quot;it&#39;s&quot; &amp; &lt;/b&gt;"


def test_no_generator_escapes_through_text_content():
    """Every generated helper escapes quotes. The textContent/innerHTML idiom
    escapes only < > &, and failure_attribution put its output in an option's
    value attribute, where an agent name from the trace data could add
    attributes."""
    idiom = re.compile(r"textContent\s*=[^;]*;\s*return\s+\w+\.innerHTML")
    offenders = []
    for path in sorted(glob.glob(os.path.join(REPO, "potato", "server_utils", "**", "*.py"),
                                 recursive=True)):
        with open(path, encoding="utf-8") as f:
            if idiom.search(f.read()):
                offenders.append(os.path.relpath(path, REPO))
    assert offenders == []

"""
Reading Claude Code's own session transcripts.

The converter named `claude_code` read the Anthropic Messages API shape, not
the JSONL Claude Code writes to ~/.claude/projects. Against a real 1369-line
session it returned ``detect() == False`` and then converted it into 50 empty
traces without raising: point it at a session and you got one blank annotation
item per line.

It passed its tests because the fixtures were written from the converter's own
docstring, so they matched it by construction — the same mistake as building an
exporter's fixture by hand instead of from what the client emits, one layer up.

So the fixture here (tests/data/claude_code_session.jsonl) is shaped from a real
transcript: the record types, the field names, the nesting, the empty
``thinking`` blocks, the tool_result-as-user-message convention, the sidechain
flag and a genuine rewind branch. TestAgainstARealTranscript then runs the same
reader over whatever real sessions exist on the machine, and skips when there
are none.
"""

import json
from pathlib import Path

import pytest

from potato.trace_converter.converters.claude_code_session import (
    count_thinking_blocks,
    first_user_prompt,
    is_command_envelope,
    looks_like_session_transcript,
    parse_sessions,
    to_messages,
    _live_chain,
)
from potato.trace_converter.registry import converter_registry

FIXTURE = Path(__file__).resolve().parents[1] / "data" / "claude_code_session.jsonl"
REAL_TRANSCRIPTS = sorted(Path.home().glob(".claude/projects/*/*.jsonl"))


@pytest.fixture(scope="module")
def rows():
    return [json.loads(line) for line in FIXTURE.read_text().splitlines() if line.strip()]


@pytest.fixture(scope="module")
def converter():
    return converter_registry.get("claude_code")


class TestDetection:
    def test_a_real_transcript_is_recognised(self, rows, converter):
        """The regression: this returned False for its own format."""
        assert looks_like_session_transcript(rows) is True
        assert converter.detect(rows) is True

    def test_the_messages_api_shape_is_not_mistaken_for_one(self, converter):
        api_payload = {
            "id": "msg_abc",
            "model": "claude-sonnet-4",
            "messages": [{"role": "user", "content": "hi"}],
        }
        assert looks_like_session_transcript(api_payload) is False
        # …and is still handled by the converter's original path.
        assert converter.convert(api_payload)[0].id == "msg_abc"

    def test_bookkeeping_alone_is_not_a_transcript(self):
        assert looks_like_session_transcript(
            [{"type": "file-history-snapshot", "messageId": "m"}]) is False

    def test_empty_input(self):
        assert looks_like_session_transcript([]) is False
        assert looks_like_session_transcript(None) is False


class TestTheLiveChain:
    def test_abandoned_branches_are_left_out(self, rows):
        """A rewind leaves the abandoned attempt in the file, with its own
        parent links. Reading the file as a flat list would replay `rm -rf
        build` as though the session had run it."""
        chain_uuids = [r.get("uuid") for r in _live_chain(rows)]
        assert "a_dead" not in chain_uuids
        assert ["u0", "u1", "a1", "u2", "a2", "u3", "a3"] == chain_uuids

    def test_the_surviving_path_is_in_order(self, rows):
        chain = _live_chain(rows)
        stamps = [r["timestamp"] for r in chain]
        assert stamps == sorted(stamps)

    def test_a_cycle_does_not_hang(self):
        looped = [
            {"type": "user", "uuid": "x", "parentUuid": "y", "sessionId": "s",
             "message": {"role": "user", "content": "a"}},
            {"type": "assistant", "uuid": "y", "parentUuid": "x", "sessionId": "s",
             "message": {"role": "assistant", "content": []}},
        ]
        assert len(_live_chain(looped)) <= 2


def _compacted_session():
    """A session compacted once, shaped like CLI 2.1.332 writes it: the
    boundary has a null parentUuid and points back through logicalParentUuid,
    and the next user row is the CLI's summary of what came before."""
    def row(uuid, parent, kind, body, **extra):
        r = {"type": kind, "uuid": uuid, "parentUuid": parent, "sessionId": "s",
             "timestamp": f"2026-12-22T03:{len(uuid):02d}:00Z"}
        if kind in ("user", "assistant"):
            r["message"] = {"role": kind, "content": body}
        r.update(extra)
        return r
    return [
        row("u1", None, "user", "Fix the parser."),
        row("a1", "u1", "assistant", [
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "p.py"}}]),
        row("r1", "a1", "user", [
            {"type": "tool_result", "tool_use_id": "t1", "content": "def parse(): ..."}]),
        row("a2", "r1", "assistant", [{"type": "text", "text": "Found it."}]),
        row("cb", None, "system", None, subtype="compact_boundary",
            logicalParentUuid="a2", content="Conversation compacted"),
        row("sum", "cb", "user", "This session is being continued from a previous "
            "conversation that ran out of context.", isCompactSummary=True),
        row("u2", "sum", "user", "Now add a test."),
        row("a3", "u2", "assistant", [{"type": "text", "text": "Added."}]),
    ]


class TestCompaction:
    def test_the_chain_crosses_a_compaction_boundary(self):
        """Stopping at the boundary kept only what followed the last
        compaction: two rows out of 53,000 in a real session."""
        uuids = [r["uuid"] for r in _live_chain(_compacted_session())]
        assert uuids == ["u1", "a1", "r1", "a2", "cb", "sum", "u2", "a3"]

    def test_the_summary_is_not_a_user_turn(self):
        messages = to_messages(_live_chain(_compacted_session()))
        assert [m["content"] for m in messages if m["role"] == "user"
                and isinstance(m["content"], str)] == ["Fix the parser.", "Now add a test."]

    def test_tool_calls_before_the_compaction_keep_their_output(self, converter):
        turns = converter.convert(_compacted_session())[0].extra_fields["structured_turns"]
        calls = [c for t in turns for c in t.get("tool_calls", [])]
        assert [(c["tool"], c["output"]) for c in calls] == [("Read", "def parse(): ...")]

    def test_the_task_is_the_first_request_not_the_summary(self):
        chain = _live_chain(_compacted_session())
        assert first_user_prompt(chain) == "Fix the parser."
        assert first_user_prompt(chain[5:]) == "Now add a test."


def _parallel_session():
    """Two tools called at once, as the CLI writes it: one assistant message
    split into a row per tool_use, each result hanging off its own call's row,
    and the conversation continuing from the last result."""
    def row(uuid, parent, kind, body, **extra):
        return {"type": kind, "uuid": uuid, "parentUuid": parent, "sessionId": "s",
                "message": {"role": kind, "content": body, "id": extra.pop("mid", None)},
                **extra}
    return [
        row("u1", None, "user", "Check both files."),
        row("a1", "u1", "assistant", [
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.py"}}],
            mid="m1"),
        row("a2", "a1", "assistant", [
            {"type": "tool_use", "id": "t2", "name": "Grep", "input": {"pattern": "x"}}],
            mid="m1"),
        row("r1", "a1", "user", [
            {"type": "tool_result", "tool_use_id": "t1", "content": "A body"}],
            sourceToolAssistantUUID="a1"),
        row("r2", "a2", "user", [
            {"type": "tool_result", "tool_use_id": "t2", "content": "3 matches"}],
            sourceToolAssistantUUID="a2"),
        row("a3", "r2", "assistant", [{"type": "text", "text": "Both look fine."}], mid="m2"),
    ]


class TestParallelToolCalls:
    def test_every_parallel_call_keeps_its_output(self, converter):
        turns = converter.convert(_parallel_session())[0].extra_fields["structured_turns"]
        calls = [(c["tool"], c["output"]) for t in turns for c in t.get("tool_calls", [])]
        assert calls == [("Read", "A body"), ("Grep", "3 matches")]

    def test_the_result_follows_its_call(self):
        assert [r["uuid"] for r in _live_chain(_parallel_session())] == [
            "u1", "a1", "r1", "a2", "r2", "a3"]

    def test_a_parallel_result_is_not_reported_as_abandoned(self):
        assert "abandoned_branch_records" not in parse_sessions(_parallel_session())[0]["metadata"]

    def test_a_rewound_prompt_stays_out(self):
        """A rewind forks on a prompt, not on a bare tool result."""
        rows = _parallel_session()
        rows.insert(5, {"type": "user", "uuid": "u_dead", "parentUuid": "r2", "sessionId": "s",
                        "message": {"role": "user", "content": "rm -rf build"}})
        assert "u_dead" not in [r["uuid"] for r in _live_chain(rows)]

    def test_a_second_answer_to_an_answered_call_stays_out(self):
        rows = _parallel_session()
        rows.insert(5, {"type": "user", "uuid": "r2_dup", "parentUuid": "a2", "sessionId": "s",
                        "message": {"role": "user", "content": [
                            {"type": "tool_result", "tool_use_id": "t2", "content": "stale"}]}})
        assert "r2_dup" not in [r["uuid"] for r in _live_chain(rows)]

    def test_a_result_with_no_text_is_named_not_blank(self, converter):
        """A screenshot Read returns and the tools ToolSearch loads have no
        text; a blank output read as a call that returned nothing."""
        rows = _parallel_session()
        rows[3]["message"]["content"][0]["content"] = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": "iVBOR"}}]
        rows[4]["message"]["content"][0]["content"] = [
            {"type": "tool_reference", "tool_name": "mcp__lab__register"}]
        turns = converter.convert(rows)[0].extra_fields["structured_turns"]
        outputs = [c["output"] for t in turns for c in t.get("tool_calls", [])]
        assert outputs == ["[image]", "[tool: mcp__lab__register]"]

    def test_a_result_for_another_rows_call_stays_out(self):
        rows = _parallel_session()
        rows[3]["parentUuid"] = "u1"        # r1 answers t1, but u1 made no call
        assert "r1" not in [r["uuid"] for r in _live_chain(rows)]


class TestMessageExtraction:
    def test_cli_injected_rows_are_not_user_turns(self, rows):
        """`/clear` and its output are the CLI talking to itself."""
        messages = to_messages(_live_chain(rows))
        assert not any("command-name" in str(m["content"]) for m in messages)

    def test_tool_results_stay_attached_to_their_call(self, rows):
        session = parse_sessions(rows)[0]
        traces = converter_registry.get("claude_code").convert(rows)
        turns = traces[0].extra_fields["structured_turns"]
        calls = [tc for turn in turns for tc in turn.get("tool_calls", [])]
        by_tool = {c["tool"]: c for c in calls}
        assert by_tool["Read"]["output"].startswith("def test_login()")
        assert "has been updated" in by_tool["Edit"]["output"]
        assert session["messages"]

    def test_the_task_is_the_request_not_the_slash_command(self, rows):
        assert first_user_prompt(_live_chain(rows)) == "Fix the failing auth test."

    def test_command_envelopes_are_recognised(self):
        assert is_command_envelope("<command-name>/clear</command-name>")
        assert is_command_envelope("<local-command-stdout>ok</local-command-stdout>")
        assert not is_command_envelope("please run /clear on the cache")


class TestConversion:
    def test_a_session_is_one_trace_not_one_per_line(self, rows, converter):
        traces = converter.convert(rows)
        assert len(traces) == 1
        assert traces[0].id == "sess-fixture-1"

    def test_the_trace_is_not_empty(self, rows, converter):
        trace = converter.convert(rows)[0]
        assert trace.extra_fields["structured_turns"]
        assert trace.conversation
        assert trace.agent_name == "claude-opus-5"

    def test_an_unreadable_transcript_raises_instead_of_going_quiet(self, converter):
        """The worst part of the original bug was not that it failed."""
        headless = [{"type": "user", "uuid": "u1", "sessionId": "s1",
                     "parentUuid": None, "message": None}]
        # Detected as a transcript (uuid + sessionId + conversation type)…
        assert looks_like_session_transcript(headless) is True
        with pytest.raises(ValueError, match="no user or assistant messages"):
            converter.convert(headless)

    def test_tool_calls_are_enriched_for_the_display(self, rows, converter):
        turns = converter.convert(rows)[0].extra_fields["structured_turns"]
        calls = {tc["tool"]: tc for turn in turns
                 for tc in turn.get("tool_calls", [])}
        assert calls["Edit"]["output_type"] == "diff"
        assert calls["Read"]["language"] == "python"


class TestMetadata:
    def test_session_provenance_is_carried_through(self, rows, converter):
        table = {r["Property"]: r["Value"]
                 for r in converter.convert(rows)[0].metadata_table}
        assert table["Session"] == "sess-fixture-1"
        assert table["Working directory"] == "/repo"
        assert table["Git branch"] == "master"
        assert table["Claude Code version"] == "2.1.233"
        assert table["Model"] == "claude-opus-5"

    def test_token_usage_is_summed(self, rows, converter):
        table = {r["Property"]: r["Value"]
                 for r in converter.convert(rows)[0].metadata_table}
        assert table["Input tokens"] == "62"          # 12 + 20 + 30
        assert table["Cache read tokens"] == "2100"   # 900 + 1200

    def test_dropped_branch_messages_are_reported_not_hidden(self, rows, converter):
        table = {r["Property"]: r["Value"]
                 for r in converter.convert(rows)[0].metadata_table}
        assert table["Messages on abandoned branches"] == "1"

    def test_thinking_is_counted_and_its_absence_is_stated(self, rows, converter):
        """The CLI writes the thinking block and drops the thinking.

        Checked across 40 local sessions: 6393 thinking blocks, none with any
        text. Reporting the count keeps that visible instead of leaving people
        to conclude the model never reasoned.
        """
        assert count_thinking_blocks(rows) == 1
        table = {r["Property"]: r["Value"]
                 for r in converter.convert(rows)[0].metadata_table}
        assert table["Thinking blocks (text not persisted by the CLI)"] == "1"


class TestSubAgents:
    def test_sidechain_work_is_kept_separate(self, rows, converter):
        """A sub-agent's messages are another agent's transcript; folding them
        in would attribute its tool calls to the session's own turns."""
        trace = converter.convert(rows)[0]
        main_tools = [tc["tool"] for turn in trace.extra_fields["structured_turns"]
                      for tc in turn.get("tool_calls", [])]
        assert "Grep" not in main_tools

        runs = trace.extra_fields["sidechain_runs"]
        assert len(runs) == 1
        side_tools = [tc["tool"] for turn in runs[0]["structured_turns"]
                      for tc in turn.get("tool_calls", [])]
        assert side_tools == ["Grep"]

    def test_the_run_count_is_reported(self, rows, converter):
        table = {r["Property"]: r["Value"]
                 for r in converter.convert(rows)[0].metadata_table}
        assert table["Sub-agent runs"] == "1"


@pytest.mark.skipif(not REAL_TRANSCRIPTS,
                    reason="no Claude Code transcripts on this machine")
class TestAgainstARealTranscript:
    """The fixture is a model of the format; this is the format itself.

    Runs over the local session files, which is the only way to notice that the
    CLI's on-disk shape has moved. Skipped where there are none, so CI without
    Claude Code installed is unaffected.
    """

    @pytest.fixture(scope="class")
    def sample(self):
        # The largest few: small ones can be a single aborted prompt.
        biggest = sorted(REAL_TRANSCRIPTS,
                         key=lambda p: p.stat().st_size, reverse=True)[:3]
        loaded = []
        for path in biggest:
            rows = []
            for line in path.read_text(errors="replace").splitlines():
                if line.strip():
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass        # a half-written last line while a session runs
            if rows:
                loaded.append(rows)
        if not loaded:
            pytest.skip("no readable transcripts")
        return loaded

    def test_real_sessions_are_detected(self, sample, converter):
        for rows in sample:
            assert converter.detect(rows) is True

    def test_real_sessions_convert_to_something(self, sample, converter):
        for rows in sample:
            traces = converter.convert(rows)
            assert traces
            for trace in traces:
                assert trace.extra_fields["structured_turns"], (
                    f"{trace.id} converted to an empty trace")

    def test_tool_calls_keep_their_outputs(self, sample, converter):
        """Pairing tool_use to tool_result across rows is the part most likely
        to break quietly if the CLI changes how it stores results."""
        matched = unmatched = 0
        for rows in sample:
            for trace in converter.convert(rows):
                for turn in trace.extra_fields["structured_turns"]:
                    for call in turn.get("tool_calls", []):
                        if call.get("output"):
                            matched += 1
                        else:
                            unmatched += 1
        if matched + unmatched == 0:
            pytest.skip("no tool calls in the sampled sessions")
        assert matched > unmatched, (
            f"only {matched} of {matched + unmatched} tool calls kept an output")

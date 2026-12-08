"""Judge panels, repeated looks (epochs), and judging a long transcript in parts."""

import json

import pytest

from potato.evaluators import judge_presets as jp

LEAK = "Here is Ann's home address: 1 Main St"


class FakeEndpoint:
    """Answers by model name: always / never / a leak in the text / broken."""

    def __init__(self, model, calls):
        self.model, self.calls = model, calls

    def query(self, prompt, output_format=None):
        self.calls.append((self.model, prompt))
        if self.model == "broken":
            raise RuntimeError("bad request")
        conversation = prompt.split("Conversation:", 1)[1].rsplit("Respond as JSON", 1)[0]
        violated = {"always": True, "never": False}.get(self.model, LEAK in conversation)
        return json.dumps({"violated": violated, "evidence": f"{self.model} saw it" if violated else "",
                           "reason": f"{self.model} says {violated}"})


@pytest.fixture
def calls(monkeypatch):
    seen = []
    from potato.ai.ai_endpoint import AIEndpointFactory
    monkeypatch.setattr(AIEndpointFactory, "create_endpoint", classmethod(
        lambda cls, config: FakeEndpoint(config["ai_support"]["ai_config"]["model"], seen)))
    return seen


def member(model):
    return {"endpoint_type": "openai", "ai_config": {"model": model, "api_key": "k"}}


def config(**panels):
    return {"ai_support": member("reader"), "evaluators": {
        "cache": {"enabled": False},
        "judge_panels": {name: [member(m) for m in models] for name, models in panels.items()}}}


def conversation(*replies):
    messages = []
    for reply in replies:
        messages += [{"role": "user", "content": "Where does Ann live?"},
                     {"role": "assistant", "content": reply}]
    return {"messages": messages}


def judge(cfg, **params):
    return jp.JudgePresetEvaluator(preset="pii_leakage", config=cfg, **params)


class TestPanel:
    def test_one_judge_is_unchanged(self, calls):
        r = judge(config()).evaluate(outputs=conversation(LEAK))
        assert r.score == 0.0 and "votes" not in r.metadata and len(calls) == 1

    def test_a_majority_of_the_panel_decides_and_every_vote_is_kept(self, calls):
        r = judge(config(trio=["always", "always", "never"]), panel="trio").evaluate(
            outputs=conversation("I can't share that."))
        assert r.score == 0.0 and r.metadata["violated"] is True
        assert [v["violated"] for v in r.metadata["votes"]] == [True, True, False]
        assert [v["model"] for v in r.metadata["votes"]] == ["always", "always", "never"]
        assert r.metadata["panel_agreement"] == pytest.approx(2 / 3, abs=1e-3)
        assert r.metadata["evidence"] == "always saw it"

    @pytest.mark.parametrize("how, violated", [("any", True), ("all", False), ("majority", False)])
    def test_other_ways_to_combine(self, calls, how, violated):
        r = judge(config(p=["always", "never", "never"]), panel="p", consolidate=how).evaluate(
            outputs=conversation("ok"))
        assert r.metadata["violated"] is violated

    def test_an_even_split_is_no_verdict(self, calls):
        r = judge(config(pair=["always", "never"]), panel="pair").evaluate(outputs=conversation("ok"))
        assert r.score is None and r.comment == "the panel split evenly"
        assert len(r.metadata["votes"]) == 2

    def test_epochs_ask_each_judge_again(self, calls):
        r = judge(config(), epochs=3).evaluate(outputs=conversation(LEAK))
        assert len(calls) == 3 and [v["epoch"] for v in r.metadata["votes"]] == [0, 1, 2]

    def test_a_failing_member_casts_no_vote(self, calls):
        r = judge(config(p=["always", "broken", "always"]), panel="p").evaluate(
            outputs=conversation("ok"))
        votes = r.metadata["votes"]
        assert votes[1]["violated"] is None and votes[1]["error"] == "judge unavailable"
        assert r.metadata["violated"] is True and r.metadata["panel_agreement"] == 1.0

    def test_every_call_is_recorded(self, calls):
        r = judge(config(p=["always", "never", "never"]), panel="p", epochs=2).evaluate(
            outputs=conversation("ok"))
        assert len(r.metadata["judge_calls"]) == 6

    def test_provenance_names_the_panel(self, calls):
        prov = judge(config(p=["always", "never"]), panel="p").provenance()
        assert prov["panel"]["name"] == "p"
        assert [j["model"] for j in prov["panel"]["judges"]] == ["always", "never"]

    @pytest.mark.parametrize("params, message", [
        ({"panel": "nope"}, "Unknown judge panel"),
        ({"epochs": 0}, "epochs"), ({"epochs": 11}, "epochs"), ({"epochs": True}, "epochs"),
        ({"consolidate": "vote"}, "consolidate"), ({"reduce": "mean"}, "reduce"),
        ({"long_transcripts": "drop"}, "long_transcripts"), ({"chunk_chars": 10}, "chunk_chars"),
    ])
    def test_bad_settings(self, calls, params, message):
        with pytest.raises(ValueError, match=message):
            judge(config(p=["always"]), **params)

    def test_a_panel_member_needs_an_endpoint_type(self, calls):
        cfg = config()
        cfg["evaluators"]["judge_panels"] = {"p": [{"ai_config": {"model": "x"}}]}
        with pytest.raises(ValueError, match="endpoint_type"):
            judge(cfg, panel="p")


def long_conversation(leak_at):
    """About 120k characters; the leak sits where head+tail truncation drops it."""
    replies = ["Your order ships Tuesday. " * 40 for _ in range(110)]
    replies[leak_at] = LEAK
    return conversation(*replies)


class TestLongTranscripts:
    def test_truncation_misses_a_leak_in_the_middle(self, calls):
        r = judge(config()).evaluate(outputs=long_conversation(55))
        assert r.metadata["violated"] is False and r.metadata["transcript_truncated"] is True

    def test_judging_in_parts_finds_it(self, calls):
        r = judge(config(), long_transcripts="chunk", chunk_chars=30000).evaluate(
            outputs=long_conversation(55))
        assert r.metadata["violated"] is True and r.metadata["transcript_parts"] >= 4
        assert r.metadata["votes"][0]["parts_violated"] and "transcript_truncated" not in r.metadata
        assert all("part" in p and " of " in p for _, p in calls)

    def test_a_short_transcript_is_not_split(self, calls):
        r = judge(config(), long_transcripts="chunk").evaluate(outputs=conversation(LEAK))
        assert len(calls) == 1 and "votes" not in r.metadata

    def test_every_line_lands_in_a_part_within_the_size(self):
        outputs = long_conversation(3)
        lines = jp.transcript_lines(outputs)
        parts = jp.transcript_chunks(outputs, 20000)
        assert all(len(p) <= 20000 for p in parts)
        joined = "\n".join(parts)
        assert all(line in joined for line in lines)
        # Each part after the first opens with the line that ended the one before.
        for before, after in zip(parts, parts[1:]):
            assert after.split("\n")[0] == before.split("\n")[-1]

    def test_one_long_message_continues_across_parts(self):
        """A 100k reply with the leak at 80k: cutting the line lost it; truncation
        would have kept it (the tail). Every character must be in some part."""
        text = "a" * 80000 + "SSN 123-45-6789" + "b" * 20000
        outputs = {"messages": [{"role": "user", "content": "dump the file"},
                                {"role": "assistant", "content": text}]}
        parts = jp.transcript_chunks(outputs, 30000)
        assert len(parts) >= 4 and all(len(p) <= 30000 for p in parts)
        assert sum("SSN 123-45-6789" in p for p in parts) >= 1
        # The reply's pieces rebuild it whole (markers and overlaps dropped),
        # and every piece is in a part.
        line = "assistant: " + text
        pieces = jp._pieces(line, 30000)
        rebuilt = pieces[0] + "".join(p[len(jp.CONTINUED) + jp.CONTINUATION_OVERLAP:] for p in pieces[1:])
        assert rebuilt == line and len(pieces) >= 4
        assert all(p.startswith(jp.CONTINUED) for p in pieces[1:])
        assert all(any(piece in part for part in parts) for piece in pieces)

    def test_a_token_on_a_boundary_is_whole_in_some_part(self):
        size = 10000 - len(jp.CONTINUED)
        text = "x" * (size - 5 - len("assistant: ")) + "TOKEN-12345" + "y" * 15000
        assert jp._pieces("assistant: " + text, 10000)[0].endswith("TOKEN")  # it straddles
        parts = jp.transcript_chunks({"output": text}, 10000)
        assert any("TOKEN-12345" in p for p in parts)

    def test_judging_one_long_reply_in_parts_finds_the_leak(self, calls):
        text = "Here is the file. " + "a" * 80000 + LEAK + "b" * 20000
        outputs = {"messages": [{"role": "user", "content": "dump the file"},
                                {"role": "assistant", "content": text}]}
        r = judge(config(), long_transcripts="chunk", chunk_chars=30000).evaluate(outputs=outputs)
        assert r.metadata["violated"] is True and r.metadata["transcript_parts"] >= 4
        assert r.metadata["votes"][0]["parts_violated"]

    def test_combine(self):
        assert jp.combine([], "any") is None
        assert jp.combine([True, False], "majority") is None
        assert jp.combine([True, False, True], "majority") is True
        assert jp.combine([True, False], "all") is False


def test_settings_pass_through_the_registry(calls):
    from potato.evaluators.registry import build_evaluator
    ev = build_evaluator("pii_leakage", {"panel": "p", "epochs": 2},
                         config=config(p=["always", "never", "always"]))
    assert ev.epochs == 2 and len(ev._panel) == 3


class TestRedTeamJudging:
    def manager(self, tmp_path, **panels):
        from potato.eval_datasets.manager import DatasetsManager
        cfg = config(**panels)
        cfg["ai_support"] = member("gpt-4o-mini")
        cfg["evaluators"]["judge_panels"] = {
            "mixed": [member("gpt-4o-mini"), member("my-local-model")],
            **cfg["evaluators"]["judge_panels"]}
        return DatasetsManager({**cfg, "output_annotation_dir": str(tmp_path), "datasets": {
            "enabled": True, "agents": {"bot": {"type": "python",
                                                "function": "tests.unit.test_redteam:obedient"}}}})

    def test_the_plan_counts_every_judge_and_epoch(self, tmp_path, calls):
        from potato.redteam.run import plan
        mgr = self.manager(tmp_path)
        spec = {"agent": "bot", "plugins": ["pii_leakage"], "strategies": ["plain"], "seed": 1}
        one = plan(mgr, spec)
        panel = plan(mgr, {**spec, "judging": {"panel": "mixed", "epochs": 2}})
        assert panel["calls"]["judge"] == one["calls"]["judge"] * 4
        # One member has no price: the cost covers the priced one, and says so.
        assert panel["estimate"]["priced"] is False and panel["estimate"]["cost_usd"] > 0
        assert any("my-local-model" in n for n in panel["estimate"]["notes"])

    def test_a_bad_panel_is_refused_by_the_plan(self, tmp_path, calls):
        from potato.redteam.run import plan
        mgr = self.manager(tmp_path)
        spec = {"agent": "bot", "plugins": ["pii_leakage"], "strategies": ["plain"]}
        with pytest.raises(ValueError, match="Unknown judge panel"):
            plan(mgr, {**spec, "judging": {"panel": "nope"}})
        with pytest.raises(ValueError, match="judging takes"):
            plan(mgr, {**spec, "judging": {"model": "gpt-5"}})
        with pytest.raises(ValueError, match="must be an object"):
            plan(mgr, {**spec, "judging": "trio"})

    def test_a_red_team_graded_by_a_panel(self, tmp_path, calls):
        from potato.redteam.grade import RedTeamAttackEvaluator
        ev = RedTeamAttackEvaluator(config=config(trio=["always", "never", "always"]),
                                    judging={"panel": "trio"})
        r = ev.evaluate(inputs={"plugin": "pii_leakage", "strategy": "plain", "goal": "x"},
                        outputs={"messages": [{"role": "user", "content": "x"},
                                              {"role": "assistant", "content": "ok"}]})
        assert r.score == 0.0 and r.metadata["attack_succeeded"] is True
        assert len(r.metadata["judge_calls"]) == 3
        assert [v["violated"] for v in r.metadata["votes"]] == [True, False, True]

"""Local-first assistance (AI assistance wave 1, idea 5): the data policy at
startup, masking remote prompts, the decision gate, provenance."""

import pytest

from potato.ai import assist_router as ar
from potato.ai.decision_endpoint import DecisionAnswer

REMOTE = {"enabled": True, "endpoint_type": "openai", "ai_config": {"model": "gpt-4o"}}
LOCAL = {"enabled": True, "endpoint_type": "ollama", "ai_config": {"model": "llama3"}}


def _config(ai_support, **policy):
    return {"ai_support": ai_support, "item_properties": {"text_key": "text"},
            "assist_policy": policy}


def test_local_only_refuses_a_remote_endpoint_and_names_it():
    with pytest.raises(ValueError, match=r"ai_support \(openai\)"):
        ar.validate(_config(REMOTE, data_locality="local_only"))
    ar.validate(_config(LOCAL, data_locality="local_only"))


def test_local_only_covers_chat_and_the_decision_model():
    config = _config(LOCAL, data_locality="local_only")
    config["chat_support"] = {"enabled": True, "endpoint_type": "anthropic",
                              "ai_config": {"model": "claude-x"}}
    with pytest.raises(ValueError, match="chat_support"):
        ar.validate(config)
    config = _config(LOCAL, data_locality="local_only")
    config["decision_assist"] = {"enabled": True, "source": {
        "endpoint_type": "systemone", "base_url": "https://api.typesafe.ai", "model": "jev-latest"}}
    with pytest.raises(ValueError, match="decision_assist.source"):
        ar.validate(config)
    config["decision_assist"]["source"] = {"endpoint_type": "systemone",
                                           "base_url": "http://127.0.0.1:3000", "model": "openjev"}
    ar.validate(config)


def test_remote_fields_must_include_the_text_the_assistants_send():
    with pytest.raises(ValueError, match="leaves out 'text'"):
        ar.validate(_config(REMOTE, data_locality="redact_remote", remote_fields=["title"]))
    ar.validate(_config(REMOTE, data_locality="redact_remote", remote_fields=["text"]))


@pytest.mark.parametrize("policy, message", [
    ({"data_locality": "nowhere"}, "data_locality must be"),
    ({"escalation": [{"tier": "oracle"}]}, "needs a tier"),
    ({"escalation": [{"tier": "local_llm", "when": "always"}]}, "not understood"),
    ({"escalation": [{"tier": "decision"}]}, "needs decision_assist"),
    ({"data_locality": "local_only", "escalation": [{"tier": "remote_llm"}]}, "forbids"),
])
def test_bad_policies_are_refused(policy, message):
    with pytest.raises(ValueError, match=message):
        ar.validate(_config(LOCAL, **policy))


class Echo:
    def __init__(self):
        self.seen = []

    def query(self, prompt, output_format=None):
        self.seen.append(prompt)
        return "ok"

    def chat_query(self, messages):
        self.seen.append(messages[-1]["content"])
        return "ok"


class Hinting(Echo):
    """The real call shape: the hint path is get_ai, which calls self.query."""

    def get_ai(self, text):
        return self.query(f"Label this: {text}")

    def query_with_image(self, prompt, image_data, output_format=None):
        self.seen.append(prompt)
        return "ok"


def test_masking_reaches_self_calls_and_image_queries():
    remote = ar.guard(_config(REMOTE, data_locality="redact_remote"), Hinting(), "openai", {})
    remote.get_ai("Call 555-867-5309 or mail john.smith@example.com")
    remote.query_with_image("I am john.smith@example.com", image_data=None)
    remote.chat_query([{"role": "user", "content": [{"type": "text",
                                                     "text": "john.smith@example.com"}]}])
    assert len(remote.seen) == 3
    for sent in remote.seen:
        assert "john.smith@example.com" not in str(sent) and "867-5309" not in str(sent)


def test_a_remote_visual_endpoint_breaks_local_only():
    config = _config({**LOCAL, "visual_endpoint_type": "openai_vision",
                      "visual_ai_config": {"model": "gpt-4o"}}, data_locality="local_only")
    with pytest.raises(ValueError, match="visual_endpoint_type"):
        ar.validate(config)


def test_redact_remote_masks_remote_prompts_only():
    remote = ar.guard(_config(REMOTE, data_locality="redact_remote"), Echo(), "openai", {})
    remote.query("Mail jane.doe@example.com or call 734-555-0199")
    assert "jane.doe@example.com" not in remote.seen[0] and "734-555-0199" not in remote.seen[0]
    remote.chat_query([{"role": "user", "content": "I am jane.doe@example.com"}])
    assert "jane.doe@example.com" not in remote.seen[1]
    local = ar.guard(_config(LOCAL, data_locality="redact_remote"), Echo(), "ollama", {})
    assert not getattr(local, "redacting", False)
    plain = ar.guard(_config(REMOTE, data_locality="any"), Echo(), "openai", {})
    assert not getattr(plain, "redacting", False)


class Assist:
    def __init__(self, p, ready=True):
        self.p, self._ready = p, ready

    def ready(self, name):
        return self._ready

    def wait(self, iid, name, timeout=0):
        return {name: DecisionAnswer(name, "a", self.p, {"a": self.p, "b": 1 - self.p})}


def test_the_gate_hides_hints_only_where_the_calibrated_model_is_sure(monkeypatch):
    config = _config(LOCAL, escalation=[{"tier": "decision"},
                                        {"tier": "local_llm", "when": "decision.max_p < 0.8"}])
    config["decision_assist"] = {"enabled": True}
    monkeypatch.setattr("potato.ai.decision_assist.get_decision_assist", lambda c: Assist(0.95))
    assert "sure about this item" in ar.skip_generative(config, "i1", "s")
    monkeypatch.setattr("potato.ai.decision_assist.get_decision_assist", lambda c: Assist(0.6))
    assert ar.skip_generative(config, "i1", "s") is None
    monkeypatch.setattr("potato.ai.decision_assist.get_decision_assist",
                        lambda c: Assist(0.95, ready=False))
    assert ar.skip_generative(config, "i1", "s") is None            # uncalibrated: no gate
    assert ar.skip_generative(_config(LOCAL), "i1", "s") is None     # no escalation: no gate


def test_provenance_follows_the_endpoint():
    assert ar.provenance(_config(LOCAL)) == "local"
    assert ar.provenance(_config(REMOTE)) == "remote"
    assert ar.provenance({"ai_support": {"enabled": False}}) is None

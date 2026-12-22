"""LangSmith webhook payloads as LangSmith sends them.

- A rule's webhook sends a polling window of runs, from several traces, in
  one POST; they were read as one trace rooted at whichever run came first.
- An LLM run keeps its text in ``messages`` (in) and ``generations`` (out);
  only ``input``/``prompt`` and ``output``/``text`` were read.
- A runnable called with a string has string inputs, which raised.
"""

from potato.trace_ingestion.webhook_receiver import WebhookReceiver, _run_text


def run(run_id, trace_id, parent=None, run_type="chain", **extra):
    return {"id": run_id, "trace_id": trace_id, "parent_run_id": parent,
            "run_type": run_type, "name": f"run {run_id}", **extra}


class TestBatches:
    def test_two_traces_in_one_post_become_two(self):
        payload = {"runs": [run("a1", "A"), run("b1", "B"), run("a2", "A", "a1"),
                            run("b2", "B", "b1")]}
        parts = WebhookReceiver.split_langsmith_batch(payload)
        assert [[r["id"] for r in p["runs"]] for p in parts] == [["a1", "a2"], ["b1", "b2"]]

    def test_runs_without_trace_ids_stay_one_trace(self):
        payload = {"runs": [{"id": "x", "run_type": "chain"}, {"id": "y", "run_type": "llm"}]}
        assert WebhookReceiver.split_langsmith_batch(payload) == [payload]

    def test_the_root_is_the_run_without_a_parent(self):
        """LangSmith does not list the root first."""
        payload = {"runs": [run("c1", "C", "c0", "llm"), run("c0", "C")]}
        trace = WebhookReceiver({}).process_webhook(payload, format_hint="langsmith")
        assert trace["id"] == "langsmith_c0"
        assert trace["steps"][0]["metadata"]["run_id"] == "c0"


class TestText:
    def test_messages_in_and_generations_out(self):
        llm = run("m1", "M", run_type="llm",
                  inputs={"messages": [[{"type": "human", "content": "Capital of France?"}]]},
                  outputs={"generations": [[{"text": "Paris."}]]})
        trace = WebhookReceiver({}).process_webhook({"runs": [llm]}, format_hint="langsmith")
        assert trace["steps"][0]["thought"] == "Capital of France?"
        assert trace["steps"][0]["observation"] == "Paris."

    def test_serialized_langchain_messages_and_content_parts(self):
        msg = {"lc": 1, "type": "constructor",
               "kwargs": {"content": [{"type": "text", "text": "Hello"},
                                      {"type": "text", "text": " there"}]}}
        assert _run_text({"messages": [[msg]]}, ("messages",)) == "Hello there"

    def test_string_inputs_do_not_lose_the_trace(self):
        chain = run("s1", "S", inputs="Capital of France?", outputs="Paris.")
        trace = WebhookReceiver({}).process_webhook({"runs": [chain]}, format_hint="langsmith")
        assert trace is not None
        assert trace["steps"][0]["thought"] == "Capital of France?"
        assert trace["steps"][0]["observation"] == "Paris."

    def test_plain_keys_still_win(self):
        assert _run_text({"input": "q", "messages": [["x"]]}, ("input", "messages")) == "q"


class TestAuditRound2:
    def test_children_without_trace_id_join_their_parent(self):
        """f1 has trace_id; its children do not. They became three traces."""
        payload = {"runs": [run("f1", "TF"), {"id": "f2", "parent_run_id": "f1", "run_type": "llm"},
                            {"id": "f3", "parent_run_id": "f2", "run_type": "tool"}]}
        parts = WebhookReceiver.split_langsmith_batch(payload)
        assert [[r["id"] for r in p["runs"]] for p in parts] == [["f1", "f2", "f3"]]

    def test_a_tool_call_only_message_keeps_the_call(self):
        from potato.trace_ingestion.webhook_receiver import _message_content
        msg = {"type": "ai", "content": "",
               "tool_calls": [{"name": "search", "args": {"q": "paris"}}]}
        assert 'search({"q": "paris"})' in _message_content(msg)

    def test_an_image_part_is_named(self):
        from potato.trace_ingestion.webhook_receiver import _message_content
        msg = {"content": [{"type": "text", "text": "What is this?"},
                           {"type": "image_url", "image_url": {"url": "x"}}]}
        assert _message_content(msg) == "What is this?[image]"

    def test_messages_are_separated(self):
        assert _run_text({"messages": [["human", "a"], ["ai", "b"]]}, ("messages",)) == "a\nb"

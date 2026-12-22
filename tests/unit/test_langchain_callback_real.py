"""PotatoCallbackHandler under real LangChain.

The existing tests call the handler's methods directly. Under real
langchain-core the handler, a plain class with the right method names,
raised ``AttributeError: ... 'raise_error'`` out of the user's own
``chain.invoke`` and never sent a trace. These go through LangChain's
callback manager, as a user's chain does.
"""

from unittest import mock

import pytest

pytest.importorskip("langchain_core")

from langchain_core.language_models.fake_chat_models import FakeListChatModel  # noqa: E402
from langchain_core.runnables import RunnableLambda  # noqa: E402

from potato.integrations.langchain_callback import PotatoCallbackHandler  # noqa: E402


@pytest.fixture
def posted():
    sent = []

    def fake_post(url, json=None, headers=None, timeout=None):
        sent.append(json)
        return mock.Mock(status_code=200, json=lambda: {"status": "accepted"})

    with mock.patch("potato.integrations.langchain_callback.requests.post", side_effect=fake_post):
        yield sent


def test_a_chain_runs_and_its_trace_is_sent(posted):
    handler = PotatoCallbackHandler(potato_url="http://potato.test", api_key="k")
    chain = RunnableLambda(lambda x: x + 1) | RunnableLambda(lambda x: x * 2)
    assert chain.invoke(1, config={"callbacks": [handler]}) == 4
    handler.flush(timeout=5)
    assert len(posted) == 1
    runs = posted[0]["runs"]
    assert sum(1 for r in runs if r["parent_run_id"] is None) == 1
    assert all(r["status"] == "completed" for r in runs)


def test_a_chat_model_run_carries_its_text(posted):
    handler = PotatoCallbackHandler(potato_url="http://potato.test")
    model = FakeListChatModel(responses=["Paris."])
    chain = RunnableLambda(lambda q: [("human", q)]) | model
    chain.invoke("Capital of France?", config={"callbacks": [handler]})
    handler.flush(timeout=5)
    [payload] = posted
    llm = next(r for r in payload["runs"] if r["run_type"] == "llm")
    assert "Capital of France?" in llm["inputs"]["input"]
    assert llm["outputs"]["text"] == "Paris."


def test_the_trace_is_read_by_the_receiver(posted):
    """End to end: the payload the handler sends becomes an item whose steps
    have the chat text."""
    from potato.trace_ingestion.webhook_receiver import WebhookReceiver

    handler = PotatoCallbackHandler(potato_url="http://potato.test")
    model = FakeListChatModel(responses=["Paris."])
    chain = RunnableLambda(lambda q: [("human", q)]) | model
    chain.invoke("Capital of France?", config={"callbacks": [handler]})
    handler.flush(timeout=5)
    trace = WebhookReceiver({}).process_webhook(posted[0], format_hint="langsmith")
    texts = " ".join(f"{s.get('thought')} {s.get('observation')}" for s in trace["steps"])
    assert "Capital of France?" in texts and "Paris." in texts


def test_a_reused_handler_sends_each_trace_alone(posted):
    """The handler kept every run it had seen. The second invoke's POST held
    both traces; the server took the first trace's root, found it present,
    and the new trace was lost (three invokes gave one item)."""
    handler = PotatoCallbackHandler(potato_url="http://potato.test")
    chain = RunnableLambda(lambda x: x + 1) | RunnableLambda(lambda x: x * 2)
    for value in (1, 2, 3):
        chain.invoke(value, config={"callbacks": [handler]})
    handler.flush(timeout=5)
    assert len(posted) == 3
    roots = [[r["id"] for r in p["runs"] if r["parent_run_id"] is None] for p in posted]
    assert all(len(r) == 1 for r in roots)
    assert len({r[0] for r in roots}) == 3
    ids = [r["id"] for p in posted for r in p["runs"]]
    assert len(ids) == len(set(ids)), "a run was sent twice"
    assert all(r["trace_id"] == root[0] for p, root in zip(posted, roots) for r in p["runs"])


def test_batch_sends_one_trace_per_input(posted):
    """batch() runs several roots at once on one handler; a single root id
    meant the posts mixed them."""
    handler = PotatoCallbackHandler(potato_url="http://potato.test")
    chain = RunnableLambda(lambda x: x + 1) | RunnableLambda(lambda x: x * 2)
    chain.batch([1, 2, 3], config={"callbacks": [handler]})
    handler.flush(timeout=5)
    from potato.trace_ingestion.webhook_receiver import WebhookReceiver
    traces = [part for p in posted for part in WebhookReceiver.split_langsmith_batch(p)]
    assert len(traces) == 3
    ids = [r["id"] for p in posted for r in p["runs"]]
    assert len(ids) == len(set(ids))


def test_a_handler_on_the_model_alone_still_sends(posted):
    """ChatOpenAI(callbacks=[handler]) inside a chain invoked without it: the
    model run's parent is the chain, which the handler never sees. It was
    filed under that unseen parent, which never ends, and never sent."""
    handler = PotatoCallbackHandler(potato_url="http://potato.test")
    model = FakeListChatModel(responses=["Paris.", "Rome."], callbacks=[handler])
    chain = RunnableLambda(lambda q: [("human", q)]) | model
    chain.invoke("Capital of France?")
    model.invoke("Capital of Italy?")
    handler.flush(timeout=5)
    assert len(posted) == 2
    assert handler._runs == {} and handler._root_of == {}


def test_unfinished_traces_do_not_pile_up(posted, monkeypatch):
    handler = PotatoCallbackHandler(potato_url="http://potato.test")
    monkeypatch.setattr(PotatoCallbackHandler, "MAX_PENDING_RUNS", 10)
    import uuid as _uuid
    for _ in range(25):   # roots that start and never end
        handler.on_chain_start({}, {"input": "x"}, run_id=_uuid.uuid4())
    assert len(handler._runs) <= 10

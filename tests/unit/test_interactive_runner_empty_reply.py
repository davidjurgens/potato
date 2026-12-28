"""A persona reply that was reasoning only is no message, not its repr."""

import pytest

from potato.simulator.config import InteractiveConfig
from potato.simulator.interactive_runner import InteractiveSessionRunner


class QueryOnly:
    """An endpoint without chat_query, as the runner's fallback path sees it."""

    def __init__(self, reply):
        self.reply = reply

    def query(self, prompt, output_format):
        return self.reply


def _message(reply):
    runner = InteractiveSessionRunner(InteractiveConfig(enabled=True), "http://localhost:0")
    runner._endpoint = QueryOnly(reply)
    history = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Where to?"}]
    return runner._generate_persona_message("book a flight", history)


@pytest.mark.parametrize("reply", [{"response": ""}, {"content": ""}, {"response": None}])
def test_an_empty_reply_is_no_message(reply):
    assert _message(reply) is None


@pytest.mark.parametrize("reply, text", [
    ({"response": "Hi there"}, "Hi there"),
    ({"content": "Hi there"}, "Hi there"),
    ("Hi there", "Hi there"),
])
def test_a_reply_with_text_is_the_message(reply, text):
    assert _message(reply) == text

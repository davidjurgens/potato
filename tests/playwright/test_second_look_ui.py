"""
The second look in a real browser (AI assistance wave 1, idea 1), against a
stub /v1/systemone server: the note after Next when the calibrated model
confidently disagrees, Keep and Change, no note when it agrees, and the first
answer kept in the exposure record while the final answer is saved.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tests.playwright.test_base import BasePlaywrightTest


class _Model(BaseHTTPRequestHandler):
    """Answers 'neg' with 0.97 for texts that mention 'refund', else 'pos'."""

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = json.dumps(body.get("state"))
        probs = {"pos": 0.01, "neg": 0.97, "neutral": 0.02} if "refund" in text else \
            {"pos": 0.96, "neg": 0.02, "neutral": 0.02}
        answers = {qid: {"type": "choice", "choice": max(probs, key=probs.get),
                         "probabilities": probs} for qid in body["questions"]}
        payload = json.dumps({"model": "stub", "answers": answers}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="class")
def second_look_server():
    import yaml
    from tests.helpers.flask_test_setup import FlaskTestServer
    from tests.helpers.port_manager import find_free_port
    from tests.helpers.test_utils import create_test_directory

    model = HTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    test_dir = Path(create_test_directory("playwright_second_look"))
    items = [{"id": "a", "text": "I want a refund, this broke in a day."},
             {"id": "b", "text": "Lovely, works as promised."},
             {"id": "c", "text": "They refused my refund request twice."},
             {"id": "d", "text": "Fine product, fast shipping."}]
    (test_dir / "items.json").write_text(json.dumps(items))
    (test_dir / "calibration.json").write_text(json.dumps({
        "v": 1, "method": "temperature", "n": {"sentiment": 500},
        "questions": {"sentiment": {"kind": "choice", "options": ["pos", "neg", "neutral"],
                                    "temperature": 1.0, "bias": {}, "fitted": True}},
        "metrics": {"val_ece_after": 0.03}}))
    config = {
        "port": 0, "annotation_task_name": "Second look UI", "task_dir": str(test_dir),
        "output_annotation_dir": str(test_dir / "out"),
        "data_files": [str(test_dir / "items.json")],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "user_config": {"allow_all_users": True},
        "assignment_strategy": "fixed_order",
        "annotation_schemes": [{"annotation_type": "radio", "name": "sentiment",
                                "description": "Sentiment?", "labels": ["pos", "neg", "neutral"]}],
        "decision_assist": {
            "enabled": True,
            "source": {"endpoint_type": "systemone",
                       "base_url": f"http://127.0.0.1:{model.server_address[1]}",
                       "model": "stub", "calibration": "calibration.json"},
            "second_look": {"enabled": True, "placebo_rate": 0.0, "max_rate": 1.0}},
    }
    path = test_dir / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    srv = FlaskTestServer(port=find_free_port(), debug=False, config_file=str(path))
    if not srv.start():
        raise RuntimeError("server did not start")
    from potato.ai import decision_assist
    decision_assist.reset()
    yield srv
    srv.stop()
    model.shutdown()
    decision_assist.reset()


def _item(page):
    return json.loads(page.locator("[data-instance-json]").get_attribute("data-instance-json"))["id"]


def _choose(page, label):
    page.locator(f"input[name='sentiment'][value='{label}'], "
                 f"input[name='sentiment:::{label}']").first.check()
    page.wait_for_timeout(300)


def _exposures(page, item):
    return page.evaluate(f"""fetch('/get_annotations?instance_id={item}').then(r => r.json())""")


@pytest.mark.playwright
class TestSecondLook(BasePlaywrightTest):

    def test_keep_moves_on_and_change_lets_the_answer_be_fixed(self, page, second_look_server):
        self.register_and_login(page, second_look_server)
        page.wait_for_selector("#next-btn")
        assert page.evaluate("typeof window.potatoSecondLook") == "object"

        # Item a: the model is sure it is negative; answer positive.
        assert _item(page) == "a"
        _choose(page, "pos")
        page.locator("#next-btn").click()
        note = page.locator(".second-look-note")
        note.wait_for(timeout=10_000)
        assert "second look" in note.inner_text().lower()
        assert "neg" not in note.inner_text()                   # reveal: none names nothing
        assert page.evaluate("document.activeElement.classList.contains('second-look-keep')")
        assert _item(page) == "a"                                # Next did not move on
        page.locator(".second-look-keep").click()
        page.wait_for_function("JSON.parse(document.querySelector('[data-instance-json]')"
                               ".getAttribute('data-instance-json')).id === 'b'", timeout=10_000)

        # Item b: the model agrees; no note.
        _choose(page, "pos")
        page.locator("#next-btn").click()
        page.wait_for_function("JSON.parse(document.querySelector('[data-instance-json]')"
                               ".getAttribute('data-instance-json')).id === 'c'", timeout=10_000)
        assert page.locator(".second-look-note").count() == 0

        # Item c: Change, pick another answer, Next moves on without asking again.
        _choose(page, "pos")
        page.locator("#next-btn").click()
        page.locator(".second-look-note").wait_for(timeout=10_000)
        page.locator(".second-look-change").click()
        assert page.locator(".second-look-note").count() == 0
        assert _item(page) == "c"
        _choose(page, "neg")
        page.locator("#next-btn").click()
        page.wait_for_function("JSON.parse(document.querySelector('[data-instance-json]')"
                               ".getAttribute('data-instance-json')).id === 'd'", timeout=10_000)

        # The saved answers are the final ones; the first answers are on the
        # exposure records (read from the server's own state below).
        saved_a = _exposures(page, "a")
        saved_c = _exposures(page, "c")
        assert "pos" in json.dumps(saved_a) and "neg" in json.dumps(saved_c)

    def test_the_records_keep_the_first_answer_and_the_choice(self, page, second_look_server):
        from potato.user_state_management import get_user_state_manager
        from potato.ai.exposure import exposures
        user = self._current_user if hasattr(self, "_current_user") else None
        self.register_and_login(page, second_look_server)
        page.wait_for_selector("#next-btn")
        _choose(page, "pos")
        page.locator("#next-btn").click()
        page.locator(".second-look-note").wait_for(timeout=10_000)
        page.locator(".second-look-change").click()
        page.wait_for_timeout(500)
        state = get_user_state_manager().get_user_state(self._current_user)
        [record] = exposures(state, "a", "second_look")
        assert record["first_answer"] == {"sentiment": "pos"}
        assert record["choice"] == "change" and record["placebo"] is False
        assert record["disagreement"]["model_label"] == "neg" and user != self._current_user

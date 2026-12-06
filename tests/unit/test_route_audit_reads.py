"""What the read routes hand back, after the December route audit."""

import queue

import pytest

pytest.importorskip("flask")


class TestQualityControlStaysBlind:
    """/updateinstance told the worker which items were checks."""

    def _visible(self, qc):
        from potato.routes import _visible_qc_result
        return _visible_qc_result(qc)

    def test_a_passed_attention_check_says_nothing(self):
        assert self._visible({"type": "attention_check", "passed": True}) is None

    def test_an_unwarned_failure_says_nothing(self):
        # Below warn_threshold a failure is not shown; returning it let the
        # worker retry until the verdict flipped.
        assert self._visible({"type": "attention_check", "passed": False}) is None

    def test_silent_gold_says_nothing(self):
        assert self._visible({"type": "gold_standard", "recorded": True,
                              "silent": True}) is None

    def test_a_warning_carries_only_its_message(self):
        shown = self._visible({"type": "attention_check", "passed": False,
                               "warning": True, "message": "Read carefully"})
        assert shown == {"warning": True, "message": "Read carefully"}

    def test_gold_feedback_is_kept_when_the_study_turned_it_on(self):
        qc = {"type": "gold_standard", "correct": False, "recorded": True,
              "gold_label": {"rating": "good"}}
        assert self._visible(qc) == qc


class TestProxiedMediaType:
    """/api/audio/proxy copied the remote host's Content-Type."""

    @pytest.mark.parametrize("upstream,sent", [
        ("audio/mpeg", "audio/mpeg"),
        ("video/mp4; codecs=avc1", "video/mp4; codecs=avc1"),
        ("text/html; charset=utf-8", "application/octet-stream"),
        ("image/svg+xml", "application/octet-stream"),
        ("application/xhtml+xml", "application/octet-stream"),
        (None, "application/octet-stream"),
        ("", "application/octet-stream"),
    ])
    def test_only_audio_and_video_keep_their_type(self, upstream, sent):
        from potato.routes import _proxied_media_type
        assert _proxied_media_type(upstream) == sent


class TestTraceNotifications:
    def test_a_new_trace_event_carries_no_item_text(self):
        from potato.trace_ingestion.sse_notifier import SSENotifier
        notifier = SSENotifier()
        q = notifier.add_client()
        notifier.notify_new_trace("t1", "SECRET TASK TEXT", "webhook")
        event = q.get_nowait() if isinstance(q, queue.Queue) else q.get()
        assert "SECRET TASK TEXT" not in str(event)
        assert "t1" in str(event)

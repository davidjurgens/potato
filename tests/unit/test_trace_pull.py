"""The pull clients stop at MAX_SPANS and say so."""

from potato.trace_ingestion import pull as tp


class Response:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body


class Pages:
    """Endless Phoenix pages of two spans each."""

    def __init__(self):
        self.calls = 0

    def request(self, method, url, **kw):
        self.calls += 1
        return Response({"data": [{"context": {"trace_id": "t", "span_id": f"s{self.calls}{i}"}}
                                  for i in range(2)], "next_cursor": f"c{self.calls}"})


def test_phoenix_stops_at_the_cap(monkeypatch):
    monkeypatch.setattr(tp, "MAX_SPANS", 5)
    config = {"trace_ingestion": {"pull": {"phoenix": {"url": "http://phoenix"}}}}
    session = Pages()
    spans, cut = tp.pull_phoenix(config, "p", session=session)
    assert len(spans) == 5 and cut is True and session.calls == 3


def test_a_redirect_is_not_followed():
    seen = {}

    class Session:
        def request(self, method, url, **kw):
            seen.update(kw)
            return Response({"data": [], "next_cursor": None})
    tp.pull_phoenix({"trace_ingestion": {"pull": {"phoenix": {"url": "http://phoenix"}}}}, "p",
                    session=Session())
    assert seen["allow_redirects"] is False and seen["timeout"] == tp.TIMEOUT


def test_a_cursor_that_does_not_move_stops(monkeypatch):
    """{data: [], next_cursor: same} used to loop forever."""
    class Stuck:
        calls = 0

        def request(self, method, url, **kw):
            Stuck.calls += 1
            return Response({"data": [], "next_cursor": "same"})
    spans, cut = tp.pull_phoenix({"trace_ingestion": {"pull": {"phoenix": {"url": "http://p"}}}}, "p",
                                 session=Stuck())
    assert spans == [] and cut is True and Stuck.calls <= 2

    class Repeats:
        calls = 0

        def request(self, method, url, **kw):
            Repeats.calls += 1
            return Response({"data": [{"context": {"trace_id": "t", "span_id": f"s{Repeats.calls}"}}],
                             "next_cursor": "c"})
    spans, cut = tp.pull_phoenix({"trace_ingestion": {"pull": {"phoenix": {"url": "http://p"}}}}, "p",
                                 session=Repeats())
    assert cut is True and Repeats.calls == 2


def span(trace, sid, parent=None, end="2026-11-01T10:00:01+00:00"):
    return {"context": {"trace_id": trace, "span_id": sid}, "parent_id": parent,
            "start_time": "2026-11-01T10:00:00+00:00", "end_time": end}


def test_partial_traces_are_left_out():
    spans = [span("whole", "a"), span("whole", "b", "a"),
             span("began_earlier", "c", "missing-parent"),
             span("has_a_gap", "r"), span("has_a_gap", "x", "gone"),
             span("no_root", "d", "e"), span("no_root", "e", "d"),
             span("ends_late", "f", end="2026-11-01T12:00:00+00:00"),
             span("at_cut", "g")]
    whole, partial = tp.complete_traces("phoenix", spans, "2026-11-01T11:00:00Z", cut_short=True)
    assert {s["context"]["trace_id"] for s in whole} == {"whole"}
    assert sorted(partial) == ["at_cut", "began_earlier", "ends_late", "has_a_gap", "no_root"]
    whole, partial = tp.complete_traces("phoenix", spans[:2], None, cut_short=False)
    assert len(whole) == 2 and partial == []


LOGFIRE = {"trace_ingestion": {"pull": {"logfire": {"url": "http://logfire"}}}}


class LogfireSession:
    def __init__(self, n_rows):
        self.n_rows, self.body = n_rows, None

    def request(self, method, url, **kw):
        self.body = kw.get("json")
        return Response([{"trace_id": "t", "span_id": f"s{i}", "span_name": "step"}
                         for i in range(self.n_rows)])


def test_logfire_asks_for_its_maximum_and_sends_min_timestamp():
    """Logfire returns 100 rows unless `limit` is set (max 10,000), and
    requires min_timestamp; neither was sent."""
    session = LogfireSession(3)
    tp.pull_logfire(LOGFIRE, start_time="2026-12-01T00:00:00Z", session=session)
    assert session.body["limit"] == tp.LOGFIRE_MAX_ROWS == 10000
    assert session.body["min_timestamp"] == "2026-12-01T00:00:00Z"
    assert f"LIMIT {tp.LOGFIRE_MAX_ROWS}" in session.body["sql"]


def test_logfire_without_start_time_is_refused():
    import pytest
    with pytest.raises(tp.PullProblem, match="start_time"):
        tp.pull_logfire(LOGFIRE, session=LogfireSession(0))


def test_a_full_logfire_page_is_cut_short(monkeypatch):
    monkeypatch.setattr(tp, "LOGFIRE_MAX_ROWS", 4)
    _, cut = tp.pull_logfire(LOGFIRE, start_time="2026-12-01", session=LogfireSession(4))
    assert cut is True
    _, cut = tp.pull_logfire(LOGFIRE, start_time="2026-12-01", session=LogfireSession(3))
    assert cut is False

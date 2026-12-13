"""
Limits on the endpoints added for QDA, tokens and the admin audit log:
work that an annotator's invented data could make quadratic, values that
reach a page's style, the client's credentials on a redirect, the Host
header in the HTTPS redirect, and what the audit log writes.
"""

import http.server
import random
import threading
import time
from unittest.mock import patch

import pytest
from flask import Flask

from potato.item_state_management import SpanAnnotation


# ------------------------------------------------------ overlap co-occurrence


def _brute_pairs(marks):
    out = set()
    for i in range(len(marks)):
        for j in range(i + 1, len(marks)):
            a, b = marks[i], marks[j]
            if a[0] != b[0] and a[1] == b[1] and a[2] < b[3] and b[2] < a[3]:
                out.add(tuple(sorted((a[0], b[0]))))
    return out


@pytest.mark.parametrize("seed", range(40))
def test_overlap_sweep_matches_the_pairwise_definition(seed):
    from potato.admin import _overlapping_code_pairs
    rng = random.Random(seed)
    marks = []
    for _ in range(rng.randint(0, 30)):
        start = rng.randint(0, 50)
        marks.append((f"c{rng.randint(0, 5)}", rng.choice(["", "f"]),
                      start, start + rng.randint(1, 12)))
    assert _overlapping_code_pairs(marks) == _brute_pairs(marks)


def test_touching_spans_do_not_pair():
    from potato.admin import _overlapping_code_pairs
    assert _overlapping_code_pairs([("a", "", 0, 5), ("b", "", 5, 9)]) == set()


def test_many_spans_of_few_codes_stay_fast():
    from potato.admin import _overlapping_code_pairs
    marks = [(f"c{i % 3}", "", i, i + 50) for i in range(20000)]
    began = time.perf_counter()
    pairs = _overlapping_code_pairs(marks)
    assert time.perf_counter() - began < 2.0
    assert pairs == {("c0", "c1"), ("c0", "c2"), ("c1", "c2")}


class _State:
    def __init__(self, spans):
        self._spans = spans

    def get_span_annotations(self, instance_id):
        return {s: s.name for s in self._spans.get(instance_id, [])}

    def get_all_annotations(self):
        return {iid: {"labels": {}, "spans": self.get_span_annotations(iid)}
                for iid in self._spans}


class _Item:
    def __init__(self, iid):
        self._id = iid

    def get_id(self):
        return self._id


CONFIG = {"annotation_schemes": [{"name": "codes", "annotation_type": "span",
                                  "labels": ["A", "B"]}]}


def _cooccurrence(states, mode):
    from types import SimpleNamespace
    from potato.admin import AdminDashboard
    dash = AdminDashboard()
    dash.check_admin_access = lambda: True
    ism = SimpleNamespace(items=lambda: [_Item("i1")])
    usm = SimpleNamespace(get_user_state=lambda u: states.get(u))
    with patch("potato.admin.get_item_state_manager", lambda: ism), \
            patch("potato.admin.get_user_state_manager", lambda: usm), \
            patch("potato.admin.get_users", lambda: list(states)), \
            patch("potato.admin.config", CONFIG):
        return dash.get_code_cooccurrence_matrix(mode=mode)


@pytest.mark.parametrize("mode", ["item", "overlap"])
def test_codes_no_scheme_declares_are_not_counted(mode):
    spans = [SpanAnnotation("codes", "A", "A", 0, 10),
             SpanAnnotation("codes", "B", "B", 5, 15)]
    spans += [SpanAnnotation("codes", f"made-up-{i}", "x", i, i + 20) for i in range(300)]
    result = _cooccurrence({"u1": _State({"i1": spans})}, mode)
    assert result["codes"] == ["codes::A", "codes::B"]
    assert [(p["code_a"], p["code_b"]) for p in result["pairs"]] == [("codes::A", "codes::B")]


def test_agreement_leaves_out_codes_no_scheme_declares():
    from potato.codebook import agreement

    def rows(config, users):
        out = []
        for coder in ("u1", "u2"):
            out.append({"kind": "span", "schema": "codes", "name": "A", "instance_id": "i1",
                        "coder": coder, "start": 0, "end": 5, "field": ""})
        for i in range(200):
            out.append({"kind": "span", "schema": "codes", "name": f"made-up-{i}",
                        "instance_id": "i1", "coder": "u1", "start": 0, "end": 5,
                        "field": f"f{i}"})
        return out

    class _Texts:
        def __init__(self, config):
            pass

        def anchor(self, iid, field):
            return "x" * 40

    with patch.object(agreement, "_all_rows", rows), \
            patch.object(agreement, "_annotated", lambda users: {"i1": {"u1", "u2"}}), \
            patch.object(agreement, "_ItemText", _Texts), \
            patch.object(agreement, "segment_schemes", lambda cfg: ({"codes"}, set())):
        result = agreement.code_agreement(CONFIG, usernames=["u1", "u2"])
    assert [c["code"] for c in result["codes"]] == ["codes::A", "codes::B"]


# ------------------------------------------------------------------ colours


@pytest.mark.parametrize("color", ["#4e79a7", "#abc", "#11223344", "rgb(1, 2, 3)",
                                   "rgba(1,2,3,0.5)", "hsl(120, 50%, 40%)", "steelblue"])
def test_plain_colours_are_kept(color):
    from potato.codebook.service import clean_color
    assert clean_color(color) == color


@pytest.mark.parametrize("color", ["url(https://attacker.example/x)", "red; background:url(x)",
                                   "var(--x)", "expression(alert(1))", "#12", "rgb(1,2,3) url(x)"])
def test_colours_that_load_or_inject_are_refused(color):
    from potato.codebook.service import InvalidColor, clean_color
    with pytest.raises(InvalidColor):
        clean_color(color)


def test_empty_colour_is_no_colour():
    from potato.codebook.service import clean_color
    assert clean_color("") is None and clean_color(None) is None


def test_seeded_label_colours_are_normalised_not_fatal():
    from potato.codebook.schema_bridge import _label_color
    assert _label_color({"name": "A", "color": "(255, 0, 10)"}) == "rgb(255, 0, 10)"
    assert _label_color({"name": "A", "color": "#123456"}) == "#123456"
    assert _label_color({"name": "A", "color": "url(x)"}) is None


# ---------------------------------------------------------- auto-code runs


def test_a_second_run_while_one_is_going_is_refused():
    from potato.codebook import autocode
    with autocode._RUNNING_LOCK:
        autocode._RUNNING.add("ann")
    try:
        with pytest.raises(autocode.AutocodeError) as err:
            autocode.apply({}, username="ann", kind="search", query="x", code="c::A")
        assert err.value.status == 429
    finally:
        autocode._RUNNING.discard("ann")


def test_a_failed_run_does_not_leave_the_coder_locked_out():
    from potato.codebook import autocode
    with patch.object(autocode, "_apply", side_effect=autocode.AutocodeError("boom", 400)):
        for _ in range(2):
            with pytest.raises(autocode.AutocodeError) as err:
                autocode.apply({}, username="ann", kind="search", query="x", code="c::A")
            assert err.value.status == 400
    assert "ann" not in autocode._RUNNING


# --------------------------------------------------------- HTTPS redirect


@pytest.fixture
def redirecting():
    from potato.server_utils import security_headers
    app = Flask(__name__)

    @app.route("/page")
    def page():
        return "ok"

    security_headers.install(app)
    with patch("potato.server_utils.config_module.config",
               {"security_headers": {"enabled": True, "https_redirect": True}}):
        yield app.test_client()


@pytest.mark.parametrize("host", ["evil.example:443@x", "a b", "x.org\\y"])
def test_a_host_header_that_is_not_a_host_gets_no_redirect(redirecting, host):
    r = redirecting.get("/page", headers={"Host": host})
    assert r.status_code == 400
    assert "Location" not in r.headers


@pytest.mark.parametrize("host", ["study.example.org", "study.example.org:8080",
                                  "127.0.0.1:5000", "[::1]:8000"])
def test_a_plain_host_still_redirects(redirecting, host):
    r = redirecting.get("/page", headers={"Host": host})
    assert r.status_code == 308
    assert r.headers["Location"] == f"https://{host}/page"


# --------------------------------------------------------- client redirects


class _Recorder(http.server.BaseHTTPRequestHandler):
    seen = []
    target = None

    def do_GET(self):  # noqa: N802
        type(self).seen.append((self.server.server_port, self.path,
                                self.headers.get("X-API-Key"),
                                self.headers.get("Authorization")))
        if self.path.startswith("/hop") and type(self).target:
            self.send_response(302)
            self.send_header("Location", type(self).target + self.path.replace("/hop", "/land", 1))
            self.end_headers()
            return
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def two_servers():
    servers = [http.server.HTTPServer(("127.0.0.1", 0), _Recorder) for _ in range(2)]
    for s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    _Recorder.seen = []
    yield servers
    for s in servers:
        s.shutdown()
        s.server_close()


def test_the_client_keeps_its_credentials_on_its_own_server(two_servers):
    from potato.client import PotatoClient
    home, other = two_servers
    _Recorder.target = f"http://127.0.0.1:{other.server_port}"
    client = PotatoClient(f"http://127.0.0.1:{home.server_port}",
                          api_key="ADMINKEY", token="potato_pat_abc")
    client.get("/hop")
    landed = [s for s in _Recorder.seen if s[0] == other.server_port]
    assert landed and landed[0][2] is None and landed[0][3] is None
    first = [s for s in _Recorder.seen if s[0] == home.server_port][0]
    assert first[2] == "ADMINKEY" and first[3] == "Bearer potato_pat_abc"


def test_a_same_server_redirect_keeps_the_credentials(two_servers):
    from potato.client import PotatoClient
    home, _ = two_servers
    _Recorder.target = f"http://127.0.0.1:{home.server_port}"
    client = PotatoClient(f"http://127.0.0.1:{home.server_port}", api_key="ADMINKEY")
    client.get("/hop")
    landed = [s for s in _Recorder.seen if s[1].startswith("/land")]
    assert landed and landed[0][2] == "ADMINKEY"


# ---------------------------------------------------------------- audit log


def test_audit_args_keep_identifiers_not_bodies():
    from potato.server_utils.admin_audit import _clean
    assert _clean(["i1", {"secret": "potato_pat_x"}, ["nested"], 3, None]) == \
        ["i1", "[object]", "[list]", 3, None]
    assert _clean("potato_pat_" + "z" * 30) == "[redacted]"
    assert _clean("n" * 500).endswith("...")


def test_the_audit_log_reads_newest_first_from_the_end(tmp_path):
    from potato.server_utils.admin_audit import _lines_from_end
    path = tmp_path / "log.jsonl"
    path.write_text("".join(f'{{"n":{i},"pad":"{"é" * (i % 7)}"}}\n' for i in range(3000)),
                    encoding="utf-8")
    lines = list(_lines_from_end(str(path), block=97))
    assert len(lines) == 3000
    assert lines[0].startswith('{"n":2999') and lines[-1].startswith('{"n":0,')


def test_the_plain_host_check_takes_the_whole_header():
    from potato.server_utils.security_headers import _PLAIN_HOST
    assert _PLAIN_HOST.fullmatch("x.com:443")
    assert not _PLAIN_HOST.fullmatch("x.com\n")

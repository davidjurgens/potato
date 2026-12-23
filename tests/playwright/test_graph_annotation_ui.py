"""
graph_annotation in a real browser, on the graph-annotation example, with
real mouse clicks on the drawing and real keys in the list view:

* clicking a node and a label button types the node; clicking an edge and
  "correct" marks it; the server stores both, and after navigating away and
  back the drawing and the list show them again;
* "Add edge", a click on two nodes, then a label: the new edge is stored and
  can be deleted;
* the list view sets the same labels from the keyboard alone;
* the page fits a phone.
"""

import json
import os
import shutil

import pytest

pytest.importorskip("playwright.sync_api")

from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.mobile import layout_problems, mobile_page  # noqa: E402
from tests.helpers.test_utils import create_test_directory  # noqa: E402

pytestmark = pytest.mark.playwright

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLE = os.path.join(REPO, "examples", "advanced", "graph-annotation")
IGNORE = shutil.ignore_patterns("annotation_output", "*.sqlite*", ".potato_cache", "layouts",
                                "__pycache__")
FIRST = "lovelace"


@pytest.fixture(scope="module")
def server():
    work = os.path.join(create_test_directory("graph_annotation_ui"), "project")
    if os.path.exists(work):
        shutil.rmtree(work)
    shutil.copytree(EXAMPLE, work, ignore=IGNORE)
    import yaml
    path = os.path.join(work, "config.yaml")
    with open(path) as f:
        cfg = yaml.safe_load(f)
    # Navigating away with the item unanswered has to be allowed.
    cfg["annotation_schemes"][0].pop("label_requirement", None)
    with open(path, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    # An item edge whose id is the one the first added edge will get.
    data_path = os.path.join(work, "data", "relations.json")
    with open(data_path) as f:
        items = json.load(f)
    items[0]["graph"]["edges"][3]["id"] = "added-1"
    # Last, an item whose graph cannot be read.
    items.append({"id": "broken-dot", "text": "x", "graph": "digraph { a -> }"})
    with open(data_path, "w") as f:
        json.dump(items, f)
    srv = FlaskTestServer(config_file=path)
    if not srv.start():
        pytest.fail("could not start the graph-annotation project")
    yield srv
    srv.stop()


class Browser:
    def __init__(self, base_url, user):
        from playwright.sync_api import sync_playwright
        self.p = sync_playwright().start()
        self.browser = self.p.chromium.launch()
        self.page = self.browser.new_page(base_url=base_url, viewport={"width": 1280, "height": 1200})
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        try:
            req = self.page.context.request
            req.post(f"{base_url}/register", form={"action": "signup", "email": user, "pass": "pass"})
            req.post(f"{base_url}/auth", form={"action": "login", "email": user, "pass": "pass"})
            self.page.goto("/annotate")
            self.wait_ready()
        except Exception:
            self.close()
            raise

    def wait_ready(self):
        self.page.wait_for_function(
            "() => { const r = document.querySelector('.graph-annotation-container');"
            " return r && r._grAnnotation && r._grAnnotation.cy && r._grAnnotation.cy.nodes().length > 0; }")
        self.page.locator(".graph-annotation-container .gr-stage").scroll_into_view_if_needed()
        self.page.wait_for_timeout(300)

    def at(self, element_id):
        """Viewport pixel of a node's centre or an edge's midpoint."""
        return self.page.evaluate(
            """(id) => {
                const ga = document.querySelector('.graph-annotation-container')._grAnnotation;
                const el = ga.cy.getElementById(id);
                const p = el.isNode() ? el.renderedPosition() : el.renderedMidpoint();
                const r = ga.stage.getBoundingClientRect();
                return [r.left + p.x, r.top + p.y];
            }""", element_id)

    def click_at(self, element_id):
        x, y = self.at(element_id)
        self.page.mouse.click(x, y)
        self.page.wait_for_timeout(150)

    def hidden(self):
        raw = self.page.input_value(".graph-annotation-container .annotation-data-input")
        return json.loads(raw) if raw else None

    def stored(self, instance_id):
        body = self.page.context.request.get(f"/get_annotations?instance_id={instance_id}").json()
        raw = (body.get("label_values") or {}).get("relations", {}).get("_data")
        return json.loads(raw) if raw else None

    def go(self, button, ready=True):
        """Click Next or Previous and wait for the other item's graph: the
        old page can still answer `wait_ready` while the new one loads."""
        before = self.page.input_value("#instance_id")
        self.page.click(button)
        self.page.wait_for_function(
            "(old) => { const i = document.getElementById('instance_id'); return i && i.value && i.value !== old; }",
            arg=before)
        self.page.wait_for_load_state("networkidle")
        if ready:
            self.wait_ready()

    def close(self):
        self.browser.close()
        self.p.stop()


def test_label_a_node_and_an_edge_and_they_survive_navigating_away_and_back(server):
    b = Browser(server.base_url, "gr_click")
    try:
        b.click_at("n:Ada Lovelace")
        b.page.click(".gr-palette [data-gr-label='person']")
        b.click_at("e:r3")                     # "Ada Lovelace born in London": not in the passage
        b.page.click(".gr-palette [data-gr-label='incorrect']")
        assert b.hidden()["nodes"] == {"Ada Lovelace": "person"}
        # Each edge label carries the edge's ends.
        r3 = {"label": "incorrect", "source": "Ada Lovelace", "target": "London"}
        assert b.hidden()["edges"] == {"r3": r3}
        b.page.wait_for_timeout(1500)
        assert b.stored(FIRST)["edges"] == {"r3": r3}
        b.go("#next-btn")
        b.go("#prev-btn")
        colors = b.page.evaluate("""() => {
            const cy = document.querySelector('.graph-annotation-container')._grAnnotation.cy;
            return [cy.getElementById('n:Ada Lovelace').data('labelColor'),
                    cy.getElementById('e:r3').data('labelColor')];
        }""")
        assert colors == ["#4e79a7", "#e15759"]
        b.page.click(".gr-list summary")
        assert b.page.input_value(".gr-select[aria-label='Edge Ada Lovelace → London (born in)']") == "incorrect"
        assert not b.errors, b.errors
    finally:
        b.close()


def test_add_an_edge_label_it_and_delete_it(server):
    b = Browser(server.base_url, "gr_add")
    try:
        b.page.click("[data-gr-action='add_edge']")
        b.click_at("n:Charles Babbage")
        b.click_at("n:London")
        added = b.hidden()["added_edges"]
        assert [(e["source"], e["target"]) for e in added] == [("Charles Babbage", "London")]
        b.page.click(".gr-palette [data-gr-label='correct']")
        assert b.hidden()["added_edges"][0]["label"] == "correct"
        b.page.wait_for_timeout(1500)
        assert b.stored(FIRST)["added_edges"][0]["target"] == "London"
        b.page.click("[data-gr-action='delete_edge']")
        assert b.hidden()["added_edges"] == []
        assert b.page.evaluate(
            "document.querySelector('.graph-annotation-container')._grAnnotation.cy.edges('[?added]').length") == 0
        # A deleted edge's number is not given to the next one.
        b.page.click("[data-gr-action='add_edge']")
        b.click_at("n:London")
        b.click_at("n:Analytical Engine")
        assert [e["id"] for e in b.hidden()["added_edges"]] == ["added-2"]
    finally:
        b.close()


def test_adding_ends_after_one_edge(server):
    b = Browser(server.base_url, "gr_once")
    try:
        b.page.click("[data-gr-action='add_edge']")
        assert b.page.get_attribute("[data-gr-action='add_edge']", "aria-pressed") == "true"
        b.click_at("n:Charles Babbage")
        b.click_at("n:London")
        assert b.page.get_attribute("[data-gr-action='add_edge']", "aria-pressed") == "false"
        # The next node click selects the node; it does not start another edge.
        b.click_at("n:Ada Lovelace")
        sel = b.page.evaluate("document.querySelector('.graph-annotation-container')._grAnnotation.selected")
        assert sel["kind"] == "node" and sel["id"] == "Ada Lovelace"
        assert len(b.hidden()["added_edges"]) == 1
    finally:
        b.close()


def test_an_item_edge_named_like_an_added_edge_stays_separate(server):
    """The item's edge r4 is called "added-1" here, the id the first added
    edge gets. Selecting and labelling it must not touch the added edge."""
    b = Browser(server.base_url, "gr_collide")
    try:
        b.page.click("[data-gr-action='add_edge']")
        b.click_at("n:Charles Babbage")
        b.click_at("n:London")
        b.click_at("e:added-1")                 # the item's edge, not the added one
        sel = b.page.evaluate("document.querySelector('.graph-annotation-container')._grAnnotation.selected")
        assert sel == {"kind": "edge", "id": "added-1", "added": False}
        b.page.click(".gr-palette [data-gr-label='incorrect']")
        h = b.hidden()
        assert h["edges"]["added-1"]["label"] == "incorrect"
        assert h["added_edges"] == [{"id": "added-1", "source": "Charles Babbage", "target": "London",
                                     "label": ""}]
    finally:
        b.close()


def test_an_edge_can_be_added_from_the_keyboard(server):
    b = Browser(server.base_url, "gr_keyadd")
    try:
        b.page.focus(".gr-list summary")
        b.page.keyboard.press("Enter")
        row = b.page.locator(".gr-add-row")
        row.locator("select").nth(0).select_option("London")
        row.locator("select").nth(1).select_option("Charles Babbage")
        row.locator("select").nth(2).select_option("correct")
        row.locator(".gr-add-btn").focus()
        b.page.keyboard.press("Enter")
        assert b.hidden()["added_edges"] == [{"id": "added-1", "source": "London", "target": "Charles Babbage",
                                              "label": "correct"}]
        # It is drawn, and listed with a delete button that works from the keyboard.
        assert b.page.evaluate("""document.querySelector('.graph-annotation-container')._grAnnotation
            .cy.getElementById('a:added-1').length""") == 1
        b.page.focus(".gr-row-delete")
        b.page.keyboard.press("Enter")
        assert b.hidden()["added_edges"] == []
        # A self-loop is allowed, as in item graphs.
        row.locator("select").nth(0).select_option("London")
        row.locator("select").nth(1).select_option("London")
        row.locator(".gr-add-btn").click()
        assert [(e["source"], e["target"]) for e in b.hidden()["added_edges"]] == [("London", "London")]
    finally:
        b.close()


def test_the_layout_is_the_same_on_every_visit(server):
    """Adjudicators and screenshots rely on "the node top left" staying put."""
    b = Browser(server.base_url, "gr_stable")
    try:
        js = """() => { const cy = document.querySelector('.graph-annotation-container')._grAnnotation.cy;
            return cy.nodes().map(n => [n.id(), Math.round(n.position('x')), Math.round(n.position('y'))]); }"""
        first = b.page.evaluate(js)
        b.page.reload()
        b.wait_ready()
        assert b.page.evaluate(js) == first
        # An added edge, now stored, must not move the graph on the next
        # visit: the layout runs on the item's own elements.
        b.page.click("[data-gr-action='add_edge']")
        b.click_at("n:London")
        b.click_at("n:Analytical Engine")
        b.page.wait_for_timeout(1500)
        b.page.reload()
        b.wait_ready()
        assert b.page.evaluate("document.querySelector('.graph-annotation-container')._grAnnotation.cy.edges('[?added]').length") == 1
        assert b.page.evaluate(js) == first
    finally:
        b.close()


def test_the_list_view_works_from_the_keyboard(server):
    b = Browser(server.base_url, "gr_keys")
    try:
        b.page.focus(".gr-list summary")
        b.page.keyboard.press("Enter")
        sel = ".gr-select[aria-label='Node Charles Babbage']"
        b.page.focus(sel)
        b.page.select_option(sel, "person")     # what a keyboard choice in a <select> does
        assert b.hidden()["nodes"] == {"Charles Babbage": "person"}
        # The drawing follows the list.
        assert b.page.evaluate("""() => document.querySelector('.graph-annotation-container')
            ._grAnnotation.cy.getElementById('n:Charles Babbage').data('labelColor')""") == "#4e79a7"
    finally:
        b.close()



def test_graphml_file_and_inline_dot_items_annotate_like_the_rest(server):
    """Item 4 names a GraphML file in the project; item 5 holds Graphviz DOT.
    Both reach the page as node-link JSON, with their attributes."""
    b = Browser(server.base_url, "gr_formats")
    try:
        for _ in range(3):
            b.go("#next-btn")
        assert b.page.input_value("#instance_id") == "curie-graphml"
        ga = "document.querySelector('.graph-annotation-container')._grAnnotation"
        assert b.page.evaluate(ga + ".graph.nodes.length") == 5
        # Find, then the details panel shows the GraphML attributes.
        b.page.fill(".gr-find", "becq")
        b.page.keyboard.press("Enter")
        assert b.page.evaluate(ga + ".selected") == {"kind": "node", "id": "becquerel"}
        details = b.page.text_content(".gr-details")
        assert "entity_type" in details and "PER" in details
        b.page.click(".gr-palette [data-gr-label='person']")
        assert b.hidden()["nodes"] == {"becquerel": "person"}
        # An edge's attributes, from the file's <data> elements. Find centred
        # the graph on Becquerel; fit it back into view first.
        b.page.click("[data-gr-action='fit']")
        b.page.wait_for_timeout(150)
        b.click_at("e:c3")
        assert "confidence" in b.page.text_content(".gr-details") and "0.42" in b.page.text_content(".gr-details")
        b.page.click(".gr-palette [data-gr-label='incorrect']")
        assert b.hidden()["edges"]["c3"] == {"label": "incorrect", "source": "pierre", "target": "chem1911"}
        b.page.wait_for_timeout(1500)
        b.go("#next-btn")
        assert b.page.input_value("#instance_id") == "turing-dot"
        assert b.page.evaluate(ga + ".graph.edges.map(e => e.caption)") == ["worked at", "designed", "founded"]
        b.click_at("e:@2")
        b.page.click(".gr-palette [data-gr-label='incorrect']")
        assert b.hidden()["edges"]["@2"]["label"] == "incorrect"
        b.page.fill(".gr-find", "nobody here")
        b.page.keyboard.press("Enter")
        assert "No node matches" in b.page.text_content(".gr-status")
        b.page.wait_for_timeout(1500)
        b.go("#prev-btn")
        assert b.hidden()["nodes"] == {"becquerel": "person"}
        assert not b.errors, b.errors
    finally:
        b.close()



def test_an_unreadable_graph_says_why(server):
    """The fixture's last item holds broken DOT: the page shows the reader's
    own reason, and records it so a required item can be passed."""
    b = Browser(server.base_url, "gr_badfmt")
    try:
        for _ in range(5):
            b.go("#next-btn", ready=False)
        assert b.page.input_value("#instance_id") == "broken-dot"
        b.page.wait_for_function("() => document.querySelector('.gr-status').textContent.includes('could not be read')")
        assert "needs a node after" in b.page.text_content(".gr-status")
        assert b.hidden()["unreadable"] == "no_graph"
    finally:
        b.close()

def test_fits_a_phone(server):
    with mobile_page("iPhone 13", server.base_url) as page:
        req = page.context.request
        req.post(f"{server.base_url}/register", form={"action": "signup", "email": "gr_phone", "pass": "pass"})
        req.post(f"{server.base_url}/auth", form={"action": "login", "email": "gr_phone", "pass": "pass"})
        page.goto(server.base_url + "/annotate")
        page.wait_for_selector(".graph-annotation-container canvas")
        assert not layout_problems(page, reachable=[".graph-annotation-container .gr-list summary"])

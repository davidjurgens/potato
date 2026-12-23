"""
phylo_tree in a real browser, on the phylo-tree-selection example, with
real mouse clicks on the drawing:

* clicking a branch line, and a tip's name, gives each the active label; the
  server stores the labels and the tagged Newick, and after navigating away
  and back the drawing and the list show them again;
* clicking a labelled branch again with its label takes the label off;
* the list view sets the same labels from the keyboard;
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
EXAMPLE = os.path.join(REPO, "examples", "advanced", "phylo-tree-selection")
IGNORE = shutil.ignore_patterns("annotation_output", "*.sqlite*", ".potato_cache", "layouts",
                                "__pycache__")
FIRST = "primates"


@pytest.fixture(scope="module")
def server():
    work = os.path.join(create_test_directory("phylo_tree_ui"), "project")
    if os.path.exists(work):
        shutil.rmtree(work)
    shutil.copytree(EXAMPLE, work, ignore=IGNORE)
    import yaml
    path = os.path.join(work, "config.yaml")
    with open(path) as f:
        cfg = yaml.safe_load(f)
    cfg["annotation_schemes"][0].pop("label_requirement", None)
    with open(path, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    # A fourth item: 80 tips in a caterpillar, whose names overlapped at
    # the old fixed height.
    data_path = os.path.join(work, "data", "trees.json")
    with open(data_path) as f:
        items = json.load(f)
    items.append({"id": "big", "question": "q",
                  "tree": "(" * 79 + "T0:1," + ",".join(f"T{i}:1)" for i in range(1, 80)) + ";"})
    with open(data_path, "w") as f:
        json.dump(items, f)
    srv = FlaskTestServer(config_file=path)
    if not srv.start():
        pytest.fail("could not start the phylo-tree-selection project")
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
            "() => { const r = document.querySelector('.phylo-tree-container');"
            " return r && r._ptTree && r._ptTree.r && document.querySelectorAll('.pt-stage path.branch').length > 0; }")
        self.page.locator(".phylo-tree-container .pt-stage").scroll_into_view_if_needed()
        self.page.wait_for_timeout(200)

    def branch_point(self, tip):
        """A viewport pixel on the branch above ``tip``, 70% of the way down."""
        return self.page.evaluate("""(name) => {
            const p = [...document.querySelectorAll('.pt-stage path.branch')]
                .find(e => e.__data__.target.data.name === name);
            const pt = p.getPointAtLength(p.getTotalLength() * 0.7);
            const m = p.getScreenCTM();
            return [pt.x * m.a + pt.y * m.c + m.e, pt.x * m.b + pt.y * m.d + m.f];
        }""", tip)

    def tip_text(self, tip):
        return self.page.evaluate("""(name) => {
            const t = [...document.querySelectorAll('.pt-stage g.node')]
                .find(g => g.__data__.data.name === name).querySelector('text');
            const r = t.getBoundingClientRect();
            return [r.x + r.width / 2, r.y + r.height / 2];
        }""", tip)

    def click(self, xy):
        self.page.mouse.click(*xy)
        self.page.wait_for_timeout(200)

    def hidden(self):
        raw = self.page.input_value(".phylo-tree-container .annotation-data-input")
        return json.loads(raw) if raw else None

    def stored(self, instance_id):
        body = self.page.context.request.get(f"/get_annotations?instance_id={instance_id}").json()
        raw = (body.get("label_values") or {}).get("branches", {}).get("_data")
        return json.loads(raw) if raw else None

    def stroke(self, tip):
        return self.page.evaluate("""(name) => getComputedStyle([...document.querySelectorAll('.pt-stage path.branch')]
            .find(e => e.__data__.target.data.name === name)).stroke""", tip)

    def go(self, button):
        before = self.page.input_value("#instance_id")
        self.page.click(button)
        self.page.wait_for_function(
            "(old) => { const i = document.getElementById('instance_id'); return i && i.value && i.value !== old; }",
            arg=before)
        self.page.wait_for_load_state("networkidle")
        self.wait_ready()

    def close(self):
        self.browser.close()
        self.p.stop()


def test_label_a_branch_and_a_tip_and_they_survive_navigating_away_and_back(server):
    b = Browser(server.base_url, "pt_click")
    try:
        b.click(b.branch_point("Gorilla"))                 # Foreground is the active label
        b.click(b.tip_text("Human"))
        assert b.hidden()["branches"] == {"Gorilla": "Foreground", "Human": "Foreground"}
        assert "Human{Foreground}" in b.hidden()["tagged_newick"]
        assert "Gorilla{Foreground}" in b.hidden()["tagged_newick"]
        b.page.wait_for_timeout(1500)
        assert b.stored(FIRST)["branches"] == {"Gorilla": "Foreground", "Human": "Foreground"}
        b.go("#next-btn")
        b.go("#prev-btn")
        assert b.stroke("Gorilla") == "rgb(225, 87, 89)"
        assert b.stroke("Chimpanzee") != "rgb(225, 87, 89)"
        b.page.click(".pt-list summary")
        assert b.page.input_value(".pt-select[aria-label='Tip Human']") == "Foreground"
        assert not b.errors, b.errors
    finally:
        b.close()


def test_switching_label_and_clicking_again_takes_it_off(server):
    b = Browser(server.base_url, "pt_toggle")
    try:
        b.page.click(".pt-palette [data-pt-label='Background']")
        b.click(b.branch_point("Macaque"))
        assert b.hidden()["branches"] == {"Macaque": "Background"}
        b.click(b.branch_point("Macaque"))
        assert b.hidden()["branches"] == {}
        assert "{" not in b.hidden()["tagged_newick"]
    finally:
        b.close()


def test_the_list_view_labels_a_clade_from_the_keyboard(server):
    b = Browser(server.base_url, "pt_keys")
    try:
        b.page.focus(".pt-list summary")
        b.page.keyboard.press("Enter")
        sel = ".pt-select[aria-label^='Clade Baboon, Macaque']"
        b.page.focus(sel)
        b.page.select_option(sel, "Background")
        assert b.hidden()["branches"] == {"{Baboon,Macaque}": "Background"}
        # An unnamed clade is tagged after its closing parenthesis.
        assert "(Macaque:0.0075,Baboon:0.0081){Background}:0.0262" in b.hidden()["tagged_newick"]
        assert b.page.evaluate("""() => { const p = [...document.querySelectorAll('.pt-stage path.branch')]
            .find(e => { const n = e.__data__.target; return n.children && n.children.length === 2
                && n.children.every(c => ['Macaque', 'Baboon'].includes(c.data.name)); });
            return getComputedStyle(p).stroke; }""") == "rgb(78, 121, 167)"
    finally:
        b.close()


def test_fits_a_phone(server):
    with mobile_page("iPhone 13", server.base_url) as page:
        req = page.context.request
        req.post(f"{server.base_url}/register", form={"action": "signup", "email": "pt_phone", "pass": "pass"})
        req.post(f"{server.base_url}/auth", form={"action": "login", "email": "pt_phone", "pass": "pass"})
        page.goto(server.base_url + "/annotate")
        page.wait_for_selector(".pt-stage path.branch")
        assert not layout_problems(page, reachable=[".phylo-tree-container .pt-list summary"])


def test_a_big_tree_grows_the_drawing_and_the_list_filters(server):
    b = Browser(server.base_url, "pt_big")
    try:
        for _ in range(3):
            next_item(b)
        b.wait_ready()
        # About 18 px per tip, instead of 460 px for any tree.
        h = b.page.evaluate("document.querySelector('.pt-stage').getBoundingClientRect().height")
        texts = b.page.evaluate("document.querySelectorAll('.pt-stage .phylotree-node-text').length")
        assert texts == 80 and h >= 80 * 18, (texts, h)
        b.page.click(".pt-list summary")
        b.page.fill(".pt-filter", "T7")
        shown = b.page.evaluate("""[...document.querySelectorAll('.pt-list-body tr')]
            .filter(tr => !tr.hidden).map(tr => tr.querySelector('th').textContent)""")
        assert shown and all("T7" in t for t in shown), shown
        assert "T7" in shown and "T70" in shown
        # The row's name only: every row's menu offers "Foreground".
        b.page.fill(".pt-filter", "Foreground")
        assert b.page.evaluate("[...document.querySelectorAll('.pt-list-body tr')].every(tr => tr.hidden)")
        b.page.fill(".pt-filter", "")
        assert b.page.evaluate("[...document.querySelectorAll('.pt-list-body tr')].every(tr => !tr.hidden)")
    finally:
        b.close()



def test_an_unreadable_marker_from_before_a_data_fix_is_dropped(server):
    """An earlier visit stored "could not draw" for this item; its tree draws
    now. Left in place, the marker would pass the item unanswered."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(base_url=server.base_url, viewport={"width": 1280, "height": 1200})
        req = ctx.request
        req.post(f"{server.base_url}/register", form={"action": "signup", "email": "pt_stale", "pass": "pass"})
        req.post(f"{server.base_url}/auth", form={"action": "login", "email": "pt_stale", "pass": "pass"})
        page = ctx.new_page()
        page.goto("/annotate")
        marker = {"branches": {}, "tagged_newick": "", "unreadable": "too_small"}
        r = req.post("/updateinstance", data=json.dumps(
            {"instance_id": FIRST, "annotations": {"branches:::_data": json.dumps(marker)}}),
            headers={"Content-Type": "application/json"})
        assert r.ok, r.text()
        page.reload()
        page.wait_for_selector(".pt-stage path.branch")
        page.wait_for_timeout(1800)
        hidden = json.loads(page.input_value(".phylo-tree-container .annotation-data-input"))
        assert "unreadable" not in hidden and hidden["branches"] == {}
        body = req.get(f"/get_annotations?instance_id={FIRST}").json()
        stored = json.loads(body["label_values"]["branches"]["_data"])
        assert "unreadable" not in stored
        browser.close()

ODD_TREES = [
    {"id": "tagged", "question": "q", "tree": "((A{Foreground}:1,B:1):1,(C:1,D:1):1,E:1);"},
    {"id": "dups", "question": "q", "tree": "((A:1,A:1):1,(B:1,B:1):1,C:1);"},
    {"id": "single", "question": "q", "tree": "(A:0.1);"},
    {"id": "broken", "question": "q", "tree": "((A,B);"},
]


@pytest.fixture(scope="module")
def odd_server():
    """A radial, required scheme over trees that are awkward on purpose.

    Test servers in one process share their state singletons, so once this
    starts the first server serves these items too: the tests that use it
    come last in the file."""
    work = os.path.join(create_test_directory("phylo_tree_odd"), "project")
    if os.path.exists(work):
        shutil.rmtree(work)
    shutil.copytree(EXAMPLE, work, ignore=IGNORE)
    import yaml
    path = os.path.join(work, "config.yaml")
    with open(path) as f:
        cfg = yaml.safe_load(f)
    cfg["annotation_schemes"][0]["tree_layout"] = "radial"
    with open(os.path.join(work, "data", "trees.json"), "w") as f:
        json.dump(ODD_TREES, f)
    with open(path, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    srv = FlaskTestServer(config_file=path)
    if not srv.start():
        pytest.fail("could not start the odd-trees project")
    yield srv
    srv.stop()


def next_item(b):
    before = b.page.input_value("#instance_id")
    b.page.click("#next-btn")
    b.page.wait_for_function(
        "(old) => { const i = document.getElementById('instance_id'); return i && i.value && i.value !== old; }",
        arg=before)
    b.page.wait_for_load_state("networkidle")


def test_existing_tags_seed_the_labels_and_radial_trees_fill_the_stage(odd_server):
    b = Browser(odd_server.base_url, "pt_radial")
    try:
        # {Foreground} in the input is taken as the starting answer, and saved.
        assert b.hidden()["branches"] == {"A": "Foreground"}
        b.page.wait_for_timeout(1500)
        assert b.stored("tagged")["branches"] == {"A": "Foreground"}
        # phylotree drew radial trees about 70 px across; now fitted to the stage.
        box = b.page.evaluate("""() => { const g = document.querySelector('.pt-stage .phylotree-container').getBoundingClientRect();
            const s = document.querySelector('.pt-stage').getBoundingClientRect();
            return [g.width, g.left - s.left, g.top - s.top, s.right - g.right, s.bottom - g.bottom]; }""")
        # It drew about 70 px wide in a corner; now enlarged (up to twice, so
        # names stay a sane size), centred, and wholly inside the stage.
        assert box[0] > 120 and min(box[1:]) >= 0, box
        assert abs(box[1] - box[3]) < 4 and abs(box[2] - box[4]) < 4, box
        b.click(b.tip_text("C"))
        assert b.hidden()["branches"] == {"A": "Foreground", "C": "Foreground"}
        assert "C{Foreground}:1" in b.hidden()["tagged_newick"]
    finally:
        b.close()


def test_repeated_tip_names_are_kept_apart(odd_server):
    b = Browser(odd_server.base_url, "pt_dups")
    try:
        next_item(b)
        b.wait_ready()
        def a_tip(k):
            # Measured right before each click: clicking a palette button can scroll.
            return b.page.evaluate("""(k) => { const g = [...document.querySelectorAll('.pt-stage g.node')]
                .filter(g => g.__data__.data.name === 'A')[k]; const r = g.querySelector('text').getBoundingClientRect();
                return [r.x + r.width / 2, r.y + r.height / 2]; }""", k)
        b.click(a_tip(0))
        b.page.click(".pt-palette [data-pt-label='Background']")
        b.click(a_tip(1))
        assert b.hidden()["branches"] == {"A#1": "Foreground", "A#2": "Background"}
        tagged = b.hidden()["tagged_newick"]
        assert "A{Foreground}" in tagged and "A{Background}" in tagged
        b.page.wait_for_timeout(1500)
        b.go("#prev-btn")
        b.go("#next-btn")
        assert b.hidden()["branches"] == {"A#1": "Foreground", "A#2": "Background"}
    finally:
        b.close()


def test_a_tree_that_cannot_be_drawn_does_not_trap_a_required_item(odd_server):
    b = Browser(odd_server.base_url, "pt_trap")
    try:
        next_item(b)
        b.wait_ready()
        b.click(b.branch_point("C"))                       # answer the repeated-names item
        next_item(b)                                       # the single-tip tree
        b.page.wait_for_selector(".pt-stage .pt-loading")
        assert "fewer than two tips" in b.page.text_content(".pt-status")
        assert b.hidden()["unreadable"] == "too_small"
        b.page.wait_for_timeout(1500)
        next_item(b)                                       # required, yet it lets the annotator on
        b.page.wait_for_selector(".pt-stage .pt-loading")
        assert "could not be read" in b.page.text_content(".pt-status")
        assert b.hidden()["unreadable"] == "unreadable"
    finally:
        b.close()


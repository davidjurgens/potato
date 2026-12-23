"""
gene_model in a real browser, on the gene-model-curation example, driven
with real mouse and keyboard input:

* take a candidate, drag an exon's end until it snaps to the other model's
  exon end, jump an exon start to a splice site from the keyboard, find the
  CDS; the checks clear; navigate away and back -> the model is redrawn,
  and the server holds it;
* "No gene here" survives navigating away and back, pressed;
* drawing an exon on the empty row, and a drawn exon that would touch
  another is refused with a message;
* undo and redo from the keyboard;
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
EXAMPLE = os.path.join(REPO, "examples", "advanced", "gene-model-curation")
SCRATCH = os.environ.get("GENE_MODEL_SCREENSHOT_DIR") or create_test_directory("gene_model_screens")
IGNORE = shutil.ignore_patterns("annotation_output", "*.sqlite*", ".potato_cache", "layouts",
                                "__pycache__")


@pytest.fixture(scope="module")
def server():
    work = os.path.join(create_test_directory("gene_model_ui"), "project")
    if os.path.exists(work):
        shutil.rmtree(work)
    shutil.copytree(EXAMPLE, work, ignore=IGNORE)
    # The example caps each locus at two curators; these tests sign in a
    # dozen users who each need the first locus.
    import yaml
    path = os.path.join(work, "config.yaml")
    with open(path) as f:
        cfg = yaml.safe_load(f)
    cfg.pop("max_annotations_per_item", None)
    with open(path, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    srv = FlaskTestServer(config_file=path)
    if not srv.start():
        pytest.fail("could not start the gene-model-curation project")
    yield srv
    srv.stop()


class Browser:
    def __init__(self, base_url, user, viewport=(1280, 1400)):
        from playwright.sync_api import sync_playwright
        self.p = sync_playwright().start()
        self.browser = self.p.chromium.launch()
        self.page = self.browser.new_page(base_url=base_url,
                                          viewport={"width": viewport[0], "height": viewport[1]})
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("console", lambda m: self.errors.append(m.text)
                     if m.type == "error" and "[gene_model]" in m.text else None)
        try:
            req = self.page.context.request
            req.post(f"{base_url}/register", form={"action": "signup", "email": user, "pass": "pass"})
            req.post(f"{base_url}/auth", form={"action": "login", "email": user, "pass": "pass"})
            self.page.goto("/annotate")
            self.wait_ready()
        except Exception:
            # Stop Playwright here, or every later test in the module fails
            # with "Sync API inside the asyncio loop" instead of its own error.
            self.close()
            raise

    def wait_ready(self):
        self.page.wait_for_selector(".gene-model-container svg.gm-svg")
        self.page.wait_for_selector(".gene-model-container .gm-use")
        self.page.wait_for_timeout(300)

    def close(self):
        self.browser.close()
        self.p.stop()

    def instance(self):
        return self.page.eval_on_selector("#instance_id", "e => e.value")

    def answer(self):
        raw = self.page.eval_on_selector(".gene-model-container .annotation-data-input",
                                         "e => e.value")
        return json.loads(raw) if raw else None

    def stored(self, instance_id):
        body = self.page.context.request.get(
            f"/get_annotations?instance_id={instance_id}").json()
        raw = (body.get("label_values") or {}).get("gene_model", {}).get("_data")
        return json.loads(raw) if raw else None

    def px(self, pos, row=0):
        """Viewport pixel of a base boundary (the left edge of base *pos*) on
        row *row* of "Your model"."""
        self.page.locator(".gene-model-container .gm-stage").scroll_into_view_if_needed()
        return self.page.evaluate(
            """([pos, row]) => {
                const ed = document.querySelector('.gene-model-container')._gmEditor;
                const r = ed.svgEl.getBoundingClientRect();
                return [r.left + ed.x(pos), r.top + ed.mineTop + row * 34 + 17];
            }""", [pos, row])

    def use(self, candidate):
        self.page.click(f".gm-use[data-candidate='{candidate}']")
        self.page.wait_for_timeout(200)

    def checks(self):
        self.page.wait_for_timeout(900)     # the 400 ms debounce and the request
        return self.page.inner_text(".gene-model-container .gm-checks-body")

    def shot(self, name):
        path = os.path.join(SCRATCH, name)
        self.page.screenshot(path=path, full_page=True)
        return path


def go(b, button):
    b.page.click(button)
    b.page.wait_for_load_state("networkidle")
    b.wait_ready()


def answer_and_next(b, candidate):
    """The scheme is required: Next leaves only an answered locus."""
    b.use(candidate)
    go(b, "#next-btn")


def test_edit_a_candidate_and_it_survives_navigating_away_and_back(server):
    b = Browser(server.base_url, "gm_edit")
    try:
        assert b.instance() == "locus_A"
        b.use("helixer:Sp_chr1_000001")
        assert "not GT-AG" in b.checks()
        # Exon 4's end, dragged to about 8 bases past braker's end (2030):
        # it snaps to 2030.
        x0, y = b.px(1991)
        x1, _ = b.px(2039)
        b.page.mouse.move(x0, y)
        b.page.mouse.down()
        b.page.mouse.move((x0 + x1) / 2, y, steps=4)
        b.page.mouse.move(x1, y, steps=4)
        b.page.mouse.up()
        assert b.answer()["transcripts"][0]["exons"][3] == [1905, 2030]
        # Exon 3's start, off its acceptor at 1677: select it, pick its start,
        # and jump to the splice sites on the left (1675, then 1671).
        xm, y = b.px(1715)
        b.page.mouse.click(xm, y)
        b.page.keyboard.press("[")
        b.page.keyboard.press("Alt+ArrowLeft")
        b.page.keyboard.press("Alt+ArrowLeft")
        assert b.answer()["transcripts"][0]["exons"][2] == [1671, 1754]
        b.page.click("[data-gm-action='find_cds']")
        assert "No problems found." in b.checks()
        answer = b.answer()
        assert answer["decision"] == "edited" and answer["transcripts"][0]["cds"] == [1041, 1970]
        # The history: who, when, what. The two Alt+Left jumps of one edge
        # are one entry.
        ops = [(e["op"], e.get("from"), e.get("to")) for e in answer["edits"]]
        assert ops == [("use", None, None), ("move_edge", 1990, 2030),
                       ("move_edge", 1677, 1671), ("set_cds", [1041, 1929], [1041, 1970])]
        assert {e["by"] for e in answer["edits"]} == {"gm_edit"}
        assert all(e["at"].endswith("Z") for e in answer["edits"])
        # The RNA-seq junctions in the locus are drawn: gene A's three introns.
        assert b.page.locator(".gm-junctions .gm-junction").count() == 3
        go(b, "#next-btn")
        assert b.instance() == "locus_B"
        go(b, "#prev-btn")
        assert b.instance() == "locus_A"
        # Redrawn, not just held in the input: four exons on the model row,
        # with the coding region thick, and the isoform button pressed.
        assert b.page.locator(".gm-mine .gm-exon.gm-utr").count() == 4
        assert b.page.locator(".gm-mine .gm-cds").count() == 4
        assert b.page.get_attribute(".gm-tab", "aria-pressed") == "true"
        assert b.stored("locus_A")["transcripts"][0]["exons"][2] == [1671, 1754]
        assert "No problems found." in b.checks()
        b.shot("gene_model_edited.png")
        assert not b.errors, b.errors
    finally:
        b.close()


def test_no_gene_here_survives_navigating_away_and_back(server):
    b = Browser(server.base_url, "gm_none")
    try:
        # Unanswered, the required scheme keeps the annotator here.
        b.page.click("#next-btn")
        b.page.wait_for_timeout(800)
        assert b.instance() == "locus_A"
        answer_and_next(b, "braker:A")
        answer_and_next(b, "braker:B")
        assert b.instance() == "locus_C"
        b.page.click("[data-gm-action='no_gene']")
        answer = b.answer()
        assert (answer["decision"], answer["transcripts"]) == ("no_gene", [])
        assert [(e["op"], e["by"]) for e in answer["edits"]] == [("no_gene", "gm_none")]
        go(b, "#prev-btn")
        go(b, "#next-btn")
        assert b.instance() == "locus_C"
        assert b.page.get_attribute("[data-gm-action='no_gene']", "aria-pressed") == "true"
        assert b.stored("locus_C")["decision"] == "no_gene"
    finally:
        b.close()



def test_an_answer_taken_back_is_forgotten_by_the_server(server):
    """Undoing the only decision empties the answer. Written as "", an empty
    hidden input was never sent, so the server kept the old "no_gene"."""
    b = Browser(server.base_url, "gm_takeback")
    try:
        assert b.instance() == "locus_A"
        b.page.click("[data-gm-action='no_gene']")
        b.page.wait_for_timeout(1800)
        assert b.stored("locus_A")["decision"] == "no_gene"
        b.page.focus(".gm-stage")
        b.page.keyboard.press("Control+z")
        b.page.wait_for_timeout(1800)
        assert b.answer() == {"decision": None, "transcripts": [], "edits": []}
        stored = b.stored("locus_A")
        assert stored is not None and stored.get("decision") is None
    finally:
        b.close()

def test_drawing_an_exon_and_a_refused_overlap(server):
    b = Browser(server.base_url, "gm_draw")
    try:
        answer_and_next(b, "braker:A")
        assert b.instance() == "locus_B"
        x0, y = b.px(5000)
        x1, _ = b.px(5100)
        b.page.mouse.move(x0, y)
        b.page.mouse.down()
        b.page.mouse.move(x1, y, steps=5)
        b.page.mouse.up()
        (t,) = b.answer()["transcripts"]
        (a, e), = t["exons"]
        assert abs(a - 5000) <= 3 and abs(e - 5100) <= 3 and t["strand"] == "-"
        # A second exon drawn across the first is refused, with a message.
        # The editor must not have moved under the pointer: the isoform row
        # is reserved before the first isoform exists.
        x2, y2 = b.px(4900)               # empty row, left of the exon
        x3, _ = b.px(5050)                # inside it
        assert y2 == y
        b.page.mouse.move(x2, y)
        b.page.mouse.down()
        b.page.mouse.move(x3, y, steps=5)
        b.page.mouse.up()
        assert len(b.answer()["transcripts"][0]["exons"]) == 1
        assert "cannot overlap" in b.page.inner_text(".gm-status")
    finally:
        b.close()


def test_an_edge_snaps_to_an_rna_seq_junction(server):
    b = Browser(server.base_url, "gm_junction")
    try:
        b.use("helixer:Sp_chr1_000001")
        # Drop exon 3's start (1677) 4 bases short of the junction's exon side
        # (1671): it lands on 1671. Alt keeps it where it was dropped.
        x0, y = b.px(1677)
        x1, _ = b.px(1675)
        b.page.mouse.move(x0, y)
        b.page.mouse.down()
        b.page.mouse.move(x1, y, steps=3)
        b.page.mouse.up()
        assert b.answer()["transcripts"][0]["exons"][2][0] == 1671
    finally:
        b.close()


def test_undo_and_redo_from_the_keyboard(server):
    b = Browser(server.base_url, "gm_undo")
    try:
        b.use("braker:A")
        b.page.click("[data-gm-action='clear_cds']")
        assert b.answer()["transcripts"][0]["cds"] is None
        b.page.focus(".gm-stage")
        b.page.keyboard.press("Control+z")
        assert b.answer()["transcripts"][0]["cds"] == [1041, 1970]
        b.page.keyboard.press("Control+Shift+z")
        assert b.answer()["transcripts"][0]["cds"] is None
        # Tab walks the exons, then lets focus leave the editor.
        b.page.keyboard.press("Tab")
        assert "Exon 1:" in b.page.inner_text(".gm-status")
        for _ in range(4):
            b.page.keyboard.press("Tab")
        assert b.page.evaluate("document.activeElement.classList.contains('gm-stage')") is False
    finally:
        b.close()


def test_fits_a_phone(server):
    with mobile_page("iPhone 13", server.base_url) as page:
        req = page.context.request
        req.post(f"{server.base_url}/register", form={"action": "signup", "email": "gm_phone", "pass": "pass"})
        req.post(f"{server.base_url}/auth", form={"action": "login", "email": "gm_phone", "pass": "pass"})
        page.goto("/annotate")
        page.wait_for_selector(".gene-model-container svg.gm-svg")
        page.wait_for_selector(".gene-model-container .gm-use")
        page.click(".gm-use[data-candidate='braker:A']")
        page.wait_for_timeout(1200)
        problems = layout_problems(page, reachable=[
            ".gene-model-container .gm-stage", "[data-gm-action='add_exon']",
            "[data-gm-action='no_gene']", ".gm-use[data-candidate='helixer:Sp_chr1_000001']",
            ".gene-model-container .gm-tab", ".gene-model-container .gm-checks-body"])
        page.screenshot(path=os.path.join(SCRATCH, "gene_model_phone.png"), full_page=True)
        assert not problems, problems


def test_review_fixes_on_the_page(server):
    """An empty isoform is not an answer; a drawing past the left edge stops
    at base 1; a refused drawing keeps the redo stack."""
    b = Browser(server.base_url, "gm_review")
    ed = "document.querySelector('.gene-model-container')._gmEditor"
    try:
        page = b.page
        # An isoform added before any exon, then flipped: no answer (stored as
        # the explicit empty answer, which counts as unanswered).
        page.click("[data-gm-action='add_isoform']")
        page.click("[data-gm-action='flip_strand']")
        assert b.answer() in (None, {"decision": None, "transcripts": [], "edits": []})
        # Zoom out until base 1 is on screen, then draw from base 400 to far
        # left of the drawing: the exon starts at 1, not below it.
        page.focus(".gm-stage")
        for _ in range(4):
            page.keyboard.press("-")
        assert page.evaluate(f"{ed}.view.start") == 1
        x0, y = b.px(400)
        page.mouse.move(x0, y)
        page.mouse.down()
        page.mouse.move(x0 - 600, y, steps=5)
        page.mouse.up()
        (exon,) = b.answer()["transcripts"][0]["exons"]
        assert exon[0] == 1 and abs(exon[1] - 400) <= 3
        # Take a candidate and undo it, so there is something to redo; then a
        # drawing across the exon at 1-400 is refused and the redo survives.
        b.use("braker:A")
        page.focus(".gm-stage")
        page.keyboard.press("Control+z")
        assert page.evaluate(f"{ed}.future.length") == 1
        page.mouse.move(b.px(700)[0], y)
        page.mouse.down()
        page.mouse.move(b.px(350)[0], y, steps=5)
        page.mouse.up()
        assert "cannot overlap" in page.inner_text(".gm-status")
        assert page.evaluate(f"{ed}.future.length") == 1
        page.keyboard.press("Control+Shift+z")
        assert b.answer()["based_on"] == "braker:A"
    finally:
        b.close()


def test_an_arrow_key_against_a_limit_is_not_an_edit(server):
    b = Browser(server.base_url, "gm_limit")
    try:
        b.use("braker:A")
        # Exon 1's end can go no further than 2 bases before exon 2 (1311).
        xm, y = b.px(1065)
        b.page.mouse.click(xm, y)
        b.page.keyboard.press("]")
        for _ in range(18):
            b.page.keyboard.press("Shift+ArrowRight")
        assert b.answer()["transcripts"][0]["exons"][0] == [1001, 1309]
        value = b.page.eval_on_selector(".gene-model-container .annotation-data-input", "e => e.value")
        undo_depth = b.page.evaluate("document.querySelector('.gene-model-container')._gmEditor.history.length")
        b.page.keyboard.press("ArrowRight")
        assert b.page.eval_on_selector(".gene-model-container .annotation-data-input",
                                       "e => e.value") == value
        assert b.page.evaluate("document.querySelector('.gene-model-container')._gmEditor.history.length") == undo_depth
        # Alt+arrow on a transcript's outer end says why it does nothing.
        b.page.keyboard.press("[")
        b.page.keyboard.press("Alt+ArrowLeft")
        assert "not splice sites" in b.page.inner_text(".gm-status")
    finally:
        b.close()


def test_junk_in_a_stored_answer_does_not_stop_the_editor(server):
    b = Browser(server.base_url, "gm_junk")
    try:
        stored = {"decision": "edited", "based_on": None, "edits": [5, None, {"op": "use"}],
                  "transcripts": [None, {"id": "x", "strand": "+"},
                                  {"id": "ok", "seqid": "chr1", "strand": "+",
                                   "exons": [[1001, 1130]], "cds": None}]}
        r = b.page.context.request.post("/updateinstance", data={
            "instance_id": "locus_A", "annotations": {"gene_model:::_data": json.dumps(stored)}})
        assert r.ok
        b.page.goto("/annotate")
        b.wait_ready()
        ed = "document.querySelector('.gene-model-container')._gmEditor"
        assert b.page.evaluate(f"{ed}.answer.transcripts.map(t => t.id)") == ["ok"]
        assert b.page.evaluate(f"{ed}.answer.edits.length") == 1
        assert b.page.locator(".gm-mine .gm-exon.gm-utr").count() == 1
        assert not b.errors, b.errors
    finally:
        b.close()

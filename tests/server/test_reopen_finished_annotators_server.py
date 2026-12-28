"""
An annotator who answered everything goes back to annotating when items are
added later.

Finishing moved them to DONE, and the top-up in /annotate only runs in the
annotation phase, so a returning annotator saw the end page whatever arrived.
A test that expects the end page adds an item first, and then lifts what held
the annotator back (or has a twin without it) to show the item could be given.
"""

import json

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file,
    create_test_directory)

SCHEMES = [{"name": "mood", "description": "Mood", "annotation_type": "radio",
            "labels": ["calm", "upset"]}]
FINISHED = "Thank"


class Study:
    """A running study with one item, and the steps an annotator takes in it."""

    def __init__(self, name, **config):
        # The default limit is the number of items at startup unless items
        # arrive live, and every later item would be over it.
        config.setdefault("max_annotations_per_user", -1)
        self.dir = create_test_directory(name)
        self.data_file = create_test_data_file(self.dir, [{"id": "first", "text": "hello"}])
        self.config_file = create_test_config(
            self.dir, SCHEMES, data_files=[self.data_file], require_password=False, **config)
        self.server = None
        self.start()

    def start(self):
        self.server = FlaskTestServer(config_file=self.config_file, debug=False)
        if not self.server.start():
            pytest.fail("server did not start")

    def restart(self):
        self.server.stop()
        self.start()

    def close(self):
        self.server.stop()
        cleanup_test_directory(self.dir)

    def add_item(self, iid="later"):
        """Add an item to the running study, as the directory watcher does."""
        from potato.item_state_management import get_item_state_manager
        get_item_state_manager().add_item(iid, {"id": iid, "text": "a later item"})

    def login(self, user):
        s = requests.Session()
        s.post(f"{self.server.base_url}/register", data={"email": user, "pass": "pw"})
        s.post(f"{self.server.base_url}/auth", data={"email": user, "pass": "pw"})
        return s

    def arrive(self, user):
        s = requests.Session()
        s.get(f"{self.server.base_url}/", params={"pid": user})
        return s

    def page(self, s, path="/annotate"):
        r = s.get(f"{self.server.base_url}{path}")
        assert r.status_code == 200, r.text
        return r.text

    def answer(self, s, iid):
        assert f'value="{iid}"' in self.page(s)
        r = s.post(f"{self.server.base_url}/updateinstance", json={
            "instance_id": iid, "annotations": {"mood:::calm": "calm"}, "span_annotations": []})
        assert r.status_code == 200, r.text

    def finish(self, s, iid="first"):
        self.answer(s, iid)
        page = self.page(s)
        assert FINISHED in page
        return page

    def state(self, user):
        from potato.user_state_management import get_user_state_manager
        return get_user_state_manager().get_user_state(user)

    def phase(self, user):
        return str(self.state(user).get_phase())


@pytest.fixture
def study(request):
    studies = []

    def make(**config):
        studies.append(Study(f"reopen_{request.node.name[:40]}", **config))
        return studies[-1]

    yield make
    for s in studies:
        s.close()


@pytest.mark.parametrize("path", ["/", "/annotate", "/done"])
def test_items_added_after_finishing_reopen_the_annotator(study, path):
    st = study()
    s = st.login("ann")
    st.finish(s)
    st.add_item()
    assert 'value="later"' in st.page(s, path)
    # The answer is stored on the item, and with nothing left they finish again.
    st.finish(s, "later")
    assert set(st.state("ann").get_annotated_instance_ids()) == {"first", "later"}


def test_an_item_someone_took_and_left_reopens_the_annotator(study):
    """Someone still annotating is given such an item, so it is not stranded."""
    st = study(additional_config={"num_annotators_per_item": 1})
    ann = st.login("ann")
    st.finish(ann)
    st.add_item()
    assert 'value="later"' in st.page(st.login("bob"))
    assert 'value="later"' in st.page(ann)


def test_nothing_left_keeps_the_end_page(study):
    st = study()
    s = st.login("ann")
    st.finish(s)
    assert FINISHED in st.page(s) and st.phase("ann") == "done"


def test_items_that_cannot_be_assigned_keep_the_end_page(study):
    """An item is waiting, but assignment is paused and gives nothing out."""
    st = study()
    s = st.login("ann")
    st.finish(s)
    st.add_item()
    from potato.item_state_management import get_item_state_manager
    get_item_state_manager().pause_assignment()
    assert FINISHED in st.page(s) and st.phase("ann") == "done"
    get_item_state_manager().resume_assignment()
    assert 'value="later"' in st.page(s)


def test_a_blocked_annotator_stays_finished(study):
    st = study(additional_config={"attention_checks": {
        "enabled": True, "items_file": "checks.json", "frequency": 100}})
    s = st.login("ann")
    st.finish(s)
    from potato.quality_control import get_quality_control_manager
    get_quality_control_manager().blocked_users.add("ann")
    st.add_item()
    r = s.get(f"{st.server.base_url}/annotate")
    assert r.status_code == 403 and "Your part of this study has ended" in r.text
    assert st.phase("ann") == "done"
    get_quality_control_manager().blocked_users.discard("ann")
    assert 'value="later"' in st.page(s)


def test_an_annotator_who_failed_training_stays_out(study):
    st = study()
    s = st.login("ann")
    st.finish(s)
    training = st.state("ann").get_training_state()
    training.set_failed(True)
    st.add_item()
    assert 'value="later"' not in st.page(s) and st.phase("ann") == "done"
    training.set_failed(False)
    assert 'value="later"' in st.page(s)


@pytest.mark.parametrize("hold", ["blocked", "failed training"])
def test_a_crowd_worker_sent_away_without_a_code_stays_finished(study, hold):
    """With a crowd platform the end page does not stop them earlier on."""
    st = study(additional_config={**crowd({}), "attention_checks": {
        "enabled": True, "items_file": "checks.json", "frequency": 100}})
    s = st.arrive("w1")
    st.finish(s)
    from potato.quality_control import get_quality_control_manager
    state = st.state("w1")
    blocked = get_quality_control_manager().blocked_users
    if hold == "blocked":
        blocked.add("w1")
    else:
        state.get_training_state().set_failed(True)
    st.add_item()
    assert 'value="later"' not in st.page(s, "/done") and st.phase("w1") == "done"
    assert state.get_assigned_instance_ids() == {"first"}
    blocked.discard("w1")
    state.get_training_state().set_failed(False)
    assert 'value="later"' in st.page(s, "/done")


CROWD = {"login": {"type": "url_direct", "url_argument": "pid"}}


def crowd(completion):
    return {**CROWD, "crowdsourcing": {"provider": "generic", "generic": {
        "id_param": "pid", "completion": completion}}}


@pytest.mark.parametrize("restart", [False, True])
def test_a_crowd_worker_with_a_code_stays_finished(study, restart):
    st = study(additional_config=crowd({"code": "PAID-1"}))
    s = st.arrive("w1")
    assert "PAID-1" in st.finish(s)
    if restart:
        st.restart()
    st.add_item()
    page = st.page(st.arrive("w1"))
    assert "PAID-1" in page and 'value="later"' not in page
    assert st.phase("w1") == "done"


def test_a_code_from_the_study_config_counts_too(study):
    st = study(additional_config={"completion_code": "PAID-2"})
    s = st.login("ann")
    assert "PAID-2" in st.finish(s)
    st.add_item()
    assert "PAID-2" in st.page(s) and st.phase("ann") == "done"


def test_a_credit_granted_on_the_platform_counts_too(study):
    st = study(additional_config=crowd({}))
    s = st.arrive("w1")
    st.finish(s)
    st.state("w1").crowd_metadata["sona_credit_granted"] = True
    st.add_item()
    assert FINISHED in st.page(s) and st.phase("w1") == "done"


def test_a_link_login_without_a_code_is_reopened(study):
    st = study(additional_config=crowd({}))
    s = st.arrive("w1")
    st.finish(s)
    st.add_item()
    assert 'value="later"' in st.page(s)


def test_an_annotator_at_their_limit_stays_finished(study):
    st = study(max_annotations_per_user=1)
    s = st.login("ann")
    st.finish(s)
    st.add_item()
    assert FINISHED in st.page(s) and st.phase("ann") == "done"
    state = st.state("ann")
    assert state.get_assigned_instance_ids() == {"first"}
    state.set_max_assignments(2)
    assert 'value="later"' in st.page(s)


def test_a_check_of_the_models_label_does_not_pass_the_limit(study, monkeypatch):
    """Assignment hands those out before it looks at the limit."""
    from potato.item_state_management import get_item_state_manager
    st = study(max_annotations_per_user=1)
    s = st.login("ann")
    st.finish(s)
    st.add_item()
    ism = get_item_state_manager()

    def assign(user_state):
        user_state.assign_instance(ism.get_item("later"))
        return 1

    monkeypatch.setattr(ism, "_maybe_assign_icl_verification", assign)
    assert FINISHED in st.page(s) and st.phase("ann") == "done"
    st.state("ann").set_max_assignments(2)
    assert 'value="later"' in st.page(s)


def test_a_queue_that_lost_its_answered_items_is_refilled_in_one_visit(study):
    """Restarts with a watched directory used to save emptied queues, and
    fixed_order gives the answered items back first, one at a time."""
    st = study(assignment_strategy="fixed_order")
    s = st.login("ann")
    st.finish(s)
    for iid in ("second", "third"):
        st.add_item(iid)
        st.finish(s, iid)
    for iid in ("first", "second", "third"):
        st.state("ann").unassign_instance(iid)
    st.add_item()
    assert 'value="later"' in st.page(s)


def test_items_added_before_a_restart_reopen_the_annotator(study):
    st = study()
    st.finish(st.login("ann"))
    st.server.stop()
    with open(st.data_file, "a", encoding="utf-8") as f:
        f.write("\n" + json.dumps({"id": "later", "text": "a later item"}) + "\n")
    st.start()
    assert st.phase("ann") == "done"
    assert 'value="later"' in st.page(st.login("ann"))
    # Reopening is saved: a second restart does not lose it.
    st.restart()
    assert st.phase("ann") == "annotation"

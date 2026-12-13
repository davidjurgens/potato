"""
Partial loading's auto-load, driven by annotation saves.

``partial_loading.auto_load_threshold`` promises that once enough of the pool
is annotated, the next batch is fetched without an admin pressing "load
more". Nothing called ``DataSourceManager.check_auto_load`` until it was
hooked into ``finish_annotation_write``, the end of every annotation save.
The check runs on a background thread, so these tests drive the real save
path and then wait for that thread.
"""

import json
import logging
import threading
import time
from collections import defaultdict
from unittest.mock import MagicMock, patch

import pytest

import potato.data_sources.sources  # noqa: F401 - registers the source types
from potato.data_sources import manager as manager_module
from potato.data_sources.manager import DataSourceManager
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory


class FakeItemStateManager:
    """The parts of ItemStateManager that ingestion and the save path use."""

    def __init__(self):
        self.items = {}
        self.instance_annotators = defaultdict(set)

    def has_item(self, instance_id):
        return instance_id in self.items

    def get_item(self, instance_id):
        data = self.items.get(instance_id)
        if data is None:
            return None
        item = MagicMock()
        item.get_data.return_value = data
        return item

    def add_item(self, instance_id, data):
        if instance_id in self.items:
            raise ValueError("duplicate")
        self.items[instance_id] = data

    def item_count(self):
        return len(self.items)

    def register_annotator(self, instance_id, user_id):
        self.instance_annotators[instance_id].add(user_id)

    def unregister_annotator(self, instance_id, user_id):
        self.instance_annotators[instance_id].discard(user_id)


@pytest.fixture
def task_dir():
    path = create_test_directory("auto_load")
    yield path
    cleanup_test_directory(path)


def _make_manager(task_dir, rows=20, initial=10, batch=5, threshold=0.5,
                  auto_load_enabled=True, partial_enabled=True):
    data_file = f"{task_dir}/data.jsonl"
    with open(data_file, "w") as f:
        for i in range(rows):
            f.write(json.dumps({"id": f"item_{i}", "text": f"Text {i}",
                                "displayed_text": f"Text {i}"}) + "\n")
    config = {
        "task_dir": task_dir,
        "output_annotation_dir": f"{task_dir}/output",
        "item_properties": {"id_key": "id", "text_key": "text"},
        "data_sources": [{"type": "file", "path": data_file, "id": "src"}],
        "data_cache": {"enabled": False},
        "partial_loading": {
            "enabled": partial_enabled,
            "initial_count": initial,
            "batch_size": batch,
            "auto_load_threshold": threshold,
            "auto_load_enabled": auto_load_enabled,
        },
    }
    ism = FakeItemStateManager()
    mgr = DataSourceManager(config, ism)
    mgr.load_initial_data()
    # Rate limiting is tested on its own; elsewhere every save may check.
    mgr._auto_load_interval = 0
    return mgr, ism


def _save(mgr, ism, instance_id, user="alice"):
    """Run the real end of an annotation save with ``mgr`` as the singleton."""
    from potato import annotation_commit

    state = MagicMock()
    state.has_labeled.return_value = True
    with patch.object(manager_module, "DATA_SOURCE_MANAGER", mgr), \
            patch("potato.item_state_management.get_item_state_manager", return_value=ism), \
            patch("potato.user_state_management.get_user_state_manager",
                  return_value=MagicMock()), \
            patch("potato.labeling_engine.integration.hooks.on_human_save"), \
            patch("potato.trace_ingestion.writeback.on_save"), \
            patch("potato.media.monai_loop.on_save"):
        annotation_commit.finish_annotation_write(state, instance_id, user)


def _wait(mgr):
    thread = mgr._auto_load_thread if hasattr(mgr, "_auto_load_thread") else None
    if thread is not None:
        thread.join(timeout=10)
        assert not thread.is_alive(), "auto-load thread did not finish"


class TestThreshold:

    def test_saves_below_the_threshold_load_nothing(self, task_dir):
        mgr, ism = _make_manager(task_dir, threshold=0.5)
        for i in range(4):  # 4 of 10 annotated
            _save(mgr, ism, f"item_{i}")
            _wait(mgr)
        assert ism.item_count() == 10

    def test_a_save_reaching_the_threshold_loads_one_batch(self, task_dir):
        mgr, ism = _make_manager(task_dir, threshold=0.5, batch=5)
        calls = []
        real = mgr._load_from_source

        def counting(*args, **kwargs):
            calls.append(kwargs.get("is_initial"))
            return real(*args, **kwargs)

        mgr._load_from_source = counting
        for i in range(5):  # the fifth save makes it 5 of 10
            _save(mgr, ism, f"item_{i}")
            _wait(mgr)

        assert ism.item_count() == 15
        assert calls == [False]
        assert set(ism.items) == {f"item_{i}" for i in range(15)}
        assert mgr.partial_reader.get_state("src").items_loaded == 15

    def test_the_batch_lowers_the_ratio_so_the_next_save_waits(self, task_dir):
        mgr, ism = _make_manager(task_dir, threshold=0.5, batch=5)
        for i in range(6):  # 5/10 loads; 6/15 is below 0.5 again
            _save(mgr, ism, f"item_{i}")
            _wait(mgr)
        assert ism.item_count() == 15

    def test_auto_load_disabled_loads_nothing(self, task_dir):
        mgr, ism = _make_manager(task_dir, threshold=0.1, auto_load_enabled=False)
        for i in range(5):
            _save(mgr, ism, f"item_{i}")
        assert mgr.maybe_auto_load_async() is False
        assert mgr._auto_load_thread is None
        assert ism.item_count() == 10

    def test_cleared_answers_do_not_count_as_annotated(self):
        from potato.data_sources.manager import count_annotated_items

        ism = FakeItemStateManager()
        ism.instance_annotators["a"].add("u1")
        ism.instance_annotators["b"]  # registered, then cleared
        assert count_annotated_items(ism) == 1


class TestConcurrency:

    def test_a_save_during_a_running_load_starts_no_second_load(self, task_dir):
        mgr, ism = _make_manager(task_dir, threshold=0.5, batch=5)
        source = mgr.get_source("src")
        real_read = source.read_items
        release = threading.Event()
        entered = threading.Event()
        reads = []

        def slow_read(start=0, count=None):
            reads.append(start)
            entered.set()
            release.wait(10)
            return real_read(start=start, count=count)

        source.read_items = slow_read
        for i in range(5):
            _save(mgr, ism, f"item_{i}")
        assert entered.wait(5), "no background load started"
        first = mgr._auto_load_thread

        # More saves while the fetch is blocked: none may start another.
        for i in range(5, 8):
            _save(mgr, ism, f"item_{i}")
        assert mgr._auto_load_thread is first
        assert reads == [10]

        release.set()
        _wait(mgr)
        assert reads[0] == 10 and ism.item_count() >= 15
        mgr.close()

    def test_the_save_never_waits_on_the_manager_lock(self, task_dir):
        mgr, ism = _make_manager(task_dir, threshold=0.5)
        for i in range(4):
            ism.register_annotator(f"item_{i}", "alice")

        held = threading.Event()
        done = threading.Event()

        def hold_lock():
            with mgr._lock:
                held.set()
                done.wait(10)

        holder = threading.Thread(target=hold_lock, daemon=True)
        holder.start()
        assert held.wait(5)
        try:
            start = time.monotonic()
            _save(mgr, ism, "item_4")  # reaches the threshold
            elapsed = time.monotonic() - start
            assert elapsed < 1.0, f"the save blocked for {elapsed:.2f}s"
            assert ism.item_count() == 10  # the load is still waiting
        finally:
            done.set()
            holder.join(5)
        _wait(mgr)
        assert ism.item_count() == 15

    def test_checks_are_rate_limited(self, task_dir):
        mgr, ism = _make_manager(task_dir)
        mgr._auto_load_interval = 60
        assert mgr.maybe_auto_load_async() is True
        _wait(mgr)
        assert mgr.maybe_auto_load_async() is False


class TestFailures:

    def test_a_failing_source_does_not_break_the_save(self, task_dir, caplog):
        mgr, ism = _make_manager(task_dir, threshold=0.5)
        source = mgr.get_source("src")

        def broken(start=0, count=None):
            raise OSError("remote went away")

        source.read_items = broken
        with caplog.at_level(logging.ERROR, logger="potato.data_sources.manager"):
            for i in range(5):
                _save(mgr, ism, f"item_{i}")  # must not raise
                _wait(mgr)
        assert ism.item_count() == 10
        assert "remote went away" in caplog.text
        # The guard was released: a later check can still start.
        assert mgr.maybe_auto_load_async() is True
        _wait(mgr)

    def test_an_error_counting_items_is_logged_not_raised(self, task_dir, caplog):
        mgr, ism = _make_manager(task_dir, threshold=0.5)
        ism.item_count = MagicMock(side_effect=RuntimeError("count failed"))
        with caplog.at_level(logging.ERROR, logger="potato.data_sources.manager"):
            _save(mgr, ism, "item_0")
            _wait(mgr)
        assert "auto-load check failed" in caplog.text
        assert mgr.maybe_auto_load_async() is True
        _wait(mgr)

    def test_a_closed_manager_starts_nothing(self, task_dir):
        mgr, ism = _make_manager(task_dir, threshold=0.1)
        mgr.close()
        assert mgr.maybe_auto_load_async() is False


class TestSourceSelection:

    def test_live_sources_are_left_to_their_poll_worker(self, task_dir):
        mgr, ism = _make_manager(task_dir, threshold=0.5)
        with patch.object(mgr._live_ingestion, "get_worker", return_value=object()):
            assert mgr.check_auto_load(annotated_count=10, total_loaded=10) == {}
        assert ism.item_count() == 10


def test_a_server_without_data_sources_skips_the_hook():
    """No manager: the hook is a lookup and nothing else."""
    from potato import annotation_commit

    with patch.object(manager_module, "DATA_SOURCE_MANAGER", None):
        annotation_commit._maybe_auto_load()


class TestOwedCheck:
    """The throttle dropped the save that crossed the threshold when it came
    within the window of the last check: an annotator who had run out of
    items never triggered the next load (potato-skill F2 review)."""

    def test_a_save_inside_the_window_is_checked_when_it_ends(self, task_dir):
        mgr, ism = _make_manager(task_dir, threshold=0.5, batch=5)
        mgr._auto_load_interval = 0.3
        for i in range(4):          # 4/10: below the threshold
            _save(mgr, ism, f"item_{i}")
        _wait(mgr)
        _save(mgr, ism, "item_4")   # 5/10 crosses it, inside the window
        assert ism.item_count() == 10
        deadline = time.time() + 5
        while ism.item_count() < 15 and time.time() < deadline:
            time.sleep(0.05)
        _wait(mgr)
        assert ism.item_count() == 15
        mgr.close()

    def test_closing_cancels_an_owed_check(self, task_dir):
        mgr, ism = _make_manager(task_dir, threshold=0.5)
        mgr._auto_load_interval = 60
        assert mgr.maybe_auto_load_async() is True
        _wait(mgr)
        assert mgr.maybe_auto_load_async() is False
        assert mgr._auto_load_timer is not None
        mgr.close()
        assert mgr._auto_load_timer is None


class TestInvalidSourcesStopStartup:
    """A source whose own configuration check failed was logged and skipped,
    and the server started without its items (website item 28)."""

    def test_an_invalid_source_is_refused_with_its_reason(self, task_dir):
        from potato.server_utils.config_module import ConfigValidationError
        config = {
            "task_dir": task_dir, "output_annotation_dir": f"{task_dir}/output",
            "item_properties": {"id_key": "id", "text_key": "text"},
            "data_sources": [{"type": "file", "path": f"{task_dir}/data.xyz", "id": "bad"}],
            "data_cache": {"enabled": False},
        }
        with pytest.raises(ConfigValidationError, match=r"bad: Unsupported file extension"):
            DataSourceManager(config, FakeItemStateManager())

    def test_a_valid_source_still_starts(self, task_dir):
        mgr, ism = _make_manager(task_dir)
        assert mgr.get_source("src") is not None
        mgr.close()

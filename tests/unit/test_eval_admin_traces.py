"""Which ingested traces the analytics page covers when there are more than its limit."""
from types import SimpleNamespace

from potato.eval_datasets import eval_admin
from potato.eval_datasets.manager import DatasetsManager
from potato.item_store import MemoryItemStore


class _Items:
    """The two calls the page makes on the item manager, over the real store."""

    def __init__(self, ids):
        self._store = MemoryItemStore()
        for n, iid in enumerate(ids):
            data = {"n": n}
            self._store.put(iid, SimpleNamespace(get_data=lambda data=data: data))

    def get_instance_ids(self):
        return self._store.ids()

    def get_item(self, iid):
        return self._store.get(iid)


def _numbers(ids, **kwargs):
    manager = SimpleNamespace(
        _is_ingested_trace=lambda iid, item: str(iid).startswith(DatasetsManager._TRACE_ID_PREFIXES))
    return [d["n"] for d in eval_admin._ingested_trace_data(manager, _Items(ids), **kwargs)]


def _trace_ids(count):
    prefix = DatasetsManager._TRACE_ID_PREFIXES[0]
    return [f"{prefix}{n}" for n in range(count)]


def test_newest_traces_are_kept_in_order_of_arrival():
    assert _numbers(_trace_ids(8), limit=5) == [3, 4, 5, 6, 7]


def test_all_traces_are_kept_up_to_the_limit():
    assert _numbers(_trace_ids(5), limit=5) == [0, 1, 2, 3, 4]


def test_other_items_do_not_use_up_the_limit():
    ids = _trace_ids(4)
    # Ordinary items before, between and after the traces.
    mixed = ["item-a", ids[0], ids[1], "item-b", ids[2], ids[3], "item-c"]
    assert _numbers(mixed, limit=3) == [2, 4, 5]


def test_default_limit_keeps_the_last_trace():
    count = eval_admin._ANALYTICS_CAP + 600
    numbers = _numbers(_trace_ids(count))
    assert len(numbers) == eval_admin._ANALYTICS_CAP
    assert (numbers[0], numbers[-1]) == (600, count - 1)


def test_no_item_manager_gives_no_traces():
    assert eval_admin._ingested_trace_data(None, None) == []


def test_total_counts_traces_past_the_limit_but_not_other_items():
    ids = _trace_ids(7)
    mixed = ["item-a"] + ids[:3] + ["item-b"] + ids[3:]
    manager = SimpleNamespace(
        _is_ingested_trace=lambda iid, item: str(iid).startswith(DatasetsManager._TRACE_ID_PREFIXES))
    data, total = eval_admin._ingested_traces(manager, _Items(mixed), limit=4)
    assert total == 7
    assert [d["n"] for d in data] == [5, 6, 7, 8]  # store positions of the newest 4 traces


def test_limit_defaults_to_the_cap_when_called():
    count = 12
    manager = SimpleNamespace(
        _is_ingested_trace=lambda iid, item: str(iid).startswith(DatasetsManager._TRACE_ID_PREFIXES))
    saved = eval_admin._ANALYTICS_CAP
    eval_admin._ANALYTICS_CAP = 10
    try:
        data, total = eval_admin._ingested_traces(manager, _Items(_trace_ids(count)))
    finally:
        eval_admin._ANALYTICS_CAP = saved
    assert (len(data), total) == (10, count)

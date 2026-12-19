"""
A runtime item recorded more than once is restored from its latest record.

The OTel ingest route records a trace again each time a later export adds
spans to it. Restoring from the first record brought back the partial trace.
"""

from potato.server_utils.runtime_items import load_runtime_items, record_runtime_item


class _Store:
    def __init__(self, existing=None):
        self.items = dict(existing or {})

    def has_item(self, instance_id):
        return instance_id in self.items

    def add_item(self, instance_id, data):
        self.items[instance_id] = data


def test_latest_record_wins_and_first_order_is_kept(tmp_path):
    config = {"output_annotation_dir": str(tmp_path)}
    record_runtime_item(config, "t1", {"text": "partial"}, "trace_ingestion")
    record_runtime_item(config, "t2", {"text": "other"}, "trace_ingestion")
    record_runtime_item(config, "t1", {"text": "complete"}, "trace_ingestion")

    store = _Store()
    assert load_runtime_items(config, store) == 2
    assert list(store.items) == ["t1", "t2"]
    # Marked on replay: a trace's values are never read as server file paths.
    assert store.items["t1"] == {"text": "complete",
                                 "_potato_untrusted_source": "trace_ingestion"}


def test_an_item_the_data_files_supplied_is_left_alone(tmp_path):
    config = {"output_annotation_dir": str(tmp_path)}
    record_runtime_item(config, "t1", {"text": "journal"}, "trace_ingestion")
    store = _Store({"t1": {"text": "data file"}})
    assert load_runtime_items(config, store) == 0
    assert store.items["t1"] == {"text": "data file"}

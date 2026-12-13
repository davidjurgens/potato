"""
Scheduled auto-export built its export context with ``items={}``, so the
exporters that read items got none: span text came out blank in csv, tsv
and parquet, and items.parquet was never written, while the same format
exported from the CLI had both. It now reads the live item store.
"""

from types import SimpleNamespace
from unittest.mock import patch

from potato.user_state_management import UserStateManager


class _Item:
    def __init__(self, data):
        self._data = data

    def get_data(self):
        return self._data


ITEMS = {"i1": {"id": "i1", "text": "Alice met Bob."}}


def _manager(formats):
    mgr = UserStateManager.__new__(UserStateManager)
    mgr.config = {"output_annotation_dir": "unused", "annotation_schemes": []}
    mgr._auto_export_formats = formats
    import logging
    mgr.logger = logging.getLogger("test")
    return mgr


def _run(mgr):
    seen = {}

    def export(fmt, context, out):
        seen["context"] = context
        return SimpleNamespace(success=True, files_written=[], errors=[])

    ism = SimpleNamespace(iter_items=lambda: ((k, _Item(v)) for k, v in ITEMS.items()))
    with patch("potato.export.cli.load_annotations_from_output_dir",
               return_value=[{"instance_id": "i1", "user_id": "u", "labels": {},
                              "spans": {}}]), \
            patch("potato.export.registry.export_registry.is_registered", return_value=True), \
            patch("potato.export.registry.export_registry.export", side_effect=export), \
            patch("potato.item_state_management.get_item_state_manager", return_value=ism):
        mgr._run_auto_export()
    return seen["context"]


def test_auto_export_hands_the_exporters_the_items():
    context = _run(_manager(["csv"]))
    assert context.items == ITEMS
    span = {"start": 0, "end": 5, "target_field": ""}
    assert context.covered_text("i1", span) == "Alice"


def test_without_an_item_store_it_falls_back_to_the_data_files():
    mgr = _manager([])
    with patch("potato.item_state_management.get_item_state_manager",
               side_effect=RuntimeError("not initialised")), \
            patch("potato.export.cli.load_items_from_data_files",
                  return_value={"f1": {"id": "f1"}}) as loader:
        assert mgr._items_for_export() == {"f1": {"id": "f1"}}
    assert loader.called


def test_exporters_get_copies_not_the_live_items():
    context = _run(_manager(["csv"]))
    context.items["i1"]["text"] = "changed by an exporter"
    assert ITEMS["i1"]["text"] == "Alice met Bob."

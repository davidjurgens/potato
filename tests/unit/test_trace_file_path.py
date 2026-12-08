"""Ingested traces are saved under a name built from the trace id, which the
request body supplies (an OTLP traceId is passed through unchanged). The id
must never act as a path (CodeQL #214)."""

import os

from potato.routes_trace_ingestion import _trace_file_path


def test_a_plain_id_keeps_its_name(tmp_path):
    path = _trace_file_path(str(tmp_path), "trace_42.a-b")
    assert os.path.basename(path) == "trace_42.a-b.json"
    assert os.path.dirname(path) == os.path.realpath(tmp_path)


def test_traversal_and_absolute_ids_stay_inside(tmp_path):
    root = os.path.realpath(tmp_path)
    for tid in ("../../etc/x", "/etc/passwd", "..", ".hidden", "a/b", "a\\b", ""):
        path = _trace_file_path(str(tmp_path), tid)
        assert os.path.dirname(path) == root, (tid, path)
        assert not os.path.basename(path).startswith(".")


def test_ids_that_clean_alike_get_different_files(tmp_path):
    a = _trace_file_path(str(tmp_path), "a/b")
    b = _trace_file_path(str(tmp_path), "a?b")
    assert a != b


def test_a_long_id_still_makes_a_valid_file_name(tmp_path):
    """A 300-character id made only of safe characters became a 305-byte
    file name, which macOS refuses, so the trace was dropped with HTTP 200."""
    long_a = _trace_file_path(str(tmp_path), "a" * 300)
    long_b = _trace_file_path(str(tmp_path), "a" * 301)
    assert len(os.path.basename(long_a)) <= 120
    assert long_a != long_b
    open(long_a, "w").close()


def test_ids_differing_only_in_case_get_different_files(tmp_path):
    """On a case-insensitive file system "Item1.json" and "item1.json" are one file."""
    from potato.routes_trace_ingestion import _trace_file_path
    upper = _trace_file_path(str(tmp_path), "Item1")
    lower = _trace_file_path(str(tmp_path), "item1")
    assert upper.lower() != lower.lower()
    # A plain lower-case id (an OTLP hex trace id) keeps its own name.
    assert lower.endswith("item1.json")
    assert _trace_file_path(str(tmp_path), "4bf92f3577b34da6a3ce929d0e0e4736").endswith(
        "4bf92f3577b34da6a3ce929d0e0e4736.json")

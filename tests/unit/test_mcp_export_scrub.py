"""Export summaries name files after annotators; the agent sees stand-ins."""

import time

from potato.mcp_server.live_handlers import _scrub_names_in
from potato.mcp_server.pseudonyms import Pseudonymizer
from tests.helpers.test_utils import create_test_directory

# Its own directory: the pseudonym key file is written under task_dir.
CONFIG = {"mcp": {}, "task_dir": create_test_directory(f"mcp_export_scrub_{time.time_ns()}")}


def _ps(names):
    ps = Pseudonymizer(CONFIG, names)
    ps._key = b"k" * 32
    ps._forward, ps._back = {}, {}
    for n in names:
        ps.display(n)
    return ps


def test_a_username_inside_a_path_is_replaced():
    ps = _ps(["alice@example.com"])
    alias = ps.display("alice@example.com")
    out = _scrub_names_in("alice@example.com/tei/potato.xml", ps)
    assert out == f"{alias}/tei/potato.xml"


def test_the_file_name_form_is_replaced_too():
    ps = _ps(["alice@example.com"])
    out = _scrub_names_in("conll/alice_example.com.conll", ps)
    assert "alice" not in out


def test_the_longer_name_wins():
    ps = _ps(["ann", "anne.smith"])
    out = _scrub_names_in("anne.smith.csv", ps)
    assert out == f"{ps.display('anne.smith')}.csv"


def test_names_shown_when_the_study_exposes_them():
    ps = Pseudonymizer({"mcp": {"expose_usernames": True},
                        "task_dir": CONFIG["task_dir"]}, ["alice"])
    assert _scrub_names_in("alice.csv", ps) == "alice.csv"

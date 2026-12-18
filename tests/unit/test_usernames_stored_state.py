"""
usernames.has_stored_state: whether a name owns saved work on disk.

It is reached from /register, `potato reset-password` and
/admin/create_reset_token with a username from the request, so it must answer
only for a directory directly inside the output directory. Each case below
puts a real user_state.json where the name would reach it if the check let it
through.
"""

import os

import pytest

from potato.server_utils.usernames import has_stored_state
from tests.helpers.test_utils import create_test_directory


@pytest.fixture
def layout():
    base = create_test_directory("usernames_stored_state")
    out = os.path.join(base, "annotation_output")
    outside = os.path.join(base, "elsewhere")
    for d in (os.path.join(out, "alice"), os.path.join(out, "empty"), outside):
        os.makedirs(d, exist_ok=True)
    for d in (os.path.join(out, "alice"), outside):
        with open(os.path.join(d, "user_state.json"), "w") as f:
            f.write("{}")
    return out, outside


def test_a_user_with_a_state_file(layout):
    out, _ = layout
    assert has_stored_state(out, "alice") is True


def test_a_directory_without_a_state_file(layout):
    out, _ = layout
    assert has_stored_state(out, "empty") is False


def test_a_name_with_no_directory(layout):
    out, _ = layout
    assert has_stored_state(out, "bob") is False


@pytest.mark.parametrize("name", ["../elsewhere", "zz/../alice", "..", ".", "/etc",
                                  "alice\\..\\..\\elsewhere", ""])
def test_names_that_leave_the_output_directory(layout, name):
    out, _ = layout
    assert has_stored_state(out, name) is False


def test_a_symlinked_user_directory_pointing_outside(layout):
    out, outside = layout
    link = os.path.join(out, "linked")
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert os.path.isfile(os.path.join(link, "user_state.json"))
    assert has_stored_state(out, "linked") is False


def test_no_output_directory(layout):
    assert has_stored_state("", "alice") is False
    assert has_stored_state(None, "alice") is False

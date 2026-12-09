"""user_message keeps a message Potato raised and replaces one a library
raised (CodeQL py/stack-trace-exposure, 2.16.0): routes that caught
ValueError around scikit-learn, numpy, pydicom or json code returned the
library's text to the browser."""

import json
import logging

import pytest

from potato.server_utils.public_errors import raised_by_potato, user_message


def test_a_message_potato_raised_is_kept():
    from potato.ai.decision_assist import validate
    with pytest.raises(ValueError) as info:
        validate({"decision_assist": "not a mapping"})
    assert raised_by_potato(info.value)
    try:
        validate({"decision_assist": "not a mapping"})
    except ValueError as exc:
        assert user_message(exc, "Validating") == "decision_assist must be a mapping"


def test_a_builtin_called_by_potato_counts_as_potato():
    from potato.server_utils import public_errors
    # float() has no Python frame of its own: the innermost frame is the caller.
    code = compile("float('x')", public_errors.__file__, "exec")
    try:
        exec(code, {})
    except ValueError as exc:
        assert raised_by_potato(exc)
        assert "could not convert" in user_message(exc, "Parsing")


def test_a_library_message_is_logged_and_replaced(caplog):
    try:
        json.loads("{")
    except ValueError as exc:
        assert not raised_by_potato(exc)
        with caplog.at_level(logging.ERROR, logger="potato.errors"):
            message = user_message(exc, "Reading the file")
    assert message == "Reading the file failed; see the server log"
    assert "Expecting property name" not in message
    assert "Expecting property name" in caplog.text        # the detail is in the log


def test_server_paths_in_a_kept_message_are_still_stripped():
    from potato.server_utils import public_errors
    code = compile("raise ValueError('cannot read /srv/data/ct/01.nii.gz')",
                   public_errors.__file__, "exec")
    try:
        exec(code, {})
    except ValueError as exc:
        assert user_message(exc, "Reading") == "cannot read 01.nii.gz"

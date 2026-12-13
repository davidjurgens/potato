"""
AdminDashboard._effective_user_limit agrees with
UserStateManager._resolve_user_quota about when per_annotator_quota.default
sets the per-user limit.

_resolve_user_quota uses the default whenever it is present (``is not
None``) and calls int() on it. A default int() cannot read used to be
treated as absent here, so the dashboard offered max_annotations_per_user
as editable while every new annotator's limit still came from the quota.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from potato.admin import AdminDashboard


def _usm(quota, legacy=7):
    return SimpleNamespace(per_annotator_quota=quota,
                           get_max_annotations_per_user=lambda: legacy)


@pytest.mark.parametrize("quota, expected", [
    ({}, (7, True)),
    (None, (7, True)),
    ({"by_user": {"a": 2}}, (7, True)),      # no default: the field is read
    ({"default": 3}, (3, False)),
    ({"default": 0}, (0, False)),
    ({"default": "4"}, (4, False)),          # int() reads it, as the quota does
    ({"default": "lots"}, ("lots", False)),  # present but unreadable: still locked
])
def test_any_present_default_locks_the_field(quota, expected):
    with patch("potato.admin.get_user_state_manager", return_value=_usm(quota)):
        assert AdminDashboard._effective_user_limit() == expected


def test_an_unreadable_default_still_refuses_the_edit():
    dash = AdminDashboard()
    with patch("potato.admin.get_user_state_manager",
               return_value=_usm({"default": "lots"})), \
            patch.object(AdminDashboard, "check_admin_access", return_value=True):
        result = dash.update_config({"max_annotations_per_user": 2})
    assert isinstance(result, tuple) and result[1] == 409
    assert "per_annotator_quota.default" in result[0]["error"]

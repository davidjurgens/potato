"""The helpers behind the December route-audit fixes, one behaviour each."""

from types import SimpleNamespace

import pytest

pytest.importorskip("flask")


class TestAIRateLimit:
    def test_the_limit_is_per_user_and_slides(self):
        from potato.server_utils import ai_rate_limit as rl
        rl.reset()
        for i in range(3):
            assert rl.allow("ann", now=100.0 + i, limit=3)[0]
        ok, wait = rl.allow("ann", now=103.0, limit=3)
        assert not ok and wait > 0
        assert rl.allow("someone_else", now=103.0, limit=3)[0]
        # A minute after the first call, one slot is free again.
        assert rl.allow("ann", now=160.5, limit=3)[0]
        rl.reset()

    def test_zero_turns_it_off(self):
        from potato.server_utils import ai_rate_limit as rl
        rl.reset()
        assert all(rl.allow("ann", now=1.0, limit=0)[0] for _ in range(500))


class TestSignInThrottle:
    def test_ten_failures_for_a_name_back_off_and_a_success_clears_them(self):
        from potato.server_utils import sign_in_throttle as t
        t.reset()
        for i in range(t.MAX_PER_NAME):
            t.note_failure("1.2.3.4", "Alice", now=10.0 + i)
        assert t.wait_seconds("5.6.7.8", "alice", now=30.0) > 0      # by name, any address
        t.note_success("alice")
        assert t.wait_seconds("5.6.7.8", "alice", now=30.0) == 0
        t.reset()

    def test_failures_age_out(self):
        from potato.server_utils import sign_in_throttle as t
        t.reset()
        for i in range(t.MAX_PER_NAME):
            t.note_failure("1.2.3.4", "bob", now=0.0)
        assert t.wait_seconds("1.2.3.4", "bob", now=t.WINDOW + 1) == 0
        t.reset()


class TestDebugBypassNeedsTheDevelopersOwnBrowser:
    def _req(self, host, method="GET", origin=None):
        headers = {"Origin": origin} if origin else {}
        return SimpleNamespace(remote_addr="127.0.0.1", headers=headers, host=host,
                               method=method, host_url=f"http://{host}/")

    def test_a_rebound_hostname_gets_nothing(self):
        from potato.server_utils.admin_key import debug_grants_admin
        cfg = {"debug": True, "host": "127.0.0.1"}
        assert debug_grants_admin(cfg, self._req("localhost:8000"))
        assert not debug_grants_admin(cfg, self._req("rebind.evil.example:8000"))

    def test_a_cross_site_write_gets_nothing(self):
        from potato.server_utils.admin_key import debug_grants_admin
        cfg = {"debug": True, "host": "127.0.0.1"}
        assert not debug_grants_admin(cfg, self._req(
            "localhost:8000", "POST", origin="https://evil.example"))
        assert debug_grants_admin(cfg, self._req(
            "localhost:8000", "POST", origin="http://localhost:8000"))


class TestAdminKeyMarker:
    def test_the_session_holds_a_marker_not_the_key(self):
        from potato.server_utils import admin_key as ak
        session = {}
        cfg = {"admin_api_key": "the-real-admin-key-1234"}
        ak.remember_admin_key(session, "the-real-admin-key-1234")
        assert "the-real-admin-key-1234" not in repr(session)
        assert ak.session_admin_key(session, cfg) == "the-real-admin-key-1234"
        # A different configured key does not match the marker.
        assert ak.session_admin_key(session, {"admin_api_key": "rotated-key-5678"}) is None

    def test_a_legacy_session_is_moved_to_the_marker(self):
        from potato.server_utils import admin_key as ak
        session = {"admin_api_key": "the-real-admin-key-1234"}
        cfg = {"admin_api_key": "the-real-admin-key-1234"}
        assert ak.session_admin_key(session, cfg) == "the-real-admin-key-1234"
        assert "admin_api_key" not in session


class TestExportOptions:
    @pytest.mark.parametrize("options", [
        {"corpus_dir": "/tmp/x"}, {"write_into_corpus": True}, {"synonyms": "/etc/passwd"},
        {"filename": "../../x.json"}, {"filename": "/abs/x.json"}, {"_private": 1},
        {"nested": {"a": 1}},
    ])
    def test_path_and_hidden_options_are_refused(self, options):
        from potato.export.option_safety import export_options_problem
        assert export_options_problem(options)

    def test_plain_options_pass(self):
        from potato.export.option_safety import export_options_problem
        assert export_options_problem({"filename": "out.json", "split": "train"}) is None
        assert export_options_problem(None) is None


class TestTrainerDestinations:
    @pytest.mark.parametrize("key,pinned", [
        ("url", True), ("base_url", True), ("api_key_env", True), ("callback_url", True),
        ("endpoint", True), ("host", True), ("epochs", False), ("lora_r", False),
    ])
    def test_which_params_the_config_owns(self, key, pinned):
        from potato.training.routes import _names_a_destination_or_secret
        assert _names_a_destination_or_secret(key) is pinned


class TestExcludedParticipants:
    def _state(self, failed=False, flow=None):
        return SimpleNamespace(
            flow_record=flow or {},
            training_state=SimpleNamespace(is_failed=lambda: failed),
            user_id="p1")

    def test_a_failed_trainee_is_excluded(self):
        from potato.server_utils.item_access import excluded
        assert excluded(self._state(failed=True))
        assert not excluded(self._state())

    def test_a_failed_trainee_cannot_walk_back_from_done(self):
        from unittest.mock import MagicMock

        from potato.phase import UserPhase
        from potato.user_state_management import UserStateManager
        usm = UserStateManager.__new__(UserStateManager)
        state = MagicMock()
        state.get_current_phase_and_page.return_value = (UserPhase.DONE, None)
        state.training_state.is_failed.return_value = True
        usm.get_user_state = lambda _u: state
        usm._ensure_phase_caches = lambda: None
        assert usm.get_prev_user_phase_page("p1") == (UserPhase.DONE, None)


class TestResetPasswordCreatesAReservedAccount:
    def test_the_cli_creates_an_adjudicator_it_is_told_to(self, monkeypatch, tmp_path):
        # The documented way to issue a reserved name on the server. It
        # stopped at the SSO check before reaching its create path.
        from types import SimpleNamespace

        import potato.password_reset as pr
        from potato.authentication import UserAuthenticator

        # The authenticator is a singleton; another test on this worker may
        # have built it against a directory that no longer exists.
        import potato.authentication as authentication
        monkeypatch.setattr(authentication, "USER_AUTHENTICATOR_SINGLETON", None)
        cfg = {"task_dir": str(tmp_path), "output_annotation_dir": str(tmp_path),
               "require_password": True,
               "adjudication": {"enabled": True, "adjudicator_users": ["adjudicator"]}}
        monkeypatch.setattr(pr, "init_config", lambda args: None)
        monkeypatch.setattr(pr, "config", cfg)
        monkeypatch.setattr(pr.getpass, "getpass", lambda prompt="": "s3cret-pass")
        pr.cli_reset_password(SimpleNamespace(username="adjudicator"))
        auth = UserAuthenticator.get_instance()
        assert auth.is_valid_username("adjudicator")
        assert auth.auth_backend.authenticate("adjudicator", "s3cret-pass")
        assert not auth.auth_backend.authenticate("adjudicator", "wrong")

    def test_it_still_refuses_an_ordinary_missing_user(self, monkeypatch, tmp_path):
        from types import SimpleNamespace

        import potato.authentication as authentication
        import potato.password_reset as pr
        monkeypatch.setattr(authentication, "USER_AUTHENTICATOR_SINGLETON", None)
        monkeypatch.setattr(pr, "init_config", lambda args: None)
        monkeypatch.setattr(pr, "config", {"task_dir": str(tmp_path),
                                           "output_annotation_dir": str(tmp_path)})
        with pytest.raises(SystemExit):
            pr.cli_reset_password(SimpleNamespace(username="nobody"))

    def test_it_creates_a_coder_who_owns_saved_work(self, monkeypatch, tmp_path):
        # A coder loaded from human_annotations_file has a saved state and no
        # account. /register refuses the name, so this is the way in.
        from types import SimpleNamespace

        import potato.authentication as authentication
        import potato.password_reset as pr
        from potato.authentication import UserAuthenticator
        monkeypatch.setattr(authentication, "USER_AUTHENTICATOR_SINGLETON", None)
        (tmp_path / "coder_1").mkdir()
        (tmp_path / "coder_1" / "user_state.json").write_text('{"user_id": "coder_1"}')
        monkeypatch.setattr(pr, "init_config", lambda args: None)
        monkeypatch.setattr(pr, "config", {"task_dir": str(tmp_path),
                                           "output_annotation_dir": str(tmp_path),
                                           "require_password": True})
        monkeypatch.setattr(pr.getpass, "getpass", lambda prompt="": "s3cret-pass")
        pr.cli_reset_password(SimpleNamespace(username="coder_1"))
        auth = UserAuthenticator.get_instance()
        assert auth.auth_backend.authenticate("coder_1", "s3cret-pass")


def test_only_names_given_more_than_annotating_are_reserved():
    # A worker given the annotator role still registers as anyone does.
    from potato.server_utils.rbac import RBACManager
    rbac = RBACManager({"rbac": {"enabled": True, "user_role_assignments": {
        "worker": "annotator", "Boss": "admin"}},
        "user_roles": {"q1": "annotator"},
        "adjudication": {"adjudicator_users": ["adj"]}})
    assert rbac.reserved_usernames() == {"boss", "adj"}

"""A session cookie from one study does not sign anyone in to another study
that was started with the same signing key. Two processes of one study
still accept each other's cookies."""

import os

from flask import Flask, jsonify, session

from potato.server_utils.session_config import configure_session


def _study(tmp_path, name, out, key="shared-key"):
    app = Flask(name)
    configure_session(app, {"secret_key": key, "annotation_task_name": name,
                            "output_annotation_dir": str(tmp_path / out)})

    @app.route("/login/<user>")
    def login(user):
        session["username"] = user
        return "ok"

    @app.route("/whoami")
    def whoami():
        return jsonify(user=session.get("username"))
    return app


def _cookie_from(app, user):
    client = app.test_client()
    client.get("/login/%s" % user)
    return client.get_cookie("session").value


def _whoami(app, cookie):
    client = app.test_client()
    client.set_cookie("session", cookie)
    return client.get("/whoami").get_json()["user"]


def test_another_study_with_the_same_key_refuses_the_cookie(tmp_path, monkeypatch):
    monkeypatch.delenv("POTATO_SECRET_KEY", raising=False)
    open_study = _study(tmp_path, "open-signup", "a")
    other = _study(tmp_path, "pilot", "b")
    cookie = _cookie_from(open_study, "pi")
    assert _whoami(open_study, cookie) == "pi"
    assert _whoami(other, cookie) is None


def test_same_name_different_folder_is_another_study(tmp_path, monkeypatch):
    monkeypatch.delenv("POTATO_SECRET_KEY", raising=False)
    first = _study(tmp_path, "study", "a")
    second = _study(tmp_path, "study", "b")
    assert _whoami(second, _cookie_from(first, "pi")) is None


def test_two_processes_of_one_study_share_sessions(tmp_path, monkeypatch):
    monkeypatch.delenv("POTATO_SECRET_KEY", raising=False)
    os.makedirs(tmp_path / "a", exist_ok=True)
    one = _study(tmp_path, "study", "a")
    two = _study(tmp_path, "study", "a")
    assert _whoami(two, _cookie_from(one, "pi")) == "pi"


def test_the_key_comes_from_the_environment_too(tmp_path, monkeypatch):
    monkeypatch.setenv("POTATO_SECRET_KEY", "exported-once")
    a = Flask("a")
    b = Flask("b")
    configure_session(a, {"annotation_task_name": "x", "output_annotation_dir": str(tmp_path / "a")})
    configure_session(b, {"annotation_task_name": "y", "output_annotation_dir": str(tmp_path / "b")})
    assert a.secret_key != b.secret_key
    assert "exported-once" not in (a.secret_key, b.secret_key)

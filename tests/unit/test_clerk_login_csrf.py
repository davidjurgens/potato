"""/clerk-login is a sign-in form. A page on another site posting it signs the
visitor in to the attacker's account (login CSRF), so the origin gate checks
it with or without a session cookie, as it does /auth and /register."""

from flask import Flask

from potato.server_utils.csrf_gate import csrf_origin_gate


def _app():
    app = Flask(__name__)
    app.secret_key = "t"
    app.before_request(csrf_origin_gate)

    @app.route("/clerk-login", methods=["POST"], endpoint="clerk_login")
    def clerk_login():
        return "signed in"
    return app


def test_a_cross_site_post_without_a_cookie_is_refused():
    r = _app().test_client().post("/clerk-login", data={"clerk_token": "x"},
                                  headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_a_same_origin_post_passes():
    r = _app().test_client().post("/clerk-login", data={"clerk_token": "x"},
                                  headers={"Origin": "http://localhost"})
    assert r.status_code == 200

"""
Live Agent API Routes

Provides SSE streaming and REST control endpoints for the live agent interaction mode.
Annotators can observe an AI agent browse the web in real time, pause/resume it,
send instructions, or take over manual control.

Endpoints:
- POST /api/live_agent/start          - Create and start an agent session
- GET  /api/live_agent/stream/<id>    - SSE event stream
- POST /api/live_agent/pause/<id>     - Pause agent
- POST /api/live_agent/resume/<id>    - Resume agent
- POST /api/live_agent/instruct/<id>  - Send instruction to agent
- POST /api/live_agent/takeover/<id>  - Toggle manual control
- POST /api/live_agent/manual_action/<id> - Execute manual Playwright action
- POST /api/live_agent/stop/<id>      - Stop and save trace
- GET  /api/live_agent/screenshot/<id>/<step> - Serve screenshot
- GET  /api/live_agent/state/<id>     - Current state
"""

import json
import logging
import os
import time
from functools import wraps
from queue import Queue, Empty

from flask import (
    Blueprint,
    Response,
    current_app,
    jsonify,
    request,
    send_file,
    session as flask_session,
    redirect,
    url_for,
)

from potato.agent_runner import AgentConfig, AgentState
from potato.agent_runner_manager import AgentRunnerManager

from potato.server_utils.public_errors import public_error
logger = logging.getLogger(__name__)

live_agent_bp = Blueprint("live_agent", __name__)


def _login_required(f):
    """Require user authentication."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if "username" not in flask_session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def _task_dir() -> str:
    """The study's task_dir. Flask's app.config never holds it; the potato
    config does, and reading the former put screenshots under the cwd."""
    from potato.server_utils.config_module import config
    return os.path.abspath(config.get("task_dir") or current_app.config.get("task_dir", "."))


def _path_part(value) -> str:
    """A request value made safe to use as one directory-name component."""
    import re
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", str(value or ""))
    return cleaned.lstrip(".") or "_"


def _get_manager() -> AgentRunnerManager:
    """Get the AgentRunnerManager singleton."""
    return AgentRunnerManager.get_instance()


def _is_admin() -> bool:
    # A read needs the dashboard permission; driving another user's session
    # (instruct, takeover, manual actions) needs manage_study.
    from .server_utils.admin_permissions import admin_override_allowed
    return admin_override_allowed(request, flask_session)


def _get_runner(session_id: str):
    """Get an AgentRunner by session_id, or return (None, error_response).

    Only the annotator who started a session, or an admin, may see or drive
    it. Another user's session answers 404, the same as one that does not
    exist, so session ids cannot be probed.
    """
    manager = _get_manager()
    runner = manager.get_session(session_id)
    if runner and manager.get_session_owner(session_id) != flask_session.get("username") \
            and not _is_admin():
        runner = None
    if not runner:
        return None, (jsonify({"error": f"Unknown session: {session_id}"}), 404)
    return runner, None


@live_agent_bp.route("/api/live_agent/start", methods=["POST"])
@_login_required
def start_session():
    """
    Start a new live agent session.

    Request JSON:
        task_description: str - What the agent should do
        start_url: str - URL to begin at
        instance_id: str - Annotation instance ID
        config: dict (optional) - Override live_agent config

    Returns:
        session_id, state
    """
    data = request.get_json(silent=True) or {}
    task_description = data.get("task_description", "")
    start_url = data.get("start_url", "")
    instance_id = data.get("instance_id", "")
    user_id = flask_session.get("username", "anonymous")

    if not task_description:
        return jsonify({"error": "task_description is required"}), 400
    if not start_url or not isinstance(start_url, str):
        return jsonify({"error": "start_url is required"}), 400

    # Agent settings come from the server config only. A request-supplied
    # `config` could point ai_config.base_url at another host, and the server's
    # own API key would be sent there. The viewer never sends one.
    from potato.server_utils.config_module import config as potato_config
    server_config = potato_config.get("live_agent") or current_app.config.get("live_agent", {}) or {}
    if not isinstance(server_config, dict):
        server_config = {}
    if "config" in data:
        logger.warning("Ignoring client-supplied live_agent config from %s", user_id)
    agent_config = AgentConfig.from_config(server_config)

    # The browser runs on this server, so the URL is checked like any other
    # server-side fetch: http(s) only, and no private, loopback or metadata
    # address. The session's egress proxy enforces the same rule for every
    # later request (redirects, page scripts, the agent's own navigation);
    # this check makes a refused start URL fail with its reason.
    from potato.server_utils.browser_egress import check_navigation_url
    from potato.server_utils.url_guard import URLNotAllowed
    from potato.web_playwright import normalize_url
    try:
        check_navigation_url(normalize_url(start_url), agent_config.url_allowlist)
    except URLNotAllowed as e:
        logger.warning("Refused live_agent start_url from %s: %s", user_id, e)
        return jsonify({"error": f"start_url is not allowed: {e}"}), 400
    if instance_id:
        # A session is for an item in the caller's own queue.
        from .server_utils.item_access import refusal_for
        refused = refusal_for(user_id, instance_id)
        if refused is not None:
            return refused

    # Screenshot directory — must be absolute so both the agent runner
    # (which saves files) and Flask's send_file (which serves them) agree
    task_dir = _task_dir()
    # The folder name ends up in a public-looking URL
    # (/api/live_agent/saved_screenshot/<folder>/<n>), which any signed-in
    # user may open so saved traces can be reviewed by others. User, item
    # and a timestamp to the second could be enumerated; the random suffix
    # cannot.
    import secrets as _secrets
    session_key = (f"{_path_part(user_id)}_{_path_part(instance_id)}_{int(time.time())}"
                   f"_{_secrets.token_hex(8)}")
    screenshot_dir = os.path.join(
        task_dir, "live_sessions", session_key, "screenshots"
    )
    os.makedirs(screenshot_dir, exist_ok=True)

    try:
        manager = _get_manager()
        runner = manager.create_session(
            user_id=user_id,
            instance_id=instance_id,
            config=agent_config,
            screenshot_dir=screenshot_dir,
        )
        runner.start(task_description, start_url)

        return jsonify({
            "session_id": runner.session_id,
            "state": runner.state.value,
        })

    except RuntimeError as e:
        return jsonify({"error": public_error(e)}), 409


@live_agent_bp.route("/api/live_agent/stream/<session_id>")
@_login_required
def stream_events(session_id):
    """
    SSE event stream for a live agent session.

    Streams events: thinking, step, state_change, error, complete.
    Client connects with EventSource.
    """
    runner, error = _get_runner(session_id)
    if error:
        return error

    def event_stream():
        q = Queue()

        def listener(event):
            q.put(event)

        runner.add_listener(listener)

        try:
            # Send initial state
            yield _sse_format("connected", {
                "session_id": session_id,
                "state": runner.state.value,
                "step_count": runner.step_count,
            })

            while True:
                try:
                    event = q.get(timeout=30)
                    event_type = event.get("type", "message")
                    event_data = event.get("data", {})
                    yield _sse_format(event_type, event_data)

                    # Stop streaming when session completes
                    if event_type in ("complete", "error"):
                        break

                except Empty:
                    # Send keepalive
                    yield ": keepalive\n\n"

        finally:
            runner.remove_listener(listener)

    return Response(
        event_stream(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@live_agent_bp.route("/api/live_agent/pause/<session_id>", methods=["POST"])
@_login_required
def pause_session(session_id):
    """Pause the agent loop."""
    runner, error = _get_runner(session_id)
    if error:
        return error

    runner.pause()
    return jsonify(runner.get_state_summary())


@live_agent_bp.route("/api/live_agent/resume/<session_id>", methods=["POST"])
@_login_required
def resume_session(session_id):
    """Resume a paused agent."""
    runner, error = _get_runner(session_id)
    if error:
        return error

    runner.resume()
    return jsonify(runner.get_state_summary())


@live_agent_bp.route("/api/live_agent/instruct/<session_id>", methods=["POST"])
@_login_required
def instruct_session(session_id):
    """Send an instruction to the agent."""
    runner, error = _get_runner(session_id)
    if error:
        return error

    data = request.get_json(silent=True) or {}
    instruction = data.get("instruction", "")
    if not instruction:
        return jsonify({"error": "instruction is required"}), 400

    runner.inject_instruction(instruction)
    return jsonify(runner.get_state_summary())


@live_agent_bp.route("/api/live_agent/takeover/<session_id>", methods=["POST"])
@_login_required
def toggle_takeover(session_id):
    """Toggle manual takeover mode."""
    runner, error = _get_runner(session_id)
    if error:
        return error

    if runner.state == AgentState.TAKEOVER:
        runner.exit_takeover()
    else:
        runner.enter_takeover()

    return jsonify(runner.get_state_summary())


@live_agent_bp.route("/api/live_agent/manual_action/<session_id>", methods=["POST"])
@_login_required
def manual_action(session_id):
    """Execute a manual Playwright action during takeover mode."""
    runner, error = _get_runner(session_id)
    if error:
        return error

    if runner.state != AgentState.TAKEOVER:
        return jsonify({"error": "Not in takeover mode"}), 400

    data = request.get_json(silent=True) or {}
    action = data.get("action", {})
    if not isinstance(action, dict) or "type" not in action:
        return jsonify({"error": "action with type is required"}), 400

    if action.get("type") == "navigate":
        # The session's egress proxy refuses this too; checking here answers
        # the request with the reason instead of a silent failed step.
        from potato.server_utils.browser_egress import check_navigation_url
        from potato.server_utils.url_guard import URLNotAllowed
        from potato.web_playwright import normalize_url
        try:
            check_navigation_url(normalize_url(action.get("url")),
                                 runner.config.url_allowlist)
        except URLNotAllowed as e:
            return jsonify({"error": f"url is not allowed: {e}"}), 400

    runner.submit_manual_action(action)
    return jsonify({"status": "submitted", "action": action})


@live_agent_bp.route("/api/live_agent/stop/<session_id>", methods=["POST"])
@_login_required
def stop_session(session_id):
    """Stop the agent and return the trace."""
    runner, error = _get_runner(session_id)
    if error:
        return error

    runner.stop()

    # Wait briefly for the agent to clean up
    import threading
    if runner._thread:
        runner._thread.join(timeout=5)

    trace = runner.get_trace()

    # Colocate trace.json with the screenshots it references so the bundle
    # is self-contained and portable, and rewrite each step's
    # screenshot_url from an absolute filesystem path (not browser-fetchable
    # — this is what made static review images break) to a runner-independent
    # served URL.
    shots_dir = os.path.abspath(runner.screenshot_dir)
    session_folder = os.path.dirname(shots_dir)        # .../live_sessions/<key>
    folder_name = os.path.basename(session_folder)
    os.makedirs(session_folder, exist_ok=True)

    for step in trace.get("steps", []):
        idx = step.get("step_index")
        if idx is not None:
            step["screenshot_url"] = (
                f"/api/live_agent/saved_screenshot/{folder_name}/{idx}"
            )

    trace_path = os.path.join(session_folder, "trace.json")
    with open(trace_path, "w", encoding="utf-8") as f:
        json.dump(trace, f, indent=2)

    return jsonify({
        "status": "stopped",
        "trace": trace,
        # Relative to the task directory: an absolute path told any annotator
        # where admin_api_key.txt lives (GHSA-x77j-jrmr-qphv).
        "trace_path": os.path.relpath(trace_path, _task_dir()),
    })


@live_agent_bp.route("/api/live_agent/screenshot/<session_id>/<int:step>")
@_login_required
def get_screenshot(session_id, step):
    """Serve a screenshot file for a given step."""
    runner, error = _get_runner(session_id)
    if error:
        return error

    steps = runner.steps
    if step < 0 or step >= len(steps):
        return jsonify({"error": f"Step {step} not found"}), 404

    screenshot_path = os.path.abspath(steps[step].screenshot_path)
    if not os.path.isfile(screenshot_path):
        return jsonify({"error": "Screenshot file not found"}), 404

    return send_file(screenshot_path, mimetype="image/png")


@live_agent_bp.route(
    "/api/live_agent/saved_screenshot/<path:session_dir>/<int:step>"
)
@_login_required
def get_saved_screenshot(session_dir, step):
    """Serve a screenshot for an *exported* trace (no live runner needed).

    Reads task_dir/live_sessions/<session_dir>/screenshots/step_NNN.png
    with path-traversal containment, so saved/replayed traces render their
    real screenshots in the static web_agent_trace review display.
    """
    from flask import abort

    task_dir = _task_dir()
    base = os.path.realpath(os.path.join(task_dir, "live_sessions"))
    target = os.path.realpath(
        os.path.join(base, session_dir, "screenshots", f"step_{step:03d}.png")
    )
    if not (target == base or target.startswith(base + os.sep)):
        logger.warning(f"Saved-screenshot path traversal blocked: {session_dir}")
        abort(403)
    if not os.path.isfile(target):
        abort(404)
    return send_file(target, mimetype="image/png")


@live_agent_bp.route("/api/live_agent/state/<session_id>")
@_login_required
def get_state(session_id):
    """Get current session state."""
    runner, error = _get_runner(session_id)
    if error:
        return error

    return jsonify(runner.get_state_summary())


@live_agent_bp.route("/api/live_agent/sessions")
@_login_required
def list_sessions():
    """List live agent sessions: all of them for an admin, otherwise the caller's own."""
    sessions = _get_manager().list_sessions()
    if not _is_admin():
        me = flask_session.get("username")
        sessions = [s for s in sessions if s.get("user_id") == me]
    return jsonify({"sessions": sessions})


def _sse_format(event_type: str, data: dict) -> str:
    """Format an SSE message."""
    return f"event: {event_type}\ndata: {json.dumps(data)}\n\n"

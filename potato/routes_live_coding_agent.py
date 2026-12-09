"""
Live Coding Agent Routes

REST API endpoints for controlling live coding agent sessions.
Mirrors routes_live_agent.py but adapted for coding agents.
"""

import json
import logging
import os
import queue
import time
from functools import wraps

from flask import Blueprint, Response, jsonify, request, stream_with_context
from flask import session as flask_session

from potato.server_utils.public_errors import log_failure
logger = logging.getLogger(__name__)

live_coding_agent_bp = Blueprint("live_coding_agent", __name__)


def _login_required(f):
    """Require an authenticated session.

    These endpoints start, instruct, roll back and stop real coding-agent
    subprocesses, so they are the most consequential surface in the app -- and
    they shipped with no auth at all. The global `before_request` gate cannot
    cover them either: it whitelists the bare "/api/" prefix, so it never runs
    for any route in this blueprint.

    Answers with 401 JSON rather than redirecting to the login page: every
    caller here is XHR, and a 302 to HTML reads as success to a JSON client.
    """
    @wraps(f)
    def decorated(*args, **kwargs):
        if "username" not in flask_session:
            return jsonify({"error": "Authentication required"}), 401
        return f(*args, **kwargs)
    return decorated


def _get_manager():
    from .coding_agent_runner_manager import CodingAgentRunnerManager
    return CodingAgentRunnerManager.get_instance()


def _owned_session(session_id):
    """The session if the caller started it or is an admin, else None.

    Another user's session reads as missing, so its id cannot be probed.
    """
    manager = _get_manager()
    runner = manager.get_session(session_id)
    if runner is None:
        return None
    if manager.get_session_owner(session_id) == flask_session.get("username"):
        return runner
    # A read needs the dashboard permission; driving another user's session
    # (instruct, rollback, replay, switch branch) needs manage_study.
    from .server_utils.admin_permissions import admin_override_allowed
    if admin_override_allowed(request, flask_session):
        return runner
    return None


def _path_part(value) -> str:
    """A request value made safe to use as one directory-name component."""
    import re
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", str(value or ""))
    return cleaned.lstrip(".") or "_"


def _get_config():
    from .server_utils.config_module import config
    return config


@live_coding_agent_bp.route("/api/live_coding_agent/start", methods=["POST"])
@_login_required
def start_session():
    """Start a new coding agent session."""
    from .coding_agent_runner import CodingAgentConfig

    data = request.get_json() or {}
    task_description = data.get("task_description", "")
    instance_id = data.get("instance_id", "")
    # The session's user, never a value from the request: the body field and
    # cookie were the caller's claim, which let one annotator attribute a
    # sandbox run to another.
    user_id = flask_session["username"]

    if not task_description:
        return jsonify({"error": "task_description is required"}), 400
    if instance_id:
        # A session is for an item in the caller's own queue.
        from .server_utils.item_access import refusal_for
        refused = refusal_for(user_id, instance_id)
        if refused is not None:
            return refused

    config = _get_config()
    agent_config = CodingAgentConfig.from_config(config)

    # Deliberately no client config overrides here. The request used to be
    # able to set `backend_type`, `ai_config` and `working_dir`; `working_dir`
    # selects what gets mounted into the sandbox, and `ai_config` carries
    # credentials. Sandbox settings are server-side, from YAML, only.
    if "config" in data:
        logger.warning(
            "Ignoring client-supplied agent config from %s: sandbox and "
            "backend settings come from the server config only.",
            flask_session.get("username", "anonymous"),
        )

    # Set up trace directory
    task_dir = config.get("task_dir", ".")
    trace_dir = os.path.join(
        task_dir, "live_coding_sessions",
        f"{_path_part(user_id)}_{_path_part(instance_id)}_{int(time.time())}",
    )

    manager = _get_manager()
    from .coding_agent_runner_manager import SessionCapacityError
    try:
        runner = manager.create_session(user_id, instance_id, agent_config, trace_dir)
    except SessionCapacityError as e:
        return jsonify({"error": str(e)}), 429

    try:
        runner.start(task_description)
    except Exception:
        return jsonify({"error": log_failure("Starting the coding agent", logger)}), 500

    return jsonify({
        "session_id": runner.session_id,
        "state": runner.state.value,
        "backend": agent_config.backend_type,
    })


@live_coding_agent_bp.route("/api/live_coding_agent/stream/<session_id>")
@_login_required
def stream_events(session_id):
    """SSE event stream for a coding agent session."""
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404

    event_queue = queue.Queue()

    def listener(event_type, data):
        event_queue.put((event_type, data))

    runner.add_listener(listener)

    def generate():
        # Send initial connection event
        yield _sse_event("connected", {
            "session_id": session_id,
            "state": runner.state.value,
            "turns": len(runner.get_structured_turns()),
        })

        try:
            while True:
                try:
                    event_type, data = event_queue.get(timeout=30)
                    yield _sse_event(event_type, data)

                    if event_type in ("complete", "error"):
                        break
                except queue.Empty:
                    # Keepalive
                    yield ": keepalive\n\n"
        finally:
            runner.remove_listener(listener)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@live_coding_agent_bp.route("/api/live_coding_agent/pause/<session_id>", methods=["POST"])
@_login_required
def pause_session(session_id):
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404
    runner.pause()
    return jsonify({"state": runner.state.value})


@live_coding_agent_bp.route("/api/live_coding_agent/resume/<session_id>", methods=["POST"])
@_login_required
def resume_session(session_id):
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404
    runner.resume()
    return jsonify({"state": runner.state.value})


@live_coding_agent_bp.route("/api/live_coding_agent/instruct/<session_id>", methods=["POST"])
@_login_required
def instruct_session(session_id):
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404

    data = request.get_json() or {}
    instruction = data.get("instruction", "")
    if not instruction:
        return jsonify({"error": "instruction is required"}), 400

    try:
        runner.inject_instruction(instruction)
    except RuntimeError as e:
        # A backend that cannot take one now says so (claude_sdk after its
        # Claude Code session has ended) rather than dropping it.
        return jsonify({"error": str(e)}), 409
    return jsonify({"state": runner.state.value, "instruction": instruction})


@live_coding_agent_bp.route("/api/live_coding_agent/checkpoints/<session_id>")
@_login_required
def get_checkpoints(session_id):
    """List all checkpoints for a session."""
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404
    return jsonify({"checkpoints": runner.get_checkpoints()})


@live_coding_agent_bp.route("/api/live_coding_agent/rollback/<session_id>", methods=["POST"])
@_login_required
def rollback_session(session_id):
    """Rollback to a specific step."""
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404

    data = request.get_json() or {}
    step_index = data.get("step_index")
    if step_index is None:
        return jsonify({"error": "step_index is required"}), 400

    success = runner.rollback_to_step(int(step_index))
    return jsonify({
        "success": success,
        "state": runner.state.value,
        "remaining_turns": len(runner.get_structured_turns()),
    })


@live_coding_agent_bp.route("/api/live_coding_agent/diff/<session_id>/<int:step>")
@_login_required
def get_diff(session_id, step):
    """Get diff from a step to current state."""
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404
    diff = runner.get_diff_since_step(step)
    return jsonify({"diff": diff, "step_index": step})


@live_coding_agent_bp.route("/api/live_coding_agent/replay/<session_id>", methods=["POST"])
@_login_required
def replay_session(session_id):
    """Replay from a step with optional new instructions or edited actions."""
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404

    data = request.get_json() or {}
    step_index = data.get("step_index")
    if step_index is None:
        return jsonify({"error": "step_index is required"}), 400

    instructions = data.get("instructions")
    edited_actions = data.get("edited_actions")

    try:
        branch_id = runner.replay_from_step(
            int(step_index),
            instructions=instructions,
            edited_actions=edited_actions,
        )
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 409

    if branch_id:
        return jsonify({
            "success": True,
            "branch_id": branch_id,
            "state": runner.state.value,
        })
    else:
        return jsonify({"error": "Failed to create branch"}), 500


@live_coding_agent_bp.route("/api/live_coding_agent/branches/<session_id>")
@_login_required
def get_branches(session_id):
    """List all branches for a session."""
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404
    return jsonify({"branches": runner.get_branches()})


@live_coding_agent_bp.route("/api/live_coding_agent/switch_branch/<session_id>", methods=["POST"])
@_login_required
def switch_branch(session_id):
    """Switch to a different branch."""
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404

    data = request.get_json() or {}
    branch_id = data.get("branch_id")
    if not branch_id:
        return jsonify({"error": "branch_id is required"}), 400

    success = runner.switch_branch(branch_id)
    return jsonify({
        "success": success,
        "active_branch": branch_id if success else None,
        "turns": len(runner.get_structured_turns()),
    })


@live_coding_agent_bp.route("/api/live_coding_agent/stop/<session_id>", methods=["POST"])
@_login_required
def stop_session(session_id):
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404
    runner.stop()
    return jsonify({
        "state": runner.state.value,
        "trace": runner.get_trace(),
    })


@live_coding_agent_bp.route("/api/live_coding_agent/state/<session_id>")
@_login_required
def get_state(session_id):
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404
    return jsonify(runner.get_state_summary())


@live_coding_agent_bp.route("/api/live_coding_agent/trace/<session_id>")
@_login_required
def get_trace(session_id):
    runner = _owned_session(session_id)
    if not runner:
        return jsonify({"error": "Session not found"}), 404
    return jsonify(runner.get_trace())


@live_coding_agent_bp.route("/api/live_coding_agent/sessions")
@_login_required
def list_sessions():
    sessions = _get_manager().list_sessions()
    me = flask_session.get("username")
    try:
        from .server_utils.rbac import Permission, get_rbac_manager
        is_admin = get_rbac_manager().check(Permission.VIEW_ADMIN_DASHBOARD, request, flask_session)
    except Exception:
        is_admin = False
    if not is_admin:
        sessions = [x for x in sessions if x.get("user_id") == me]
    return jsonify({"sessions": sessions})


def _sse_event(event_type: str, data: dict) -> str:
    """Format a Server-Sent Event."""
    json_data = json.dumps(data, ensure_ascii=False)
    return f"event: {event_type}\ndata: {json_data}\n\n"

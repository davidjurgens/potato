"""
A2A Agent Proxy

Talks to an agent over the Agent2Agent protocol's JSON-RPC binding, with plain
``requests`` (no SDK). Protocol 1.0 by default:

- the Agent Card is read from ``<url>/.well-known/agent-card.json``, and the
  JSON-RPC endpoint is its first ``supportedInterfaces`` entry whose
  ``protocolBinding`` is ``JSONRPC``;
- each message is ``SendMessage`` with ``{"messageId", "role": "ROLE_USER",
  "parts": [{"text": ...}]}``; the reply is a Task or a Message;
- a Task still ``SUBMITTED`` or ``WORKING`` is followed with ``GetTask``
  until it is completed, failed, canceled, rejected, or needs input.

``protocol_version: "0.3"`` speaks the earlier wire format (``message/send``,
``tasks/get``, ``role: "user"``, parts tagged ``kind: "text"``, lowercase
states) for servers that have not moved to 1.0.

Configuration::

    type: a2a
    url: https://agent.internal          # where the Agent Card is served
    # endpoint: https://agent.internal/a2a/v1   # skip the card
    protocol_version: "1.0"              # or "0.3"
    headers: {Authorization: "Bearer ..."}
    poll_interval_seconds: 1

The card names the endpoint, and a card is the agent's to write: an endpoint
on a different origin (scheme, host or port) from ``url`` is refused unless
``allow_cross_host_endpoint: true``, and redirects are not followed, so
neither a card nor a 307 can send Potato's requests (and its headers)
somewhere else.

Turns of one conversation share the task's ``contextId``, and a follow-up to
a task waiting for input carries its ``taskId``. ``outputs["a2a"]`` records
the task id, context id and final state; a task left needing input is an
answer (the state says so), a failed or rejected one is an error.
"""

import logging
import time
import uuid
from urllib.parse import urlparse

import requests

from .base import AgentMessage, AgentProxyFactory, AgentResponse, BaseAgentProxy

logger = logging.getLogger(__name__)

#: Wire format per protocol version.
_PROTOCOLS = {
    "1.0": {"send": "SendMessage", "get": "GetTask", "role": "ROLE_USER",
            "card": "/.well-known/agent-card.json",
            "terminal": {"TASK_STATE_COMPLETED": "completed", "TASK_STATE_FAILED": "failed",
                         "TASK_STATE_CANCELED": "canceled", "TASK_STATE_REJECTED": "rejected",
                         "TASK_STATE_INPUT_REQUIRED": "input-required",
                         "TASK_STATE_AUTH_REQUIRED": "auth-required"}},
    "0.3": {"send": "message/send", "get": "tasks/get", "role": "user",
            "card": "/.well-known/agent-card.json",
            "terminal": {s: s for s in ("completed", "failed", "canceled", "rejected",
                                        "input-required", "auth-required")}},
}
_FAILED = {"failed", "canceled", "rejected", "auth-required"}


class A2AProxy(BaseAgentProxy):
    """An agent reached over A2A JSON-RPC."""

    proxy_type = "a2a"

    def _initialize(self):
        self.url = self.config.get("url")
        self.endpoint = self.config.get("endpoint")
        if not (self.url or self.endpoint):
            raise ValueError("an a2a agent needs url (its Agent Card's host) or endpoint")
        version = str(self.config.get("protocol_version", "1.0"))
        if version not in _PROTOCOLS:
            raise ValueError(f"a2a protocol_version must be one of {', '.join(_PROTOCOLS)}")
        self.version = version
        self.wire = _PROTOCOLS[version]
        self.headers = dict(self.config.get("headers") or {})
        self.timeout = float(self.config.get("sandbox", {}).get("request_timeout_seconds", 60))
        self.poll_interval = float(self.config.get("poll_interval_seconds", 1.0))
        self.cross_host = bool(self.config.get("allow_cross_host_endpoint", False))
        self._card_endpoint = None

    # ----- endpoint ----------------------------------------------------------

    def _resolve_endpoint(self, headers) -> str:
        if self.endpoint:
            return self.endpoint
        if self._card_endpoint:
            return self._card_endpoint
        card_url = self.url.rstrip("/") + self.wire["card"]
        resp = requests.get(card_url, headers=headers, timeout=self.timeout,
                            allow_redirects=False)
        _refuse_redirect(resp)
        resp.raise_for_status()
        card = resp.json()
        endpoint = None
        for iface in card.get("supportedInterfaces") or []:
            if isinstance(iface, dict) and str(iface.get("protocolBinding", "")).upper() == "JSONRPC":
                endpoint = iface.get("url")
                break
        endpoint = endpoint or card.get("url")  # 0.3 cards name it at the top level
        if not endpoint:
            raise ValueError("the Agent Card names no JSON-RPC endpoint")
        if not self.cross_host and _origin(endpoint) != _origin(self.url):
            raise ValueError(f"the Agent Card's endpoint {_show(endpoint)} has another "
                             f"scheme, host or port than {_show(self.url)}; set "
                             f"allow_cross_host_endpoint to allow it")
        self._card_endpoint = endpoint
        return endpoint

    # ----- conversation ----------------------------------------------------------

    def start_session(self, task_description: str) -> dict:
        return {"context_id": None, "task_id": None}

    def _rpc(self, endpoint, method, params, headers):
        body = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method, "params": params}
        resp = requests.post(endpoint, json=body, headers=headers, timeout=self.timeout,
                             allow_redirects=False)
        _refuse_redirect(resp)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("the agent's reply is not a JSON-RPC response")
        if data.get("error"):
            err = data["error"]
            raise _RpcError(f"{err.get('code')}: {err.get('message')}")
        return data.get("result")

    def _message(self, text, session_context):
        msg = {"messageId": str(uuid.uuid4()), "role": self.wire["role"]}
        msg["parts"] = ([{"kind": "text", "text": text}] if self.version == "0.3"
                        else [{"text": text}])
        if self.version == "0.3":
            msg["kind"] = "message"
        if session_context.get("context_id"):
            msg["contextId"] = session_context["context_id"]
        if session_context.get("task_id"):
            msg["taskId"] = session_context["task_id"]
        return msg

    def _unwrap(self, result):
        """``(task, message)`` from a send result, one of them None."""
        if not isinstance(result, dict):
            raise ValueError("the agent's result is not an object")
        if self.version == "1.0":  # SendMessageResponse: exactly one of task, message
            if not isinstance(result.get("task") or result.get("message"), dict):
                raise ValueError("the result holds neither a task nor a message")
            return result.get("task"), result.get("message")
        if result.get("kind") == "task" or "status" in result:  # 0.3: the object itself
            return result, None
        return None, result

    def send_message(self, message: str, session_context: dict) -> AgentResponse:
        headers = {"Content-Type": "application/json", "A2A-Version": self.version,
                   **self.headers, **(session_context.get("headers") or {})}
        try:
            endpoint = self._resolve_endpoint(headers)
            result = self._rpc(endpoint, self.wire["send"],
                               {"message": self._message(message, session_context)}, headers)
            task, reply = self._unwrap(result)
            deadline = time.monotonic() + self.timeout
            while task is not None and self._state(task) is None:
                if time.monotonic() > deadline:
                    return _error("The A2A task did not finish in time.", "timeout")
                time.sleep(self.poll_interval)
                task = self._rpc(endpoint, self.wire["get"], {"id": task["id"]}, headers)
        except requests.Timeout:
            return _error("The A2A agent did not answer in time.", "timeout")
        except requests.RequestException as e:
            logger.error("A2A request failed", exc_info=True)
            status = getattr(getattr(e, "response", None), "status_code", None)
            out = _error(f"The A2A agent could not be reached ({type(e).__name__}).",
                         type(e).__name__)
            if status:
                out.message.metadata["status"] = status
            return out
        except (_RpcError, ValueError, KeyError, TypeError) as e:
            return _error(f"The A2A agent's reply could not be used ({e}).", "protocol_error")

        if task is None:
            text = _text((reply or {}).get("parts"))
            return AgentResponse(message=AgentMessage(
                role="agent", content=text, metadata={"response": {"message": reply}}))
        state = self._state(task)
        session_context["context_id"] = task.get("contextId") or session_context.get("context_id")
        # A task waiting for input takes the next turn; a finished one does not.
        session_context["task_id"] = task.get("id") if state == "input-required" else None
        status_message = (task.get("status") or {}).get("message") or {}
        text = "\n".join(t for t in (_text(a.get("parts")) for a in task.get("artifacts") or []
                                     if isinstance(a, dict)) if t)
        text = text or _text(status_message.get("parts"))
        info = {"task_id": task.get("id"), "context_id": task.get("contextId"), "state": state}
        if state in _FAILED:
            return _error(f"The A2A task ended {state}: {text[:300]}", f"task_{state}")
        return AgentResponse(message=AgentMessage(
            role="agent", content=text,
            metadata={"response": {"task": task, "a2a": info}, "a2a": info}))

    def _state(self, task):
        """The task's state if it is final or waiting, else None (keep polling)."""
        raw = (task.get("status") or {}).get("state")
        return self.wire["terminal"].get(raw)


class _RpcError(Exception):
    pass


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin(url):
    """``(scheme, host, port)``: what must match for an endpoint to be the
    configured agent's. Host alone let a card point at any port on the
    agent's machine (often localhost)."""
    parts = urlparse(url)
    scheme = (parts.scheme or "").lower()
    try:
        port = parts.port or _DEFAULT_PORTS.get(scheme)
    except ValueError:
        port = None
    return scheme, (parts.hostname or "").lower(), port


def _show(url):
    scheme, host, port = _origin(url)
    return f"{scheme}://{host}:{port}"


def _refuse_redirect(resp):
    """Redirects are not followed: a 307 replays the POST, configured headers
    and all, to wherever the agent points, past the endpoint check."""
    if 300 <= resp.status_code < 400:
        target = urlparse(resp.headers.get("Location", "")).hostname or "?"
        raise _RpcError(f"the agent redirected to {target}; redirects are not followed")


def _text(parts) -> str:
    out = []
    for part in parts or []:
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            out.append(part["text"])
    return "\n".join(out)


def _error(content: str, name: str) -> AgentResponse:
    return AgentResponse(message=AgentMessage(role="error", content=content), error=name)


AgentProxyFactory.register("a2a", A2AProxy)

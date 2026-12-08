"""
Generic HTTP Agent Proxy

POSTs to any REST endpoint with configurable field mapping.
Supports sending full conversation history and custom headers.

Configuration:
    agent_proxy:
      type: http
      url: "http://localhost:8080/chat"
      headers:
        Authorization: "Bearer YOUR_KEY"
      message_key: "message"        # key in request body for user message
      response_key: "response"      # key in response JSON for agent reply
      session_id_key: "session_id"  # key in request/response for session tracking
      send_history: false           # whether to send full conversation history
      history_key: "messages"       # key for history array in request body
"""

import json
import logging
import uuid
from urllib.parse import urlparse

import requests

from .base import BaseAgentProxy, AgentMessage, AgentResponse, AgentProxyFactory

logger = logging.getLogger(__name__)


class GenericHTTPProxy(BaseAgentProxy):
    """Generic REST API proxy with configurable field mapping."""

    proxy_type = "http"

    def _initialize(self):
        self.url = self.config.get("url")
        if not self.url:
            raise ValueError("http proxy requires 'url' in agent_proxy config")

        self.headers = self.config.get("headers", {})
        self.message_key = self.config.get("message_key", "message")
        self.response_key = self.config.get("response_key", "response")
        self.session_id_key = self.config.get("session_id_key", "session_id")
        self.send_history = self.config.get("send_history", False)
        self.history_key = self.config.get("history_key", "messages")
        self.timeout = self.config.get("sandbox", {}).get(
            "request_timeout_seconds", 60
        )

    def start_session(self, task_description: str) -> dict:
        return {
            "session_id": str(uuid.uuid4()),
            "task_description": task_description,
            "history": [],
        }

    def send_message(self, message: str, session_context: dict) -> AgentResponse:
        payload = {
            self.message_key: message,
            self.session_id_key: session_context["session_id"],
        }

        if self.send_history:
            payload[self.history_key] = session_context.get("history", [])

        try:
            # Per-call headers (an experiment's trace context) go on top of
            # the configured ones.
            resp = requests.post(
                self.url,
                json=payload,
                headers={**self.headers, **(session_context.get("headers") or {})},
                timeout=self.timeout,
                # A 307 would replay the POST, headers and all, to wherever
                # the agent points; requests strips only Authorization.
                allow_redirects=False,
            )
            if 300 <= resp.status_code < 400:
                target = urlparse(resp.headers.get("Location", "")).hostname or "?"
                logger.error("HTTP agent redirected to %s; not followed", target)
                return AgentResponse(
                    message=AgentMessage(
                        role="error",
                        content=f"The agent redirected elsewhere ({target}); "
                                f"redirects are not followed.",
                        metadata={"status": resp.status_code}),
                    error="redirect",
                )
            resp.raise_for_status()
            data = resp.json()

            # An agent may reply with a bare JSON string (or list) rather
            # than an object; .get() on it raised AttributeError, which no
            # caller expected.
            if isinstance(data, dict):
                response_text = data.get(self.response_key, "")
            else:
                response_text = data if isinstance(data, str) else json.dumps(data)

            # Update history
            session_context.setdefault("history", []).append(
                {"role": "user", "content": message}
            )
            session_context["history"].append(
                {"role": "agent", "content": response_text}
            )

            return AgentResponse(
                message=AgentMessage(role="agent", content=str(response_text),
                                     metadata={"response": data})
            )

        except requests.Timeout:
            return AgentResponse(
                message=AgentMessage(role="error", content="Agent request timed out."),
                error="timeout",
            )
        except requests.RequestException as e:
            # The exception text names the agent's host and port, which the
            # annotator's page has no use for; it stays in the log.
            logger.error("HTTP proxy request failed", exc_info=True)
            status = getattr(getattr(e, "response", None), "status_code", None)
            return AgentResponse(
                message=AgentMessage(
                    role="error",
                    content=f"The agent could not be reached ({type(e).__name__}).",
                    metadata={"status": status} if status else {},
                ),
                error=type(e).__name__,
            )


# Register with factory
AgentProxyFactory.register("http", GenericHTTPProxy)

"""
Network egress guard for the server-side headless browser.

The live agent drives a Chromium instance on the server, pointed at a URL an
annotator supplies, and lets a language model click and navigate from there.
Checking only the URL the annotator typed leaves every other request the
browser makes unchecked:

- a public page that answers 302 to ``http://169.254.169.254/``: Playwright's
  request interception is not called for redirect hops;
- ``<iframe src="http://127.0.0.1:8080/">``, ``fetch()`` and WebSockets from a
  page's own scripts;
- a link the agent clicks, or a navigate action a page talked it into;
- a host name that resolves to a public address when it is checked and to
  127.0.0.1 when the browser connects (DNS rebinding).

So the browser is launched with every request routed through this proxy. It
listens on loopback, resolves each destination once with
``url_guard.resolve_public_addresses`` (the rules the media and web proxies
use), refuses private, loopback, link-local and metadata addresses, and
connects to the address it checked rather than resolving the name again.
Each redirect hop arrives here as a new request and is checked again.

``file://`` URLs never reach a proxy. ``check_navigation_url`` refuses every
scheme but http and https for the URLs the session navigates to itself, and
Chromium refuses to load a local file from a web page.
"""

import logging
import select
import socket
import socketserver
import threading
from collections import deque
from typing import Iterable, List, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

from potato.server_utils.url_guard import (
    URLNotAllowed,
    resolve_public_addresses,
    validate_url,
)

logger = logging.getLogger(__name__)

ALLOWED_NAVIGATION_SCHEMES = ("http", "https")
MAX_HEAD_BYTES = 64 * 1024
CONNECT_TIMEOUT = 10
IDLE_TIMEOUT = 120

# Headers that describe the hop to the proxy, not the request.
_HOP_HEADERS = (
    b"proxy-connection:", b"proxy-authorization:", b"connection:", b"keep-alive:",
)


def check_navigation_url(url: str, allowlist: Optional[Iterable[str]] = None) -> None:
    """Raise URLNotAllowed unless ``url`` is a public http(s) URL.

    Used before ``page.goto`` so a refused URL fails with a reason, rather than
    as a browser error page produced by the proxy refusing it. The proxy is
    still what enforces the rule.
    """
    scheme = urlsplit(url or "").scheme.lower()
    if scheme not in ALLOWED_NAVIGATION_SCHEMES:
        raise URLNotAllowed(
            "scheme %r is not allowed; only http and https are" % scheme
        )
    validate_url(url, allowlist=list(allowlist or []))


def _split_host_port(authority: str, default_port: int) -> Tuple[str, int]:
    """Split ``host:port`` or ``[v6]:port`` from a CONNECT target."""
    parts = urlsplit("//" + authority)
    host = parts.hostname
    if not host:
        raise URLNotAllowed("no host in %r" % authority)
    try:
        port = parts.port or default_port
    except ValueError:
        raise URLNotAllowed("bad port in %r" % authority)
    return host, port


class _EgressServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, guard: "EgressProxy"):
        self.guard = guard
        super().__init__(("127.0.0.1", 0), _EgressHandler)


class _EgressHandler(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        client.settimeout(IDLE_TIMEOUT)
        try:
            head, rest = self._read_head(client)
        except (OSError, ValueError):
            return
        if head is None:
            return

        lines = head.split(b"\r\n")
        try:
            method, target, version = lines[0].decode("latin-1").split(" ", 2)
        except ValueError:
            self._refuse(client, 400, "malformed request line")
            return

        guard = self.server.guard
        try:
            if method.upper() == "CONNECT":
                host, port = _split_host_port(target, 443)
                upstream = guard.open_connection(host, port)
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                first = rest
            else:
                headers = [
                    h for h in lines[1:]
                    if h and not h.lower().startswith(_HOP_HEADERS)
                ]
                body_length = _request_body_length(headers)
                parts = urlsplit(target)
                if parts.scheme.lower() != "http" or not parts.hostname:
                    raise URLNotAllowed("not an absolute http URL: %r" % target[:200])
                try:
                    port = parts.port or 80
                except ValueError:
                    raise URLNotAllowed("bad port in %r" % target[:200])
                upstream = guard.open_connection(parts.hostname, port)
                path = urlunsplit(("", "", parts.path or "/", parts.query, ""))
                first = (
                    ("%s %s %s\r\n" % (method, path, version)).encode("latin-1")
                    + b"".join(h + b"\r\n" for h in headers)
                    + b"Connection: close\r\n\r\n"
                    + rest
                )
        except _UnsupportedBody as e:
            self._refuse(client, 411, str(e))
            return
        except URLNotAllowed as e:
            guard.record_refusal(target, str(e))
            self._refuse(client, 403, "Blocked by Potato: %s" % e)
            return
        except OSError as e:
            self._refuse(client, 502, "Could not connect: %s" % e)
            return

        try:
            if method.upper() == "CONNECT":
                if first:
                    upstream.sendall(first)
                _splice(client, upstream)
            else:
                _relay_one_request(client, upstream, first, body_length)
        except (OSError, ValueError):
            pass
        finally:
            upstream.close()

    @staticmethod
    def _read_head(sock):
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(8192)
            if not chunk:
                return None, b""
            buf += chunk
            if len(buf) > MAX_HEAD_BYTES:
                raise ValueError("request head too large")
        head, _, rest = buf.partition(b"\r\n\r\n")
        return head, rest

    @staticmethod
    def _refuse(sock, status: int, message: str):
        reason = {400: "Bad Request", 403: "Forbidden", 411: "Length Required",
                  502: "Bad Gateway"}[status]
        body = message.encode("utf-8", "replace")
        try:
            sock.sendall(
                ("HTTP/1.1 %d %s\r\nContent-Type: text/plain; charset=utf-8\r\n"
                 "Content-Length: %d\r\nConnection: close\r\n\r\n"
                 % (status, reason, len(body))).encode("latin-1") + body
            )
        except OSError:
            pass


class _UnsupportedBody(Exception):
    """A plain-http request body the proxy cannot delimit."""


def _request_body_length(headers) -> int:
    """The request body's length from its headers.

    The proxy relays exactly one request per plain-http connection, so it has
    to know where the body ends. Browsers send Content-Length on HTTP/1.1
    uploads; a chunked body is refused rather than guessed at.
    """
    length = 0
    for h in headers:
        name, _, value = h.partition(b":")
        name = name.strip().lower()
        if name == b"transfer-encoding":
            raise _UnsupportedBody("chunked request bodies are not supported")
        if name == b"content-length":
            try:
                length = int(value.strip())
            except ValueError:
                raise _UnsupportedBody("bad Content-Length")
            if length < 0:
                raise _UnsupportedBody("bad Content-Length")
    return length


def _close_response_head(head: bytes) -> bytes:
    """``head`` with its connection headers replaced by Connection: close."""
    lines = head.split(b"\r\n")
    kept = [lines[0]] + [
        h for h in lines[1:] if h and not h.lower().startswith(_HOP_HEADERS)
    ]
    return b"\r\n".join(kept) + b"\r\nConnection: close\r\n\r\n"


def _relay_one_request(client: socket.socket, upstream: socket.socket,
                       request_head: bytes, body_length: int) -> None:
    """Send one plain-http request upstream and its response back, then stop.

    Only the request line that was checked may reach this upstream. Relaying
    raw bytes after it would carry a second request on the same client
    connection to the first request's host unchecked (keep-alive), so
    anything the client sends past the declared body ends the connection,
    and the response is marked Connection: close so the client does not try.
    """
    # request_head already holds the head plus whatever body bytes arrived
    # with it; send the rest of the body, and nothing beyond it.
    head_end = request_head.index(b"\r\n\r\n") + 4
    sent_body = request_head[head_end:head_end + body_length]
    upstream.sendall(request_head[:head_end] + sent_body)
    remaining = body_length - len(sent_body)
    while remaining > 0:
        chunk = client.recv(min(65536, remaining))
        if not chunk:
            return
        upstream.sendall(chunk)
        remaining -= len(chunk)

    # Response heads: rewrite the connection headers of each one, including
    # interim 1xx heads (103 Early Hints) before the final response's.
    buf = b""
    while True:
        while b"\r\n\r\n" not in buf:
            # Watch the client too: a browser that gives up (an aborted
            # fetch) must free this thread, not leave it waiting the idle
            # timeout on an upstream that never answers.
            readable, _, _ = select.select([upstream, client], [], [], IDLE_TIMEOUT)
            if not readable or client in readable:
                return
            chunk = upstream.recv(65536)
            if not chunk:
                if buf:
                    client.sendall(buf)
                return
            buf += chunk
            if len(buf) > MAX_HEAD_BYTES:
                raise ValueError("response head too large")
        head, _, buf = buf.partition(b"\r\n\r\n")
        client.sendall(_close_response_head(head))
        status = head.split(b" ", 2)[1:2]
        if not (status and status[0].startswith(b"1") and status[0] != b"101"):
            break
    if buf:
        client.sendall(buf)

    # Response body: upstream -> client until either side closes. Anything
    # from the client now is a second request (not relayed) or its EOF, and
    # Chromium does not half-close HTTP/1.1, so either one ends the relay.
    # Waiting on after the client has gone would hold this thread for the
    # idle timeout against an upstream that ignores Connection: close.
    while True:
        readable, _, _ = select.select([upstream, client], [], [], IDLE_TIMEOUT)
        if not readable or client in readable:
            return
        data = upstream.recv(65536)
        if not data:
            return
        client.sendall(data)


def _splice(a: socket.socket, b: socket.socket) -> None:
    """Copy bytes both ways until either side closes or the tunnel idles.

    Either side's EOF ends the tunnel. Waiting for the other side as well
    keeps this thread alive for the idle timeout whenever the peer holds its
    socket open, and a page can open tunnels faster than they time out.
    """
    peers = {a: b, b: a}
    while True:
        readable, _, _ = select.select([a, b], [], [], IDLE_TIMEOUT)
        if not readable:
            return  # idle
        for src in readable:
            try:
                data = src.recv(65536)
            except OSError:
                data = b""
            if not data:
                return
            peers[src].sendall(data)


class EgressProxy:
    """A loopback HTTP proxy that only connects to public addresses.

    ``allowlist`` names hosts an operator has decided the browser may reach
    whatever they resolve to (an intranet site under evaluation, say). Matching
    is on the exact host name, as in ``url_guard.validate_url``.
    """

    def __init__(self, allowlist: Optional[Iterable[str]] = None):
        self.allowlist = {h.lower() for h in (allowlist or []) if h}
        self.refusals: deque = deque(maxlen=50)
        self._server: Optional[_EgressServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def server_url(self) -> str:
        if not self._server:
            raise RuntimeError("egress proxy is not running")
        return "http://127.0.0.1:%d" % self._server.server_address[1]

    def start(self) -> str:
        if self._server is None:
            self._server = _EgressServer(self)
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                name="browser-egress-proxy",
                daemon=True,
            )
            self._thread.start()
        return self.server_url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
            self._thread = None

    def record_refusal(self, target: str, reason: str) -> None:
        logger.warning("Headless browser request refused: %s (%s)", target[:200], reason)
        self.refusals.append({"target": target[:200], "reason": reason})

    def _addresses(self, host: str, port: int) -> List[Tuple[int, str]]:
        if host.lower() in self.allowlist:
            infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
            return [(family, sockaddr[0]) for family, _t, _p, _c, sockaddr in infos]
        return resolve_public_addresses(host, port)

    def open_connection(self, host: str, port: int) -> socket.socket:
        """Connect to ``host``'s checked address, or raise URLNotAllowed."""
        last_error: Optional[OSError] = None
        # IPv4 first: a server with a broken IPv6 route would otherwise spend
        # the whole connect timeout on each v6 address before trying v4.
        # Chromium races the two itself, but behind a proxy it cannot.
        addresses = sorted(self._addresses(host, port),
                           key=lambda fa: fa[0] != socket.AF_INET)
        for family, addr in addresses:
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.settimeout(CONNECT_TIMEOUT)
            try:
                sock.connect((addr, port))
            except OSError as e:
                sock.close()
                last_error = e
                continue
            sock.settimeout(IDLE_TIMEOUT)
            return sock
        raise last_error or OSError("no address to connect to for %s" % host)

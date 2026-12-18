"""
Shared SSRF guard for server-side fetches of a caller-supplied URL.

Three separate URL validators existed before this module and none of them was
shared: one in ``data_sources/sources/url_source.py``, one in ``web_proxy.py``,
and a bare scheme check in the audio proxy. They disagreed about which addresses
were dangerous, and the weakest of them decided what the most exposed endpoint
allowed.

What this adds over the strongest of the three:

- **Fails closed.** ``web_proxy`` allowed a host it could not resolve, on the
  reasoning that the fetch would fail anyway. It does not: a name that fails to
  resolve once can resolve on the retry, and "the request will fail" is not a
  property the validator can assert about someone else's DNS.
- **Pins the address it validated.** Checking a hostname and then handing the
  hostname to ``requests`` re-resolves it, so a name that answered with a public
  address during the check can answer with 127.0.0.1 microseconds later. The
  fetch connects to the address that passed.
- **Re-validates redirects.** A public URL that 302s to the metadata service
  defeats any check that only looks at the URL the caller supplied.
- **Caps the response.** Reading an endless stream into memory is a denial of
  service whoever the upstream is.
- **Refuses URLs the two parsers read differently.** The check reads the host
  with ``urllib.parse``; ``requests`` connects with urllib3. They split the
  authority at different characters, so ``http://127.0.0.1\\@public.example/``
  names ``public.example`` to the check and ``127.0.0.1`` to the connection.
  A URL is fetched only when both name the same host and port.
"""

import ipaddress
import logging
import socket
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 15
DEFAULT_MAX_BYTES = 50 * 1024 * 1024
MAX_REDIRECTS = 5

# Checked in addition to the ipaddress module's own classifications. The
# module does not consider these special, and both are routinely reachable
# from a cloud instance.
EXTRA_BLOCKED = (
    ipaddress.ip_network("169.254.0.0/16"),   # link-local, incl. 169.254.169.254
    ipaddress.ip_network("100.64.0.0/10"),    # CGNAT
    ipaddress.ip_network("fd00::/8"),         # unique local
    ipaddress.ip_network("fe80::/10"),        # link-local v6
    ipaddress.ip_network("::ffff:0:0/96"),    # v4-mapped v6, e.g. ::ffff:127.0.0.1
)


class URLNotAllowed(Exception):
    """The URL is not safe to fetch server-side."""


def _ip_is_blocked(ip_str: str) -> Optional[str]:
    """Why this address is not allowed, or None when it is fine."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return "not a valid IP address"

    # A v4-mapped v6 address carries a v4 address that must be judged on its
    # own terms; ::ffff:127.0.0.1 is loopback however it is spelled.
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    # 6to4 (2002::/16) and Teredo (2001::/32) carry a v4 address, and a host
    # that routes them reaches it: 2002:7f00:1:: is 127.0.0.1. Both are
    # refused whole, whatever they embed. Python's own answer differs by patch
    # release (3.11.10 and 3.12.4 began counting 2002::/16 as private), and
    # both mechanisms are deprecated, so no real endpoint needs them.
    if getattr(ip, "sixtofour", None) is not None:
        return "6to4 address (%s embedded)" % ip.sixtofour
    if getattr(ip, "teredo", None) is not None:
        return "Teredo address"
    if ip.version == 6 and ip in ipaddress.ip_network("fec0::/10"):
        # Deprecated site-local, still routed inside some networks.
        return "site-local address"

    if ip.is_loopback:
        return "loopback address"
    if ip.is_private:
        return "private address"
    if ip.is_link_local:
        return "link-local address"
    if ip.is_reserved:
        return "reserved address"
    if ip.is_multicast:
        return "multicast address"
    if ip.is_unspecified:
        return "unspecified address"
    for net in EXTRA_BLOCKED:
        if ip in net:
            return "address in blocked range %s" % net
    return None


def resolve_public_addresses(hostname: str, port: int) -> List[Tuple[int, str]]:
    """Resolve ``hostname`` and return its (family, address) pairs.

    Raises URLNotAllowed if the name does not resolve, or if *any* address it
    resolves to is blocked. Rejecting on any rather than all is deliberate: a
    name with one public and one loopback address is a rebinding primitive, not
    a host with a fallback.
    """
    try:
        infos = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        # Fail closed. The previous implementation allowed this case.
        raise URLNotAllowed("could not resolve host %r: %s" % (hostname, e))

    if not infos:
        raise URLNotAllowed("host %r resolved to no addresses" % hostname)

    resolved = []
    for family, _type, _proto, _canon, sockaddr in infos:
        addr = sockaddr[0]
        reason = _ip_is_blocked(addr)
        if reason:
            raise URLNotAllowed(
                "host %r resolves to %s (%s)" % (hostname, addr, reason)
            )
        resolved.append((family, addr))
    return resolved


def _parsers_agree(url: str, parsed) -> None:
    """Raise URLNotAllowed unless urllib3 reads the same host and port.

    Pinning hides the disagreement for a host that resolves, because the
    pinned URL is rebuilt from ``parsed``. An allowlisted host is not pinned,
    so ``requests`` gets the caller's string and connects wherever urllib3
    says it points.
    """
    if "\\" in parsed.netloc:
        raise URLNotAllowed("backslash in the URL authority")
    try:
        from urllib3.util import parse_url
        client = parse_url(url)
        # urllib3 normalizes a host (punycode for an IDN name, lower case), so
        # compare against its reading of the host the check saw, rebuilt
        # cleanly, rather than against the string urlparse returned.
        expected = parse_url("%s://%s/" % (parsed.scheme, _host_header(parsed)))
    except Exception as e:
        raise URLNotAllowed("could not parse URL: %s" % e)
    if (client.host, client.port) != (expected.host, expected.port):
        raise URLNotAllowed(
            "URL is ambiguous: its host reads as %r to the check and %r to "
            "the connection" % (expected.host, client.host)
        )


def _host_header(parsed) -> str:
    """The Host header for ``parsed``: hostname and explicit port only.

    ``netloc`` can carry userinfo, which does not belong upstream.
    """
    host = parsed.hostname
    if ":" in host:
        host = "[%s]" % host
    if parsed.port:
        host += ":%d" % parsed.port
    return host


def validate_url(url: str, allowlist: Optional[List[str]] = None,
                 allow_private: bool = False):
    """Check a caller-supplied URL, returning (parsed, resolved_addresses).

    ``allowlist`` names hosts an operator has decided are fine regardless --
    an internal media server, typically. Matching is on exact hostname.
    ``allow_private`` skips the address check for every host; it is for a
    URL the operator configured and explicitly opted out for, never for one
    that reaches the server from a request.
    """
    if not url or not isinstance(url, str):
        raise URLNotAllowed("no URL supplied")

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise URLNotAllowed(
            "scheme %r is not allowed; only http and https are" % parsed.scheme
        )
    hostname = parsed.hostname
    if not hostname:
        raise URLNotAllowed("URL has no host")
    _parsers_agree(url, parsed)

    if allowlist and hostname in allowlist:
        logger.debug("Host %s is allowlisted", hostname)
        return parsed, []
    if allow_private:
        return parsed, []

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return parsed, resolve_public_addresses(hostname, port)


#: Request headers that still go out after a redirect to another origin. The
#: rest are dropped there: a caller's ``Authorization`` or ``X-Api-Key`` was
#: meant for the host it named, and a redirect is that host's say-so, not the
#: caller's. Header names are arbitrary, so this lists what is safe to keep
#: rather than what is secret.
CROSS_ORIGIN_SAFE_HEADERS = frozenset(
    h.lower() for h in (
        "User-Agent", "Accept", "Accept-Language", "Accept-Encoding", "Range",
    )
)


def _origin(parsed) -> Tuple[str, str, int]:
    """(scheme, host, port) of a parsed URL, with the scheme's default port."""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return parsed.scheme, (parsed.hostname or "").lower(), port


def _headers_for_hop(headers: Optional[dict], same_origin: bool) -> dict:
    if same_origin:
        return dict(headers or {})
    return {k: v for k, v in (headers or {}).items()
            if k.lower() in CROSS_ORIGIN_SAFE_HEADERS}


#: The caller's `on_socket` for a fetch running on this thread (see fetch).
_SOCKET_WATCH = threading.local()
_WATCHED_POOLS: Dict[str, Any] = {}


def _watched_pool_classes() -> Dict[str, Any]:
    """urllib3 pool classes whose connections report each new socket to the
    fetch running on their thread, before any TLS handshake."""
    if _WATCHED_POOLS:
        return _WATCHED_POOLS
    from urllib3.connection import HTTPConnection, HTTPSConnection
    from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

    def watched(conn_cls):
        class Watched(conn_cls):
            def _new_conn(self):
                sock = super()._new_conn()
                report = getattr(_SOCKET_WATCH, "on_socket", None)
                if report is not None:
                    report(sock)
                return sock
        return Watched

    class WatchedHTTPPool(HTTPConnectionPool):
        ConnectionCls = watched(HTTPConnection)

    class WatchedHTTPSPool(HTTPSConnectionPool):
        ConnectionCls = watched(HTTPSConnection)

    _WATCHED_POOLS.update({"http": WatchedHTTPPool, "https": WatchedHTTPSPool})
    return _WATCHED_POOLS


def _watched_adapter(hostname: Optional[str] = None):
    """A requests adapter whose sockets are reported to `on_socket`. With
    `hostname`, it is the https adapter for a pinned IP: urllib3 takes SNI
    and the name to verify from the URL unless told otherwise, so a pinned
    fetch used to send no SNI (servers that need it fail the handshake,
    which is most CDNs) and ran with verification off."""
    from requests.adapters import HTTPAdapter

    class Adapter(HTTPAdapter):
        def init_poolmanager(self, *args, **kwargs):
            if hostname:
                kwargs["server_hostname"] = hostname
                kwargs["assert_hostname"] = hostname
            super().init_poolmanager(*args, **kwargs)
            try:
                self.poolmanager.pool_classes_by_scheme = dict(_watched_pool_classes())
            except Exception:  # noqa: BLE001 - an unwatched fetch still works
                pass

    return Adapter()


def _pinned_host_adapter(hostname: str):
    return _watched_adapter(hostname)


def fetch(url: str, *, headers: Optional[dict] = None,
          timeout: int = DEFAULT_TIMEOUT,
          max_bytes: int = DEFAULT_MAX_BYTES,
          allowlist: Optional[List[str]] = None,
          stream: bool = False,
          method: str = "GET",
          on_socket: Optional[Callable[[Any], None]] = None,
          allow_private: bool = False,
          only_hosts: Optional[List[str]] = None):
    """Fetch ``url`` with SSRF protection, following redirects safely.

    Returns the ``requests`` response. Redirects are followed one hop at a time
    with every hop re-validated, because the caller's URL being safe says
    nothing about where it points.

    ``headers`` go to the origin (scheme, host, port) of ``url`` only. A hop
    to any other origin gets the ones in ``CROSS_ORIGIN_SAFE_HEADERS`` and
    nothing else, so a credential header is not handed to wherever the
    first host redirects.

    ``only_hosts``, when given, refuses any hop whose host is not in it,
    before that hop is requested. ``allow_private`` is passed to
    ``validate_url``.

    ``on_socket`` is called with each socket as it is opened, so a caller
    enforcing a deadline can shut it down even before the headers arrive.

    ``response.url`` is the final URL by hostname, not the pinned address the
    connection used, so a caller can resolve the page's relative links
    against it. Userinfo in the URL is dropped and never sent.
    """
    import requests

    current = url
    first_origin = None
    for hop in range(MAX_REDIRECTS + 1):
        if only_hosts is not None:
            host = (urlparse(current).hostname or "").lower()
            if host not in {h.lower() for h in only_hosts}:
                raise URLNotAllowed("host %r is not in the allowed hosts" % host)
        parsed, addresses = validate_url(current, allowlist=allowlist,
                                         allow_private=allow_private)
        if first_origin is None:
            first_origin = _origin(parsed)

        # Connect to the address that passed validation rather than letting
        # requests re-resolve the name. The Host header keeps virtual hosting
        # working; for https the adapter sends the hostname as SNI and checks
        # the certificate against it, since the URL itself now holds an IP.
        # The URL without any user:password@ part. A pinned fetch never sent
        # it, an allowlisted one sent it as Basic auth, and either way it
        # ended up in response.url and so in every link a caller rewrote.
        current = urlunparse(parsed._replace(netloc=_host_header(parsed)))
        request_headers = _headers_for_hop(headers, _origin(parsed) == first_origin)
        session = requests.Session()
        if on_socket is not None:
            session.mount("http://", _watched_adapter())
            session.mount("https://", _watched_adapter())
        if addresses:
            family, addr = addresses[0]
            netloc_host = "[%s]" % addr if family == socket.AF_INET6 else addr
            if parsed.port:
                netloc_host += ":%d" % parsed.port
            pinned = urlunparse(parsed._replace(netloc=netloc_host))
            request_headers["Host"] = _host_header(parsed)
            if parsed.scheme == "https":
                session.mount("https://", _pinned_host_adapter(parsed.hostname))
        else:
            pinned = current

        _SOCKET_WATCH.on_socket = on_socket
        try:
            response = session.request(
                method, pinned, headers=request_headers, timeout=timeout,
                stream=True, allow_redirects=False,
            )
        except Exception:
            session.close()
            raise
        finally:
            _SOCKET_WATCH.on_socket = None

        if response.is_redirect or response.is_permanent_redirect:
            location = response.headers.get("Location")
            response.close()
            session.close()
            if not location:
                raise URLNotAllowed("redirect with no Location header")
            current = requests.compat.urljoin(current, location)
            continue

        response.url = current
        # The caller streams the body, so the session has to outlive this
        # function; closing the response closes it too.
        _close_with(response, session)
        try:
            _enforce_size(response, max_bytes)
        except URLNotAllowed:
            response.close()
            raise
        return response

    raise URLNotAllowed("too many redirects (more than %d)" % MAX_REDIRECTS)


def _close_with(response, session) -> None:
    close = response.close

    def close_both():
        try:
            close()
        finally:
            session.close()
    response.close = close_both


def _enforce_size(response, max_bytes: int) -> None:
    declared = response.headers.get("Content-Length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        response.close()
        raise URLNotAllowed(
            "response is %s bytes, over the %d byte limit" % (declared, max_bytes)
        )


def read_capped(response, max_bytes: int = DEFAULT_MAX_BYTES,
                deadline: Optional[float] = None) -> bytes:
    """Read a streamed response, stopping at ``max_bytes``.

    Content-Length is a claim, not a measurement, so the cap is enforced again
    while reading. ``deadline`` bounds the whole read in seconds: the request
    timeout applies to each socket read, so a server sending a byte every few
    seconds could otherwise hold the caller for hours.
    """
    import time

    started = time.monotonic()
    chunks, total = [], 0
    for chunk in response.iter_content(chunk_size=8 * 1024 if deadline else 64 * 1024):
        total += len(chunk)
        if total > max_bytes:
            response.close()
            raise URLNotAllowed("response exceeded the %d byte limit" % max_bytes)
        if deadline is not None and time.monotonic() - started > deadline:
            response.close()
            raise URLNotAllowed("response took longer than %g s" % deadline)
        chunks.append(chunk)
    return b"".join(chunks)


def _configured_media_allowlist() -> Optional[List[str]]:
    try:
        from potato.server_utils.config_module import config
        allow = config.get("media_url_allowlist") or []
    except Exception:  # noqa: BLE001 - no config loaded (a script)
        return None
    return list(allow) if isinstance(allow, (list, tuple)) else [allow]


def fetch_media_bytes(url: str, *, timeout: int = 30,
                      max_bytes: int = DEFAULT_MAX_BYTES) -> Tuple[bytes, Any]:
    """Download an image or video named in item data: ``(body, headers)``.

    For the AI helpers (critique, visual endpoints, YOLO, the hint cache),
    which fetched item URLs with a bare ``requests.get``: redirects followed,
    no address check, no size cap. An item whose image URL redirected to the
    cloud metadata address was fetched by the server on any annotator's
    click. The same rules as the media proxy apply here, including the
    operator's ``media_url_allowlist``.

    Raises ``URLNotAllowed`` for a refused address or an oversized body, and
    ``requests`` exceptions for network errors.
    """
    response = fetch(url, timeout=timeout, max_bytes=max_bytes, stream=True,
                     allowlist=_configured_media_allowlist())
    try:
        response.raise_for_status()
        return read_capped(response, max_bytes, deadline=timeout * 4), response.headers
    finally:
        response.close()

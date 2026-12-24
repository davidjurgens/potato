"""
Web Proxy Blueprint

Provides a reverse proxy for browsing external websites within an iframe.
Used by the web agent creation mode to allow annotators to browse sites
while recording their interactions.

Security considerations:
- Strips X-Frame-Options and CSP frame-ancestors headers
- Rewrites relative URLs to route through proxy
- Injects interaction recording JavaScript
- Only active when web_agent_recorder display type is configured
- Blocks requests to private/internal IPs through server_utils.url_guard
  (SSRF protection)
"""

import logging
import re
from html import escape as html_escape
from urllib.parse import urljoin, urlparse, quote

from flask import Blueprint, request, Response, current_app, session, redirect, url_for

logger = logging.getLogger(__name__)

web_proxy_bp = Blueprint('web_proxy', __name__)

#: Scripts and forms run, but in an opaque origin: no access to this site's
#: cookies, storage or same-origin APIs.
_PROXY_SANDBOX_CSP = "sandbox allow-scripts allow-forms allow-popups allow-modals"


#: Path prefix that carries a proxy token in rewritten URLs.
_TOKEN_PREFIX = "_pt_"
_TOKEN_SALT = "potato-web-proxy"
#: How long a token works: as long as a recording can last
#: (routes_web_agent._SESSION_TTL_SECONDS). Pages the recording opens inside
#: the frame send no cookie, so they carry the token they were given and
#: cannot renew it; a token that leaves the page (the proxied page can read
#: its own URL) stops working when a recording would have ended.
_TOKEN_MAX_AGE = 2 * 60 * 60


def _token_serializer():
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(current_app.secret_key, salt=_TOKEN_SALT)


def _proxy_token() -> str:
    """A signed, expiring token that authorizes proxy requests, and nothing else.

    The sandboxed proxied page has an opaque origin, so the browser does not
    send the session cookie (SameSite=Lax) with its image, stylesheet and
    link requests. The token in each rewritten URL stands in for it. The
    proxied page can read its own URL, so the token carries no username:
    a digest of it, so a token taken away is tied to the account that
    leaked it (in the log) rather than to nobody.
    """
    import hashlib
    who = hashlib.sha256(str(session.get("username", "")).encode("utf-8")).hexdigest()[:16]
    return _token_serializer().dumps("proxy:" + who)


def _split_token(url: str):
    """``(token is valid, url without the token segment)``."""
    if not url.startswith(_TOKEN_PREFIX):
        return False, url
    token, _, rest = url[len(_TOKEN_PREFIX):].partition("/")
    try:
        from itsdangerous import BadSignature
        payload = _token_serializer().loads(token, max_age=_TOKEN_MAX_AGE)
        valid = isinstance(payload, str) and payload.startswith("proxy:")
    except BadSignature:
        return False, rest
    return valid, rest


def _login_required(f):
    """Require user authentication for web proxy routes."""
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'username' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated


def _blocked(error_msg: str) -> Response:
    return Response(
        f'<html><body><h2>Blocked</h2><p>{html_escape(error_msg)}</p></body></html>',
        status=403,
        content_type='text/html',
    )


@web_proxy_bp.route('/api/web_agent/proxy/<path:url>')
def proxy(url):
    """
    Reverse proxy endpoint that fetches and serves external web content.

    Strips framing restrictions and rewrites URLs to maintain proxy routing.

    The fetch goes through ``url_guard``: it refuses names that do not
    resolve, connects to the address it checked, and checks every redirect
    hop. This module used to check the caller's hostname once and hand the
    URL to ``requests``, so a redirect to loopback, or a URL that urllib3
    reads as a different host (``http://127.0.0.1\\@public.example/``), was
    fetched and returned (GHSA-hh7f-fmp2-c679).
    """
    from potato.server_utils import url_guard

    incoming = url[len(_TOKEN_PREFIX):].partition("/")[0] \
        if url.startswith(_TOKEN_PREFIX) else None
    token_ok, url = _split_token(url)
    if 'username' not in session and not token_ok:
        return redirect(url_for('login'))
    # Links in the page carry a token. Only a signed-in request mints a fresh
    # one; a token-only request passes its own on unchanged. Minting there
    # renewed a token taken from a proxied page's URL on every page it
    # fetched, so it never expired and the proxy stayed open to its holder.
    page_token = _proxy_token() if 'username' in session else incoming

    # Reconstruct the full URL (path may have been split)
    target_url = url
    if '://' in target_url and not target_url.startswith(('http://', 'https://')):
        # Non-HTTP scheme (ftp://, file://, etc.): refuse rather than
        # prepending https:// to it.
        scheme = target_url.split('://', 1)[0]
        logger.warning("SSRF blocked proxy request to %s: scheme %s", target_url, scheme)
        return _blocked(
            f"Scheme '{scheme}' is not allowed. Only HTTP and HTTPS are permitted."
        )
    elif not target_url.startswith(('http://', 'https://')):
        target_url = 'https://' + target_url

    # Forward query parameters
    query_string = request.query_string.decode('utf-8')
    if query_string:
        target_url += '?' + query_string

    headers = {
        'User-Agent': request.headers.get('User-Agent', 'Mozilla/5.0'),
        'Accept': request.headers.get('Accept', '*/*'),
        'Accept-Language': request.headers.get('Accept-Language', 'en-US,en;q=0.9'),
    }

    try:
        resp = url_guard.fetch(target_url, headers=headers, timeout=15)
    except url_guard.URLNotAllowed as e:
        logger.warning("SSRF blocked proxy request to %s: %s", target_url, e)
        # The reason (resolved address, private range) stays in the log: it
        # tells the caller how internal names resolve.
        return _blocked("Requests to this address are not allowed.")
    except Exception as e:
        logger.warning("Proxy error for %s", target_url, exc_info=True)
        return Response(
            f'<html><body><h2>Proxy Error</h2><p>Could not load: {html_escape(target_url)}</p>'
            f'<p>The site could not be reached ({html_escape(type(e).__name__)}).</p></body></html>',
            status=502,
            content_type='text/html',
        )

    try:
        try:
            content = url_guard.read_capped(resp, url_guard.DEFAULT_MAX_BYTES)
        except url_guard.URLNotAllowed as e:
            logger.warning("Proxy response too large for %s: %s", target_url, e)
            return Response(
                f'<html><body><h2>Proxy Error</h2><p>{html_escape(str(e))}</p></body></html>',
                status=502,
                content_type='text/html',
            )
    finally:
        resp.close()

    content_type = resp.headers.get('Content-Type', 'text/html')

    if 'text/html' in content_type:
        body = content.decode(resp.encoding or 'utf-8', errors='replace')
        # resp.url is the final URL by hostname (url_guard keeps it that way),
        # so rewritten links name the site rather than the address it pinned.
        body = _rewrite_urls(body, resp.url, page_token)
        body = _inject_recorder_script(body)
        proxy_resp = Response(body, status=resp.status_code)
        proxy_resp.headers['Content-Type'] = content_type
    else:
        # For non-HTML (CSS, JS, images), pass through
        proxy_resp = Response(content, status=resp.status_code, content_type=content_type)

    # Remove framing restrictions
    proxy_resp.headers.pop('X-Frame-Options', None)
    proxy_resp.headers.pop('Content-Security-Policy', None)

    # Set permissive CSP
    proxy_resp.headers['X-Frame-Options'] = 'ALLOWALL'
    # The proxied page is someone else's HTML served from this server's
    # origin. Without a sandbox its scripts run as this site, with the
    # viewer's session: a link to the proxy sent to an admin would act as
    # the admin. `sandbox` without allow-same-origin gives the page an
    # opaque origin. The recorder only talks to it through postMessage,
    # which still works. Applied to every proxied type: an SVG or XHTML
    # document runs script too.
    proxy_resp.headers['Content-Security-Policy'] = _PROXY_SANDBOX_CSP
    proxy_resp.headers['X-Content-Type-Options'] = 'nosniff'

    return proxy_resp


@web_proxy_bp.route('/api/web_agent/check_frameable')
@_login_required
def check_frameable():
    """
    Check if a URL can be loaded in an iframe.

    Returns JSON with {frameable: true/false, reason: string}.

    A HEAD through ``url_guard``, so redirects are checked hop by hop like
    the proxy's own fetch.
    """
    from potato.server_utils import url_guard

    url = request.args.get('url', '')
    if not url:
        return {'frameable': False, 'reason': 'No URL provided'}

    if not url.startswith(('http://', 'https://')):
        url = 'https://' + url

    try:
        resp = url_guard.fetch(url, timeout=5, method='HEAD')
    except url_guard.URLNotAllowed as e:
        logger.warning(f"SSRF blocked check_frameable request to {url}: {e}")
        return {'frameable': False, 'reason': "Requests to this address are not allowed."}
    except Exception as e:
        logger.warning("Frameability check failed for %s", url, exc_info=True)
        return {'frameable': False,
                'reason': f"The site could not be reached ({type(e).__name__})."}

    try:
        # Check X-Frame-Options
        xfo = resp.headers.get('X-Frame-Options', '').upper()
        if xfo in ('DENY', 'SAMEORIGIN'):
            return {'frameable': False, 'reason': f'X-Frame-Options: {xfo}'}

        # Check CSP frame-ancestors
        csp = resp.headers.get('Content-Security-Policy', '')
        if 'frame-ancestors' in csp:
            # Simple check - if it specifies frame-ancestors, likely restrictive
            if "'none'" in csp or "'self'" in csp:
                return {'frameable': False, 'reason': 'CSP frame-ancestors restriction'}

        return {'frameable': True, 'reason': 'OK'}
    finally:
        resp.close()


def _rewrite_urls(html_content: str, base_url: str, token: str = "") -> str:
    """Rewrite relative URLs in HTML to route through proxy.

    With ``token``, each rewritten URL carries it, so requests from the
    sandboxed page authenticate without the session cookie.
    """
    prefix = "/api/web_agent/proxy/" + (f"{_TOKEN_PREFIX}{token}/" if token else "")
    parsed_base = urlparse(base_url)
    base_origin = f"{parsed_base.scheme}://{parsed_base.netloc}"

    # Rewrite href and src attributes with absolute URLs
    def replace_url(match):
        attr = match.group(1)
        quote_char = match.group(2)
        url_val = match.group(3)

        if url_val.startswith(('data:', 'javascript:', 'mailto:', '#', 'blob:')):
            return match.group(0)

        # Make absolute
        if url_val.startswith('//'):
            abs_url = f"{parsed_base.scheme}:{url_val}"
        elif url_val.startswith('/'):
            abs_url = base_origin + url_val
        elif url_val.startswith(('http://', 'https://')):
            abs_url = url_val
        else:
            abs_url = urljoin(base_url, url_val)

        proxy_url = f"{prefix}{abs_url}"
        return f'{attr}={quote_char}{proxy_url}{quote_char}'

    pattern = r'(href|src|action)=(["\'])(.*?)\2'
    html_content = re.sub(pattern, replace_url, html_content, flags=re.IGNORECASE)

    return html_content


def _inject_recorder_script(html_content: str) -> str:
    """Inject the interaction recording script into proxied HTML."""
    recorder_script = '''
    <script>
    // Notify parent frame of page load
    if (window.parent !== window) {
        window.parent.postMessage({
            type: 'proxy-page-loaded',
            url: window.location.href,
            title: document.title
        }, '*');

        // Forward interaction events to parent
        ['click', 'input', 'scroll', 'keydown'].forEach(function(eventType) {
            document.addEventListener(eventType, function(e) {
                var rect = e.target ? e.target.getBoundingClientRect() : {};
                window.parent.postMessage({
                    type: 'proxy-interaction',
                    eventType: eventType,
                    x: e.clientX || 0,
                    y: e.clientY || 0,
                    target: {
                        tag: e.target ? e.target.tagName : '',
                        text: e.target ? (e.target.textContent || '').substring(0, 100) : '',
                        id: e.target ? e.target.id : '',
                        className: e.target ? e.target.className : '',
                        bbox: rect ? [rect.left, rect.top, rect.right, rect.bottom] : []
                    },
                    key: e.key || '',
                    value: e.target ? (e.target.value || '') : '',
                    scrollX: window.scrollX,
                    scrollY: window.scrollY,
                    timestamp: Date.now() / 1000
                }, '*');
            }, true);
        });

        // Track mouse movement (throttled)
        var lastMouseMove = 0;
        document.addEventListener('mousemove', function(e) {
            var now = Date.now();
            if (now - lastMouseMove > 50) {
                lastMouseMove = now;
                window.parent.postMessage({
                    type: 'proxy-mousemove',
                    x: e.clientX,
                    y: e.clientY,
                    timestamp: now / 1000
                }, '*');
            }
        }, true);
    }
    </script>
    '''

    # Insert before closing </body> or at end
    if '</body>' in html_content.lower():
        insert_pos = html_content.lower().rfind('</body>')
        return html_content[:insert_pos] + recorder_script + html_content[insert_pos:]
    else:
        return html_content + recorder_script

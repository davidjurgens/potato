"""
Playwright Fallback for Web Agent Recording

Server-side headless browser for sites that block iframe embedding.
Uses Playwright to render pages and stream screenshots back to the client.

This is an optional dependency - only imported when needed.
Install with: pip install playwright && playwright install chromium

Usage:
    session = PlaywrightSession()
    await session.start("https://example.com")
    screenshot_bytes = await session.screenshot()
    await session.click(100, 200)
    await session.stop()
"""

import asyncio
import logging
from collections import deque
import os
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Matches a leading URI scheme like "https://", "http://", "about:", "file:".
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:")


def normalize_url(url: str) -> str:
    """Return a URL Playwright can navigate to.

    Users (and agents) routinely supply a bare host like ``google.com`` or
    ``www.wikipedia.org``. Playwright's ``page.goto`` rejects those with
    "Cannot navigate to invalid URL" because they lack a scheme. Prepend
    ``https://`` when no scheme is present. Whitespace is stripped; empty
    input is returned unchanged so callers can validate it.
    """
    if not isinstance(url, str):
        return ""
    if not url:
        return url
    url = url.strip()
    if not url:
        return url
    # Protocol-relative ("//example.com") → https.
    if url.startswith("//"):
        return "https:" + url
    if _SCHEME_RE.match(url):
        return url
    return "https://" + url


class PlaywrightSession:
    """
    Manages a headless browser session for web agent recording.

    Each session runs a Chromium instance that navigates pages,
    captures screenshots, and executes user interactions.
    """

    def __init__(self, width: int = 1280, height: int = 720,
                 egress_guard: bool = True,
                 url_allowlist: Optional[List[str]] = None):
        """``egress_guard`` routes every browser request through
        ``server_utils.browser_egress``, which refuses private, loopback and
        metadata addresses, and limits the URLs this session navigates to
        itself to http(s). Turn it off only to point the browser at a server
        the operator runs locally, as ``potato preview`` does with Potato's
        own pages; never for a URL an annotator or a model supplies.
        ``url_allowlist`` names hosts the guard lets through anyway.
        """
        self.width = width
        self.height = height
        self.egress_guard = egress_guard
        # Lower case, as url_guard compares it with urlparse's lower-cased host.
        self.url_allowlist = [h.strip().lower() for h in (url_allowlist or [])
                              if isinstance(h, str) and h.strip()]
        self._egress_proxy = None
        # Requests the egress guard refused, most recent last.
        self.refused_requests: deque = deque(maxlen=50)
        self.browser = None
        self.context = None
        self.page = None
        self._playwright = None
        # Browser-side failures, collected as they happen. A page that renders
        # but throws is the failure mode no server-side check can see, and it
        # is invisible unless something is listening when it happens.
        self.console_messages: List[Dict[str, str]] = []
        self.console_errors: List[str] = []
        self.page_errors: List[str] = []
        self.failed_requests: List[Dict[str, Any]] = []

    async def start(self, url: str) -> bool:
        """Launch browser and navigate to URL."""
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            logger.error(
                "Playwright is not installed. Install with: "
                "pip install playwright && playwright install chromium"
            )
            return False

        url = normalize_url(url)
        if not await self._url_allowed(url):
            return False

        try:
            self._playwright = await async_playwright().start()

            # Launch with flags that reduce bot detection signals.
            # Sites use these JS-side checks to trigger captchas:
            #   navigator.webdriver, missing plugins, headless UA, etc.
            args = [
                "--disable-blink-features=AutomationControlled",
                "--disable-infobars",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
            ]
            launch_kwargs = {}
            if self.egress_guard:
                from potato.server_utils.browser_egress import EgressProxy
                self._egress_proxy = EgressProxy(self.url_allowlist)
                self._egress_proxy.refusals = self.refused_requests
                # "<-loopback>" removes Chromium's built-in rule that sends
                # localhost and 127.0.0.1 around the proxy, which would
                # otherwise exempt exactly the addresses the guard exists for.
                launch_kwargs["proxy"] = {
                    "server": self._egress_proxy.start(),
                    "bypass": "<-loopback>",
                }
                # WebRTC sends UDP directly unless told to use the proxy only.
                args.append(
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"
                )
            self.browser = await self._playwright.chromium.launch(
                headless=True,
                args=args,
                **launch_kwargs,
            )

            # Current, realistic user-agent and locale/timezone
            self.context = await self.browser.new_context(
                viewport={"width": self.width, "height": self.height},
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
                locale="en-US",
                timezone_id="America/New_York",
                color_scheme="light",
            )

            self.page = await self.context.new_page()
            self._attach_diagnostics(self.page)

            # Remove the navigator.webdriver flag that headless Chromium sets.
            # This is the single most common bot-detection signal.
            await self.page.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', {
                    get: () => undefined,
                });
                // Fake plugins array (headless has 0 plugins)
                Object.defineProperty(navigator, 'plugins', {
                    get: () => [1, 2, 3, 4, 5],
                });
                // Fake languages
                Object.defineProperty(navigator, 'languages', {
                    get: () => ['en-US', 'en'],
                });
                // Remove chrome.runtime that automation sets
                if (window.chrome) {
                    window.chrome.runtime = undefined;
                }
            """)

            await self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
            logger.info(f"Playwright session started at {url}")
            return True
        except Exception as e:
            logger.error(f"Failed to start Playwright session: {e}")
            await self.stop()
            return False

    async def _url_allowed(self, url: str) -> bool:
        """Whether this session may navigate to ``url``; logs the refusal.

        The egress proxy enforces the address rules for every request. This
        check runs first for the URLs the session is told to open, so a
        refused one fails with its reason instead of as a browser error page,
        and so ``file:``, ``chrome:`` and other non-network schemes, which
        never reach a proxy, are refused.
        """
        if not self.egress_guard:
            return True
        from potato.server_utils.browser_egress import check_navigation_url
        from potato.server_utils.url_guard import URLNotAllowed
        try:
            # Resolving the host blocks; keep it off the event loop.
            await asyncio.get_running_loop().run_in_executor(
                None, check_navigation_url, url, self.url_allowlist)
        except URLNotAllowed as e:
            logger.warning("Refusing to navigate the browser to %s: %s", url[:200], e)
            self.refused_requests.append({"target": url[:200], "reason": str(e)})
            return False
        return True

    def _attach_diagnostics(self, page) -> None:
        """Record console output, uncaught exceptions and failed requests."""

        def on_console(message):
            entry = {"type": message.type, "text": message.text}
            location = getattr(message, "location", None)
            if location:
                entry["location"] = (
                    f"{location.get('url', '')}:{location.get('lineNumber', '')}"
                )
            self.console_messages.append(entry)
            if message.type == "error":
                self.console_errors.append(message.text)

        def on_page_error(error):
            self.page_errors.append(str(error))

        def on_response(response):
            if response.status >= 400:
                self.failed_requests.append(
                    {"url": response.url, "status": response.status}
                )

        page.on("console", on_console)
        page.on("pageerror", on_page_error)
        page.on("response", on_response)

    def clear_diagnostics(self) -> None:
        """Drop collected console output, e.g. between navigations."""
        self.console_messages.clear()
        self.console_errors.clear()
        self.page_errors.clear()
        self.failed_requests.clear()

    async def wait_for_selector(self, selector: str, timeout_ms: int = 10000) -> bool:
        """Wait for an element to appear. False on timeout rather than raising."""
        if not self.page:
            return False
        try:
            await self.page.wait_for_selector(selector, timeout=timeout_ms)
            return True
        except Exception as e:
            logger.debug("wait_for_selector(%s) timed out: %s", selector, e)
            return False

    async def content(self) -> Optional[str]:
        """Rendered HTML of the current page."""
        if not self.page:
            return None
        try:
            return await self.page.content()
        except Exception as e:
            logger.error(f"Reading page content failed: {e}")
            return None

    async def screenshot(self) -> Optional[bytes]:
        """Capture current page screenshot as PNG bytes."""
        if not self.page:
            return None
        try:
            return await self.page.screenshot(type="png")
        except Exception as e:
            logger.error(f"Screenshot failed: {e}")
            return None

    async def click(self, x: int, y: int) -> bool:
        """Execute click at coordinates."""
        if not self.page:
            return False
        try:
            await self.page.mouse.click(x, y)
            await self.page.wait_for_load_state("domcontentloaded", timeout=5000)
            return True
        except Exception as e:
            logger.warning(f"Click failed at ({x}, {y}): {e}")
            return False

    async def type_text(self, text: str) -> bool:
        """Type text into the currently focused element."""
        if not self.page:
            return False
        try:
            await self.page.keyboard.type(text)
            return True
        except Exception as e:
            logger.warning(f"Type failed: {e}")
            return False

    async def scroll(self, dx: int = 0, dy: int = 0) -> bool:
        """Scroll the page."""
        if not self.page:
            return False
        try:
            await self.page.mouse.wheel(dx, dy)
            return True
        except Exception as e:
            logger.warning(f"Scroll failed: {e}")
            return False

    async def navigate(self, url: str) -> bool:
        """Navigate to a new URL."""
        if not self.page:
            return False
        url = normalize_url(url)
        if not await self._url_allowed(url):
            return False
        try:
            await self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
            return True
        except Exception as e:
            logger.warning(f"Navigation failed to {url}: {e}")
            return False

    async def get_state(self) -> Dict[str, Any]:
        """Get current page state."""
        if not self.page:
            return {}
        try:
            return {
                "url": self.page.url,
                "title": await self.page.title(),
                "viewport": {"width": self.width, "height": self.height},
            }
        except Exception:
            return {}

    async def stop(self):
        """Close browser and clean up."""
        try:
            if self.browser:
                await self.browser.close()
            if self._playwright:
                await self._playwright.stop()
        except Exception as e:
            logger.warning(f"Cleanup error: {e}")
        finally:
            self.browser = None
            self.context = None
            self.page = None
            self._playwright = None
            if self._egress_proxy is not None:
                self._egress_proxy.stop()
                self._egress_proxy = None


def check_playwright_available() -> bool:
    """Check if Playwright is installed and has browsers."""
    try:
        import playwright
        return True
    except ImportError:
        return False

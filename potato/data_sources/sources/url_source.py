"""
URL data source.

Data loading from HTTP/HTTPS URLs with security
protections against SSRF attacks.
"""

import ipaddress
import json
import logging
import os
import socket
import tempfile
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlparse

from potato.data_sources.base import DataSource, SourceConfig

logger = logging.getLogger(__name__)

# Default limits
DEFAULT_MAX_SIZE_MB = 100
DEFAULT_TIMEOUT_SECONDS = 30

def is_private_ip(ip_str: str) -> bool:
    """Whether the shared SSRF guard refuses this address.

    Delegates to ``url_guard`` so this module and the proxies agree. The
    list this used to keep missed ``::ffff:127.0.0.1``, ``0.0.0.1``,
    CGNAT (100.64.0.0/10) and NAT64 spellings of internal addresses.
    """
    from potato.server_utils.url_guard import _ip_is_blocked
    try:
        ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return _ip_is_blocked(ip_str) is not None


def resolve_and_validate_url(url: str, block_private_ips: bool = True) -> tuple:
    """
    Validate a URL and resolve it, checking for SSRF vulnerabilities.

    Returns the validated URL and a list of validated (non-private) IP addresses
    that can be used for IP-pinned connections, preventing DNS rebinding attacks.

    Args:
        url: The URL to validate
        block_private_ips: Whether to block private/internal IPs

    Returns:
        Tuple of (validated_url, list_of_validated_ips)

    Raises:
        ValueError: If the URL is invalid or points to a blocked IP
    """
    parsed = urlparse(url)

    # Only allow http/https
    if parsed.scheme not in ('http', 'https'):
        raise ValueError(f"Invalid URL scheme '{parsed.scheme}'. Only http/https allowed.")

    if not parsed.netloc:
        raise ValueError("Invalid URL: missing host")

    # Extract hostname (without port)
    hostname = parsed.hostname
    if not hostname:
        raise ValueError("Invalid URL: missing hostname")

    validated_ips = []

    if block_private_ips:
        # Resolve hostname to IP
        try:
            # Get all IP addresses for the hostname
            addr_info = socket.getaddrinfo(hostname, None)
            for info in addr_info:
                ip = info[4][0]
                if is_private_ip(ip):
                    raise ValueError(
                        f"URL host '{hostname}' resolves to private IP {ip}. "
                        f"Access to private networks is not allowed."
                    )
                validated_ips.append(ip)
        except socket.gaierror as e:
            raise ValueError(f"Could not resolve hostname '{hostname}': {e}")

    return url, validated_ips


class URLSource(DataSource):
    """
    Data source for HTTP/HTTPS URLs.

    Supports fetching data from remote URLs with:
    - SSRF protection (blocks private IPs)
    - Custom headers for authentication
    - Size limits and timeouts
    - Content-type validation
    - Caching integration

    Configuration:
        type: url
        url: "https://example.com/data.jsonl"  # Required
        headers:                               # Optional custom headers
          Authorization: "Bearer ${API_TOKEN}"
        max_size_mb: 100                       # Optional size limit
        timeout_seconds: 30                    # Optional request timeout
        block_private_ips: true                # Optional SSRF protection

    Supported content types:
        - application/json, application/x-ndjson
        - text/csv, text/tab-separated-values
        - application/x-jsonlines
    """

    def __init__(self, config: SourceConfig):
        """Initialize the URL source."""
        super().__init__(config)

        self._url = config.config.get("url", "")
        self._headers = config.config.get("headers", {})
        self._max_size_bytes = config.config.get(
            "max_size_mb", DEFAULT_MAX_SIZE_MB
        ) * 1024 * 1024
        self._timeout = config.config.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        self._block_private_ips = config.config.get("block_private_ips", True)
        # One host may be given as a string; host names compare in lower case.
        allowed = config.config.get("allowed_domains")
        if isinstance(allowed, str):
            allowed = [allowed]
        self._allowed_domains = (
            [str(h).lower() for h in allowed] if allowed else None
        )

        # Cached data
        self._cached_data: Optional[List[Dict]] = None
        self._content_type: Optional[str] = None

    def get_source_id(self) -> str:
        """Get unique identifier."""
        return self._source_id

    def validate_config(self) -> List[str]:
        """Validate source configuration."""
        errors = []

        if not self._url:
            errors.append("'url' is required for URL source")
            return errors

        try:
            parsed = urlparse(self._url)
            if parsed.scheme not in ('http', 'https'):
                errors.append(
                    f"Invalid URL scheme '{parsed.scheme}'. Only http/https allowed."
                )

            if not parsed.netloc:
                errors.append("Invalid URL: missing host")

            # Check domain allowlist if configured
            if self._allowed_domains:
                hostname = parsed.hostname
                if hostname and hostname.lower() not in self._allowed_domains:
                    errors.append(
                        f"Domain '{hostname}' is not in allowed domains list"
                    )

        except Exception as e:
            errors.append(f"Invalid URL: {e}")

        return errors

    def is_available(self) -> bool:
        """Check if the URL is accessible."""
        try:
            resolve_and_validate_url(self._url, self._block_private_ips)
            return True
        except ValueError as e:
            logger.warning(f"URL not available: {e}")
            return False
        except Exception as e:
            logger.warning(f"Error checking URL availability: {e}")
            return False

    def _fetch_data(self) -> List[Dict[str, Any]]:
        """Fetch and parse data from the URL.

        Goes through ``url_guard.fetch``, which checks every redirect hop
        before requesting it, connects to the address it checked, and drops
        the configured headers on a redirect to another origin. This used
        ``urllib.request.urlopen``, which followed redirects itself: a public
        URL that redirected to loopback was requested with the configured
        ``Authorization`` header before the one check on the connected
        address ran.
        """
        import requests
        from potato.server_utils import url_guard

        headers = dict(self._headers)
        if not any(k.lower() == 'user-agent' for k in headers):
            headers['User-Agent'] = 'Potato-Annotation-Tool/1.0'

        try:
            response = url_guard.fetch(
                self._url,
                headers=headers,
                timeout=self._timeout,
                max_bytes=self._max_size_bytes,
                allow_private=not self._block_private_ips,
                only_hosts=self._allowed_domains,
            )
        except url_guard.URLNotAllowed as e:
            raise ValueError(f"URL not allowed: {e}") from e
        except requests.RequestException as e:
            raise RuntimeError(f"URL error: {e}") from e

        try:
            if response.status_code >= 400:
                raise RuntimeError(
                    f"HTTP error {response.status_code}: {response.reason}"
                )
            try:
                data = url_guard.read_capped(response, self._max_size_bytes)
            except url_guard.URLNotAllowed as e:
                raise ValueError(
                    f"Response exceeded size limit of "
                    f"{self._max_size_bytes / (1024*1024):.1f}MB"
                ) from e
            except requests.RequestException as e:
                raise RuntimeError(f"URL error: {e}") from e
            self._content_type = response.headers.get('Content-Type', '')
        finally:
            response.close()

        return self._parse_content(data, self._content_type)

    def _parse_content(
        self,
        data: bytes,
        content_type: str
    ) -> List[Dict[str, Any]]:
        """Parse content based on content type or URL extension.

        Uses the shared parser, so CSV/TSV cells are verbatim, TSV has no
        quoting, and a malformed JSON line is an error naming the line.
        """
        from potato.data_sources.parsing import format_for, parse_records
        text = data.decode('utf-8-sig')

        url_path = urlparse(self._url).path.lower()
        fmt = format_for(url_path)
        if fmt is None:
            if any(ct in content_type for ct in ['json', 'ndjson', 'jsonlines']):
                fmt = 'jsonl'
            elif 'tab-separated' in content_type:
                fmt = 'tsv'
            elif 'csv' in content_type:
                fmt = 'csv'
        if fmt is None:
            try:
                return parse_records(text, 'jsonl', self._url)
            except ValueError as e:
                raise ValueError(
                    f"Could not parse content. "
                    f"Content-Type: {content_type}, URL: {self._url}"
                ) from e
        return parse_records(text, fmt, self._url)

    def read_items(
        self,
        start: int = 0,
        count: Optional[int] = None
    ) -> Iterator[Dict[str, Any]]:
        """Read items from the URL."""
        # Fetch data if not cached
        if self._cached_data is None:
            self._cached_data = self._fetch_data()

        # Apply start/count
        items = self._cached_data[start:]
        if count is not None:
            items = items[:count]

        yield from items

    def get_total_count(self) -> Optional[int]:
        """Get total number of items."""
        if self._cached_data is None:
            try:
                self._cached_data = self._fetch_data()
            except Exception as e:
                logger.error(f"Error fetching data for count: {e}")
                return None

        return len(self._cached_data)

    def supports_partial_reading(self) -> bool:
        """URL source supports partial reading after fetch."""
        return True

    def refresh(self) -> bool:
        """Refresh by clearing cached data."""
        self._cached_data = None
        return True

    def get_status(self) -> Dict[str, Any]:
        """Get source status."""
        status = super().get_status()
        status["url"] = self._url
        status["cached"] = self._cached_data is not None
        status["content_type"] = self._content_type
        return status

"""Bounded HTTPS-only web retrieval with DNS pinning and robots enforcement."""

from __future__ import annotations

import http.client
import math
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import ipaddress
import socket
import ssl
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser


class WebSafetyError(ValueError):
    pass


class WebFetchError(RuntimeError):
    def __init__(self, code: str, *, retry_after_seconds: float | None = None):
        super().__init__(code)
        self.retry_after_seconds = retry_after_seconds


def _retry_after_seconds(header: str | None) -> float | None:
    """Parse bounded Retry-After seconds or an HTTP date; never log raw headers."""
    if not header or len(header) > 128:
        return None
    value = header.strip()
    if value.isascii() and value.isdecimal() and len(value) <= 9:
        return min(float(value), 3600.0)
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            return None
        return min(3600.0, max(0.0, math.ceil((date - datetime.now(timezone.utc)).total_seconds())))
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class WebResponse:
    url: str
    body: bytes
    content_type: str
    status: int
    location: str | None = None
    retry_after_seconds: float | None = None


def validate_https_url(url: str) -> str:
    """Reject credentials, local/IP hosts, non-HTTPS, ambiguous ports/URLs."""
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 for c in url):
        raise WebSafetyError("URL_INVALID")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
        if parsed.scheme.lower() != "https" or not host or parsed.username is not None or parsed.password is not None:
            raise WebSafetyError("URL_HTTPS_HOST_REQUIRED")
        if port not in (None, 443) or "\\" in url or parsed.netloc.count("@") or host.endswith("."):
            raise WebSafetyError("URL_UNSAFE_AUTHORITY")
        host = host.encode("idna").decode("ascii").lower()
        if not host or len(host) > 253 or "." not in host or any(not re_label(label) for label in host.split(".")):
            raise WebSafetyError("URL_INVALID_HOST")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise WebSafetyError("URL_IP_LITERAL_DENIED")
        return urlunsplit(("https", host, parsed.path or "/", parsed.query, ""))
    except (ValueError, UnicodeError) as exc:
        if isinstance(exc, WebSafetyError):
            raise
        raise WebSafetyError("URL_INVALID") from exc


def normalize_live_url(value: str) -> str:
    """Accept a bare website at the operator boundary, not at network boundaries."""
    value = value.strip()
    if value and not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", value) and not value.startswith(("/", "\\")):
        value = "https://" + value
    return validate_https_url(value)


def _https_redirect_target(current: str, location: str) -> str:
    """Upgrade an advertised HTTP target without making any HTTP request."""
    target = urljoin(current, location)
    if target[:5].lower() == "http:":
        # Preserve the authority so the strict HTTPS validator still rejects
        # credentials, unsafe ports, IP literals, and ambiguous URLs.
        target = "https:" + target[len("http:"):]
    return validate_https_url(target)


def re_label(label: str) -> bool:
    return 0 < len(label) <= 63 and label[0].isalnum() and label[-1].isalnum() and all(c.isalnum() or c == "-" for c in label)


class PublicHttpsFetcher:
    """Connection pins the DNS-validated IP while TLS validates original host.

    No proxy or redirect is trusted implicitly; 2 robots/page requests per host
    are normally sufficient for the first slice. Cross-host redirects fail closed.
    """

    def __init__(self, *, timeout_seconds: float = 8, max_bytes: int = 2 * 1024 * 1024, delay_seconds: float = 1, user_agent: str = "BrandDiscoveryResearch/0.1"):
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.delay_seconds = delay_seconds
        self.user_agent = user_agent
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser] = {}
        self._minimum_delay_by_host: dict[str, float] = {}
        self._wikidata_cooldown_until = 0.0

    def _resolved_public_ip(self, host: str) -> str:
        try:
            addresses = {item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        except OSError as exc:
            raise WebFetchError("DNS_LOOKUP_FAILED") from exc
        if not addresses or any(not ipaddress.ip_address(addr).is_global for addr in addresses):
            raise WebSafetyError("NON_PUBLIC_DESTINATION_DENIED")
        return sorted(addresses)[0]

    def _request(self, url: str, *, max_bytes: int, accept: str = "text/html,text/plain,application/json;q=0.5", extra_headers: dict[str, str] | None = None) -> WebResponse:
        url = validate_https_url(url)
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        target = (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")
        ip = self._resolved_public_ip(host)
        last = self._last_request.get(host)
        if last is not None and self.delay_seconds > 0:
            interval = self._minimum_delay_by_host.get(host, self.delay_seconds)
            time.sleep(max(0, interval - (time.monotonic() - last)))
        self._last_request[host] = time.monotonic()
        conn = http.client.HTTPSConnection(host, timeout=self.timeout_seconds, context=ssl.create_default_context())
        try:
            raw = socket.create_connection((ip, 443), timeout=self.timeout_seconds)
            try:
                conn.sock = conn._context.wrap_socket(raw, server_hostname=host)
            except Exception:
                raw.close()
                raise
            headers = {"User-Agent": self.user_agent, "Accept": accept, "Connection": "close"}
            if extra_headers:
                if (host != "api.search.brave.com" or set(extra_headers) != {"X-Subscription-Token"}):
                    raise WebSafetyError("SEARCH_API_HEADER_DENIED")
                headers.update(extra_headers)
            conn.request("GET", target, headers=headers)
            response = conn.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                return WebResponse(url, b"", response.getheader("Content-Type", ""), response.status, response.getheader("Location"))
            if response.status >= 400:
                return WebResponse(url, b"", response.getheader("Content-Type", ""), response.status,
                                   retry_after_seconds=_retry_after_seconds(response.getheader("Retry-After")))
            length = response.getheader("Content-Length")
            if length and int(length) > max_bytes:
                raise WebSafetyError("WEB_RESPONSE_TOO_LARGE")
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise WebSafetyError("WEB_RESPONSE_TOO_LARGE")
            return WebResponse(url, body, response.getheader("Content-Type", ""), response.status)
        except (OSError, ssl.SSLError, http.client.HTTPException, TimeoutError) as exc:
            raise WebFetchError("WEB_REQUEST_FAILED") from exc
        finally:
            conn.close()

    def _allow_by_robots(self, url: str) -> None:
        host = urlsplit(url).hostname or ""
        parser = self._robots.get(host)
        if parser is None:
            # Follow bounded HTTPS robots redirects within the existing
            # same-site policy. Rules apply to the original authority.
            robots_url = f"https://{host}/robots.txt"
            apex = host.removeprefix("www.")
            allowed_hosts = {apex, "www." + apex}
            visited: set[str] = set()
            for hop in range(6):  # initial request + at most five redirects
                if robots_url in visited:
                    raise WebSafetyError("ROBOTS_REDIRECT_LOOP_DENIED")
                visited.add(robots_url)
                result = self._request(robots_url, max_bytes=64 * 1024)
                if result.status not in (301, 302, 303, 307, 308):
                    break
                if not result.location:
                    raise WebSafetyError("ROBOTS_REDIRECT_LOCATION_MISSING")
                if hop == 5:
                    raise WebSafetyError("ROBOTS_TOO_MANY_REDIRECTS")
                target = _https_redirect_target(robots_url, result.location)
                if urlsplit(target).hostname not in allowed_hosts:
                    raise WebSafetyError("ROBOTS_CROSS_HOST_REDIRECT_DENIED")
                robots_url = target
            if result.status == 404:
                lines: list[str] = []
            elif result.status == 200:
                lines = result.body.decode("utf-8", "replace").splitlines()
            else:
                raise WebSafetyError(f"ROBOTS_HTTP_STATUS_{result.status}")
            parser = RobotFileParser()
            parser.parse(lines)
            robots_delay = parser.crawl_delay(self.user_agent)
            if robots_delay is not None and robots_delay > 60:
                raise WebSafetyError("ROBOTS_CRAWL_DELAY_EXCEEDS_BUDGET")
            self._minimum_delay_by_host[host] = max(self.delay_seconds, float(robots_delay or 0))
            self._robots[host] = parser
        if not parser.can_fetch(self.user_agent, url):
            raise WebSafetyError("ROBOTS_DISALLOW")

    def fetch_html(self, url: str) -> WebResponse:
        original = validate_https_url(url)
        current = original
        first_host = urlsplit(original).hostname or ""
        equivalent_hosts = {first_host, "www." + first_host}
        if first_host.startswith("www."):
            equivalent_hosts.add(first_host[4:])
        visited: set[str] = set()
        for _ in range(3):  # initial page + up to two controlled redirects
            if current in visited:
                raise WebSafetyError("REDIRECT_LOOP_DENIED")
            visited.add(current)
            self._allow_by_robots(current)
            result = self._request(current, max_bytes=self.max_bytes)
            if result.status in (301, 302, 303, 307, 308):
                if not result.location:
                    raise WebSafetyError("REDIRECT_LOCATION_MISSING")
                target = _https_redirect_target(current, result.location)
                if urlsplit(target).hostname not in equivalent_hosts:
                    raise WebSafetyError("CROSS_HOST_REDIRECT_DENIED")
                current = target
                continue
            if result.status != 200:
                raise WebFetchError(f"WEB_HTTP_STATUS_{result.status}")
            if not result.content_type.lower().startswith(("text/html", "application/xhtml+xml")):
                raise WebFetchError("NON_HTML_RESPONSE")
            return result
        raise WebSafetyError("TOO_MANY_REDIRECTS")


    def fetch_search_api(self, url: str, *, token: str | None = None) -> bytes:
        """Read only two fixed public JSON APIs; never follow redirects or result URLs.

        Uses the same DNS/public-IP pinning, hostname TLS validation, timeout,
        and bounded response reads as the website fetcher. No arbitrary URL
        from the inspected website can become an API endpoint.
        """
        parsed = urlsplit(validate_https_url(url))
        target = (parsed.hostname, parsed.path)
        if target not in {("www.wikidata.org", "/w/api.php"),
                          ("api.search.brave.com", "/res/v1/web/search")}:
            raise WebSafetyError("SEARCH_API_ENDPOINT_DENIED")
        if token is not None:
            if (target[0] != "api.search.brave.com" or not isinstance(token, str)
                    or not 16 <= len(token) <= 256 or any(not 33 <= ord(c) <= 126 for c in token)):
                raise WebSafetyError("SEARCH_API_TOKEN_INVALID")
        elif target[0] == "api.search.brave.com":
            raise WebSafetyError("SEARCH_API_TOKEN_REQUIRED")
        # Wikimedia may return 429/503 with Retry-After. One bounded retry
        # is allowed; longer server-directed pauses block subsequent lookups
        # in this process rather than causing a request storm or a long hang.
        is_wikidata = target[0] == "www.wikidata.org"
        for attempt in range(2 if is_wikidata else 1):
            if is_wikidata:
                remaining = max(0.0, self._wikidata_cooldown_until - time.monotonic())
                if remaining > 12.0:
                    raise WebFetchError("SEARCH_API_RATE_LIMIT_COOLDOWN",
                                        retry_after_seconds=remaining)
                if remaining:
                    time.sleep(remaining)
            response = self._request(url, max_bytes=512 * 1024,
                                     accept="application/json",
                                     extra_headers={"X-Subscription-Token": token} if token else None)
            if is_wikidata and response.status in (429, 503):
                delay = response.retry_after_seconds
                if delay is None:
                    delay = 5.0  # Wikimedia's documented no-header fallback.
                self._wikidata_cooldown_until = max(self._wikidata_cooldown_until,
                                                    time.monotonic() + delay)
                if attempt == 0 and delay <= 12.0:
                    continue
            if response.status != 200:
                raise WebFetchError("SEARCH_API_HTTP_" + str(response.status),
                                    retry_after_seconds=response.retry_after_seconds)
            break
        media = response.content_type.split(";", 1)[0].strip().lower()
        if media not in {"application/json", "application/json; charset=utf-8"}:
            raise WebFetchError("SEARCH_API_NOT_JSON")
        return response.body

    def fetch_image(self, url: str) -> WebResponse:
        """Fetch one remote logo hint with the same SSRF/robots/redirect guards.

        Only compressed raster PNG/JPEG/WebP is accepted, capped at 2 MiB;
        decompression and pixel-count limits are enforced by the model loader.
        """
        original = validate_https_url(url)
        host = urlsplit(original).hostname or ""
        allowed_hosts = {host, "www." + host}
        if host.startswith("www."):
            allowed_hosts.add(host[4:])
        current = original
        seen: set[str] = set()
        for _ in range(3):
            if current in seen:
                raise WebSafetyError("IMAGE_REDIRECT_LOOP_DENIED")
            seen.add(current)
            self._allow_by_robots(current)
            result = self._request(current, max_bytes=2 * 1024 * 1024, accept="image/png,image/jpeg,image/webp")
            if result.status in (301, 302, 303, 307, 308):
                if not result.location:
                    raise WebSafetyError("IMAGE_REDIRECT_LOCATION_MISSING")
                target = validate_https_url(urljoin(current, result.location))
                if urlsplit(target).hostname not in allowed_hosts:
                    raise WebSafetyError("IMAGE_CROSS_HOST_REDIRECT_DENIED")
                current = target
                continue
            if result.status != 200:
                raise WebFetchError(f"IMAGE_HTTP_STATUS_{result.status}")
            media = result.content_type.split(";", 1)[0].strip().lower()
            if media not in {"image/png", "image/jpeg", "image/webp"}:
                raise WebFetchError("IMAGE_CONTENT_TYPE_UNSUPPORTED")
            return result
        raise WebSafetyError("IMAGE_TOO_MANY_REDIRECTS")

import ipaddress
import socket
import select
import socketserver
import threading
from contextlib import contextmanager
import time
from urllib.parse import urlparse, urlencode
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent

MAX_HEADER_BYTES = 65536
DEFAULT_MAX_RESPONSE_BYTES = 2000000


def resolve_public_addresses(host, port):
    host = str(host).rstrip(".")
    normalized = host.lower()
    if (
        not host
        or normalized == "localhost"
        or normalized.endswith((".localhost", ".local", ".internal"))
        or "%" in host
    ):
        raise ValueError("Local and special-use hosts are blocked.")

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        if not literal.is_global:
            raise ValueError("Private or non-public network addresses are blocked.")
        address = (str(literal), port, 0, 0) if literal.version == 6 else (str(literal), port)
        return [(socket.AF_INET6 if literal.version == 6 else socket.AF_INET, address)]

    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise ValueError("Could not resolve website.") from error

    unique = []
    seen = set()
    for family, _socktype, _protocol, _canonname, sockaddr in answers:
        address = ipaddress.ip_address(sockaddr[0])
        if not address.is_global:
            raise ValueError("Private or non-public network addresses are blocked.")
        key = (family, sockaddr)
        if key not in seen:
            seen.add(key)
            unique.append((family, sockaddr))
    if not unique:
        raise ValueError("Could not resolve website.")
    return unique


def validate_url(url):
    parsed = urlparse(str(url))
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only HTTP and HTTPS are allowed.")
    if parsed.username or parsed.password:
        raise ValueError("URLs containing credentials are blocked.")
    if not parsed.hostname:
        raise ValueError("URL must include a host.")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as error:
        raise ValueError("URL contains an invalid port.") from error
    resolve_public_addresses(parsed.hostname, port)
    return url


def _connect_to_validated_url(url, timeout=10):
    parsed = urlparse(url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    last_error = None
    for family, sockaddr in resolve_public_addresses(parsed.hostname, port):
        upstream = socket.socket(family, socket.SOCK_STREAM)
        upstream.settimeout(timeout)
        try:
            upstream.connect(sockaddr)
            return upstream
        except OSError as error:
            last_error = error
            upstream.close()
    raise OSError("Could not connect to a validated public address.") from last_error


class _BoundedProxyServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, max_response_bytes, max_requests):
        self.max_response_bytes = max_response_bytes
        self.max_requests = max_requests
        self.request_count = 0
        self.response_bytes = 0
        self.policy_lock = threading.Lock()
        super().__init__(address, _BoundedProxyHandler)

    def reserve_request(self):
        with self.policy_lock:
            if self.request_count >= self.max_requests:
                return False
            self.request_count += 1
            return True

    def reserve_response_bytes(self, requested):
        with self.policy_lock:
            available = max(0, self.max_response_bytes - self.response_bytes)
            accepted = min(available, requested)
            self.response_bytes += accepted
            return accepted, accepted == requested


class _BoundedProxyHandler(socketserver.BaseRequestHandler):
    def _read_headers(self):
        data = bytearray()
        while len(data) <= MAX_HEADER_BYTES:
            chunk = self.request.recv(4096)
            if not chunk:
                return None
            data.extend(chunk)
            marker = data.find(b"\r\n\r\n")
            if marker >= 0:
                return bytes(data[:marker + 4])
        return None

    def _deny(self, status, reason):
        try:
            body = (reason + "\n").encode("utf-8")
            self.request.sendall(
                ("HTTP/1.1 " + str(status) + " " + reason + "\r\n"
                 "Connection: close\r\nContent-Length: " + str(len(body)) + "\r\n\r\n").encode("ascii")
                + body
            )
        except OSError:
            pass

    def handle(self):
        client = self.request
        client.settimeout(10)
        if not self.server.reserve_request():
            self._deny(429, "Request Limit Exceeded")
            return
        header = self._read_headers()
        if not header:
            return
        try:
            lines = header.decode("iso-8859-1").split("\r\n")
            method, target, version = lines[0].split(" ", 2)
            headers = [line for line in lines[1:] if line]
            lower_headers = {
                line.split(":", 1)[0].strip().lower(): line.split(":", 1)[1].strip()
                for line in headers if ":" in line
            }
            if any(key in lower_headers for key in ("authorization", "proxy-authorization", "cookie")):
                self._deny(403, "Credentials Blocked")
                return

            if method.upper() == "CONNECT":
                authority = urlparse("http://" + target)
                if not authority.hostname:
                    self._deny(400, "Invalid Target")
                    return
                _port = authority.port or 443
                checked_url = "https://" + target + "/"
                validate_url(checked_url)
                upstream = _connect_to_validated_url(checked_url)
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self._relay(client, upstream)
                return

            if method.upper() not in ("GET", "HEAD"):
                self._deny(403, "Request Method Blocked")
                return
            parsed = urlparse(target)
            if not parsed.scheme or not parsed.hostname:
                self._deny(400, "Absolute URL Required")
                return
            validate_url(target)
            upstream = _connect_to_validated_url(target)
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            forwarded_headers = [line for line in headers if not line.lower().startswith("proxy-connection:")]
            forwarded_headers = [line for line in forwarded_headers if not line.lower().startswith("connection:")]
            request_bytes = (method + " " + path + " " + version + "\r\n"
                             + "\r\n".join(forwarded_headers)
                             + "\r\nConnection: close\r\n\r\n").encode("iso-8859-1")
            upstream.sendall(request_bytes)
            self._relay(client, upstream)
        except (ValueError, OSError, UnicodeError):
            self._deny(403, "Network Request Blocked")

    def _relay(self, client, upstream):
        client.settimeout(None)
        upstream.settimeout(None)
        try:
            while True:
                readable, _, _ = select.select((client, upstream), (), (), 5)
                if not readable:
                    continue
                for source in readable:
                    data = source.recv(65536)
                    if not data:
                        return
                    if source is upstream:
                        accepted, complete = self.server.reserve_response_bytes(len(data))
                        if accepted:
                            client.sendall(data[:accepted])
                        if not complete:
                            return
                    else:
                        upstream.sendall(data)
        except OSError:
            return
        finally:
            try:
                upstream.close()
            except OSError:
                pass


@contextmanager
def bounded_browser_proxy(max_response_bytes, max_requests):
    server = _BoundedProxyServer(("127.0.0.1", 0), max_response_bytes, max_requests)
    thread = threading.Thread(target=server.serve_forever, name="kxko-browser-proxy", daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_address[1])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _validate_browser_request(request, redirect_state, max_redirects):
    if request.method.upper() not in ("GET", "HEAD"):
        raise ValueError("Only read-only browser requests are allowed.")
    headers = {key.lower(): value for key, value in request.headers.items()}
    if any(key in headers for key in ("authorization", "proxy-authorization", "cookie")):
        raise ValueError("Authenticated browser requests are blocked.")
    validate_url(request.url)
    if request.is_navigation_request() and request.redirected_from is not None:
        redirect_state["count"] += 1
        if redirect_state["count"] > max_redirects:
            raise ValueError("The browser redirect limit was reached.")


def browser_action(
    action,
    timeout_seconds=None,
    max_response_bytes=DEFAULT_MAX_RESPONSE_BYTES,
    max_requests=50,
    max_redirects=8,
    max_content_chars=10000,
    navigation_timeout_seconds=30,
):
    kind = action.get("type")

    deadline = None
    if timeout_seconds is not None:
        if timeout_seconds <= 0:
            raise TimeoutError("No cycle time remains for browser access.")
        deadline = time.monotonic() + min(timeout_seconds, navigation_timeout_seconds)

    def remaining_ms(default):
        if deadline is None:
            return default
        remaining = int((deadline - time.monotonic()) * 1000)
        if remaining <= 0:
            raise TimeoutError("The cycle runtime limit was reached during browser access.")
        return min(default, remaining)

    with bounded_browser_proxy(max_response_bytes, max_requests) as proxy_url:
        with sync_playwright() as playwright:
            launch_options = {
                "headless": True,
                "proxy": {"server": proxy_url, "bypass": ""},
                "args": ["--proxy-bypass-list=<-loopback>"],
            }
            if deadline is not None:
                launch_options["timeout"] = remaining_ms(30000)
            browser = playwright.chromium.launch(**launch_options)
            context = None
            try:
                context = browser.new_context(
                    accept_downloads=False,
                    service_workers="block",
                    java_script_enabled=False,
                )
                page = context.new_page()
                page.set_default_timeout(remaining_ms(15000))
                redirect_state = {"count": 0, "requests": 0}

                def check_request(route):
                    try:
                        redirect_state["requests"] += 1
                        if redirect_state["requests"] > max_requests:
                            raise ValueError("The browser request limit was reached.")
                        _validate_browser_request(route.request, redirect_state, max_redirects)
                        route.continue_()
                    except Exception:
                        route.abort()

                page.route("**/*", check_request)

                if kind == "browser_search":
                    query = str(action.get("query", "")).strip()[:200]
                    if not query:
                        raise ValueError("Search query is empty.")
                    url = "https://www.bing.com/search?" + urlencode({"q": query})
                elif kind == "browser_open":
                    url = validate_url(action.get("url", ""))
                else:
                    raise ValueError("Unsupported browser action.")

                response = page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=remaining_ms(30000),
                )

                if deadline is None:
                    page.wait_for_timeout(1500)
                else:
                    page.wait_for_timeout(min(1500, remaining_ms(1500)))
                    page.set_default_timeout(remaining_ms(15000))

                results = []
                if kind == "browser_search":
                    for item in page.locator("li.b_algo").all()[:10]:
                        try:
                            heading = item.locator("h2 a").first
                            title = heading.inner_text()
                            link = heading.get_attribute("href")
                            description = item.locator("p").first.inner_text()
                            if link:
                                results.append({
                                    "title": title[:1000],
                                    "url": link[:2048],
                                    "description": description[:4000],
                                })
                        except Exception:
                            continue

                return {
                    "title": page.title()[:1000],
                    "url": page.url[:2048],
                    "status": response.status if response else None,
                    "results": results,
                    "content": page.locator("body").inner_text()[:max_content_chars],
                }
            finally:
                if context is not None:
                    context.close()
                browser.close()

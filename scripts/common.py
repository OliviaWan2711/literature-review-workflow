"""Private local state, credential access and constrained HTTP."""
import contextlib
import datetime as dt
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

APP = "Social Science Literature Search"
USER_AGENT = "SocialScienceLiteratureSearch/1.0"
HOME = Path.home() / ".config" / "social-science-literature-search"
ROOT = Path(__file__).resolve().parents[1]
IDENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
os.umask(0o077)


class Problem(Exception):
    pass


class HTTPProblem(Problem):
    def __init__(self, status, retry=None, location=None):
        self.status = status
        self.retry = retry
        self.location = location
        super().__init__(f"HTTP {status}")


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def digest(value):
    return hashlib.sha256(value).hexdigest()


def chinese_output(config, text=""):
    language = config.get("output_language", "auto")
    return language == "zh" or (language == "auto" and len(re.findall(r"[\u3400-\u9fff]", text)) >= 8)


def read(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write(path, value):
    with atomic(path) as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, default=str)
        stream.write("\n")


@contextlib.contextmanager
def atomic(path, binary=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="wb" if binary else "w", encoding=None if binary else "utf-8",
        prefix=".partial-", delete=False
    ) as stream:
        tmp = Path(stream.name)
        try:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


@contextlib.contextmanager
def lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def credential(name):
    value = os.environ.get(name, "").strip()
    if not value and name == "OPENALEX_API_KEY":
        saved = HOME / "openalex.key"
        if saved.exists() or saved.is_symlink():
            return credential_file(saved)
    if not value and os.uname().sysname == "Darwin":
        try:
            proc = subprocess.run(
                ["/usr/bin/security", "find-generic-password", "-s", f"ssls.{name}",
                 "-a", os.environ.get("USER", ""), "-w"],
                capture_output=True, text=True, timeout=5, check=False
            )
            return proc.stdout.strip() if proc.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            pass
    return value


def credential_file(path):
    if path.is_symlink() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise Problem("Credential file must be a regular private file with mode 0600")
    if not path.is_file():
        raise Problem("Credential file must be a regular private file")
    return path.read_text().strip()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Do not send loopback requests through a configured external proxy.
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def request(url, *, method="GET", data=None, headers=None, limit=16 * 1024**2, timeout=22, retry=0):
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"User-Agent": USER_AGENT, **(headers or {})})
    for attempt in range(retry + 1):
        try:
            with DIRECT.open(req, timeout=timeout) as resp:
                if int(resp.headers.get("Content-Length", "0")) > limit:
                    raise Problem("Response exceeds size limit")
                body = resp.read(limit + 1)
                if len(body) > limit:
                    raise Problem("Response exceeds size limit")
                return body, resp.headers
        except urllib.error.HTTPError as exc:
            retry_after = exc.headers.get("Retry-After", "")
            can_retry = exc.code in (429, 502, 503, 504) and attempt < retry
            if not can_retry or (retry_after and (not retry_after.isdigit() or int(retry_after) > 12)):
                raise HTTPProblem(exc.code, retry_after or None, exc.headers.get("Location")) from None
            time.sleep(float(retry_after or 2 ** (attempt + 1)))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise Problem(f"Network or response error ({type(exc).__name__})") from None


def endpoint(base, path, params=None):
    return base + path + ("?" + urllib.parse.urlencode(params) if params else "")


def json_request(url, **kwargs):
    body, headers = request(url, **kwargs)
    try:
        return json.loads(body) if body else None, headers
    except ValueError:
        raise Problem("Invalid JSON response") from None


def public_link(url):
    try:
        p = urllib.parse.urlsplit(url or "")
        if p.scheme != "https" or not p.hostname or p.username or p.password or p.port not in (None, 443):
            return ""
        if "." not in p.hostname or p.hostname.endswith((".local", ".internal", ".localhost")):
            return ""
        try:
            if not ipaddress.ip_address(p.hostname).is_global:
                return ""
        except ValueError:
            pass
        pairs = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        if any(re.search(r"token|key|password|cookie|signat|auth|session|ticket|secret|credential|policy|expires", key, re.I)
               for key, _ in pairs):
            return ""
        return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, p.query, ""))
    except (TypeError, ValueError):
        return ""


def pdf_host_allowed(url):
    host = urllib.parse.urlsplit(url).hostname
    forbidden = ("jstor.org", "openalex.org", "doi.org", "google.com")
    return not any(host == domain or host.endswith("." + domain) for domain in forbidden)


def external_pdf(url, limit, relay_hosts=()):
    # OA URLs are untrusted. Validate every redirect, disallow credentials and
    # private destinations, never attach session cookies or cross-host auth.
    for _ in range(6):
        url = public_link(url)
        if not url or not pdf_host_allowed(url):
            raise Problem("URL requires institutional or separate budgeted access")
        host = urllib.parse.urlsplit(url).hostname
        try:
            addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            ips = [ipaddress.ip_address(row[4][0]) for row in addresses]
            managed_relay = host in relay_hosts and all(ip in ipaddress.ip_network("198.18.0.0/15") for ip in ips)
            if not ips or (not managed_relay and any(not ip.is_global for ip in ips)):
                raise Problem("Host is not a public internet destination")
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/pdf"})
            with DIRECT.open(req, timeout=22) as resp:
                if int(resp.headers.get("Content-Length", "0")) > limit:
                    raise Problem("PDF exceeds size limit")
                body = resp.read(limit + 1)
                if len(body) > limit:
                    raise Problem("PDF exceeds size limit")
                return body
        except urllib.error.HTTPError as exc:
            loc = exc.headers.get("Location")
            if exc.code in (301, 302, 303, 307, 308) and loc:
                url = urllib.parse.urljoin(url, loc)
                continue
            raise HTTPProblem(exc.code, exc.headers.get("Retry-After")) from None
        except (urllib.error.URLError, OSError, ValueError):
            raise Problem("OA download unavailable") from None
    raise Problem("Too many redirects")

"""A small GitHub REST client: stdlib only, cached, rate-limit aware."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterator

from . import __version__

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
FOREVER = float("inf")


class GitHubError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class RateLimited(GitHubError):
    def __init__(self, reset_epoch: int | None, authenticated: bool):
        self.reset_epoch = reset_epoch
        wait = ""
        if reset_epoch:
            mins = max(1, int((reset_epoch - time.time()) / 60) + 1)
            wait = f" It resets in about {mins} min."
        hint = "" if authenticated else " Set GITHUB_TOKEN to raise the limit from 60 to 5,000 requests an hour."
        super().__init__(f"GitHub API rate limit reached.{wait}{hint}", 403)


class NotCached(GitHubError):
    pass


def find_token() -> str | None:
    for var in ("PARE_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(var):
            return os.environ[var].strip()
    gh = shutil.which("gh")
    if gh:
        try:
            out = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, timeout=5)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def ssl_context() -> ssl.SSLContext:
    """A verifying TLS context that also works on Pythons with no CA bundle configured."""
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca", 0) == 0:
        # python.org builds on macOS ship without a CA bundle until the user
        # runs "Install Certificates"; fall back to the system bundle.
        candidates = ["/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt"]
        try:
            import certifi  # type: ignore
            candidates.insert(0, certifi.where())
        except ImportError:
            pass
        for cafile in candidates:
            if os.path.exists(cafile):
                ctx.load_verify_locations(cafile=cafile)
                break
    return ctx


def default_cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "pare"


class GitHub:
    def __init__(self, token: str | None = None, cache_dir: str | os.PathLike | None = None,
                 ttl: float = 3600, offline: bool = False, api: str = API):
        self.token = token
        self.api = api.rstrip("/")
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.ttl = ttl
        self.offline = offline
        self.requests = 0
        self.cache_hits = 0
        self.remaining: int | None = None
        self.reset_epoch: int | None = None
        self._ctx: ssl.SSLContext | None = None

    # -- cache ---------------------------------------------------------------
    def _cache_file(self, url: str) -> Path | None:
        if not self.cache_dir:
            return None
        return self.cache_dir / (hashlib.sha256(url.encode()).hexdigest()[:32] + ".json")

    def _cache_read(self, url: str, ttl: float) -> Any:
        f = self._cache_file(url)
        if not f or not f.exists():
            return None
        try:
            entry = json.loads(f.read_text())
        except (OSError, ValueError):
            return None
        if not self.offline and ttl != FOREVER and time.time() - entry.get("at", 0) > ttl:
            return None
        self.cache_hits += 1
        return entry

    def _cache_write(self, url: str, body: Any) -> None:
        f = self._cache_file(url)
        if not f:
            return
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps({"at": time.time(), "url": url, "body": body}))
            tmp.replace(f)
        except OSError:
            pass

    # -- http ----------------------------------------------------------------
    def _open(self, url: str, accept: str) -> tuple[bytes, dict]:
        if self.offline:
            raise NotCached(f"offline and not cached: {url}")
        headers = {"Accept": accept, "User-Agent": f"pare-ci/{__version__}", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token and url.startswith(self.api):
            headers["Authorization"] = f"Bearer {self.token}"
        if self._ctx is None:
            self._ctx = ssl_context()
        last: Exception | None = None
        for attempt in range(3):
            req = urllib.request.Request(url, headers=headers)
            try:
                self.requests += 1
                with urllib.request.urlopen(req, timeout=30, context=self._ctx) as resp:
                    self._note_limits(resp.headers)
                    return resp.read(), dict(resp.headers)
            except urllib.error.HTTPError as exc:
                self._note_limits(exc.headers)
                body = exc.read().decode("utf-8", "replace")
                exc.close()
                if exc.code in (403, 429) and ("rate limit" in body.lower() or self.remaining == 0):
                    raise RateLimited(self.reset_epoch, bool(self.token)) from None
                if exc.code == 404:
                    raise GitHubError(f"Not found: {url}", 404) from None
                if exc.code == 401:
                    raise GitHubError("GitHub rejected the token (401). Check GITHUB_TOKEN.", 401) from None
                if exc.code >= 500 and attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    last = exc
                    continue
                try:
                    msg = json.loads(body).get("message", body[:200])
                except ValueError:
                    msg = body[:200]
                raise GitHubError(f"GitHub API {exc.code}: {msg}", exc.code) from None
            except (OSError, http.client.HTTPException) as exc:
                # URLError, timeouts (socket.timeout on Python 3.9 is not TimeoutError), resets, and
                # a response cut off mid-body (IncompleteRead) are all worth a retry.
                last = exc
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
        raise GitHubError(f"Could not reach GitHub: {last}")

    def _note_limits(self, headers) -> None:
        try:
            if headers.get("x-ratelimit-remaining") is not None:
                self.remaining = int(headers["x-ratelimit-remaining"])
            if headers.get("x-ratelimit-reset") is not None:
                self.reset_epoch = int(headers["x-ratelimit-reset"])
        except (TypeError, ValueError):
            pass

    def _url(self, path: str, params: dict | None) -> str:
        url = f"{self.api}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params, safe=">=<:")
        return url

    def is_cached(self, path: str, params: dict | None = None, ttl: float | None = None) -> bool:
        hits = self.cache_hits
        found = self._cache_read(self._url(path, params), self.ttl if ttl is None else ttl) is not None
        self.cache_hits = hits
        return found

    def get(self, path: str, params: dict | None = None, ttl: float | None = None) -> Any:
        url = self._url(path, params)
        ttl = self.ttl if ttl is None else ttl
        cached = self._cache_read(url, ttl)
        if cached is not None:
            return cached["body"]
        raw, _ = self._open(url, "application/vnd.github+json")
        body = json.loads(raw.decode("utf-8"))
        self._cache_write(url, body)
        return body

    def paginate(self, path: str, params: dict, key: str, limit: int, ttl: float | None = None) -> Iterator[dict]:
        page, seen = 1, 0
        while seen < limit:
            body = self.get(path, {**params, "per_page": 100, "page": page}, ttl=ttl)
            items = body.get(key, []) if isinstance(body, dict) else body
            if not items:
                return
            for item in items:
                yield item
                seen += 1
                if seen >= limit:
                    return
            if len(items) < 100:
                return
            page += 1

    def text(self, owner: str, repo: str, ref: str, path: str) -> str:
        """Fetch a file's text. Uses the raw host for anonymous access (no API cost)."""
        if self.token:
            url = f"{self.api}/repos/{owner}/{repo}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref)}"
            accept = "application/vnd.github.raw+json"
        else:
            url = f"{RAW}/{owner}/{repo}/{urllib.parse.quote(ref)}/{urllib.parse.quote(path)}"
            accept = "*/*"
        cache_key = f"text:{owner}/{repo}@{ref}:{path}"
        cached = self._cache_read(cache_key, self.ttl)
        if cached is not None:
            return cached["body"]
        raw, _ = self._open(url, accept)
        body = raw.decode("utf-8", "replace")
        self._cache_write(cache_key, body)
        return body

    def rate_limit(self) -> dict:
        """Current core limit. This endpoint does not count against the limit."""
        if self.offline:
            return {"limit": 0, "remaining": 0, "reset": 0}
        raw, _ = self._open(f"{self.api}/rate_limit", "application/vnd.github+json")
        core = json.loads(raw.decode())["resources"]["core"]
        self.remaining, self.reset_epoch = core["remaining"], core["reset"]
        return core

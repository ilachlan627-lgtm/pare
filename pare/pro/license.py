"""Licence keys for Pare Pro.

A key is ``PARE1.<payload>.<signature>``: a base64url JSON payload and an
Ed25519 signature over it. Keys are verified offline against the public key
below.

A key bought through the website carries its Paddle subscription ID (``sub``)
and expires a week after the paid period ends. When such a key is within
``RENEW_DAYS`` of expiring, Pare sends it to the licence server, which checks
the subscription with Paddle and returns a fresh key. That is the only network
call licensing ever makes; keys without ``sub`` never renew and never call out.
Renewed keys are cached on disk so a machine only asks once per period.

Pro features are free on public repositories; everything else needs a key in
``PARE_LICENSE`` or ``~/.config/pare/license``.
"""

from __future__ import annotations

import base64
import datetime as _dt
import http.client
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .. import __version__
from ..github import ssl_context
from ..plans import PRICING_URL
from . import ed25519

PUBLIC_KEY = bytes.fromhex(os.environ.get(
    "PARE_LICENSE_PUBLIC_KEY", "bf6b679dc47727fa4e52b3cf28f636adc508a4bd169d04410a75cc56218692dd"))
LICENSE_SERVER = "https://pare-licence.ilachlan627.workers.dev"
PREFIX = "PARE1"
BUY_URL = PRICING_URL   # where checkout is
RENEW_DAYS = 3          # start renewing this many days before a key expires
RENEW_TIMEOUT = 8.0     # seconds

PLANS = {
    "trial": "Trial",
    "starter": "Starter",
    "team": "Team",
    "business": "Business",
    "enterprise": "Enterprise",
}
ORG_PLANS = {"business", "enterprise", "trial"}   # plans that include org-wide scans


class LicenseError(Exception):
    pass


class LicenseRefused(LicenseError):
    """The licence server answered and will not renew this key (for example, the subscription ended)."""


class LicenseServerUnavailable(LicenseError):
    """The licence server could not be reached or gave an unusable answer. Nothing is known either way."""


@dataclass
class License:
    id: str
    customer: str
    plan: str
    expires: str          # YYYY-MM-DD
    repos: int | None = None
    sub: str | None = None  # Paddle subscription ID: present on keys that renew themselves

    @property
    def expired(self) -> bool:
        return _today() > self.expires

    @property
    def days_left(self) -> int:
        return (_dt.date.fromisoformat(self.expires) - _dt.date.fromisoformat(_today())).days

    @property
    def renews(self) -> bool:
        return bool(self.sub)

    def describe(self) -> str:
        cap = f", up to {self.repos} repositories" if self.repos else ""
        tail = ", renews automatically while the subscription is active" if self.sub else ""
        return f"{PLANS.get(self.plan, self.plan)} plan for {self.customer}{cap}, valid until {self.expires}{tail}"


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue(secret: bytes, *, customer: str, plan: str, expires: str, key_id: str, repos: int | None = None,
          sub: str | None = None) -> str:
    if plan not in PLANS:
        raise LicenseError(f"unknown plan {plan!r}")
    time.strptime(expires, "%Y-%m-%d")
    payload = {"id": key_id, "customer": customer, "plan": plan, "exp": expires}
    if repos:
        payload["repos"] = int(repos)
    if sub:
        payload["sub"] = sub
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    sig = ed25519.sign(secret, f"{PREFIX}.{body}".encode())
    return f"{PREFIX}.{body}.{_b64(sig)}"


def parse(key: str, public_key: bytes | None = None) -> License:
    """Verify a key's signature and return it. Raises LicenseError when invalid."""
    parts = key.strip().split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        raise LicenseError("not a Pare licence key")
    try:
        sig = _unb64(parts[2])
        ok = ed25519.verify(public_key or PUBLIC_KEY, f"{PREFIX}.{parts[1]}".encode(), sig)
        payload = json.loads(_unb64(parts[1]))
    except (ValueError, TypeError):
        raise LicenseError("licence key is malformed") from None
    if not ok:
        raise LicenseError("licence key signature is not valid")
    try:
        expires = str(payload["exp"])
        _dt.date.fromisoformat(expires)
        sub = payload.get("sub")
        return License(id=str(payload["id"]), customer=str(payload["customer"]), plan=str(payload["plan"]),
                       expires=expires, repos=payload.get("repos"), sub=str(sub) if sub else None)
    except KeyError:
        raise LicenseError("licence key is missing fields") from None
    except ValueError:
        raise LicenseError("licence key has an invalid expiry date") from None


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "pare" / "license"


def cache_path() -> Path:
    """Where renewed keys are kept. Never the file the user installed their key in."""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "pare" / "license-renewed"


def find_key() -> str | None:
    if os.environ.get("PARE_LICENSE"):
        return os.environ["PARE_LICENSE"].strip()
    path = config_path()
    try:
        return path.read_text().strip() or None
    except (FileNotFoundError, NotADirectoryError):
        return None
    except UnicodeDecodeError:
        raise LicenseError(f"{path} is not plain text. Install the key with `pare license <KEY>`.") from None
    except OSError as exc:   # left behind by `sudo pare license`, say
        raise LicenseError(f"can't read {path} ({exc.strerror or exc})") from None


def _cached(for_sub: str) -> tuple[str, License] | None:
    try:
        key = cache_path().read_text().strip()
        lic = parse(key)
    except (OSError, UnicodeDecodeError, LicenseError):
        return None
    return (key, lic) if lic.sub == for_sub else None


def write_private(path: Path, text: str) -> None:
    """Write a file only its owner can read, from the first byte (no window at the umask's mode)."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)   # O_CREAT's mode is ignored when the file already exists
        os.write(fd, text.encode())
    finally:
        os.close(fd)


def _save_cache(key: str) -> None:
    path = cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        write_private(tmp, key + "\n")
        tmp.replace(path)
    except OSError:
        pass  # a read-only or missing home directory only costs a renewal next time


def _rank(lic: License) -> tuple:
    """Order two keys of one subscription: the later expiry, then the one that covers more.

    An upgrade in the middle of a billing period changes the plan but not the expiry date.
    """
    return lic.expires, lic.plan in ORG_PLANS, lic.repos or float("inf")


def best(key: str) -> tuple[str, License]:
    """The installed key, or a better renewal of the same subscription from the cache."""
    lic = parse(key)
    if lic.sub:
        cached = _cached(lic.sub)
        if cached and _rank(cached[1]) > _rank(lic):
            return cached
    return key, lic


def current() -> License | None:
    """The licence in use, or None when absent. Raises LicenseError when present but invalid."""
    key = find_key()
    return best(key)[1] if key else None


def renewal_url() -> str:
    return (os.environ.get("PARE_LICENSE_SERVER") or LICENSE_SERVER).rstrip("/") + "/v1/renew"


def request_renewal(key: str, timeout: float = RENEW_TIMEOUT) -> str:
    """Ask the licence server for a fresh copy of a subscription key and return it.

    Raises LicenseRefused when the server says no, LicenseServerUnavailable when it can't be asked.
    """
    req = urllib.request.Request(
        renewal_url(), data=json.dumps({"key": key}).encode(), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "User-Agent": f"pare/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as resp:
            body = json.loads(resp.read(65536) or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read(65536) or b"{}")
        except (ValueError, OSError, http.client.HTTPException):
            body = {}
        finally:
            exc.close()
        message = body.get("error") if isinstance(body, dict) else None
        # Our server always says why. A 4xx without that is a proxy's or Cloudflare's own page, not a refusal.
        if isinstance(message, str) and message and 400 <= exc.code < 500 and exc.code not in (408, 429):
            raise LicenseRefused(message) from None
        raise LicenseServerUnavailable(f"the licence server returned HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise LicenseServerUnavailable(f"could not reach the licence server ({reason})") from None
    new = body.get("key") if isinstance(body, dict) else None
    if not isinstance(new, str):
        raise LicenseServerUnavailable("the licence server sent an unexpected reply")
    return new


def renew(key: str, lic: License) -> License:
    """Fetch, check and cache a renewal of a subscription key. Returns the renewed licence."""
    new_key = request_renewal(key)
    try:
        new = parse(new_key)
    except LicenseError as exc:
        raise LicenseServerUnavailable(f"the licence server sent a key that does not verify ({exc})") from None
    if new.sub != lic.sub:
        raise LicenseServerUnavailable("the licence server sent a key for a different subscription")
    _save_cache(new_key)
    return new


def require(feature: str, *, public: bool | None = None, org: bool = False) -> License | None:
    """Gate a Pro feature. Public repositories are free; otherwise a valid key is needed.

    A subscription key close to expiry is renewed first. If that fails, a key that has not
    expired yet still works; an expired one raises (LicenseServerUnavailable when the server
    could not be reached, so callers in CI can step aside instead of failing the build).
    """
    if public is True and not org:
        return None
    key = find_key()
    if not key:
        raise LicenseError(
            f"`{feature}` is a Pare Pro feature. It is free on public repositories; for private ones, "
            f"set PARE_LICENSE to a licence key. Plans: {BUY_URL}")
    key, lic = best(key)
    if lic.sub and lic.days_left <= RENEW_DAYS:
        try:
            lic = renew(key, lic)
        except LicenseServerUnavailable as exc:
            if lic.expired:
                raise LicenseServerUnavailable(
                    f"Your Pare licence key expired on {lic.expires} and could not be renewed: {exc}. "
                    "It renews automatically while your subscription is active, so try again shortly.") from None
        except LicenseRefused as exc:
            if lic.expired:
                raise LicenseError(f"Your Pare licence expired on {lic.expires}: {exc}") from None
    if lic.expired:
        raise LicenseError(f"Your Pare licence expired on {lic.expires}. Renew at {BUY_URL}")
    if org and lic.plan not in ORG_PLANS:
        raise LicenseError(f"Org-wide scans need the Business plan (you have {PLANS.get(lic.plan, lic.plan)}). {BUY_URL}")
    return lic

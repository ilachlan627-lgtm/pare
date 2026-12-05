"""Licence keys for Pare Pro.

A key is ``PARE1.<payload>.<signature>``: a base64url JSON payload and an
Ed25519 signature over it. Keys are verified offline against the public key
below, so nothing phones home and CI never depends on a licence server.

Pro features are free on public repositories; everything else needs a key in
``PARE_LICENSE`` or ``~/.config/pare/license``.
"""

from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

from .. import HOMEPAGE
from . import ed25519

PUBLIC_KEY = bytes.fromhex(os.environ.get(
    "PARE_LICENSE_PUBLIC_KEY", "bf6b679dc47727fa4e52b3cf28f636adc508a4bd169d04410a75cc56218692dd"))
PREFIX = "PARE1"
BUY_URL = f"{HOMEPAGE}#pricing"

PLANS = {
    "trial": "Trial",
    "team": "Team",
    "business": "Business",
    "enterprise": "Enterprise",
}
ORG_PLANS = {"business", "enterprise", "trial"}   # plans that include org-wide scans


class LicenseError(Exception):
    pass


@dataclass
class License:
    id: str
    customer: str
    plan: str
    expires: str          # YYYY-MM-DD
    repos: int | None = None

    @property
    def expired(self) -> bool:
        return time.strftime("%Y-%m-%d", time.gmtime()) > self.expires

    def describe(self) -> str:
        cap = f", up to {self.repos} repositories" if self.repos else ""
        return f"{PLANS.get(self.plan, self.plan)} plan for {self.customer}{cap}, valid until {self.expires}"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue(secret: bytes, *, customer: str, plan: str, expires: str, key_id: str, repos: int | None = None) -> str:
    if plan not in PLANS:
        raise LicenseError(f"unknown plan {plan!r}")
    time.strptime(expires, "%Y-%m-%d")
    payload = {"id": key_id, "customer": customer, "plan": plan, "exp": expires}
    if repos:
        payload["repos"] = int(repos)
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
        return License(id=str(payload["id"]), customer=str(payload["customer"]), plan=str(payload["plan"]),
                       expires=str(payload["exp"]), repos=payload.get("repos"))
    except KeyError:
        raise LicenseError("licence key is missing fields") from None


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "pare" / "license"


def find_key() -> str | None:
    if os.environ.get("PARE_LICENSE"):
        return os.environ["PARE_LICENSE"].strip()
    path = config_path()
    if path.exists():
        return path.read_text().strip() or None
    return None


def current() -> License | None:
    """The installed licence, or None when absent. Raises LicenseError when present but invalid."""
    key = find_key()
    return parse(key) if key else None


def require(feature: str, *, public: bool | None = None, org: bool = False) -> License | None:
    """Gate a Pro feature. Public repositories are free; otherwise a valid key is needed."""
    if public is True and not org:
        return None
    lic = current()
    if lic is None:
        raise LicenseError(
            f"`{feature}` is a Pare Pro feature. It is free on public repositories; for private ones, "
            f"set PARE_LICENSE to a licence key. Plans and trial keys: {BUY_URL}")
    if lic.expired:
        raise LicenseError(f"Your Pare licence expired on {lic.expires}. Renew at {BUY_URL}")
    if org and lic.plan not in ORG_PLANS:
        raise LicenseError(f"Org-wide scans need the Business plan (you have {PLANS.get(lic.plan, lic.plan)}). {BUY_URL}")
    return lic

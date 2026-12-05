"""GitHub-hosted runner list prices and runner classification.

Rates are USD per billed minute, taken from GitHub's published table
(docs.github.com/en/billing/reference/actions-runner-pricing) as read on
2026-12-05. GitHub rounds every job up to the next whole minute. Standard
runners are free in public repositories; larger runners are always billed.
Override any rate with ``--rate sku=price`` or a ``rates`` table in config.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

PRICING_AS_OF = "2026-12-05"

# Standard runners
RATES: dict[str, float] = {
    "linux-slim": 0.002,
    "linux": 0.006,
    "linux-arm": 0.005,
    "windows": 0.010,
    "windows-arm": 0.010,
    "macos": 0.062,
    "macos-large": 0.077,
    "macos-xlarge": 0.102,
}

# Larger runners, keyed by (os, arch, cores)
_LARGER: dict[tuple[str, str, int], float] = {
    ("linux", "x64", 4): 0.012, ("linux", "x64", 8): 0.022, ("linux", "x64", 16): 0.042,
    ("linux", "x64", 32): 0.082, ("linux", "x64", 64): 0.162, ("linux", "x64", 96): 0.252,
    ("windows", "x64", 4): 0.022, ("windows", "x64", 8): 0.042, ("windows", "x64", 16): 0.082,
    ("windows", "x64", 32): 0.162, ("windows", "x64", 64): 0.322, ("windows", "x64", 96): 0.552,
    ("linux", "arm", 4): 0.008, ("linux", "arm", 8): 0.014, ("linux", "arm", 16): 0.026,
    ("linux", "arm", 32): 0.050, ("linux", "arm", 64): 0.098,
    ("windows", "arm", 4): 0.014, ("windows", "arm", 8): 0.026, ("windows", "arm", 16): 0.050,
    ("windows", "arm", 32): 0.098, ("windows", "arm", 64): 0.194,
}
for (_os, _arch, _cores), _price in _LARGER.items():
    RATES[f"{_os}-{_cores}-core" + ("-arm" if _arch == "arm" else "")] = _price

STORAGE_PER_GB_MONTH = 0.25  # artifacts + packages, beyond the plan allowance

# Runner fleets that are billed by someone other than GitHub. We count their
# minutes but never invent a price for them.
_THIRD_PARTY = re.compile(
    r"^(namespace-|nscloud-|blacksmith-|depot-|buildjet-|warp-|ubicloud-|runs-on[,=/-]|cirun-|actuated-|bitrise-)",
    re.I,
)
_CORES = re.compile(r"(\d+)[-_ ]?(?:cores?|vcpu|cpu)\b", re.I)


@dataclass(frozen=True)
class Runner:
    sku: str          # key into the rate table, or "self-hosted" / "third-party" / "unknown"
    os: str           # linux | windows | macos | unknown
    hosted: bool      # True when GitHub bills for it
    larger: bool      # larger runners are billed even in public repositories
    label: str        # the label we matched on, for display


def classify(labels: list[str] | None, runner_group: str | None = None) -> Runner:
    """Map a job's runner labels to a billing SKU."""
    labels = [str(l) for l in (labels or []) if l]
    lowered = [l.lower() for l in labels]
    shown = labels[0] if labels else "unknown"
    if "self-hosted" in lowered:
        return Runner("self-hosted", _os_of(lowered), False, False, shown)
    for raw, low in zip(labels, lowered):
        if _THIRD_PARTY.match(low):
            return Runner("third-party", _os_of(lowered), False, False, raw)
    for raw, low in zip(labels, lowered):
        r = _classify_one(raw, low)
        if r:
            return r
    hosted_group = (runner_group or "").lower() == "github actions"
    if hosted_group:
        return Runner("linux", "linux", True, False, shown)
    return Runner("unknown", _os_of(lowered), False, False, shown)


def _os_of(lowered: list[str]) -> str:
    joined = " ".join(lowered)
    if "macos" in joined or "mac-" in joined:
        return "macos"
    if "windows" in joined or "win-" in joined:
        return "windows"
    if "ubuntu" in joined or "linux" in joined:
        return "linux"
    return "unknown"


def _classify_one(raw: str, low: str) -> Runner | None:
    arm = bool(re.search(r"(^|[-_])(arm|arm64|aarch64)($|[-_])", low))
    cores_m = _CORES.search(low)
    cores = int(cores_m.group(1)) if cores_m else None
    if low.startswith("macos"):
        if "xlarge" in low:
            return Runner("macos-xlarge", "macos", True, True, raw)
        if "large" in low:
            return Runner("macos-large", "macos", True, True, raw)
        return Runner("macos", "macos", True, False, raw)
    if low.startswith("windows"):
        if cores and cores > 2:
            sku = f"windows-{cores}-core" + ("-arm" if arm else "")
            if sku in RATES:
                return Runner(sku, "windows", True, True, raw)
        return Runner("windows-arm" if arm else "windows", "windows", True, False, raw)
    if low.startswith("ubuntu") or low.startswith("linux"):
        if "slim" in low:
            return Runner("linux-slim", "linux", True, False, raw)
        if cores and cores > 2:
            sku = f"linux-{cores}-core" + ("-arm" if arm else "")
            if sku in RATES:
                return Runner(sku, "linux", True, True, raw)
        return Runner("linux-arm" if arm else "linux", "linux", True, False, raw)
    return None


def billed_minutes(seconds: float) -> int:
    """GitHub rounds each job up to the next whole minute."""
    if seconds <= 0:
        return 0
    return int(math.ceil(seconds / 60.0))


def rate_for(runner: Runner, rates: dict[str, float] | None = None) -> float:
    table = rates or RATES
    return float(table.get(runner.sku, 0.0))

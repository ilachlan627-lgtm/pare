"""Scan orchestration: fetch, cost, run rules, build the report."""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .github import FOREVER, GitHub, GitHubError, RateLimited
from .history import History, JobSample, Run, choose_samples, parse_time
from .pricing import PRICING_AS_OF, RATES
from .rules import Context, Finding, run_rules
from .workflow import Workflow, WorkflowError, load_workflow

WORKFLOW_DIR = ".github/workflows"

# GitHub returns at most this many runs for a listing filtered by `created`, however many pages are asked for.
# A busy repository can pass it inside 30 days, so the window is split until each part fits.
GITHUB_RUN_CAP = 1000


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def list_runs(gh: GitHub, owner: str, name: str, since: float, since_s: str, now: float,
              limit: int) -> tuple[list[dict], bool]:
    """Every run created since `since`, newest first, up to `limit`. Returns (runs, truncated)."""
    path = f"/repos/{owner}/{name}/actions/runs"
    first = list(gh.paginate(path, {"created": f">={since_s}"}, "workflow_runs", min(limit, GITHUB_RUN_CAP)))
    if len(first) < GITHUB_RUN_CAP or limit <= GITHUB_RUN_CAP:
        return first, len(first) >= limit

    found: dict[int, dict] = {}
    hit_cap = False

    def fetch(lo: int, hi: int) -> None:
        nonlocal hit_cap
        if len(found) >= limit:
            return
        items = list(gh.paginate(path, {"created": f"{_iso(lo)}..{_iso(hi)}"}, "workflow_runs", GITHUB_RUN_CAP))
        if len(items) >= GITHUB_RUN_CAP:
            if hi - lo > 60:
                mid = (lo + hi) // 2
                fetch(mid + 1, hi)  # newest half first, so a `limit` cut keeps the most recent runs
                fetch(lo, mid)
                return
            hit_cap = True  # over 1,000 runs in one minute: keep what GitHub gives
        for item in items:
            found.setdefault(item["id"], item)

    fetch(int(since), int(now))
    runs = sorted(found.values(), key=lambda r: (r.get("created_at") or "", r["id"]), reverse=True)
    return runs[:limit], hit_cap or len(runs) >= limit


ARTIFACT_PAGES = 3            # read at most the 300 newest artifacts
ARTIFACT_SAMPLE_SECONDS = 86400  # stop once the artifacts read cover a day of uploads
ARTIFACT_DEFAULT_KEEP = 90 * 86400


def artifact_storage(gh: GitHub, owner: str, name: str, now: float) -> tuple[int | None, int]:
    """Bytes of artifacts the repository keeps, and how many artifacts an estimate rests on.

    When GitHub lists every artifact, the bytes are the exact sum of those not yet expired and the
    second value is 0. A longer list can't be scaled by its count, because the count includes
    expired artifacts: on a busy repository it is mostly history. Instead the newest artifacts give
    the upload rate, and storage held at a steady rate is what is uploaded per second times the
    seconds each upload is kept (Little's law), capped at what the listed count could hold.
    """
    path = f"/repos/{owner}/{name}/actions/artifacts"
    listed: list[dict] = []
    total = 0
    for page in range(1, ARTIFACT_PAGES + 1):
        body = gh.get(path, {"per_page": 100, "page": page})
        items = body.get("artifacts", []) if isinstance(body, dict) else []
        total = max(total, int(body.get("total_count") or 0) if isinstance(body, dict) else 0)
        listed.extend(items)
        if len(items) < 100 or len(listed) >= total:
            break
        created = [t for t in (parse_time(a.get("created_at")) for a in listed) if t]
        if created and now - min(created) >= ARTIFACT_SAMPLE_SECONDS:
            break
    if not listed:
        return None, 0
    sizes = [int(a.get("size_in_bytes") or 0) for a in listed]
    if len(listed) >= total:
        return sum(s for s, a in zip(sizes, listed) if not a.get("expired")), 0
    created = [parse_time(a.get("created_at")) for a in listed]
    known = [t for t in created if t]
    if not known:
        return None, 0
    window = max(now - min(known), 3600.0)  # every artifact read was uploaded in this time
    kept = 0.0
    for a, s, made in zip(listed, sizes, created):
        if made:
            expires = parse_time(a.get("expires_at"))
            kept += s * (expires - made if expires and expires > made else ARTIFACT_DEFAULT_KEEP)
    ceiling = sum(sizes) / len(listed) * total
    return int(min(kept / window, ceiling)), len(listed)


@dataclass
class Options:
    days: int = 30
    max_runs: int = 1000
    sample: int | None = None          # job-detail requests to spend; None = decide from the rate limit
    disabled: set[str] = field(default_factory=set)
    rates: dict[str, float] = field(default_factory=lambda: dict(RATES))
    now: float | None = None           # fixed clock, for reproducible scans from a cache
    ref: str | None = None


@dataclass
class Report:
    repo: str
    generated_at: float
    public: bool | None
    default_branch: str
    window_days: float
    workflows: list[Workflow]
    findings: list[Finding]
    history: History | None
    coverage: dict[str, Any]
    notes: list[str]
    errors: list[str]
    context: Context | None = None

    # -- numbers -------------------------------------------------------------
    @property
    def spend_rows(self) -> list[dict[str, Any]]:
        if not self.history:
            return []
        h = self.history
        names = {w.path: w.name for w in self.workflows}
        rows = []
        for path, s in h.spend().items():
            rows.append({
                "path": path, "name": names.get(path) or s["name"] or path,
                "runs_per_month": round(s["runs"] * h.month, 1),
                "monthly_usd": round(h.monthly(s["usd"]), 2),
                "monthly_minutes": round(h.monthly(s["minutes"]), 1),
                "confidence": h.confidence(path),
                "active": path in names,
            })
        rows.sort(key=lambda r: r["monthly_usd"], reverse=True)
        return rows

    @property
    def monthly_usd(self) -> float:
        return sum(r["monthly_usd"] for r in self.spend_rows)

    @property
    def monthly_minutes(self) -> float:
        return sum(r["monthly_minutes"] for r in self.spend_rows)

    def savings(self, kind: str) -> float:
        return sum(f.monthly_usd or 0 for f in self.findings if f.kind == kind)

    @property
    def measured_usd(self) -> float:
        return min(self.savings("measured"), self.monthly_usd) if self.history else 0.0

    @property
    def estimated_usd(self) -> float:
        room = max(0.0, self.monthly_usd - self.measured_usd)
        compute = sum(f.monthly_usd or 0 for f in self.findings if f.kind == "estimate" and f.rule != "artifact-storage")
        storage = sum(f.monthly_usd or 0 for f in self.findings if f.rule == "artifact-storage")
        return min(compute, room) + storage

    def to_dict(self) -> dict:
        h = self.history
        return {
            "tool": {"name": "pare", "version": __version__},
            "repo": self.repo,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.generated_at)),
            "public": self.public,
            "default_branch": self.default_branch,
            "window_days": round(self.window_days, 1),
            "pricing_as_of": PRICING_AS_OF,
            "coverage": self.coverage,
            "spend": {
                "monthly_usd": round(self.monthly_usd, 2),
                "monthly_minutes": round(self.monthly_minutes, 1),
                "by_workflow": self.spend_rows,
                "by_os": {k: round(h.monthly(v), 2) for k, v in h.spend_by_os().items()} if h else {},
            },
            "savings": {
                "measured_monthly_usd": round(self.measured_usd, 2),
                "estimated_monthly_usd": round(self.estimated_usd, 2),
                "auto_fixable": sum(1 for f in self.findings if f.fix == "auto"),
            },
            "findings": [f.to_dict() for f in self.findings],
            "notes": self.notes,
            "errors": self.errors,
        }


# ---------------------------------------------------------------------------
# local workflows
# ---------------------------------------------------------------------------
def checkout_root(target: str | os.PathLike) -> Path:
    """The checkout that a `.github/workflows` folder, or a file in it, belongs to. Any other path comes back as it is.

    Run history and lockfiles are known by their path from the top of the repository.
    """
    path = Path(target)
    folder = (path.parent if path.is_file() else path).resolve()
    return folder.parent.parent if folder.parts[-2:] == (".github", "workflows") else path


def load_local_workflows(root: str | os.PathLike) -> tuple[list[Workflow], list[str]]:
    root = Path(root)
    wf_dir = root / WORKFLOW_DIR if (root / WORKFLOW_DIR).is_dir() else root
    # Any other folder is searched too, but its YAML need not be workflows (docker-compose.yml, a playbook).
    mixed = wf_dir.is_dir() and wf_dir.resolve().parts[-2:] != (".github", "workflows")
    workflows, errors = [], []
    if wf_dir.is_file():
        files = [wf_dir]
        base = wf_dir.parent
    else:
        files = sorted(p for p in wf_dir.glob("*") if p.suffix in (".yml", ".yaml"))
        base = root
    top = checkout_root(root)
    if top != root:   # the workflows folder, or one file in it, was named
        base, files = top, [top / WORKFLOW_DIR / f.name for f in files]
    for f in files:
        try:
            rel = str(f.relative_to(base)) if f.is_relative_to(base) else f.name
        except ValueError:
            rel = f.name
        try:
            wf = load_workflow(rel.replace(os.sep, "/"), f.read_bytes().decode("utf-8"))   # bytes: keeps CRLF
        except (WorkflowError, OSError, UnicodeDecodeError) as exc:
            if not mixed:
                errors.append(f"{rel}: {exc}")
            continue
        if not mixed or ("on" in wf.raw and "jobs" in wf.raw):
            workflows.append(wf)
    return workflows, errors


def local_files(root: str | os.PathLike) -> set[str] | None:
    """Tracked file paths in a local checkout, for lockfile checks."""
    root = checkout_root(root)
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files"], capture_output=True, text=True, timeout=20)
        if out.returncode == 0:
            return set(out.stdout.splitlines())
    except (OSError, subprocess.SubprocessError):
        pass
    return {p.name for p in root.iterdir() if p.is_file()} if root.is_dir() else None


def repo_from_git(root: str | os.PathLike) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(checkout_root(root)), "remote", "get-url", "origin"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    url = out.stdout.strip()
    if out.returncode != 0 or "github.com" not in url:
        return None
    tail = url.split("github.com", 1)[1].lstrip(":/")
    tail = tail[:-4] if tail.endswith(".git") else tail
    parts = tail.split("/")
    return "/".join(parts[:2]) if len(parts) >= 2 else None


def local_default_branch(root: str | os.PathLike) -> str:
    """A checkout's default branch: from the CI event, else from what `git clone` recorded, else `main`."""
    event = os.environ.get("GITHUB_EVENT_PATH")
    if event:
        try:
            name = json.loads(Path(event).read_text(encoding="utf-8"))["repository"]["default_branch"]
            if isinstance(name, str) and name:
                return name
        except (OSError, ValueError, KeyError, TypeError):
            pass   # a schedule's payload, for one, may not carry the repository
    path = Path(root)
    try:
        out = subprocess.run(["git", "-C", str(path.parent if path.is_file() else path), "symbolic-ref", "--quiet",
                              "--short", "refs/remotes/origin/HEAD"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "main"
    name = out.stdout.strip()
    return name[len("origin/"):] if out.returncode == 0 and name.startswith("origin/") else "main"


def lint(root: str | os.PathLike, default_branch: str = "main", disabled: set[str] | None = None) -> Report:
    workflows, errors = load_local_workflows(root)
    ctx = Context(default_branch=default_branch, files=local_files(root))
    findings = run_rules(workflows, ctx, disabled)
    return Report(repo=str(root), generated_at=time.time(), public=None, default_branch=default_branch,
                  window_days=0, workflows=workflows, findings=findings, history=None,
                  coverage={"mode": "static"}, notes=[], errors=errors, context=ctx)


# ---------------------------------------------------------------------------
# remote scan
# ---------------------------------------------------------------------------
def scan(repo: str, gh: GitHub, opts: Options | None = None, local_root: str | os.PathLike | None = None,
         progress: Callable[[str], None] | None = None) -> Report:
    opts = opts or Options()
    opts.rates = {**RATES, **(opts.rates or {})}
    say = progress or (lambda _msg: None)
    owner, name = repo.split("/", 1)
    now = opts.now or time.time()
    # Snap the window to midnight UTC so repeat scans on the same day reuse the cache.
    since = (now - opts.days * 86400) // 86400 * 86400
    notes: list[str] = []
    errors: list[str] = []

    say(f"Reading {repo}")
    meta = gh.get(f"/repos/{owner}/{name}")
    default_branch = meta.get("default_branch") or "main"
    public = not meta.get("private", False)
    ref = opts.ref or default_branch

    # Workflow files: prefer the local checkout (what the fixer will edit).
    files: set[str] | None = None
    if local_root:
        workflows, errors = load_local_workflows(local_root)
        files = local_files(local_root)
    else:
        workflows = []
        try:
            listing = gh.get(f"/repos/{owner}/{name}/contents/{WORKFLOW_DIR}", {"ref": ref})
        except GitHubError as exc:
            if exc.status != 404:
                raise
            listing = []
        for item in listing if isinstance(listing, list) else []:
            if item.get("type") == "file" and item["name"].endswith((".yml", ".yaml")):
                try:
                    workflows.append(load_workflow(item["path"], gh.text(owner, name, ref, item["path"])))
                except WorkflowError as exc:
                    errors.append(f"{item['path']}: {exc}")
        try:
            root_listing = gh.get(f"/repos/{owner}/{name}/contents/", {"ref": ref})
            files = {i["path"] for i in root_listing if i.get("type") == "file"}
        except (GitHubError, TypeError):
            files = None

    say(f"Listing workflow runs from the last {opts.days} days")
    since_s = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since))
    raw_runs, truncated = list_runs(gh, owner, name, since, since_s, now, opts.max_runs)
    runs = [Run.from_api(r) for r in raw_runs]
    if truncated:
        notes.append(f"Run list capped at {opts.max_runs:,} runs; the window was shortened to match and monthly "
                     f"figures are scaled from it. Raise --max-runs to cover the full {opts.days} days.")

    # How many job-detail requests can we afford? Cached runs are free.
    budget = opts.sample if opts.sample is not None else (250 if gh.token else 40)
    chosen = choose_samples(runs, budget)

    def jobs_cached(run: Run) -> bool:
        return gh.is_cached(f"/repos/{owner}/{name}/actions/runs/{run.id}/jobs",
                            {"filter": "latest", "per_page": 100, "page": 1}, FOREVER)

    if not gh.offline:
        try:
            affordable = max(0, gh.rate_limit()["remaining"] - 5)
        except GitHubError:
            affordable = budget
        uncached = [r for r in chosen if not jobs_cached(r)]
        if len(uncached) > affordable:
            keep = {r.id for r in chosen if r not in uncached}
            keep |= {r.id for r in choose_samples(runs, affordable) if not jobs_cached(r)}
            chosen = [r for r in chosen if r.id in keep] + [r for r in choose_samples(runs, affordable)
                                                            if r.id in keep and r not in chosen]
            notes.append("GitHub API rate limit is low, so fewer runs were sampled for job-level costs."
                         + ("" if gh.token else " Set GITHUB_TOKEN for a full-depth scan."))
    say(f"Sampling job-level billing for {len(chosen)} of {len(runs)} runs")
    samples: dict[int, list[JobSample]] = {}
    server_errors = 0
    for run in chosen:
        try:
            jobs = list(gh.paginate(f"/repos/{owner}/{name}/actions/runs/{run.id}/jobs", {"filter": "latest"},
                                    "jobs", 500, ttl=FOREVER))
        except RateLimited:
            notes.append("Hit the GitHub API rate limit while sampling jobs; costs use the samples collected so far.")
            break
        except GitHubError as exc:
            if exc.status in (404, 410) or gh.offline:
                continue
            if exc.status is not None and exc.status >= 500:
                server_errors += 1  # GitHub's fault, and only this run's; keep the scan
                continue
            raise
        parsed = [s for s in (JobSample.from_api(j, opts.rates) for j in jobs) if s]
        samples[run.id] = parsed
    if server_errors:
        notes.append(f"GitHub returned a server error for {server_errors} of the {len(chosen)} sampled runs; "
                     "those runs are priced from their wall-clock time instead of job by job.")

    try:
        artifact_bytes, artifact_sample = artifact_storage(gh, owner, name, now)
    except GitHubError:
        artifact_bytes, artifact_sample = None, 0

    history = History(runs, samples, since=since, now=now, default_branch=default_branch, public=public,
                      rates=opts.rates, truncated=truncated)
    ctx = Context(default_branch=default_branch, history=history, files=files,
                  artifact_bytes=artifact_bytes, artifact_sample=artifact_sample, rates=opts.rates)
    findings = run_rules(workflows, ctx, opts.disabled)

    if public:
        notes.append("Public repository: GitHub does not bill standard runners here. Dollar figures show the same "
                     "usage at private-repository list prices.")
    unpriced = history.unpriced_minutes()
    if unpriced:
        kinds = ", ".join(f"{k} ({v:,.0f} sampled min)" for k, v in sorted(unpriced.items()))
        notes.append(f"Some jobs run on runners GitHub does not bill ({kinds}). Their minutes are counted but "
                     f"priced at $0; pass --rate to price them.")
    unsampled = [w.path for w in workflows if w.path not in history.profiles
                 and any(r.path == w.path and r.ran for r in runs)]
    if unsampled:
        notes.append(f"{len(unsampled)} workflow(s) had no job-level sample and are priced at the repository's "
                     f"average rate (marked low confidence).")

    coverage = {
        "mode": "history", "runs": len(runs), "sampled_runs": len(samples),
        "sampled_jobs": sum(len(v) for v in samples.values()),
        "truncated": truncated, "authenticated": bool(gh.token),
        "api_requests": gh.requests, "cache_hits": gh.cache_hits,
    }
    return Report(repo=repo, generated_at=now, public=public, default_branch=default_branch,
                  window_days=history.window_days, workflows=workflows, findings=findings, history=history,
                  coverage=coverage, notes=notes, errors=errors, context=ctx)

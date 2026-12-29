"""Waste rules.

Every rule looks at a workflow file and, when run history is available, puts a
number on it. Findings come in three kinds:

* ``measured`` — the dollars come straight from run history (this happened);
* ``estimate`` — history plus one stated assumption (this is likely);
* ``hygiene``  — a risky or wasteful pattern with no dollars attached yet.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from fnmatch import fnmatchcase
from typing import Any

from .history import History, percentile, suggest_timeout
from .pricing import RATES, STORAGE_PER_GB_MONTH, billed_minutes, classify, rate_for
from .workflow import CACHING_ACTIONS, PR_EVENTS, SETUP_CACHE, Job, Step, Workflow

DEFAULT_TIMEOUT = 60          # used only when there is no history to learn from
CACHE_SAVING_SHARE = 0.5      # assumed share of install time a warm cache removes
RETENTION_DAYS = 7
COMMIT_TYPES = {"opened", "synchronize", "reopened", "ready_for_review"}   # PR activity that asks for a fresh build

_INSTALL_NAME = re.compile(r"\binstall\b.*\b(dep|dependenc|package|requirement|module)", re.I)


@dataclass
class Finding:
    rule: str
    title: str
    kind: str                      # measured | estimate | hygiene
    workflow: str | None
    detail: str
    remedy: str
    fix: str = "manual"            # auto | review | manual
    job: str | None = None
    line: int | None = None        # 1-based
    monthly_usd: float | None = None
    monthly_minutes: float | None = None
    evidence: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        if d["monthly_usd"] is not None:
            d["monthly_usd"] = round(d["monthly_usd"], 2)
        if d["monthly_minutes"] is not None:
            d["monthly_minutes"] = round(d["monthly_minutes"], 1)
        return d

    @property
    def key(self) -> tuple:
        """Identity for comparing two versions of a repo (ignores line numbers)."""
        return (self.rule, self.workflow, self.job)


@dataclass
class Context:
    default_branch: str = "main"
    history: History | None = None
    files: set[str] | None = None          # repo file paths, when known (for lockfile checks)
    artifact_bytes: int | None = None
    artifact_sample: int = 0               # >0: artifact_bytes is estimated from this many recent artifacts
    rates: dict[str, float] = field(default_factory=lambda: dict(RATES))


def _usd(n: float) -> str:
    return f"${n:,.2f}" if n < 100 else f"${n:,.0f}"


def _line(n: int | None) -> int | None:
    return None if n is None else n + 1


# ---------------------------------------------------------------------------
def _other_pr_types(wf: Workflow) -> list[str]:
    """PR activity types the workflow runs on that are not about a new commit, such as `labeled`."""
    out: list[str] = []
    for ev in PR_EVENTS:
        cfg = wf.triggers.get(ev)
        types = cfg.get("types") if isinstance(cfg, dict) else None
        out += [str(t) for t in (types if isinstance(types, list) else [types]) if t and t not in COMMIT_TYPES]
    return list(dict.fromkeys(out))


def rule_superseded(wf: Workflow, ctx: Context) -> list[Finding]:
    if wf.cancels_in_progress():
        return []
    hist = ctx.history
    waste = hist.superseded().get(wf.path) if hist else None
    pr = wf.has_trigger(*PR_EVENTS)
    push_cfg = wf.triggers.get("push") if "push" in wf.triggers else False
    branch_pushes = push_cfg is not False and not _push_limited_to(push_cfg, ctx.default_branch)
    if not waste and not pr and not branch_pushes:
        return []
    deploys = any(j.raw.get("environment") for j in wf.jobs)
    has_block = wf.concurrency is not None
    other = _other_pr_types(wf)
    fix = "auto" if pr and not deploys and not other and not has_block else ("review" if not has_block else "manual")
    line = wf.raw.key_line("concurrency") if has_block else wf.raw.key_line("on")
    f = Finding(
        rule="superseded-runs",
        title="Old runs keep billing after a newer commit is pushed",
        kind="hygiene", workflow=wf.path, line=_line(line), fix=fix,
        detail="This workflow has no `concurrency` group that cancels in-progress runs, so every push to a "
               "pull request leaves the previous run burning minutes to produce a result nobody will read.",
        remedy="Add a `concurrency` group keyed on the pull request and cancel in-progress runs for PR events.",
    )
    if other:
        names = ", ".join(f"`{t}`" for t in other)
        f.remedy += (f" This workflow also runs on {names}, which can cancel the build of a commit that is still "
                     f"current: check that the run replacing it does the same work.")
    if waste and waste["usd"] + waste["minutes"] > 0 and hist:
        f.kind = "measured"
        f.monthly_usd = hist.monthly(waste["usd"])
        f.monthly_minutes = hist.monthly(waste["minutes"])
        f.evidence = waste["evidence"]
        f.detail = (f"{waste['count']} runs in the last {hist.window_days:.0f} days kept running after a newer "
                    f"commit had already started the same workflow on the same branch. "
                    f"Nothing cancels them, so they billed {waste['minutes']:,.0f} minutes for results nobody used.")
    elif hist and not pr:
        return []  # only pushes, and history shows no overlap: nothing to say
    return [f]


def _matches_every_branch(patterns: Any) -> bool:
    items = patterns if isinstance(patterns, list) else [patterns]
    return any(str(p).strip() in ("*", "**") for p in items if p is not None)


def _push_limited_to(cfg: Any, default_branch: str) -> bool:
    """True when `push` cannot fire for ordinary feature branches."""
    if not isinstance(cfg, dict):
        return False
    if "branches" in cfg:
        return not _matches_every_branch(cfg["branches"])        # `branches: ['**']` is every branch
    if "branches-ignore" in cfg:
        return _matches_every_branch(cfg["branches-ignore"])     # ignoring a few still fires for the rest
    if ("tags" in cfg or "tags-ignore" in cfg) and "paths" not in cfg:
        return True  # tags-only: branch pushes do not trigger
    return False


_TAG_REF = re.compile(r"refs/tags|\bref_type\b|\bref_name\b")


def rule_duplicates(wf: Workflow, ctx: Context) -> list[Finding]:
    if "push" not in wf.triggers or "pull_request" not in wf.triggers:
        return []
    if _push_limited_to(wf.triggers.get("push"), ctx.default_branch):
        return []
    hist = ctx.history
    waste = hist.duplicates().get(wf.path) if hist else None
    on = wf.raw.get("on")
    line = wf.raw.key_line("on")
    if isinstance(on, dict) and on.key_line("push") is not None:
        line = on.key_line("push")
    f = Finding(
        rule="duplicate-runs",
        title="Every pull request commit is built twice",
        kind="hygiene", workflow=wf.path, line=_line(line), fix="review",
        detail="`push` fires for every branch and `pull_request` fires for the same commit, so a branch with an "
               "open pull request runs this workflow twice per push.",
        remedy=f"Limit `push` to `{ctx.default_branch}` (and release branches); pull requests still run on every commit.",
        data={"branch": ctx.default_branch},
    )
    push = wf.triggers.get("push")
    if _TAG_REF.search(wf.text) and not (isinstance(push, dict) and ("tags" in push or "tags-ignore" in push)):
        # A `branches` filter on its own also stops tag pushes, and with them any release job.
        f.data["tags"] = True
        f.remedy += " This workflow looks at the ref it runs on, so keep tag pushes with `tags: ['**']`."
    if waste and hist:
        f.kind = "measured"
        f.monthly_usd = hist.monthly(waste["usd"])
        f.monthly_minutes = hist.monthly(waste["minutes"])
        f.evidence = waste["evidence"]
        f.detail = (f"{waste['count']} commits in the last {hist.window_days:.0f} days ran this workflow twice: "
                    f"once for `push` and again for `pull_request`. The second copy billed "
                    f"{waste['minutes']:,.0f} minutes and told you nothing new.")
    return [f]


def rule_timeouts(wf: Workflow, ctx: Context) -> list[Finding]:
    missing = [j for j in wf.jobs if j.timeout is None and not j.is_reusable_call and j.runs_on is not None]
    if not missing:
        return []
    hist = ctx.history
    observed = hist.job_seconds(wf.path) if hist else {}
    timeouts: dict[str, dict] = {}
    waste_usd = waste_min = 0.0
    hung: list[tuple[float, str]] = []
    exposure = 0.0
    for job in missing:
        pat = job.name_pattern()
        rows = [(s, c, rid) for name, lst in observed.items() if pat.match(name) for (s, c, rid) in lst]
        ok = [s for s, c, _ in rows if c == "success"]
        suggestion = suggest_timeout(ok)
        timeouts[job.id] = {"minutes": suggestion or DEFAULT_TIMEOUT, "source": "history" if suggestion else "default",
                            "line": _line(job.line)}
        labels = job.runner_labels()
        rate = max([rate_for(classify([l]), ctx.rates) for l in labels] or [ctx.rates.get("linux", 0.006)])
        exposure = max(exposure, 360 * rate)
        if suggestion and hist:
            limit = suggestion * 60
            for run, sample in hist.jobs_for(wf.path):
                if pat.match(sample.name) and sample.seconds > limit and sample.conclusion != "success":
                    over_min = (sample.seconds - limit) / 60.0
                    waste_min += over_min
                    waste_usd += over_min * rate_for(sample.runner, ctx.rates)
                    hung.append((over_min, run.url))
    learned = sum(1 for t in timeouts.values() if t["source"] == "history")
    names = ", ".join(f"`{j.id}`" for j in missing[:4]) + (f" and {len(missing) - 4} more" if len(missing) > 4 else "")
    f = Finding(
        rule="missing-timeout",
        title="Jobs can hang for six hours before GitHub stops them",
        kind="hygiene", workflow=wf.path, line=_line(missing[0].line),
        fix="auto" if learned == len(missing) else "review",
        detail=f"{len(missing)} job{'s' if len(missing) != 1 else ''} ({names}) set no `timeout-minutes`, so a hung "
               f"test or a stuck network call bills until GitHub's 360-minute default. "
               f"One hung job here costs up to {_usd(exposure)}.",
        remedy="Set `timeout-minutes` on each job. Pare picks a limit no past successful run would have hit "
               "(twice the slowest success, at least 10 minutes)." if learned else
               f"Set `timeout-minutes` on each job. With no run history to learn from, Pare suggests {DEFAULT_TIMEOUT}.",
        data={"timeouts": timeouts},
    )
    if waste_usd > 0 and hist:
        f.kind = "measured"
        f.monthly_usd = hist.monthly(waste_usd)
        f.monthly_minutes = hist.monthly(waste_min)
        f.evidence = [u for _, u in sorted(hung, reverse=True)[:3] if u]
        f.detail = (f"{len(hung)} sampled job{'s' if len(hung) != 1 else ''} ran far past anything a successful run "
                    f"has needed and billed {waste_min:,.0f} extra minutes before failing or being cancelled. "
                    + f.detail)
    return [f]


def _installs_another_manager(job: Job, step: Step, managers: dict) -> bool:
    """True for `pip install poetry` when a later step runs `poetry install`: that one gets the dependencies."""
    return any(re.search(rf"\b{tool}\b", step.run or "")
               and any(s.run and s.index > step.index and re.search(managers[tool][0], s.run, re.M) for s in job.steps)
               for tool in ("poetry", "pipenv"))


def _already_caches(step: Step) -> bool:
    action = step.action or ""
    if action == "pnpm/action-setup":       # has a cache, off unless asked for
        return str(step.inputs.get("cache", "false")).lower() != "false"
    return any(action.startswith(c) for c in CACHING_ACTIONS)


def _install_manager(job: Job, setup_action: str) -> tuple[str | None, int | None, str]:
    """(package manager, index of the install step, confidence) for a job."""
    managers = SETUP_CACHE[setup_action]["managers"]
    for step in job.steps:
        if not step.run:
            continue
        for manager, (pattern, _locks) in managers.items():
            if re.search(pattern, step.run, re.M):
                if manager == "pip" and _installs_another_manager(job, step, managers):
                    continue
                return manager, step.index, "command"
    for step in job.steps:
        if step.run and step.name and _INSTALL_NAME.search(step.name):
            return next(reversed(managers)), step.index, "name"  # the default manager for that toolchain
    return None, None, ""


def _is_release_job(wf: Workflow, job: Job) -> bool:
    """Release jobs should not restore caches: a poisoned cache would ship in the artifact."""
    if job.raw.get("environment"):
        return True
    for perms in (job.raw.get("permissions"), wf.raw.get("permissions")):
        if isinstance(perms, dict) and perms.get("id-token") == "write":
            return True
    ci_events = [ev for ev in wf.triggers if ev in ("pull_request", "pull_request_target", "schedule", "merge_group")]
    push = wf.triggers.get("push") if "push" in wf.triggers else False
    tags_only = isinstance(push, dict) and ("tags" in push) and "branches" not in push
    if not ci_events and (push is False or tags_only):
        return True
    return False


def _cache_blocker(job: Job, step: Step, manager: str, files: set[str] | None) -> tuple[str, str] | None:
    """Why adding the cache input alone would fail the job, and what to do instead. None when it would not.

    The setup actions treat a cache they can't key as an error, not a warning: the lockfile has to be on
    disk, and pnpm and Poetry are run to ask where their cache is, before the step that adds the input.
    """
    spec = SETUP_CACHE[step.action or ""]
    add = f"add `{spec['input']}: {manager}` to the `{step.action}` step"
    before = [s for s in job.steps if s.index < step.index]
    checkouts = [s for s in before if s.action and "checkout" in s.action]
    if spec["root_only"]:
        checkouts = [s for s in checkouts if str(s.inputs.get("path") or ".").strip("/") in (".", "")]
    if not checkouts:
        return (f"`{step.action}` runs before the repository is checked out, so its cache would find no lockfile",
                f"Move `actions/checkout` above the `{step.action}` step (its cache reads the lockfile), then {add}.")
    said = " ".join(f"{s.uses or ''} {s.run or ''}" for s in before).lower()
    everything = " ".join(s.run or "" for s in job.steps).lower()
    if manager in ("pnpm", "poetry") and manager not in said and "corepack" not in said:
        return (f"{manager} is not installed yet when `{step.action}` runs, and its cache needs it",
                f"Install {manager} before the `{step.action}` step (its cache runs {manager}), then {add}.")
    if manager == "yarn" and "corepack" in everything and "corepack" not in said:
        return (f"Corepack is not enabled yet when `{step.action}` runs, and its cache asks for the project's Yarn",
                f"Run `corepack enable` before the `{step.action}` step (its cache runs Yarn), then {add}.")
    if files is not None:
        locks = spec["managers"][manager][1]
        # A local checkout lists every folder; a remote scan knows only the files at the root.
        known = spec["root_only"] or any("/" in f for f in files)
        there = files if spec["root_only"] else {f.rsplit("/", 1)[-1] for f in files}
        if known and not any(fnmatchcase(f, lock) for f in there for lock in locks):
            where = "at the repository root" if spec["root_only"] else "in the repository"
            wanted = " or ".join(f"`{l}`" for l in locks)
            return (f"there is no {wanted} {where} for the cache to be keyed on",
                    f"In the `{step.action}` step, set `cache-dependency-path` to the file that pins your dependencies "
                    f"(there is no {wanted} {where}, and the job fails without one), then {add}.")
    return None


def rule_cache(wf: Workflow, ctx: Context) -> list[Finding]:
    out: list[Finding] = []
    hist = ctx.history
    for job in wf.jobs:
        if _is_release_job(wf, job):
            continue
        if any(_already_caches(s) for s in job.steps):
            continue
        for step in job.steps:
            if step.action not in SETUP_CACHE:
                continue
            spec = SETUP_CACHE[step.action]
            if spec["input"] in step.inputs or "package-manager-cache" in step.inputs:
                continue
            manager, install_idx, confidence = _install_manager(job, step.action)
            if not manager:
                continue
            locks = spec["managers"][manager][1]
            verified = ctx.files is not None and any(
                fnmatchcase(f, lock) for f in ctx.files if "/" not in f for lock in locks)
            blocked = _cache_blocker(job, step, manager, ctx.files)
            fix = "manual" if blocked else "auto" if verified and confidence == "command" else "review"
            install_step = next((s for s in job.steps if s.index == install_idx), None)
            f = Finding(
                rule="uncached-dependencies",
                title="Dependencies are downloaded from scratch on every run",
                kind="hygiene", workflow=wf.path, job=job.id, line=_line(step.line), fix=fix,
                detail=f"`{job.id}` uses `{step.uses}` without its built-in cache, then installs dependencies "
                       f"with {manager}. Every run re-downloads and rebuilds them.",
                remedy=blocked[1] if blocked else f"Add `cache: {manager}` to the `{step.action}` step.",
                data={"step": step.index, "manager": manager, "input": spec["input"], "lockfile_verified": verified},
            )
            if blocked:
                f.data["blocked"] = blocked[0]
            if hist and install_step:
                names = set(install_step.display_names())
                pat = job.name_pattern()
                timed = [(s, sum(d for n, d in s.steps if n in names))
                         for _run, s in hist.jobs_for(wf.path) if pat.match(s.name)]
                timed = [(s, d) for s, d in timed if d > 0]
                prof = hist.profiles.get(wf.path)
                if timed and prof and prof.sampled:
                    avg = sum(d for _, d in timed) / len(timed)
                    # Billing is per whole minute, so only count a saving when the shorter job
                    # would actually cross a minute boundary.
                    saved_min = saved_usd = 0.0
                    for s, d in timed:
                        delta = billed_minutes(s.seconds) - billed_minutes(s.seconds - d * CACHE_SAVING_SHARE)
                        saved_min += delta
                        saved_usd += delta * rate_for(s.runner, ctx.rates)
                    per_month = hist.runs_per_month(wf.path) / prof.sampled
                    f.detail += f" The install step averages {avg:.0f}s across {len(timed)} sampled jobs."
                    if saved_min * per_month >= 1:
                        f.kind = "estimate"
                        f.monthly_minutes = saved_min * per_month
                        f.monthly_usd = saved_usd * per_month
                        f.detail += (f" Estimate assumes a warm cache removes {CACHE_SAVING_SHARE:.0%} of that, and "
                                     f"counts only jobs where that crosses a billed-minute boundary.")
                    else:
                        f.detail += (" At that size a cache rarely moves a job across a billed-minute boundary, "
                                     "so it buys faster feedback rather than a smaller bill.")
            out.append(f)
            break
    return out


def _kept_off_pull_requests(wf: Workflow, job: Job) -> bool:
    """True when the job's `if:` skips every PR event the workflow has, or needs a PR label to run on one.

    It can name the PR events it skips, as the remedy below does, or ask for something no PR run has: another
    event, a tag, or a branch (a `pull_request` run is on `refs/pull/N/merge`). Each side of an `||` has to keep
    the job off pull requests: in `github.event_name != 'pull_request' || needs.changes.outputs.tests == 'true'`
    the second lets it run.
    """
    cond = job.raw.get("if")
    if not isinstance(cond, str) or re.search(r"!\s*\(", cond):
        return False
    skips = [rf"github\.event_name\s*!=\s*['\"]{ev}['\"]" for ev in PR_EVENTS if ev in wf.triggers]
    never = [r"github\.event_name\s*==\s*['\"](?!pull_request(?:_target)?['\"])",
             r"(?<!!)\bstartsWith\(\s*github\.ref\s*,\s*['\"]refs/tags/"]
    if "pull_request_target" not in wf.triggers:     # that one runs on the base branch's ref
        never.append(r"github\.ref\s*==\s*['\"]refs/heads/")
    label = r"[\s(]*contains\(\s*github\.event\.pull_request\.labels\.\*\.name\s*,[^)]*\)\s*(\)|&&|}}|$)"
    sides = cond.strip().removeprefix("${{").split("||")
    off = [all(re.search(s, side) for s in skips) or any(re.search(n, side) for n in never) for side in sides]
    return any(off) and all(o or re.match(label, side) for o, side in zip(off, sides))


def rule_expensive_os(wf: Workflow, ctx: Context) -> list[Finding]:
    if not wf.has_trigger(*PR_EVENTS):
        return []
    hist = ctx.history
    costly = []
    for job in wf.jobs:
        if _kept_off_pull_requests(wf, job):
            continue
        for lab in job.runner_labels():
            r = classify([lab])
            if r.hosted and r.os in ("macos", "windows"):
                costly.append((job, r))
    if not costly:
        return []
    job = costly[0][0]
    oses = sorted({r.os for _, r in costly})
    linux = ctx.rates.get("linux") or 0.006
    premium = " and ".join(
        f"{'macOS' if o == 'macos' else 'Windows'} runners bill at {ctx.rates.get(o, 0) / linux:.1f}x the Linux rate"
        for o in oses)
    f = Finding(
        rule="expensive-os-on-prs",
        title="macOS and Windows jobs run on every pull request commit",
        kind="hygiene", workflow=wf.path, job=job.id, line=_line(job.line), fix="manual",
        detail=f"{premium}. Running the full OS matrix on every PR push pays that premium for commits that "
               f"usually pass or fail on Linux first.",
        data={"jobs": {j.id: sorted({r.os for k, r in costly if k is j}) for j, _ in costly}},
        remedy="Run Linux on pull requests and the full OS matrix on the default branch, on a schedule, or behind a "
               "PR label (`if: github.event_name != 'pull_request' || contains(github.event.pull_request.labels.*.name, 'full-ci')`).",
    )
    prof = hist.profiles.get(wf.path) if hist else None
    if hist and prof and prof.usd_by_os:
        total = sum(prof.usd_by_os.values()) or 1.0
        share = (prof.usd_by_os.get("macos", 0) + prof.usd_by_os.get("windows", 0)) / total
        pr_usd = sum(hist.cost(r)[0] for r in hist.runs if r.path == wf.path and r.event in PR_EVENTS)
        pr_min = sum(hist.cost(r)[1] for r in hist.runs if r.path == wf.path and r.event in PR_EVENTS)
        mins_share = sum(m for sku, m in prof.min_by_sku.items() if sku.startswith(("macos", "windows"))) / (sum(prof.min_by_sku.values()) or 1.0)
        if share < 0.15 or pr_usd * share <= 0:
            return [] if share < 0.05 else [f]
        f.kind = "estimate"
        f.monthly_usd = hist.monthly(pr_usd * share)
        f.monthly_minutes = hist.monthly(pr_min * mins_share)
        f.detail = (f"macOS and Windows jobs are {mins_share:.0%} of this workflow's minutes but {share:.0%} of its "
                    f"cost. On pull requests alone that premium is about {_usd(f.monthly_usd)} a month at list price. "
                    f"This is the ceiling: the saving is whatever share of PR commits you stop testing on those OSes.")
    return [f]


def rule_reruns(wf: Workflow, ctx: Context) -> list[Finding]:
    hist = ctx.history
    if not hist:
        return []
    waste = hist.reruns().get(wf.path)
    if not waste or hist.monthly(waste["usd"]) < 1 and waste["count"] < 3:
        return []
    return [Finding(
        rule="rerun-tax",
        title="Re-runs are paying for flaky jobs",
        kind="estimate", workflow=wf.path, fix="manual", line=1,
        monthly_usd=hist.monthly(waste["usd"]), monthly_minutes=hist.monthly(waste["minutes"]),
        evidence=waste["evidence"],
        detail=f"{waste['count']} re-run attempt{'' if waste['count'] == 1 else 's'} in the last {hist.window_days:.0f} days. Each one is somebody "
               f"clicking “Re-run” on a failure they did not trust. Estimate assumes each earlier attempt cost what "
               f"the final one did; re-running only failed jobs costs less.",
        remedy="Find the jobs that fail and then pass on the same commit, and quarantine or retry those tests "
               "inside the job instead of re-running the workflow.",
    )]


def rule_stale_schedules(wf: Workflow, ctx: Context) -> list[Finding]:
    hist = ctx.history
    if not hist or "schedule" not in wf.triggers:
        return []
    if not wf.has_trigger("push", *PR_EVENTS):
        return []  # a pure cron job does work of its own; only CI that re-tests is suspect
    waste = hist.stale_schedules().get(wf.path)
    if not waste or waste["count"] < 3:
        return []
    on = wf.raw.get("on")
    line = on.key_line("schedule") if isinstance(on, dict) and hasattr(on, "key_line") else wf.raw.key_line("on")
    return [Finding(
        rule="stale-scheduled-runs",
        title="Scheduled runs re-test commits that were already tested",
        kind="estimate", workflow=wf.path, fix="manual", line=_line(line),
        monthly_usd=hist.monthly(waste["usd"]), monthly_minutes=hist.monthly(waste["minutes"]),
        detail=f"{waste['count']} of {waste['total']} scheduled runs in the last {hist.window_days:.0f} days ran "
               f"against a commit the previous scheduled run had already tested. Scheduled CI does catch upstream "
               f"dependency drift, so treat this as a ceiling, not a certainty.",
        remedy="Run the schedule less often, or skip it when the default branch has no new commits since the last run.",
    )]


def rule_artifact_retention(wf: Workflow, ctx: Context) -> list[Finding]:
    hits = []
    for job in wf.jobs:
        for step in job.steps:
            if step.action == "actions/upload-artifact" and "retention-days" not in step.inputs:
                hits.append((job, step))
    if not hits:
        return []
    job, step = hits[0]
    return [Finding(
        rule="artifact-retention",
        title="Artifacts are kept for the 90-day default",
        kind="hygiene", workflow=wf.path, job=job.id, line=_line(step.line), fix="review",
        detail=f"{len(hits)} `upload-artifact` step{'s' if len(hits) != 1 else ''} set no `retention-days`. "
               f"Artifacts then sit in billed storage for the repository default (90 days unless changed), "
               f"at {_usd(STORAGE_PER_GB_MONTH)} per GB-month beyond your plan's allowance.",
        remedy=f"Set `retention-days: {RETENTION_DAYS}` on CI artifacts nobody downloads after the run; keep longer "
               f"retention only for release assets.",
        data={"steps": [[j.id, s.index] for j, s in hits], "days": RETENTION_DAYS},
    )]


RULES = [rule_superseded, rule_duplicates, rule_timeouts, rule_cache, rule_expensive_os,
         rule_reruns, rule_stale_schedules, rule_artifact_retention]

RULE_DOCS = {
    "superseded-runs": "Runs that keep billing after a newer commit replaces them (no cancel-in-progress).",
    "duplicate-runs": "The same commit built for both `push` and `pull_request`.",
    "missing-timeout": "Jobs with no `timeout-minutes`, exposed to the 6-hour default.",
    "uncached-dependencies": "setup-node / setup-python / setup-java without dependency caching.",
    "expensive-os-on-prs": "macOS and Windows matrix legs on every pull request commit.",
    "rerun-tax": "Minutes spent on re-run attempts.",
    "stale-scheduled-runs": "Scheduled CI that re-tests an unchanged commit.",
    "artifact-retention": "Artifacts kept for the 90-day default.",
    "artifact-storage": "Artifact storage currently held by the repository.",
}

_KIND_ORDER = {"measured": 0, "estimate": 1, "hygiene": 2}


def run_rules(workflows: list[Workflow], ctx: Context, disabled: set[str] | None = None) -> list[Finding]:
    findings: list[Finding] = []
    for wf in workflows:
        for rule in RULES:
            findings.extend(rule(wf, ctx))
    if ctx.artifact_bytes:
        gb = ctx.artifact_bytes / 2**30
        if gb >= 0.5:
            usd = _usd(gb * STORAGE_PER_GB_MONTH)
            if ctx.artifact_sample:
                held = (f"At its current upload rate the repository keeps about {gb:,.1f} GB of artifacts (estimated "
                        f"from its {ctx.artifact_sample} newest artifacts and how long each is kept). At list price "
                        f"that is about {usd}")
            else:
                held = f"The repository currently holds {gb:,.1f} GB of unexpired artifacts. At list price that is {usd}"
            findings.append(Finding(
                rule="artifact-storage", title="Artifact storage is adding up",
                kind="estimate", workflow=None, fix="manual",
                monthly_usd=gb * STORAGE_PER_GB_MONTH,
                detail=f"{held} a month before your plan's included storage.",
                remedy="Lower `retention-days` on CI artifacts and the repository's default artifact retention.",
            ))
    if disabled:
        findings = [f for f in findings if f.rule not in disabled]
    findings.sort(key=lambda f: (_KIND_ORDER[f.kind], -(f.monthly_usd or 0), f.workflow or "", f.rule))
    return findings

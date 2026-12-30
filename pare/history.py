"""Turn workflow run history into dollars.

Two sources feed the model:

* the run list (cheap: 100 runs per request) gives every run's event, branch,
  commit, outcome and wall-clock time;
* job details (one request per run) give exact billed minutes per runner.

Fetching jobs for every run is slow on busy repositories, so we sample runs per
workflow, weighted by where the time goes, and learn each workflow's cost per
wall-clock second. Runs with job data are costed exactly; the rest are costed
from their own wall-clock time at their workflow's learned rate.
"""

from __future__ import annotations

import calendar
import math
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable

from .pricing import RATES, Runner, billed_minutes, classify, rate_for


def parse_time(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(calendar.timegm(time.strptime(value[:19], "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return None


@dataclass
class Run:
    id: int
    path: str
    name: str
    event: str
    branch: str
    head_repo: str
    sha: str
    status: str
    conclusion: str | None
    attempt: int
    created: float
    started: float
    updated: float
    url: str

    @classmethod
    def from_api(cls, r: dict) -> "Run":
        created = parse_time(r.get("created_at")) or 0.0
        started = parse_time(r.get("run_started_at")) or created
        updated = parse_time(r.get("updated_at")) or started
        head_repo = (r.get("head_repository") or {}).get("full_name") or ""
        return cls(
            id=int(r["id"]), path=str(r.get("path") or "").split("@")[0], name=str(r.get("name") or ""),
            event=str(r.get("event") or ""), branch=str(r.get("head_branch") or ""), head_repo=head_repo,
            sha=str(r.get("head_sha") or ""), status=str(r.get("status") or ""),
            conclusion=r.get("conclusion"), attempt=int(r.get("run_attempt") or 1),
            created=created, started=started, updated=updated, url=str(r.get("html_url") or ""),
        )

    @property
    def wall(self) -> float:
        return max(0.0, self.updated - self.started)

    @property
    def done(self) -> bool:
        return self.status == "completed"

    @property
    def ran(self) -> bool:
        return self.done and self.conclusion not in ("skipped", "action_required", "stale", None)


@dataclass
class JobSample:
    name: str
    runner: Runner
    seconds: float
    minutes: int
    usd: float
    conclusion: str | None
    started: float
    ended: float
    steps: list[tuple[str, float]] = field(default_factory=list)

    @classmethod
    def from_api(cls, j: dict, rates: dict[str, float]) -> "JobSample | None":
        start, end = parse_time(j.get("started_at")), parse_time(j.get("completed_at"))
        conclusion = j.get("conclusion")
        if conclusion == "skipped" or start is None or end is None:
            return None
        seconds = max(0.0, end - start)
        runner = classify(j.get("labels"), j.get("runner_group_name"))
        if not j.get("runner_name") and not j.get("runner_id") and seconds < 1:
            return None  # never reached a runner
        minutes = billed_minutes(seconds)
        steps = []
        for s in j.get("steps") or []:
            s0, s1 = parse_time(s.get("started_at")), parse_time(s.get("completed_at"))
            if s0 is not None and s1 is not None and s.get("conclusion") != "skipped":
                steps.append((str(s.get("name") or ""), max(0.0, s1 - s0)))
        return cls(str(j.get("name") or ""), runner, seconds, minutes, minutes * rate_for(runner, rates),
                   conclusion, start, end, steps)


@dataclass
class Profile:
    """What we learned about one workflow from its sampled runs."""
    path: str
    sampled: int = 0
    usd_per_wall_sec: float = 0.0
    min_per_wall_sec: float = 0.0
    max_wall: float = 0.0
    usd_by_os: dict[str, float] = field(default_factory=dict)
    min_by_sku: dict[str, float] = field(default_factory=dict)


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct
    lo, hi = int(math.floor(k)), int(math.ceil(k))
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def choose_samples(runs: list[Run], budget: int) -> list[Run]:
    """Pick which runs to fetch job details for.

    Every workflow gets a few samples so no workflow is priced blind; the rest
    of the budget follows wall-clock time, because that is where the money is.
    Suspiciously long failed runs are always included so hung jobs are measured
    from real job data rather than guessed.
    """
    by_wf: dict[str, list[Run]] = defaultdict(list)
    for r in runs:
        if r.ran and r.wall > 0:
            by_wf[r.path].append(r)
    if budget <= 0 or not by_wf:
        return []
    weight = {p: sum(r.wall for r in rs) for p, rs in by_wf.items()}
    order = sorted(by_wf, key=lambda p: weight[p], reverse=True)
    quota: dict[str, int] = {p: 0 for p in order}
    left = budget
    for floor in (1, 2, 3):  # round-robin the first three per workflow
        for p in order:
            if left <= 0:
                break
            if quota[p] < floor and quota[p] < len(by_wf[p]):
                quota[p] += 1
                left -= 1
    total_w = sum(weight.values()) or 1.0
    pool = left
    for p in order:
        extra = min(len(by_wf[p]) - quota[p], int(pool * weight[p] / total_w))
        if extra > 0:
            quota[p] += extra
            left -= extra
    for p in order:  # hand out rounding leftovers
        while left > 0 and quota[p] < len(by_wf[p]):
            quota[p] += 1
            left -= 1

    chosen: dict[int, Run] = {}
    for p in order:
        rs = sorted(by_wf[p], key=lambda r: r.created)
        n = quota[p]
        if n <= 0:
            continue
        ok = [r.wall for r in rs if r.conclusion == "success"]
        picks: list[Run] = []
        if len(ok) >= 5:
            limit = 2 * max(ok)
            suspects = sorted((r for r in rs if r.conclusion != "success" and r.wall > limit),
                              key=lambda r: r.wall, reverse=True)
            picks.extend(suspects[: max(1, n // 5)])
        rest = [r for r in rs if r not in picks]
        need = n - len(picks)
        if need > 0 and rest:
            if need >= len(rest):
                picks.extend(rest)
            else:
                step = (len(rest) - 1) / max(1, need - 1) if need > 1 else 0
                idx = sorted({int(round(i * step)) for i in range(need)}) if need > 1 else [len(rest) - 1]
                picks.extend(rest[i] for i in idx)
        for r in picks:
            chosen[r.id] = r
    return list(chosen.values())


class History:
    def __init__(self, runs: Iterable[Run], samples: dict[int, list[JobSample]], *, since: float, now: float,
                 default_branch: str, public: bool, rates: dict[str, float] | None = None, truncated: bool = False):
        self.runs = sorted(runs, key=lambda r: r.created)
        self.samples = samples
        self.now = now
        self.default_branch = default_branch
        self.public = public
        self.rates = rates or RATES
        self.truncated = truncated
        start = since
        if truncated and self.runs:
            start = max(since, self.runs[0].created)  # the cap cut the window short
        self.window_days = max(1.0, (now - start) / 86400.0)
        self.month = 30.0 / self.window_days
        self.by_id = {r.id: r for r in self.runs}
        self.profiles = self._build_profiles()
        self._global = self._global_profile()

    # -- cost model ------------------------------------------------------------
    def _build_profiles(self) -> dict[str, Profile]:
        acc: dict[str, dict[str, Any]] = defaultdict(lambda: {"usd": 0.0, "min": 0.0, "wall": 0.0, "n": 0, "max": 0.0,
                                                              "os": defaultdict(float), "sku": defaultdict(float)})
        for run_id, jobs in self.samples.items():
            run = self.by_id.get(run_id)
            if not run or not jobs:
                continue
            a = acc[run.path]
            # The jobs' own span, not the run's updated_at: GitHub bumps that on later events (a re-run, a label,
            # a closed PR), which can put hours between the last job ending and the run "finishing".
            wall = max(self._span(jobs), 1.0)
            a["usd"] += sum(j.usd for j in jobs)
            a["min"] += sum(j.minutes for j in jobs)
            a["wall"] += wall
            a["n"] += 1
            a["max"] = max(a["max"], wall)
            for j in jobs:
                a["os"][j.runner.os] += j.usd
                a["sku"][j.runner.sku] += j.minutes
        out: dict[str, Profile] = {}
        for path, a in acc.items():
            out[path] = Profile(path, a["n"], a["usd"] / a["wall"], a["min"] / a["wall"], a["max"],
                                dict(a["os"]), dict(a["sku"]))
        return out

    def _global_profile(self) -> Profile:
        usd = wall = mins = 0.0
        for run_id, jobs in self.samples.items():
            run = self.by_id.get(run_id)
            if run and jobs:
                usd += sum(j.usd for j in jobs)
                mins += sum(j.minutes for j in jobs)
                wall += max(self._span(jobs), 1.0)
        if wall <= 0:
            # No job data at all: assume one standard Linux runner per wall-clock minute.
            return Profile("*", 0, self.rates.get("linux", 0.006) / 60.0, 1 / 60.0)
        return Profile("*", 0, usd / wall, mins / wall)

    @staticmethod
    def _span(jobs: list[JobSample]) -> float:
        return max(j.ended for j in jobs) - min(j.started for j in jobs)

    def _end(self, run: Run) -> float:
        """When a run's billing stopped: its last job's end if sampled, else its wall time capped by the workflow's."""
        jobs = self.samples.get(run.id)
        if jobs is not None:
            return max(j.ended for j in jobs) if jobs else run.started  # no jobs: nothing was billed
        p = self.profile(run.path)
        wall = run.wall
        if p.max_wall and run.conclusion != "timed_out":
            wall = min(wall, p.max_wall * 1.5)
        return run.started + wall

    def profile(self, path: str) -> Profile:
        return self.profiles.get(path) or self._global

    def confidence(self, path: str) -> str:
        p = self.profiles.get(path)
        if not p:
            return "low"
        return "high" if p.sampled >= 5 else "medium"

    def rate(self, path: str) -> tuple[float, float]:
        p = self.profile(path)
        return p.usd_per_wall_sec, p.min_per_wall_sec

    def cost(self, run: Run) -> tuple[float, float]:
        """(usd, billed minutes) for one run, at list price."""
        jobs = self.samples.get(run.id)
        if jobs is not None:
            return sum(j.usd for j in jobs), float(sum(j.minutes for j in jobs))
        if not run.ran:
            return 0.0, 0.0
        p = self.profile(run.path)
        wall = run.wall
        if p.max_wall and run.conclusion != "timed_out":
            wall = min(wall, p.max_wall * 1.5)  # approvals and stuck status updates inflate wall time
        return wall * p.usd_per_wall_sec, wall * p.min_per_wall_sec

    def monthly(self, value: float) -> float:
        return value * self.month

    def spend(self) -> dict[str, dict[str, float]]:
        """Per-workflow totals for the window (not yet scaled to a month)."""
        out: dict[str, dict[str, float]] = defaultdict(lambda: {"usd": 0.0, "minutes": 0.0, "runs": 0, "name": ""})
        for r in self.runs:
            if not r.done:
                continue
            usd, mins = self.cost(r)
            s = out[r.path]
            s["usd"] += usd
            s["minutes"] += mins
            s["runs"] += 1
            s["name"] = r.name or s["name"]
        return out

    def spend_by_os(self) -> dict[str, float]:
        """Share of list-price cost by OS, extrapolated from sampled jobs."""
        totals: dict[str, float] = defaultdict(float)
        spend = self.spend()
        for path, s in spend.items():
            prof = self.profiles.get(path)
            if not prof or not prof.usd_by_os:
                totals["unknown"] += s["usd"]
                continue
            base = sum(prof.usd_by_os.values()) or 1.0
            for os_name, usd in prof.usd_by_os.items():
                totals[os_name] += s["usd"] * usd / base
        return dict(totals)

    def unpriced_minutes(self) -> dict[str, float]:
        """Sampled minutes on runners GitHub does not bill (self-hosted, third-party) and no --rate prices."""
        out: dict[str, float] = defaultdict(float)
        for jobs in self.samples.values():
            for j in jobs:
                if not j.runner.hosted and not self.rates.get(j.runner.sku):
                    out[j.runner.sku] += j.minutes
        return dict(out)

    # -- measured waste ----------------------------------------------------------
    def superseded(self) -> dict[str, dict[str, Any]]:
        """Runs that kept going after a newer commit started the same workflow.

        With `cancel-in-progress`, the old run would have stopped the moment
        the new one was created, so everything it billed after that is waste.
        """
        groups: dict[tuple, list[Run]] = defaultdict(list)
        for r in self.runs:
            if r.event in ("pull_request", "pull_request_target") or (r.event == "push" and r.branch != self.default_branch):
                groups[(r.path, r.event, r.head_repo, r.branch)].append(r)
        out: dict[str, dict[str, Any]] = defaultdict(lambda: {"usd": 0.0, "minutes": 0.0, "count": 0, "evidence": []})
        for (path, *_), rs in groups.items():
            rs.sort(key=lambda r: r.created)
            usd_s, min_s = self.rate(path)
            for older, newer in zip(rs, rs[1:]):
                if not older.ran or older.conclusion == "cancelled" or older.sha == newer.sha:
                    continue
                if older.attempt > 1 and older.started >= newer.created:
                    continue  # re-run by hand after the newer commit's run began: cancelling could not have stopped it
                if older.id not in self.samples and path not in self.profiles:
                    continue  # no run of this workflow was sampled, so what this one billed is a guess, not a measurement
                prof = self.profile(path)
                if older.id not in self.samples and prof.max_wall and older.wall > prof.max_wall * 1.5:
                    # Far longer than any sampled run: an approval wait, a run with no jobs, or a late status
                    # update. Its real billing is unknown, so it is not counted as measured waste.
                    continue
                overlap = self._end(older) - max(older.started, newer.created)
                if overlap < 30:
                    continue
                # The rate is the workflow's average. A run that sat waiting between jobs bills less than that,
                # and it can't have wasted more than it billed.
                usd, mins = self.cost(older)
                o = out[path]
                o["usd"] += min(overlap * usd_s, usd)
                o["minutes"] += min(overlap * min_s, mins)
                o["count"] += 1
                o["evidence"].append((overlap, older.url))
        return _top_evidence(out)

    def duplicates(self) -> dict[str, dict[str, Any]]:
        """The same commit built twice: once for `push`, once for `pull_request`."""
        by_sha: dict[tuple[str, str], dict[str, list[Run]]] = defaultdict(lambda: defaultdict(list))
        for r in self.runs:
            if r.ran and r.event in ("push", "pull_request"):
                by_sha[(r.path, r.sha)][r.event].append(r)
        out: dict[str, dict[str, Any]] = defaultdict(lambda: {"usd": 0.0, "minutes": 0.0, "count": 0, "evidence": []})
        for (path, _sha), events in by_sha.items():
            if not (events.get("push") and events.get("pull_request")):
                continue
            for push in events["push"]:
                if push.branch == self.default_branch:
                    continue
                usd, mins = self.cost(push)
                if usd <= 0 and mins <= 0:
                    continue
                o = out[path]
                o["usd"] += usd
                o["minutes"] += mins
                o["count"] += 1
                o["evidence"].append((usd, push.url))
        return _top_evidence(out)

    def reruns(self) -> dict[str, dict[str, Any]]:
        """Re-run attempts. Earlier attempts are assumed to cost what the last one did."""
        out: dict[str, dict[str, Any]] = defaultdict(lambda: {"usd": 0.0, "minutes": 0.0, "count": 0, "evidence": []})
        for r in self.runs:
            if r.ran and r.attempt > 1:
                usd, mins = self.cost(r)
                extra = r.attempt - 1
                o = out[r.path]
                o["usd"] += usd * extra
                o["minutes"] += mins * extra
                o["count"] += extra
                o["evidence"].append((usd * extra, r.url))
        return _top_evidence(out)

    def stale_schedules(self) -> dict[str, dict[str, Any]]:
        """Scheduled runs that re-tested a commit an earlier scheduled run already covered."""
        by_wf: dict[str, list[Run]] = defaultdict(list)
        for r in self.runs:
            if r.event == "schedule" and r.ran:
                by_wf[r.path].append(r)
        out: dict[str, dict[str, Any]] = {}
        for path, rs in by_wf.items():
            rs.sort(key=lambda r: r.created)
            usd = mins = 0.0
            count = 0
            for prev, cur in zip(rs, rs[1:]):
                if cur.sha == prev.sha:
                    u, m = self.cost(cur)
                    usd, mins, count = usd + u, mins + m, count + 1
            if count:
                out[path] = {"usd": usd, "minutes": mins, "count": count, "total": len(rs), "evidence": []}
        return out

    def job_seconds(self, path: str) -> dict[str, list[tuple[float, str | None, int]]]:
        """Sampled job durations for a workflow: api name -> [(seconds, conclusion, run id)]."""
        out: dict[str, list[tuple[float, str | None, int]]] = defaultdict(list)
        for run_id, jobs in self.samples.items():
            run = self.by_id.get(run_id)
            if run and run.path == path:
                for j in jobs:
                    out[j.name].append((j.seconds, j.conclusion, run_id))
        return out

    def jobs_for(self, path: str) -> list[tuple[Run, JobSample]]:
        return [(self.by_id[rid], j) for rid, jobs in self.samples.items()
                if rid in self.by_id and self.by_id[rid].path == path for j in jobs]

    def runs_per_month(self, path: str, events: tuple[str, ...] | None = None) -> float:
        n = sum(1 for r in self.runs if r.path == path and r.ran and (events is None or r.event in events))
        return n * self.month


def _top_evidence(table: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    for entry in table.values():
        entry["evidence"] = [url for _, url in sorted(entry["evidence"], reverse=True)[:3] if url]
    return dict(table)


def suggest_timeout(success_seconds: list[float]) -> int | None:
    """A timeout no past successful job would have hit: 2x the slowest, 3x p95, min 10 min."""
    if len(success_seconds) < 3:
        return None
    need = max(2 * max(success_seconds), 3 * percentile(success_seconds, 0.95)) / 60.0
    minutes = max(10, int(math.ceil(need / 5.0) * 5))
    return min(minutes, 360)


def median(values: list[float]) -> float:
    return statistics.median(values) if values else 0.0

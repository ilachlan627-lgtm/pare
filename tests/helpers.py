"""Synthetic GitHub data: a small private repo with known, countable waste."""

from __future__ import annotations

import time

from pare.github import GitHubError

NOW = 1796428800.0  # fixed clock, midnight UTC
DAY = 86400

CI_YML = """\
name: CI
# build and test
on: [push, pull_request]

jobs:
  # the main test job
  test:
    runs-on: ${{ matrix.os }}
    strategy:
      matrix:
        os: [ubuntu-latest, macos-latest]
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 20   # LTS
      - name: Install
        run: npm ci
      - run: npm test
      - uses: actions/upload-artifact@v4
        with:
          name: coverage
          path: coverage/
"""

RELEASE_YML = """\
name: Release
on:
  push:
    tags: ['v*']
jobs:
  publish:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    environment: pypi
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.13'
      - run: pip install build && python -m build
"""

CLEAN_YML = """\
name: Clean
on:
  pull_request:
  push:
    branches: [main]
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true
jobs:
  lint:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 20
          cache: npm
      - run: npm ci
"""


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def make_run(run_id, *, path=".github/workflows/ci.yml", name="CI", event="pull_request", branch="feature",
             sha=None, start=NOW - 5 * DAY, wall=600, conclusion="success", attempt=1):
    return {
        "id": run_id, "path": path, "name": name, "event": event, "head_branch": branch,
        "head_sha": sha or f"sha{run_id}", "status": "completed", "conclusion": conclusion,
        "run_attempt": attempt, "created_at": iso(start), "run_started_at": iso(start),
        "updated_at": iso(start + wall), "html_url": f"https://github.com/acme/shop/actions/runs/{run_id}",
        "head_repository": {"full_name": "acme/shop"},
    }


def make_job(name, label, start, seconds, conclusion="success", steps=None):
    return {
        "name": name, "labels": [label], "runner_group_name": "GitHub Actions", "runner_name": "GitHub Actions 1",
        "runner_id": 1, "conclusion": conclusion, "started_at": iso(start), "completed_at": iso(start + seconds),
        "steps": [{"name": n, "conclusion": "success", "started_at": iso(start), "completed_at": iso(start + s)}
                  for n, s in (steps or [])],
    }


def ci_jobs(run, linux=300, mac=540, mac_conclusion="success"):
    start = NOW - 5 * DAY
    from pare.history import parse_time
    start = parse_time(run["run_started_at"])
    steps = [("Install", 120), ("Run npm test", 150)]
    return [make_job("test (ubuntu-latest)", "ubuntu-latest", start, linux, steps=steps),
            make_job("test (macos-latest)", "macos-latest", start, mac, mac_conclusion, steps=steps)]


class FakeGitHub:
    """Stands in for pare.github.GitHub."""

    def __init__(self, *, private=True, workflows=None, runs=None, jobs=None, files=("package-lock.json", "package.json"),
                 artifacts=None, token="t"):
        self.token = token
        self.offline = False
        self.requests = 0
        self.cache_hits = 0
        self.private = private
        self.workflows = workflows if workflows is not None else {".github/workflows/ci.yml": CI_YML}
        self.runs = runs or []
        self.jobs = jobs or {}
        self.files = files
        self.artifacts = artifacts or []

    def rate_limit(self):
        return {"limit": 5000, "remaining": 5000, "reset": 0}

    def is_cached(self, *a, **k):
        return False

    def get(self, path, params=None, ttl=None):
        self.requests += 1
        if path == "/repos/acme/shop":
            return {"default_branch": "main", "private": self.private}
        if path.endswith("/contents/.github/workflows"):
            return [{"type": "file", "name": p.rsplit("/", 1)[-1], "path": p} for p in self.workflows]
        if path.endswith("/contents/"):
            return [{"type": "file", "path": f} for f in self.files]
        if path.endswith("/actions/artifacts"):  # newest first; the count may include expired artifacts
            per, page = int((params or {}).get("per_page", 30)), int((params or {}).get("page", 1))
            return {"total_count": getattr(self, "artifact_total", len(self.artifacts)),
                    "artifacts": self.artifacts[(page - 1) * per:page * per]}
        raise GitHubError(f"unexpected {path}", 404)

    def paginate(self, path, params, key, limit, ttl=None):
        self.requests += 1
        if path.endswith("/repos"):
            yield from getattr(self, "repos", [])
        elif path.endswith("/actions/runs"):
            runs = self.runs
            created = (params or {}).get("created", "")
            if ".." in created:  # a range, as GitHub's search syntax takes it
                lo, hi = created.split("..")
                runs = [r for r in runs if lo <= r["created_at"] <= hi]
            runs = sorted(runs, key=lambda r: r["created_at"], reverse=True)
            yield from runs[:min(limit, getattr(self, "run_cap", len(runs) or 1))]
        elif path.endswith("/jobs"):
            run_id = int(path.split("/")[-2])
            yield from self.jobs.get(run_id, [])

    def text(self, owner, repo, ref, path):
        return self.workflows[path]


def scenario():
    """30 days of CI with exact, hand-countable waste.

    * 10 ordinary PR runs on separate branches (10 min wall each).
    * PR branch `busy`: run 100 starts, run 101 (new commit) starts 2 min later;
      run 100 keeps going for its full 10 min -> 8 min of superseded wall time.
    * Commit `dup`: built for push (branch `dupbranch`) and for pull_request.
    * Run 300: the macOS job hangs for 3 hours and is cancelled.
    * Run 400: second attempt.
    """
    runs, jobs = [], {}
    t0 = NOW - 20 * DAY
    for i in range(10):
        r = make_run(i + 1, branch=f"feat-{i}", start=t0 + i * 3600)
        runs.append(r)
        jobs[r["id"]] = ci_jobs(r)
    a = make_run(100, branch="busy", start=t0 + DAY)
    b = make_run(101, branch="busy", start=t0 + DAY + 120)
    c = make_run(200, event="push", branch="dupbranch", sha="dup", start=t0 + 2 * DAY)
    d = make_run(201, event="pull_request", branch="dupbranch", sha="dup", start=t0 + 2 * DAY + 5)
    hung = make_run(300, branch="hang", start=t0 + 3 * DAY, wall=3 * 3600, conclusion="cancelled")
    rerun = make_run(400, branch="flaky", start=t0 + 4 * DAY, attempt=2)
    for r in (a, b, c, d, rerun):
        runs.append(r)
        jobs[r["id"]] = ci_jobs(r)
    runs.append(hung)
    jobs[300] = ci_jobs(hung, mac=3 * 3600, mac_conclusion="cancelled")
    return FakeGitHub(runs=runs, jobs=jobs)

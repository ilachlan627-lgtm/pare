# Pare

**Find the GitHub Actions minutes you paid for and nobody used. Then fix them.**

Pare reads your real workflow run history, prices every job at GitHub's rates, and shows the waste as an itemised bill: which workflow, which runs, how many dollars a month. Each line links to the runs that prove it. Most of it can be fixed with a patch Pare writes for you.

```
$ pare scan encode/httpx

Pare · encode/httpx · last 30 days

  CI spend          $2.41 / month     401 billed min · list price
  Measured waste    $1.01 / month     42% of spend
  Further estimate  $0.15 / month     needs a stated assumption
  89 runs read, 30 sampled down to job level (129 jobs)

Findings (4)
 1. MEASURED  Jobs can hang for six hours before GitHub stops them  $0.98/mo  [auto-fix]
    .github/workflows/test-suite.yml:11  missing-timeout
    1 sampled job ran far past anything a successful run has needed and billed 165 extra
    minutes before failing or being cancelled.
    e.g. https://github.com/encode/httpx/actions/runs/43866586030

 2. MEASURED  Old runs keep billing after a newer commit is pushed  $0.03/mo  [auto-fix]
    ...
```

That is real output from a real public repository, scanned on 5 December 2026. The numbers are small because httpx is a small, quiet project on cheap Linux runners. The pattern is the point: one test job hung for 2 hours 55 minutes while its four siblings finished in under a minute, and 42% of that month's CI minutes went to it. The same hang on a macOS runner costs ten times as much. [See the full report](https://ilachlan627-lgtm.github.io/pare/sample-report.html), or the [overview page](https://ilachlan627-lgtm.github.io/pare/).

## Install

```bash
pipx install pare-ci
```

The package is `pare-ci` on PyPI (the name `pare` belongs to an unrelated project); the command it installs is `pare`. Python 3.9 or newer. One dependency (PyYAML). Nothing leaves your machine except calls to the GitHub API. Plain `pip install pare-ci` works too, and so does installing the latest commit with `pipx install git+https://github.com/ilachlan627-lgtm/pare`.

## Use

```bash
pare scan owner/repo          # price a repository from its run history
pare scan .                   # same, for the checkout you are in
pare scan . --html report.html --json report.json
pare lint .                   # check workflow files only: no network, no token
pare fix .                    # preview the patch
pare fix . --write            # apply it (Pro; free on public repos)
pare guard --base origin/main # fail a PR that adds new waste (Pro; free on public repos)
pare org my-company           # every active repo, ranked by waste (Pro, Business plan)
```

Set `GITHUB_TOKEN` (or log in with `gh`) for a full-depth scan. Without a token GitHub allows 60 API requests an hour, enough to price one small repository. The token needs read access to Actions and contents; Pare never writes to GitHub.

## What it finds

| Rule | What it catches | Dollars from | Fix |
|---|---|---|---|
| `superseded-runs` | Old runs keep billing after a newer commit replaces them | run history | auto |
| `duplicate-runs` | The same commit built for both `push` and `pull_request` | run history | review |
| `missing-timeout` | Jobs with no `timeout-minutes` that hang toward the 6-hour limit | sampled jobs | auto |
| `uncached-dependencies` | `setup-node` / `setup-python` / `setup-java` without a cache | step timings | auto when the lockfile is confirmed |
| `expensive-os-on-prs` | macOS (10x) and Windows (1.7x) legs on every PR commit | sampled jobs | manual |
| `rerun-tax` | Minutes spent re-running flaky workflows | run history | manual |
| `stale-scheduled-runs` | Scheduled CI re-testing an unchanged commit | run history | manual |
| `artifact-retention` | Artifacts kept for the 90-day default | — | review |
| `artifact-storage` | Artifact storage currently held | artifacts API | manual |

Findings come in three kinds, and the report never blurs them:

- **Measured**: read straight from run history. A run that kept going for eight minutes after its replacement started wasted eight minutes. This is the headline number.
- **Estimate**: history plus one assumption, stated in the finding (for example "a warm cache removes half of install time").
- **Hygiene**: a wasteful pattern that cost nothing in this window. No dollars are invented for it.

## How the numbers are made

1. Every run in the window is read from the runs API (100 per request).
2. A sample of runs per workflow is priced job by job: each job's duration is rounded up to a whole minute and multiplied by its runner's rate, the way GitHub bills. The sample follows wall-clock time, so the expensive workflows get the most samples, and suspiciously long failed runs are always included.
3. Unsampled runs are priced from their own wall-clock time at their workflow's sampled rate.
4. Totals are scaled to 30 days. Measured waste can never exceed spend.

Rates are GitHub's published list prices as of 2026-12-05 (`pare/pricing.py`). Standard runners are free in public repositories, so for a public repo Pare shows what the same usage would cost in a private one and says so. Self-hosted and third-party runners are counted in minutes and priced at $0 unless you pass `--rate self-hosted=0.004`.

What it does not know: your negotiated discount and your plan's included minutes. Artifact storage is extrapolated from the 100 most recent artifacts. Treat the output as list-price exposure, not an invoice.

## Auto-fix

`pare fix` writes the smallest possible patch and leaves everything else exactly as you wrote it: comments, quoting, indentation, line endings.

```diff
+concurrency:
+  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}
+  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
+
 jobs:
   tests:
     name: "Python ${{ matrix.python-version }}"
     runs-on: "ubuntu-latest"
+    timeout-minutes: 10
```

Every patch is verified before it is shown: the result must parse, and its parsed content may differ from the original only at the keys the fix declared. A patch that fails that check is dropped. Timeouts are learned from history and set to a limit no past successful job would have hit (twice the slowest success, three times the 95th percentile, never under 10 minutes).

Fixes that change behaviour you should think about (limiting `push` to the default branch, shortening artifact retention, timeouts with no history behind them) are held back unless you pass `--include-review`. Pare never suggests a dependency cache for release jobs, where a poisoned cache would ship in the artifact.

## GitHub Action

Weekly bill in the job summary, with a budget:

```yaml
name: CI cost
on:
  schedule: [{ cron: "0 7 * * 1" }]
  workflow_dispatch:
permissions:
  actions: read
  contents: read
jobs:
  pare:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v7
      - uses: ilachlan627-lgtm/pare@v1
        with:
          fail-over: "200"   # fail when measured waste passes $200 a month
```

Stop new waste at review time:

```yaml
name: CI cost guard
on:
  pull_request:
    paths: [".github/workflows/**"]
permissions:
  contents: read
concurrency:
  group: ${{ github.workflow }}-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  guard:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v7
      - uses: ilachlan627-lgtm/pare@v1
        with:
          command: guard
          license: ${{ secrets.PARE_LICENSE }}   # not needed on public repos
```

The Action runs on Linux and macOS runners. Outputs: `monthly-spend`, `measured-waste`, `findings`.

## Pricing

| | Free | Team | Business |
|---|---|---|---|
| | $0 | $99 / month | $499 / month |
| `scan`, `lint`, HTML / JSON / Markdown reports | ✓ | ✓ | ✓ |
| Fix preview | ✓ | ✓ | ✓ |
| `fix --write` and PR guard on public repositories | ✓ | ✓ | ✓ |
| `fix --write` on private repositories | | ✓ | ✓ |
| PR guard on private repositories | | ✓ | ✓ |
| Private repositories | | 25 | unlimited |
| Org-wide scan and ranking | | | ✓ |

A licence is a signed key checked offline (`PARE_LICENSE`). No licence server, no telemetry, nothing in your CI that can go down with ours.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e .
.venv/bin/python -m unittest discover -s tests -t .
```

The core (`pare/`) is MIT. `pare/pro/` (auto-fix, guard, org scans, licensing) is under the [Pare Commercial License](https://github.com/ilachlan627-lgtm/pare/blob/main/pare/pro/LICENSE): free on public repositories, paid on private ones.

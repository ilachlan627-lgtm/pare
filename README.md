# Pare

**Find the GitHub Actions minutes you paid for and nobody used. Then fix them.**

Pare reads your real workflow run history, prices every job at GitHub's rates, and shows the waste as an itemised bill: which workflow, which runs, how many dollars a month. Each line links to the runs that prove it. Most of it can be fixed with a patch Pare writes for you.

The scanner is open source (MIT) and runs on your machine; nothing but GitHub API calls leaves it. Applying fixes and the pull request guard are free on public repositories and paid on private ones ([plans from $30 a month](https://ilachlan627-lgtm.github.io/pare/#pricing)).

Running CI for a company? **[Business is free for 3 months](https://ilachlan627-lgtm.github.io/pare/#free-business)** if you scan your private repositories and spend 20 minutes walking us through the result. There's no card to enter and nothing to cancel.

```
$ pare scan psf/black --sample 600

Pare · psf/black · last 30 days

  CI spend          $806.48 / month              48,989 billed min · list price
  Measured waste    $21.86 / month               3% of spend
  Further estimate  $648.66 / month              needs a stated assumption
  2,839 runs read, 600 sampled down to job level (2956 jobs)

Findings (54)
 1. MEASURED  Old runs keep billing after a newer commit is pushed  $11.75/mo  [fix with review]
    .github/workflows/pypi_upload.yml:3  superseded-runs
    26 runs in the last 30 days kept running after a newer commit had already started the same
    workflow on the same branch. Nothing cancels them, so they billed 523 minutes for results nobody
    used.
    e.g. https://github.com/psf/black/actions/runs/44622071756

 2. MEASURED  Every pull request commit is built twice  $9.72/mo  [fix with review]
    .github/workflows/test.yml:4  duplicate-runs
    ...
```

That is real output from a real public repository, scanned on 5 December 2026. Black tests every pull request on Linux, macOS and Windows, so its CI would cost about $800 a month at private-repository list prices. Pare can prove $21.86 of that was thrown away: wheel builds that kept running after a newer commit replaced them, and commits tested twice, once for `push` and once for `pull_request`. The bigger number is an estimate: macOS and Windows legs on pull requests cost up to $384 a month, and how much of that you save depends on how many PR commits you stop testing there. [See the full report](https://ilachlan627-lgtm.github.io/pare/sample-report.html), or the [overview page](https://ilachlan627-lgtm.github.io/pare/).

We also ran Pare on the public repositories of 30 companies (Next.js, Mattermost, Deno, Pydantic and others): [what their CI would cost at list price, and the patterns behind it](https://ilachlan627-lgtm.github.io/pare/oss-ci-bills.html). The raw results are on the [`study-2026-12`](https://github.com/ilachlan627-lgtm/pare/tree/study-2026-12/data) branch.

Guides: [cancel superseded runs without breaking `main`](https://ilachlan627-lgtm.github.io/pare/cancel-superseded-runs.html) · [what a hung job costs](https://ilachlan627-lgtm.github.io/pare/github-actions-timeouts.html) · [what macOS and Windows minutes cost](https://ilachlan627-lgtm.github.io/pare/github-actions-macos-cost.html) · [GitHub Actions cost calculator](https://ilachlan627-lgtm.github.io/pare/github-actions-cost-calculator.html).

## Install

```bash
pipx install pare-ci
```

The package is `pare-ci` (`pare` on PyPI is an unrelated project); the command it installs is `pare`. Python 3.9 or newer. One dependency (PyYAML). Scans send nothing anywhere except calls to the GitHub API; a paid subscription key also asks the licence server for a fresh copy about once a month. Plain `pip install pare-ci` works too, and `pipx install git+https://github.com/ilachlan627-lgtm/pare` installs the latest unreleased commit.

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
| `artifact-storage` | Artifact storage the repository keeps | artifacts API | manual |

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

What it does not know: your negotiated discount and your plan's included minutes. Artifact storage is exact when GitHub lists every artifact; otherwise it is estimated from the upload rate of the newest artifacts (up to 300) and how long each is kept. Treat the output as list-price exposure, not an invoice.

## Auto-fix

`pare fix` writes the smallest possible patch and leaves everything else exactly as you wrote it: comments, quoting, indentation, line endings.

```diff
+concurrency:
+  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}
+  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
+
 jobs:
   tests:
     name: "Python ${{ matrix.python-version }}"
     runs-on: "ubuntu-latest"
+    timeout-minutes: 10
```

Every patch is verified before it is shown: the result must parse, and its parsed content may differ from the original only at the keys the fix declared. A patch that fails that check is dropped. Timeouts are learned from history and set to a limit no past successful job would have hit (twice the slowest success, three times the 95th percentile, never under 10 minutes).

Fixes that change behaviour you should think about (limiting `push` to the default branch, shortening artifact retention, timeouts with no history behind them, cancelling runs in a workflow that a label or a closed pull request also starts) are held back unless you pass `--include-review`. A cache that would fail the job as things stand, because the lockfile isn't checked out yet or pnpm or Poetry isn't installed yet, is explained instead of patched. Pare never suggests a dependency cache for release jobs, where a poisoned cache would ship in the artifact.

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

| | Free | Starter | Team | Business |
|---|---|---|---|---|
| | $0 | $30 / month | $99 / month | $499 / month |
| `scan`, `lint`, HTML / JSON / Markdown reports | ✓ | ✓ | ✓ | ✓ |
| Fix preview | ✓ | ✓ | ✓ | ✓ |
| `fix --write` and PR guard on public repositories | ✓ | ✓ | ✓ | ✓ |
| `fix --write` on private repositories | | ✓ | ✓ | ✓ |
| PR guard on private repositories | | ✓ | ✓ | ✓ |
| Private repositories | | 5 | 25 | unlimited |
| Organisations | | 1 | 3 | 12 |
| Org-wide scan and ranking | | | | ✓ |

**[Buy Starter](https://ilachlan627-lgtm.github.io/pare/?buy=starter)** · **[Buy Team](https://ilachlan627-lgtm.github.io/pare/?buy=team)** · **[Buy Business](https://ilachlan627-lgtm.github.io/pare/?buy=business)**: each opens Paddle's checkout on the Pare website. Paddle is our reseller and merchant of record, so it takes the payment, issues the invoice and adds any tax. Each plan is also sold yearly at 20% off ($288, $950 and $4,790 a year): pick Yearly on the pricing page, or add `&billing=yearly` to a Buy link. Monthly or yearly, cancel any time in [Paddle's customer portal](https://customer-portal.paddle.com/cpl_01m92e7kk5mtv7cfg3pfffxgm1), 14-day refund ([terms](https://ilachlan627-lgtm.github.io/pare/terms.html), [refunds](https://ilachlan627-lgtm.github.io/pare/refunds.html)).

Running CI for a company? Before you buy, [take Business free for 3 months](https://ilachlan627-lgtm.github.io/pare/#free-business) in return for a scan of your private repositories and a 20-minute call.

Your licence key appears on [the website](https://ilachlan627-lgtm.github.io/pare/#pricing) as soon as checkout finishes. Save it as the `PARE_LICENSE` secret for the Action, or run `pare license <KEY>` on your own machine. The key is checked locally and renews itself while you're subscribed: when it is a few days from expiring, Pare sends it (and nothing else) to the licence server, which checks your subscription with Paddle and returns a fresh one. In CI, where nothing is kept between runs, that means one small request per run once the saved key is a month old. You never need to replace the secret.

If the licence server is down, Pare keeps using the key it has. If that key has expired, paid steps in GitHub Actions are skipped with a warning instead of failing your build. There is no telemetry.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e .
.venv/bin/python -m unittest discover -s tests -t .
```

The licence server is a Cloudflare Worker in [`worker/`](https://github.com/ilachlan627-lgtm/pare/tree/main/worker). `npm test` there runs its tests, and `npm run dev` runs the whole purchase flow on your machine: the website with a fake checkout, and the licence server talking to a fake Paddle.

The core (`pare/`) is MIT. `pare/pro/` (auto-fix, guard, org scans, licensing) is under the [Pare Commercial License](https://github.com/ilachlan627-lgtm/pare/blob/main/pare/pro/LICENSE): free on public repositories, paid on private ones.

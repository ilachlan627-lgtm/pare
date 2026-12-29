import unittest

from pare.history import History, JobSample, Run, choose_samples, percentile, suggest_timeout
from pare.pricing import RATES, billed_minutes, classify, rate_for
from pare.rules import Context, run_rules
from pare.workflow import WorkflowError, load_workflow, parse_yaml

from .helpers import CI_YML, CLEAN_YML, DAY, NOW, RELEASE_YML, make_job, make_run


class Pricing(unittest.TestCase):
    def test_standard_runners(self):
        self.assertEqual(classify(["ubuntu-latest"]).sku, "linux")
        self.assertEqual(classify(["ubuntu-24.04-arm"]).sku, "linux-arm")
        self.assertEqual(classify(["windows-2025"]).sku, "windows")
        self.assertEqual(classify(["macos-15"]).sku, "macos")
        self.assertEqual(classify(["macos-15-xlarge"]).sku, "macos-xlarge")
        self.assertEqual(classify(["macos-14-large"]).sku, "macos-large")
        self.assertEqual(classify(["ubuntu-slim"]).sku, "linux-slim")

    def test_larger_runners_are_flagged(self):
        r = classify(["ubuntu-latest-8-cores"])
        self.assertEqual((r.sku, r.larger), ("linux-8-core", True))
        self.assertAlmostEqual(rate_for(r), 0.022)
        self.assertEqual(classify(["windows-latest-16-cores"]).sku, "windows-16-core")

    def test_unbilled_runners_are_never_priced(self):
        for labels in (["self-hosted", "linux", "x64"], ["blacksmith-4vcpu-ubuntu-2204"], ["namespace-profile-x"],
                       ["depot-ubuntu-22.04"], ["my-custom-pool"]):
            r = classify(labels)
            self.assertFalse(r.hosted, labels)
            self.assertEqual(rate_for(r), 0.0)

    def test_unknown_label_in_github_group_is_linux(self):
        self.assertEqual(classify(["team-runners"], "GitHub Actions").sku, "linux")

    def test_each_job_rounds_up_to_a_minute(self):
        self.assertEqual([billed_minutes(s) for s in (0, 1, 59, 60, 61, 3600)], [0, 1, 1, 1, 2, 60])

    def test_published_rates(self):
        self.assertEqual((RATES["linux"], RATES["windows"], RATES["macos"]), (0.006, 0.010, 0.062))

    def test_rate_flag_rejects_bad_prices_with_a_message(self):
        from pare.cli import _rates
        self.assertEqual(_rates(["self-hosted=0.004"])["self-hosted"], 0.004)
        for bad in ("linux=abc", "linux=-1", "linux=nan", "linux=inf", "=0.01"):
            with self.assertRaises(SystemExit) as cm:
                _rates([bad])
            self.assertIn("USD per minute", str(cm.exception), bad)


class Parsing(unittest.TestCase):
    def test_on_is_not_turned_into_a_boolean(self):
        wf = load_workflow("ci.yml", CI_YML)
        self.assertEqual(set(wf.triggers), {"push", "pull_request"})
        self.assertEqual(wf.on_style, "list")

    def test_on_forms(self):
        self.assertEqual(set(load_workflow("a.yml", "on: push\njobs: {}\n").triggers), {"push"})
        wf = load_workflow("a.yml", "on:\n  push:\n    branches: [main]\n  workflow_dispatch:\njobs: {}\n")
        self.assertEqual(wf.triggers["push"], {"branches": ["main"]})
        self.assertIsNone(wf.triggers["workflow_dispatch"])

    def test_positions(self):
        wf = load_workflow("ci.yml", CI_YML)
        job = wf.jobs[0]
        self.assertEqual(wf.lines[job.line].strip(), "test:")
        self.assertEqual(wf.lines[job.steps[1].line].strip(), "- uses: actions/setup-node@v4")
        self.assertEqual(wf.raw.key_line("on"), 2)

    def test_version_strings_stay_strings(self):
        data = parse_yaml("a: '3.10'\nb: 3.10\nc: yes\nd: \"on\"\n")
        self.assertEqual(data["a"], "3.10")
        self.assertEqual(data["d"], "on")

    def test_bad_yaml_raises(self):
        with self.assertRaises(WorkflowError):
            load_workflow("x.yml", "on: [push\njobs:")
        with self.assertRaises(WorkflowError):
            load_workflow("x.yml", "- just\n- a list\n")

    def test_job_name_matching(self):
        wf = load_workflow("ci.yml", CI_YML)
        self.assertIs(wf.job_for_api_name("test (ubuntu-latest)"), wf.jobs[0])
        self.assertIsNone(wf.job_for_api_name("testing"))
        named = load_workflow("n.yml", "on: push\njobs:\n  t:\n    name: Python ${{ matrix.py }} tests\n    runs-on: ubuntu-latest\n")
        self.assertIsNotNone(named.job_for_api_name("Python 3.14 tests"))
        self.assertIsNone(named.job_for_api_name("Ruby 3 tests"))

    def test_named_matrix_job_matches_its_run_history(self):
        # GitHub appends the matrix values to a job name that has no expression:
        # `name: Build` with a matrix runs as "Build (ubuntu-latest)".
        wf = load_workflow("b.yml", "on: push\njobs:\n  build:\n    name: Build\n"
                                    "    strategy:\n      matrix:\n        os: [ubuntu-latest, macos-latest]\n"
                                    "    runs-on: ${{ matrix.os }}\n  lint:\n    name: Lint\n    runs-on: ubuntu-latest\n")
        self.assertIs(wf.job_for_api_name("Build (ubuntu-latest)"), wf.jobs[0])
        self.assertIs(wf.job_for_api_name("Build"), wf.jobs[0])
        self.assertIs(wf.job_for_api_name("Lint"), wf.jobs[1])
        self.assertIsNone(wf.job_for_api_name("Builder (x)"))
        # A name with an expression is used as written: nothing is appended.
        named = load_workflow("n.yml", "on: push\njobs:\n  t:\n    name: Python ${{ matrix.py }}\n    runs-on: ubuntu-latest\n")
        self.assertIsNotNone(named.job_for_api_name("Python 3.14"))

    def test_matrix_runner_labels(self):
        wf = load_workflow("ci.yml", CI_YML)
        self.assertEqual(wf.jobs[0].runner_labels(), ["ubuntu-latest", "macos-latest"])
        inc = load_workflow("i.yml", "on: push\njobs:\n  t:\n    runs-on: ${{ matrix.os || 'ubuntu-latest' }}\n"
                                     "    strategy:\n      matrix:\n        include:\n          - {os: windows-latest}\n")
        self.assertEqual(set(inc.jobs[0].runner_labels()), {"windows-latest", "ubuntu-latest"})

    def test_matrix_runner_labels_inside_a_mapping(self):
        text = ("on: push\njobs:\n  t:\n    runs-on: ${{ matrix.config.os }}\n    strategy:\n      matrix:\n"
                "        config:\n          - {os: windows-latest, py: 3.9}\n          - {os: ubuntu-latest, py: 3.9}\n"
                "        include:\n          - config: {os: macos-latest, py: 3.14}\n")
        self.assertEqual(load_workflow("m.yml", text).jobs[0].runner_labels(),
                         ["windows-latest", "ubuntu-latest", "macos-latest"])

    def test_anchors_and_merge_keys(self):
        wf = load_workflow("m.yml", "on: push\nx-base: &base\n  runs-on: ubuntu-latest\n  timeout-minutes: 5\n"
                                    "jobs:\n  a:\n    <<: *base\n    steps: []\n")
        self.assertEqual(wf.jobs[0].timeout, 5)
        jobs = load_workflow("m.yml", "on: push\nx-jobs: &jobs\n  a:\n    runs-on: ubuntu-latest\njobs:\n  <<: *jobs\n")
        self.assertEqual([(j.id, j.line) for j in jobs.jobs], [("a", 3)])   # this once crashed


class StaticRules(unittest.TestCase):
    def rules(self, text, **ctx):
        return {f.rule: f for f in run_rules([load_workflow(".github/workflows/x.yml", text)], Context(**ctx))}

    def test_ci_workflow_trips_every_static_rule(self):
        found = self.rules(CI_YML, files={"package-lock.json"})
        self.assertEqual(set(found), {"superseded-runs", "duplicate-runs", "missing-timeout", "uncached-dependencies",
                                      "expensive-os-on-prs", "artifact-retention"})
        self.assertEqual(found["superseded-runs"].fix, "auto")
        self.assertEqual(found["uncached-dependencies"].fix, "auto")       # lockfile verified
        self.assertEqual(found["uncached-dependencies"].data["manager"], "npm")
        self.assertEqual(found["missing-timeout"].fix, "review")           # no history to learn from
        self.assertTrue(all(f.kind == "hygiene" and f.monthly_usd is None for f in found.values()))

    def test_cache_fix_needs_a_verified_lockfile(self):
        self.assertEqual(self.rules(CI_YML)["uncached-dependencies"].fix, "review")
        # setup-node fails the job when there is no lockfile at the root, so there is nothing to review.
        found = self.rules(CI_YML, files={"README.md", "web/package-lock.json"})["uncached-dependencies"]
        self.assertEqual(found.fix, "manual")
        self.assertIn("cache-dependency-path", found.remedy)

    def cache_fix(self, *steps, files):
        text = "on: pull_request\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n" + "".join(
            f"      - {s}\n" for s in steps)
        return self.rules(text, files=set(files))["uncached-dependencies"]

    def test_a_cache_that_would_fail_the_job_is_never_patched_in(self):
        # Each of these once got `cache:` added automatically, and the setup action then stopped the job.
        checkout, node, python = "uses: actions/checkout@v7", "uses: actions/setup-node@v7", "uses: actions/setup-python@v7"
        for why, steps, files in (
            ("before checkout", [node, checkout, "run: npm ci"], ["package-lock.json"]),
            ("before checkout", [python, checkout, "run: pip install ."], ["pyproject.toml"]),
            ("checked out elsewhere", [checkout + "\n        with: {path: src}", node, "run: npm ci"], ["package-lock.json"]),
            ("no pnpm yet", [checkout, node, "run: corepack enable", "run: pnpm install"], ["pnpm-lock.yaml"]),
            ("no pnpm yet", [checkout, node, "run: npm install -g pnpm", "run: pnpm install"], ["pnpm-lock.yaml"]),
            ("no Poetry yet", [checkout, python, "run: pipx install poetry", "run: poetry install"], ["poetry.lock"]),
            ("old Yarn", [checkout, node, "run: corepack enable", "run: yarn install"], ["yarn.lock"]),
            ("nothing to key on", [checkout, python, "run: pip install ."], ["setup.py", ".github/workflows/x.yml"]),
        ):
            with self.subTest(why=why, steps=steps):
                found = self.cache_fix(*steps, files=files)
                self.assertEqual(found.fix, "manual")
                self.assertIn("then add `cache: ", found.remedy)

    def test_a_cache_the_setup_action_can_use_is_still_automatic(self):
        checkout, node, python = "uses: actions/checkout@v7", "uses: actions/setup-node@v7", "uses: actions/setup-python@v7"
        for steps, files, manager in (
            ([checkout, node, "run: npm ci"], ["package-lock.json"], "npm"),
            ([checkout, node, "run: npm ci && npm i -g turbo"], ["package-lock.json"], "npm"),
            ([checkout, "run: corepack enable", node, "run: pnpm install"], ["pnpm-lock.yaml"], "pnpm"),
            ([checkout, node, "run: yarn install"], ["yarn.lock"], "yarn"),
            ([checkout, "run: pipx install poetry", python, "run: poetry install"], ["poetry.lock"], "poetry"),
            ([checkout, python, "run: pip install ."], ["pyproject.toml"], "pip"),
            ([checkout, "uses: actions/setup-java@v5", "run: ./gradlew build"], ["build.gradle.kts"], "gradle"),
        ):
            with self.subTest(manager=manager):
                found = self.cache_fix(*steps, files=files)
                self.assertEqual((found.fix, found.data["manager"]), ("auto", manager))
        # A remote scan lists only the root, so a file it can't see leaves the fix for review.
        self.assertEqual(self.cache_fix(checkout, python, "run: pip install .", files=["setup.py"]).fix, "review")

    def test_installing_poetry_with_pip_does_not_make_pip_the_package_manager(self):
        # `cache: pip` was patched in here, and it caches Poetry itself but none of the project's dependencies.
        checkout, python = "uses: actions/checkout@v7", "uses: actions/setup-python@v7"
        for tool, lock in (("poetry", "poetry.lock"), ("pipenv", "Pipfile.lock")):
            with self.subTest(tool=tool):
                found = self.cache_fix(checkout, python, f"run: pip install {tool}", f"run: {tool} install",
                                       files=["pyproject.toml", lock])
                self.assertEqual(found.data["manager"], tool)
        # Installed for something else: pip is still what installs the dependencies.
        found = self.cache_fix(checkout, python, "run: pip install poetry", "run: pip install .", "run: poetry build",
                               files=["pyproject.toml"])
        self.assertEqual(found.data["manager"], "pip")

    def test_pnpm_action_setup_is_only_a_cache_when_asked_to_be(self):
        # Its `cache` input is off by default, so the job still downloads everything.
        checkout, node = "uses: actions/checkout@v7", "uses: actions/setup-node@v7"
        pnpm = "uses: pnpm/action-setup@v4"
        found = self.cache_fix(checkout, pnpm, node, "run: pnpm install", files=["pnpm-lock.yaml"])
        self.assertEqual((found.fix, found.data["manager"]), ("auto", "pnpm"))
        for value in ("true", "'true'"):
            with self.subTest(cache=value), self.assertRaises(KeyError):   # no finding
                self.cache_fix(checkout, pnpm + f"\n        with: {{cache: {value}}}", node, "run: pnpm install",
                               files=["pnpm-lock.yaml"])

    def test_cancelling_is_left_for_review_when_a_label_starts_the_workflow(self):
        # The labelled run cancels the build of the same commit, and often skips the tests itself.
        text = ("on:\n  pull_request:\n    types: {types}\njobs:\n  a:\n    runs-on: ubuntu-latest\n"
                "    timeout-minutes: 5\n")
        found = self.rules(text.format(types="[opened, synchronize, labeled]"))["superseded-runs"]
        self.assertEqual(found.fix, "review")
        self.assertIn("`labeled`", found.remedy)
        self.assertEqual(self.rules(text.format(types="[opened, synchronize, reopened]"))["superseded-runs"].fix, "auto")

    def test_clean_workflow_is_clean(self):
        self.assertEqual(self.rules(CLEAN_YML), {})

    def test_release_jobs_are_not_told_to_cache(self):
        found = self.rules(RELEASE_YML)
        self.assertNotIn("uncached-dependencies", found)
        self.assertNotIn("superseded-runs", found)   # tags only
        self.assertNotIn("duplicate-runs", found)

    def test_push_limited_to_branches_is_not_a_duplicate(self):
        text = "on:\n  push:\n    branches: [main]\n  pull_request:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n"
        self.assertEqual(set(self.rules(text)), {"superseded-runs"})

    def test_job_level_concurrency_counts(self):
        text = ("on: pull_request\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n"
                "    concurrency:\n      group: x\n      cancel-in-progress: true\n")
        self.assertEqual(self.rules(text), {})

    def test_concurrency_without_cancel_is_flagged_for_manual_edit(self):
        text = "on: pull_request\nconcurrency: ci\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n"
        self.assertEqual(self.rules(text)["superseded-runs"].fix, "manual")

    def test_reusable_workflow_calls_need_no_timeout(self):
        text = "on: workflow_dispatch\njobs:\n  call:\n    uses: ./.github/workflows/other.yml\n"
        self.assertEqual(self.rules(text), {})

    def test_expensive_os_jobs_kept_off_pull_requests_are_not_flagged(self):
        # The rule's own remedy, applied as printed, must silence it.
        base = ("on: [push, {on}]\njobs:\n  mac:\n    if: {cond}\n    runs-on: macos-latest\n"
                "    timeout-minutes: 10\n    steps: [{{run: make}}]\n")
        remedy = ("github.event_name != 'pull_request' || "
                  "contains(github.event.pull_request.labels.*.name, 'full-ci')")
        self.assertNotIn("expensive-os-on-prs", self.rules(base.format(on="pull_request", cond=remedy)))
        self.assertNotIn("expensive-os-on-prs", self.rules(
            base.format(on="pull_request", cond='${{ github.event_name != "pull_request" }}')))
        # Still flagged when the condition does not keep the job off every PR event the workflow has.
        self.assertIn("expensive-os-on-prs", self.rules(base.format(on="pull_request_target", cond=remedy)))
        self.assertIn("expensive-os-on-prs", self.rules(base.format(on="pull_request", cond="always()")))
        for other in ("needs.changes.outputs.tests == 'true'", "github.event.pull_request.draft == false",
                      "github.event.pull_request.head.repo.full_name != github.repository"):
            for cond in (f"github.event_name != 'pull_request' || {other}", f"{other} || github.event_name != 'pull_request'"):
                with self.subTest(cond=cond):
                    self.assertIn("expensive-os-on-prs", self.rules(base.format(on="pull_request", cond=cond)))

    def test_expensive_os_jobs_that_only_run_on_other_events_are_not_flagged(self):
        base = ("on: [push, {on}]\njobs:\n  mac:\n    if: {cond}\n    runs-on: macos-latest\n"
                "    timeout-minutes: 10\n    steps: [{{run: make}}]\n")
        push, main, tag = ("github.event_name == 'push'", "github.ref == 'refs/heads/main'",
                           "startsWith(github.ref, 'refs/tags/')")
        flagged = lambda on, cond: "expensive-os-on-prs" in self.rules(base.format(on=on, cond=cond))
        for cond in (push, main, tag, f"${{{{ {push} && {main} }}}}", f"{main} || {tag}",
                     f"{push} || github.event_name == 'workflow_dispatch'", f"always() && {push}"):
            with self.subTest(cond=cond):
                self.assertFalse(flagged("pull_request", cond))
        for cond in ("github.event_name == 'pull_request'", f"{push} || github.actor != 'x'", f"${{{{ !{tag} }}}}", f"${{{{ !({push}) }}}}",
                     f"{push} && 'a' || 'b'", "github.ref != 'refs/heads/main'"):
            with self.subTest(cond=cond):
                self.assertTrue(flagged("pull_request", cond))
        # `pull_request_target` runs on the base branch's ref, so checking for `main` does not keep it off.
        self.assertTrue(flagged("pull_request_target", main))
        self.assertFalse(flagged("pull_request_target", push))
        self.assertFalse(flagged("pull_request_target", tag))

    def test_disable(self):
        wf = load_workflow("x.yml", CI_YML)
        left = {f.rule for f in run_rules([wf], Context(), {"missing-timeout", "duplicate-runs"})}
        self.assertNotIn("missing-timeout", left)
        self.assertNotIn("duplicate-runs", left)


def history(runs, jobs=None, **kw):
    parsed = [Run.from_api(r) for r in runs]
    samples = {rid: [s for s in (JobSample.from_api(j, RATES) for j in js) if s] for rid, js in (jobs or {}).items()}
    return History(parsed, samples, since=NOW - 30 * DAY, now=NOW, default_branch="main", public=False, **kw)


class Costing(unittest.TestCase):
    def test_sampled_run_is_costed_exactly(self):
        r = make_run(1)
        start = NOW - 5 * DAY
        h = history([r], {1: [make_job("a", "ubuntu-latest", start, 61), make_job("b", "macos-latest", start, 300),
                              make_job("c", "ubuntu-latest", start, 30, conclusion="skipped")]})
        usd, mins = h.cost(h.runs[0])
        self.assertEqual(mins, 2 + 5)                                  # 61s -> 2 min; skipped job is free
        self.assertAlmostEqual(usd, 2 * 0.006 + 5 * 0.062)

    def test_unsampled_runs_use_the_workflow_rate(self):
        start = NOW - 5 * DAY
        a, b = make_run(1, wall=600), make_run(2, wall=300)
        h = history([a, b], {1: [make_job("a", "ubuntu-latest", start, 600)]})
        self.assertAlmostEqual(h.cost(h.by_id[2])[0], 0.03)            # half the wall time, half of $0.06
        self.assertEqual(h.confidence(a["path"]), "medium")

    def test_no_job_data_falls_back_to_one_linux_runner(self):
        h = history([make_run(1, wall=600)])
        self.assertAlmostEqual(h.cost(h.runs[0])[0], 10 * 0.006)
        self.assertEqual(h.confidence(".github/workflows/ci.yml"), "low")

    def test_skipped_and_unfinished_runs_cost_nothing(self):
        h = history([make_run(1, conclusion="skipped"), make_run(2, conclusion="action_required")])
        self.assertEqual(sum(h.cost(r)[0] for r in h.runs), 0)

    def test_month_scaling(self):
        h = history([make_run(1, wall=600)])
        self.assertAlmostEqual(h.month, 1.0)
        self.assertAlmostEqual(h.monthly(5), 5)

    def test_runners_priced_with_rate_are_not_reported_as_unpriced(self):
        r = make_run(1)
        job = make_job("a", "self-hosted", NOW - 5 * DAY, 90)
        self.assertEqual(history([r], {1: [job]}).unpriced_minutes(), {"self-hosted": 2})
        priced = history([r], {1: [job]}, rates={**RATES, "self-hosted": 0.004})
        self.assertEqual(priced.unpriced_minutes(), {})   # --rate self-hosted=... prices them

    def test_truncated_window_scales_up(self):
        h = history([make_run(1, start=NOW - 10 * DAY)], truncated=True)
        self.assertAlmostEqual(h.window_days, 10)
        self.assertAlmostEqual(h.month, 3.0)


class MeasuredWaste(unittest.TestCase):
    def test_superseded_counts_only_the_overlap(self):
        t = NOW - 5 * DAY
        h = history([make_run(1, branch="b", start=t, wall=600), make_run(2, branch="b", start=t + 120, wall=600),
                     make_run(3, branch="other", start=t + 60, wall=600)])
        waste = h.superseded()[".github/workflows/ci.yml"]
        self.assertEqual(waste["count"], 1)
        self.assertAlmostEqual(waste["minutes"], 8.0)                  # ran 10 min, replaced after 2
        self.assertAlmostEqual(waste["usd"], 8 * 0.006)

    def test_superseded_ends_when_the_jobs_end_not_when_github_last_touched_the_run(self):
        t = NOW - 5 * DAY
        old = make_run(1, branch="b", start=t, wall=11 * 3600)        # updated_at bumped 11 hours later
        new = make_run(2, branch="b", start=t + 120, wall=600)
        late = make_run(3, branch="c", start=t, wall=11 * 3600)       # unsampled, same problem
        newer = make_run(4, branch="c", start=t + 120, wall=600)
        jobless = make_run(5, branch="d", start=t, wall=3 * 3600, conclusion="failure")  # sampled: no jobs ran
        newest = make_run(6, branch="d", start=t + 120, wall=600)
        h = history([old, new, late, newer, jobless, newest], {1: [make_job("a", "ubuntu-latest", t, 600)],
                                                               2: [make_job("a", "ubuntu-latest", t + 120, 600)],
                                                               5: []})
        waste = h.superseded()[".github/workflows/ci.yml"]
        # run 1: its job ran 10 min, replaced after 2 -> 8 min. Run 3's billing is unknown and run 5 billed nothing.
        self.assertEqual(waste["count"], 1)
        self.assertAlmostEqual(waste["minutes"], 8.0)
        self.assertAlmostEqual(h.profile(old["path"]).max_wall, 600)

    def test_superseded_ignores_cancelled_same_sha_and_default_branch(self):
        t = NOW - 5 * DAY
        h = history([
            make_run(1, branch="b", start=t, conclusion="cancelled"), make_run(2, branch="b", start=t + 60),
            make_run(3, branch="c", sha="same", start=t), make_run(4, branch="c", sha="same", start=t + 60),
            make_run(5, event="push", branch="main", start=t), make_run(6, event="push", branch="main", start=t + 60),
            make_run(7, branch="d", start=t, wall=100), make_run(8, branch="d", start=t + 500),  # finished first
        ])
        self.assertEqual(h.superseded(), {})

    def test_duplicates(self):
        t = NOW - 5 * DAY
        h = history([make_run(1, event="push", branch="f", sha="x", start=t), make_run(2, branch="f", sha="x", start=t),
                     make_run(3, event="push", branch="main", sha="y", start=t), make_run(4, branch="g", sha="y", start=t)])
        waste = h.duplicates()[".github/workflows/ci.yml"]
        self.assertEqual(waste["count"], 1)                            # the push to main is kept
        self.assertAlmostEqual(waste["minutes"], 10.0)

    def test_reruns_and_stale_schedules(self):
        t = NOW - 5 * DAY
        h = history([make_run(1, attempt=3), make_run(2),
                     make_run(10, event="schedule", sha="s", start=t), make_run(11, event="schedule", sha="s", start=t + DAY),
                     make_run(12, event="schedule", sha="new", start=t + 2 * DAY)])
        self.assertEqual(h.reruns()[".github/workflows/ci.yml"]["count"], 2)
        self.assertEqual(h.stale_schedules()[".github/workflows/ci.yml"]["count"], 1)

    def test_suggested_timeout_never_cuts_a_past_success(self):
        self.assertIsNone(suggest_timeout([60, 70]))                   # too little evidence
        self.assertEqual(suggest_timeout([40, 41, 50]), 10)            # floor
        self.assertEqual(suggest_timeout([600, 700, 1000]), 50)        # 3x p95 = 48.5 min, up to the next 5
        self.assertEqual(suggest_timeout([30000] * 3), 360)            # never above GitHub's own limit
        for values in ([55, 300, 1200, 1900], [600] * 9 + [3000]):
            self.assertGreaterEqual(suggest_timeout(values) * 60, 2 * max(values))

    def test_percentile(self):
        self.assertEqual(percentile([1, 2, 3, 4, 5], 0.5), 3)
        self.assertEqual(percentile([], 0.9), 0.0)


class Sampling(unittest.TestCase):
    def test_every_workflow_gets_a_sample_and_budget_is_respected(self):
        runs = [Run.from_api(make_run(i, path="big.yml", wall=3000, start=NOW - DAY * (1 + i % 20))) for i in range(60)]
        runs += [Run.from_api(make_run(100 + i, path="small.yml", wall=30)) for i in range(4)]
        chosen = choose_samples(runs, 12)
        self.assertEqual(len(chosen), 12)
        self.assertGreaterEqual(sum(1 for r in chosen if r.path == "small.yml"), 3)
        self.assertGreater(sum(1 for r in chosen if r.path == "big.yml"), 6)

    def test_suspiciously_long_failures_are_always_sampled(self):
        runs = [Run.from_api(make_run(i, wall=600, start=NOW - DAY * (1 + i % 20))) for i in range(40)]
        runs.append(Run.from_api(make_run(999, wall=9000, conclusion="cancelled")))
        self.assertIn(999, {r.id for r in choose_samples(runs, 6)})

    def test_zero_budget(self):
        self.assertEqual(choose_samples([Run.from_api(make_run(1))], 0), [])


if __name__ == "__main__":
    unittest.main()


class GitHubClientRetries(unittest.TestCase):
    def test_timeouts_and_cut_off_replies_are_retried_not_raised(self):
        import http.client
        import socket
        import urllib.request
        from unittest import mock
        from pare import github as gh_mod

        class Reply:
            headers = {}
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok": true}'

        for failure in (socket.timeout("timed out"), http.client.IncompleteRead(b"{")):
            calls = []
            def flaky(req, timeout=None, context=None, failure=failure):
                calls.append(req.full_url)
                if len(calls) == 1:
                    raise failure
                return Reply()
            with mock.patch.object(urllib.request, "urlopen", flaky), mock.patch.object(gh_mod.time, "sleep"):
                self.assertEqual(gh_mod.GitHub().get("/x"), {"ok": True}, type(failure).__name__)
            self.assertEqual(len(calls), 2)


class PushBranchFilters(unittest.TestCase):
    def rules_for(self, push):
        src = (f"on:\n  pull_request:\n  push:\n{push}jobs:\n  a:\n    runs-on: ubuntu-latest\n"
               "    timeout-minutes: 5\n    steps:\n      - run: echo\n")
        return {f.rule for f in run_rules([load_workflow(".github/workflows/ci.yml", src)], Context())}

    def test_filters_that_still_match_feature_branches_are_flagged(self):
        for push in ("    branches: ['**']\n", "    branches: ['*']\n", "    branches-ignore: [gh-pages]\n"):
            self.assertIn("duplicate-runs", self.rules_for(push), push)
        for push in ("    branches: [main]\n", "    branches: [main, 'release/*']\n", "    branches-ignore: ['**']\n"):
            self.assertNotIn("duplicate-runs", self.rules_for(push), push)

    def test_fix_leaves_an_existing_branch_filter_alone(self):
        from pare.pro.fix import fix_workflow
        src = ("on:\n  pull_request:\n  push:\n    branches-ignore: [gh-pages]\njobs:\n  a:\n"
               "    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    steps:\n      - run: echo\n")
        res = fix_workflow(".github/workflows/ci.yml", src, Context(), include_review=True, only={"duplicate-runs"})
        self.assertFalse(res.changed)   # adding `branches` next to `branches-ignore` is invalid on GitHub
        self.assertIn("already filters branches", res.skipped[0][1])

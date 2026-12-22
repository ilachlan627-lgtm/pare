import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from unittest import mock

from pare import cli
from pare.github import GitHubError
from pare.report import render_html, render_markdown, render_terminal
from pare.scan import Options, lint, repo_from_git, scan

from .helpers import CI_YML, CLEAN_YML, NOW, FakeGitHub, make_run, scenario

CI = ".github/workflows/ci.yml"


def run_cli(*argv, gh=None):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        if gh is not None:
            with mock.patch.object(cli, "_client", return_value=gh):
                code = cli.main(list(argv))
        else:
            code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = scan("acme/shop", scenario(), Options(now=NOW))
        cls.by_rule = {f.rule: f for f in cls.report.findings}

    def test_spend_is_the_sum_of_billed_job_minutes(self):
        # 15 ordinary runs: 5 Linux min + 9 macOS min. One hung run: 5 Linux min + 180 macOS min.
        expected = 15 * (5 * 0.006 + 9 * 0.062) + (5 * 0.006 + 180 * 0.062)
        self.assertAlmostEqual(self.report.monthly_usd, expected, places=2)
        self.assertAlmostEqual(self.report.monthly_minutes, 15 * 14 + 185, places=0)
        self.assertEqual(self.report.coverage["sampled_runs"], 16)
        self.assertFalse(self.report.public)

    def test_duplicate_build_is_priced_exactly(self):
        f = self.by_rule["duplicate-runs"]
        self.assertEqual(f.kind, "measured")
        self.assertAlmostEqual(f.monthly_usd, 5 * 0.006 + 9 * 0.062, places=3)
        self.assertEqual(f.evidence, ["https://github.com/acme/shop/actions/runs/200"])

    def test_superseded_run_is_priced_from_the_overlap(self):
        f = self.by_rule["superseded-runs"]
        self.assertEqual(f.kind, "measured")
        rate = self.report.history.rate(CI)[0]
        self.assertAlmostEqual(f.monthly_usd, 420 * rate, places=4)          # replaced 2 min in; its last job ended at 9 min
        self.assertIn("/runs/100", f.evidence[0])

    def test_hung_job_is_measured_against_the_learned_timeout(self):
        f = self.by_rule["missing-timeout"]
        self.assertEqual(f.data["timeouts"]["test"]["minutes"], 30)          # 3x the 9 min p95, up to the next 5
        self.assertEqual(f.fix, "auto")
        self.assertAlmostEqual(f.monthly_usd, (180 - 30) * 0.062, places=2)  # macOS minutes past the limit
        self.assertIn("/runs/300", f.evidence[0])

    def test_estimates_state_their_inputs(self):
        cache = self.by_rule["uncached-dependencies"]
        self.assertEqual(cache.kind, "estimate")
        # A 120s install halved saves 60s: every job drops exactly one billed minute (2 jobs x 16 runs).
        self.assertAlmostEqual(cache.monthly_minutes, 32.0, places=1)
        self.assertAlmostEqual(cache.monthly_usd, 16 * 0.006 + 16 * 0.062, places=3)
        self.assertIn("averages 120s", cache.detail)
        self.assertNotIn("rerun-tax", self.by_rule)                          # one cheap re-run is noise, not a finding
        self.assertEqual(self.by_rule["expensive-os-on-prs"].kind, "estimate")

    def test_totals_never_exceed_spend(self):
        r = self.report
        self.assertAlmostEqual(r.measured_usd, sum(self.by_rule[k].monthly_usd for k in
                                                   ("duplicate-runs", "superseded-runs", "missing-timeout")), places=4)
        self.assertLessEqual(r.measured_usd + r.estimated_usd, r.monthly_usd + 1e-9)

    def test_findings_are_ordered_measured_first_then_by_dollars(self):
        kinds = [f.kind for f in self.report.findings]
        self.assertEqual(kinds, sorted(kinds, key=["measured", "estimate", "hygiene"].index))
        measured = [f.monthly_usd for f in self.report.findings if f.kind == "measured"]
        self.assertEqual(measured, sorted(measured, reverse=True))

    def test_reports_credit_pare_with_a_plain_link(self):
        # Reports get forwarded to whoever owns the bill; the credit is how they find the tool.
        md, html = render_markdown(self.report), render_html(self.report)
        self.assertIn("Priced by [Pare](https://github.com/ilachlan627-lgtm/pare)", md)
        self.assertIn('Priced by <a href="https://github.com/ilachlan627-lgtm/pare">Pare</a>', html)
        self.assertIn("</footer>", html.split("Priced by")[1])

    def test_markdown_table_survives_a_workflow_named_with_a_pipe(self):
        import copy
        report = copy.copy(self.report)
        rows = [dict(r) for r in self.report.spend_rows]
        rows[0]["name"] = "CI | Linux <b>"
        with unittest.mock.patch.object(type(report), "spend_rows", new_callable=unittest.mock.PropertyMock,
                                        return_value=rows):
            md = render_markdown(report)
        line = next(l for l in md.splitlines() if "CI \\| Linux" in l)
        self.assertEqual(line.replace("\\|", "").count("|"), 5)   # still four cells
        self.assertIn("&lt;b&gt;", line)

    def test_reports_render(self):
        d = self.report.to_dict()
        json.dumps(d)
        self.assertEqual(d["savings"]["auto_fixable"], 3)
        text = render_terminal(self.report)
        self.assertIn("Measured waste", text)
        self.assertNotIn("\033[", text)
        self.assertIn("\033[", render_terminal(self.report, color=True))
        md = render_markdown(self.report)
        self.assertIn("| Measured waste |", md)
        html = render_html(self.report)
        self.assertIn("<title>Pare report · acme/shop</title>", html)
        self.assertNotIn("<script", html)
        self.assertEqual(html.count("<details"), len(self.report.findings))


class EdgeCases(unittest.TestCase):
    def test_cache_saving_that_never_crosses_a_billed_minute_is_not_priced(self):
        from .helpers import make_job, DAY
        runs, jobs = [], {}
        for i in range(6):
            r = make_run(i + 1, branch=f"b{i}", start=NOW - (3 + i) * DAY, wall=45)
            runs.append(r)
            jobs[r["id"]] = [make_job("test (ubuntu-latest)", "ubuntu-latest", NOW - (3 + i) * DAY, 45,
                                      steps=[("Install", 20)])]
        report = scan("acme/shop", FakeGitHub(runs=runs, jobs=jobs), Options(now=NOW))
        cache = {f.rule: f for f in report.findings}["uncached-dependencies"]
        self.assertEqual((cache.kind, cache.monthly_usd), ("hygiene", None))      # 45s -> 35s still bills 1 minute
        self.assertIn("billed-minute boundary", cache.detail)

    def test_public_repo_is_labelled(self):
        gh = scenario()
        gh.private = False
        report = scan("acme/shop", gh, Options(now=NOW))
        self.assertTrue(any("Public repository" in n for n in report.notes))
        self.assertIn("list price", render_terminal(report))

    def test_reports_end_with_the_next_step_for_fixable_findings(self):
        private = scan("acme/shop", scenario(), Options(now=NOW))
        for text in (" ".join(r(private).split()) for r in (render_terminal, render_markdown, render_html)):
            self.assertIn("Pare Starter ($30/month for up to 5 private repositories) or Team ($99/month for up to 25)",
                          text)
            self.assertIn("https://ilachlan627-lgtm.github.io/pare/?buy=starter", text)
            self.assertIn("Buy Pare Starter", text)

        gh = scenario()
        gh.private = False
        public = scan("acme/shop", gh, Options(now=NOW))
        for text in (" ".join(r(public).split()) for r in (render_terminal, render_markdown, render_html)):
            self.assertIn("Fixes are free on public repositories", text)
            self.assertNotIn("?buy=", text)

        clean = scan("acme/shop", FakeGitHub(workflows={CI: CLEAN_YML}), Options(now=NOW))
        self.assertFalse([f for f in clean.findings if f.fix in ("auto", "review")])
        for text in (render_terminal(clean), render_markdown(clean), render_html(clean)):
            self.assertNotIn("Pare Starter", text)

    def test_repo_without_actions(self):
        report = scan("acme/shop", FakeGitHub(workflows={}), Options(now=NOW))
        self.assertEqual((report.findings, report.monthly_usd), ([], 0))
        self.assertIn("No workflow files found", render_terminal(report))
        render_html(report)

    def test_no_sample_budget_still_prices_from_wall_time(self):
        gh = scenario()
        report = scan("acme/shop", gh, Options(now=NOW, sample=0))
        self.assertEqual(report.coverage["sampled_runs"], 0)
        self.assertGreater(report.monthly_usd, 0)
        self.assertTrue(any("low confidence" in n for n in report.notes))
        self.assertEqual({f.rule: f for f in report.findings}["duplicate-runs"].kind, "measured")

    def test_run_cap_shortens_the_window(self):
        gh = scenario()
        report = scan("acme/shop", gh, Options(now=NOW, max_runs=5))
        self.assertTrue(report.coverage["truncated"])
        self.assertTrue(any("capped" in n for n in report.notes))

    def test_githubs_listing_cap_is_split_not_mistaken_for_a_quiet_month(self):
        gh = scenario()
        full = scan("acme/shop", gh, Options(now=NOW))
        gh.run_cap = 5  # stands in for GitHub's 1,000-run limit on filtered listings
        with mock.patch("pare.scan.GITHUB_RUN_CAP", 5):
            report = scan("acme/shop", gh, Options(now=NOW, max_runs=1000))
        self.assertEqual(report.coverage["runs"], len(gh.runs))
        self.assertFalse(report.coverage["truncated"])
        self.assertAlmostEqual(report.monthly_usd, full.monthly_usd, places=6)

    def test_untrusted_names_are_escaped_in_html(self):
        evil = CI_YML.replace("name: CI", "name: '<script>alert(1)</script>'")
        gh = FakeGitHub(workflows={CI: evil}, runs=[make_run(1, name="<img src=x onerror=1>")])
        html = render_html(scan("acme/shop", gh, Options(now=NOW)))
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("<img src=x", html)

    def test_broken_workflow_is_reported_not_fatal(self):
        gh = FakeGitHub(workflows={CI: CI_YML, ".github/workflows/bad.yml": "on: [push\n"})
        report = scan("acme/shop", gh, Options(now=NOW))
        self.assertEqual(len(report.errors), 1)
        self.assertEqual(len(report.workflows), 1)

    def test_third_party_runners_are_counted_not_priced(self):
        from .helpers import make_job, DAY
        run = make_run(1)
        gh = FakeGitHub(runs=[run], jobs={1: [dict(make_job("test", "blacksmith-4vcpu-ubuntu-2204", NOW - 5 * DAY, 600),
                                                    runner_group_name="Default")]})
        report = scan("acme/shop", gh, Options(now=NOW))
        self.assertEqual(report.monthly_usd, 0)
        self.assertTrue(any("third-party" in n for n in report.notes))
        priced = scan("acme/shop", gh, Options(now=NOW, rates={"third-party": 0.004, "linux": 0.006}))
        self.assertAlmostEqual(priced.monthly_usd, 10 * 0.004)


def artifact(age_s, keep_days, size, expired=False):
    from .helpers import iso
    made = NOW - age_s
    return {"size_in_bytes": size, "expired": expired, "created_at": iso(made), "expires_at": iso(made + keep_days * 86400)}


class ArtifactStorage(unittest.TestCase):
    def test_a_complete_list_is_summed_exactly(self):
        from pare.scan import artifact_storage
        gh = FakeGitHub(artifacts=[artifact(3600, 90, 2 * 2**30), artifact(7200, 1, 2**30, expired=True)])
        self.assertEqual(artifact_storage(gh, "acme", "shop", NOW), (2 * 2**30, 0))

    def test_expired_artifacts_in_githubs_count_do_not_inflate_the_estimate(self):
        # One 100 MB artifact every 10 minutes, each kept 3 days, so 432 are held at any time. GitHub's count
        # (100,000) is mostly expired history; scaling the newest page by it would claim about 10 TB.
        gh = scenario()
        gh.artifacts = [artifact(600 * (i + 1), 3, 100 * 10**6) for i in range(300)]
        gh.artifact_total = 100_000
        from pare.scan import artifact_storage
        self.assertEqual(artifact_storage(gh, "acme", "shop", NOW), (432 * 100 * 10**6, 200))  # stops at a day
        report = scan("acme/shop", gh, Options(now=NOW))
        f = next(f for f in report.findings if f.rule == "artifact-storage")
        self.assertAlmostEqual(f.monthly_usd, 432 * 100 * 10**6 / 2**30 * 0.25)
        self.assertIn("estimated from its 200 newest artifacts", f.detail)

    def test_a_burst_of_uploads_is_capped_by_the_listed_count(self):
        # 100 artifacts in the last 100 minutes, each kept 90 days, but GitHub lists only 150 in all.
        from pare.scan import artifact_storage
        gh = FakeGitHub(artifacts=[artifact(60 * (i + 1), 90, 10**8) for i in range(100)])
        gh.artifact_total = 150
        self.assertEqual(artifact_storage(gh, "acme", "shop", NOW), (150 * 10**8, 100))


class OrgScan(unittest.TestCase):
    def test_active_repos_are_scanned_and_ranked(self):
        import time
        from pare.pro.org import scan_org
        from .helpers import iso
        gh = scenario()
        recent, old = iso(time.time() - 86400), iso(time.time() - 400 * 86400)
        gh.repos = [
            {"full_name": "acme/shop", "pushed_at": recent},
            {"full_name": "acme/archived", "pushed_at": recent, "archived": True},
            {"full_name": "acme/dormant", "pushed_at": old},
        ]
        result = scan_org("acme", gh, Options(now=NOW))
        self.assertEqual([r.repo for r in result.reports], ["acme/shop"])
        self.assertAlmostEqual(result.measured_usd, result.reports[0].measured_usd)
        self.assertIn("acme/shop", result.text())
        self.assertIn("| acme/shop |", result.markdown())
        json.dumps(result.to_dict())

    def test_repositories_left_out_are_reported(self):
        # Business is sold as "every repo ranked": a scan that stops early has to say so, in every format.
        import time
        from pare.pro.org import scan_org
        from .helpers import iso
        gh = scenario()
        gh.repos = [{"full_name": name, "pushed_at": iso(time.time() - age)}
                    for age, name in enumerate(["acme/shop", "acme/second", "acme/third"], 1)]
        result = scan_org("acme", gh, Options(now=NOW), max_repos=1)
        self.assertEqual([r.repo for r in result.reports], ["acme/shop"])
        for text in (result.text(), result.markdown(), json.dumps(result.to_dict())):
            self.assertIn("1 of 3 active repositories", text)
            self.assertIn("--max-repos", text)
        self.assertEqual(scan_org("acme", gh, Options(now=NOW), max_repos=3).notes, [])

    def test_markdown_lists_skipped_repositories(self):
        from pare.pro.org import OrgReport
        result = OrgReport("acme", skipped=[("acme/broken", "GitHub API 502")], notes=["Stopped at acme/shop"])
        self.assertIn("acme/broken: GitHub API 502", result.markdown())
        self.assertIn("Stopped at acme/shop", result.markdown())

    def test_org_command_needs_a_business_licence(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tempfile.mkdtemp()}):
            os.environ.pop("PARE_LICENSE", None)
            code, _, err = run_cli("org", "acme")
        self.assertEqual(code, 3)
        self.assertIn("Pare Pro", err)


class ServerErrors(unittest.TestCase):
    def test_one_failed_job_list_does_not_sink_the_scan(self):
        gh = scenario()
        broken = gh.runs[0]["id"]
        original = gh.paginate

        def paginate(path, params, key, limit, ttl=None):
            if path.endswith(f"/runs/{broken}/jobs"):
                raise GitHubError("GitHub API 502: Server Error", 502)
            return original(path, params, key, limit, ttl=ttl)

        gh.paginate = paginate
        report = scan("acme/shop", gh, Options(now=NOW))
        self.assertEqual(report.coverage["sampled_runs"], 15)
        self.assertGreater(report.monthly_usd, 0)
        self.assertTrue(any("server error for 1 of the 16" in n for n in report.notes))

    def test_other_api_errors_still_stop_the_scan(self):
        gh = scenario()
        original = gh.paginate

        def paginate(path, params, key, limit, ttl=None):
            if path.endswith("/jobs"):
                raise GitHubError("GitHub API 403: Resource not accessible", 403)
            return original(path, params, key, limit, ttl=ttl)

        gh.paginate = paginate
        with self.assertRaises(GitHubError):
            scan("acme/shop", gh, Options(now=NOW))


class CommandLine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".github" / "workflows").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        (self.root / ".github" / "workflows" / name).write_text(text)

    def test_lint_exit_codes(self):
        self.write("clean.yml", CLEAN_YML)
        self.assertEqual(run_cli("lint", str(self.root), "--strict")[0], 0)
        self.write("ci.yml", CI_YML)
        code, out, _ = run_cli("lint", str(self.root))
        self.assertEqual(code, 0)
        self.assertIn("Findings (6)", out)
        self.assertEqual(run_cli("lint", str(self.root), "--strict")[0], 1)
        self.write("bad.yml", "on: [")
        self.assertEqual(run_cli("lint", str(self.root))[0], 2)
        self.assertEqual(run_cli("lint", str(self.root / "missing"))[0], 2)

    def test_lint_single_file_and_json(self):
        self.write("ci.yml", CI_YML)
        code, out, _ = run_cli("lint", str(self.root / ".github" / "workflows" / "ci.yml"), "-f", "json")
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)["findings"]), 6)

    def test_scan_formats_and_budget_gate(self):
        code, out, _ = run_cli("scan", "acme/shop", "--now", str(NOW), "-f", "json", "-q", gh=scenario())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["repo"], "acme/shop")
        target = self.root / "report.html"
        code, out, _ = run_cli("scan", "acme/shop", "--now", str(NOW), "-q", "--html", str(target), gh=scenario())
        self.assertEqual(code, 0)
        self.assertIn("Spend by workflow", out)
        self.assertTrue(target.read_text().startswith("<!doctype html>"))
        code, _, err = run_cli("scan", "acme/shop", "--now", str(NOW), "-q", "--fail-over", "5", gh=scenario())
        self.assertEqual(code, 1)
        self.assertIn("over the $5.00 budget", err)
        self.assertEqual(run_cli("scan", "acme/shop", "--now", str(NOW), "-q", "--fail-over", "500", gh=scenario())[0], 0)

    def test_scan_rejects_impossible_numbers(self):
        # `--days 0` once read the whole history and scaled it as a single day: 30 times the real spend.
        # A NaN budget never failed the build, and zero or negative run limits priced nothing.
        for argv in (["--days", "0"], ["--days", "-5"], ["--max-runs", "0"], ["--max-runs", "-1"],
                     ["--sample", "-3"], ["--fail-over", "nan"], ["--fail-over", "inf"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as caught:
                run_cli("scan", "acme/shop", "--now", str(NOW), "-q", *argv, gh=scenario())
            self.assertEqual(caught.exception.code, 2)
        self.assertEqual(run_cli("scan", "acme/shop", "--now", str(NOW), "-q", "--days", "1", "--sample", "0",
                                 gh=scenario())[0], 0)

    def test_scan_local_folder_without_remote_explains(self):
        code, _, err = run_cli("scan", str(self.root))
        self.assertEqual(code, 2)
        self.assertIn("pare lint", err)

    def test_scan_local_folder_uses_the_runner_repository(self):
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "acme/shop"}):
            code, out, _ = run_cli("scan", str(self.root), "--now", str(NOW), "-f", "json", "-q", gh=scenario())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["repo"], "acme/shop")

    def test_fix_preview_is_free_and_write_is_gated(self):
        self.write("ci.yml", CI_YML)
        env = {"XDG_CONFIG_HOME": self.tmp.name, "NO_COLOR": "1"}
        with mock.patch.dict(os.environ, env):
            os.environ.pop("PARE_LICENSE", None)
            code, out, err = run_cli("fix", str(self.root), "--no-history")
            self.assertEqual(code, 0)
            self.assertIn("+concurrency:", out)
            self.assertIn("Preview only", err)
            code, _, err = run_cli("fix", str(self.root), "--no-history", "--write")
            self.assertEqual(code, 3)
            self.assertIn("Pare Pro", err)
        self.assertEqual((self.root / ".github" / "workflows" / "ci.yml").read_text(), CI_YML)

    def test_fix_write_with_a_licence(self):
        from pare.pro import ed25519, license as lic_mod
        secret = bytes(range(32))
        key = lic_mod.issue(secret, customer="Acme", plan="team", expires="2999-01-01", key_id="k")
        self.write("ci.yml", CI_YML)
        (self.root / "package-lock.json").write_text("{}")
        with mock.patch.object(lic_mod, "PUBLIC_KEY", ed25519.public_key(secret)), \
                mock.patch.dict(os.environ, {"PARE_LICENSE": key, "NO_COLOR": "1"}):
            code, _, err = run_cli("fix", str(self.root), "--no-history", "--write", "--include-review")
        self.assertEqual(code, 0, err)
        patched = (self.root / ".github" / "workflows" / "ci.yml").read_text()
        self.assertIn("timeout-minutes: 60", patched)
        self.assertEqual(len(lint(self.root).findings), 1)

    def test_fix_write_one_named_workflow(self):
        self.write("ci.yml", CI_YML)
        self.write("other.yml", CI_YML)
        event = self.root / "event.json"
        event.write_text(json.dumps({"repository": {"private": False}}))
        target = self.root / ".github" / "workflows" / "ci.yml"
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": str(event)}):
            code, _, err = run_cli("fix", str(target), "--no-history", "--write")   # this once crashed
        self.assertEqual(code, 0, err)
        self.assertIn("concurrency:", target.read_text())
        self.assertEqual(target.with_name("other.yml").read_text(), CI_YML)

    def test_naming_one_workflow_or_their_folder_still_uses_the_history(self):
        self.write("ci.yml", CI_YML)
        (self.root / "package-lock.json").write_text("{}")
        folder = self.root / ".github" / "workflows"

        def preview(target):
            with mock.patch("pare.pro._gh", return_value=scenario()):
                return run_cli("fix", str(target), "--repo", "acme/shop", "--now", str(NOW), "-q")

        whole = preview(self.root)
        self.assertIn("+    timeout-minutes: 30", whole[1])              # learned, not the default of 60
        self.assertEqual(preview(folder / "ci.yml"), whole)
        self.assertEqual(preview(folder), whole)
        # Without --repo, the repository is the one the file is in.
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(self.root), "remote", "add", "origin", "https://github.com/acme/shop.git"], check=True)
        self.assertEqual(repo_from_git(folder / "ci.yml"), "acme/shop")
        self.assertIn(".github/workflows/ci.yml", run_cli("lint", str(folder / "ci.yml"))[1])

    def test_fix_and_org_use_the_given_rates(self):
        from pare import pro
        seen = []

        def scanned(*args, **_kw):
            seen.append(next(a for a in args if isinstance(a, Options)).rates["self-hosted"])
            raise GitHubError("stop here")

        with mock.patch.object(pro, "scan", scanned), mock.patch("pare.pro.org.scan_org", scanned), \
                mock.patch.object(pro, "require", return_value=None):
            run_cli("fix", "acme/shop", "-q", "--rate", "self-hosted=0.004")
            run_cli("org", "acme", "-q", "--rate", "self-hosted=0.005")
        self.assertEqual(seen, [0.004, 0.005])

    def test_org_rejects_an_impossible_repository_limit(self):
        for n in ("0", "-1"):   # -1 once meant "all but the last"
            with self.subTest(n=n), self.assertRaises(SystemExit) as caught:
                run_cli("org", "acme", "--max-repos", n)
            self.assertEqual(caught.exception.code, 2)

    def test_fix_says_which_files_it_could_not_read(self):
        self.write("bad.yml", "on: [")
        gh = scenario()
        with mock.patch("pare.pro._gh", return_value=gh):
            _, _, err = run_cli("fix", str(self.root), "--repo", "acme/shop", "--now", str(NOW), "-q")
        self.assertIn("could not parse .github/workflows/bad.yml", err)

    def test_the_default_branch_is_read_from_the_checkout(self):
        # With `main` assumed, the patch for a repository on `master` cancelled builds of its default branch.
        self.write("ci.yml", "on: [push, pull_request]\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n")

        def patched(*extra):
            return run_cli("fix", str(self.root), "--no-history", *extra)[1]

        def git(*args):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)

        self.assertIn("refs/heads/main'", patched())          # nothing to go by
        git("init", "-q")
        git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")   # what `git clone` records
        self.assertIn("refs/heads/master'", patched())
        self.assertIn("refs/heads/trunk'", patched("--default-branch", "trunk"))
        event = self.root / "event.json"
        event.write_text(json.dumps({"repository": {"default_branch": "develop"}}))
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": str(event)}):
            self.assertIn("refs/heads/develop'", patched())   # actions/checkout records no origin/HEAD
            self.assertIn("`develop`", run_cli("lint", str(self.root), "-f", "json")[1])

    def test_other_yaml_is_not_mistaken_for_a_broken_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "site.yml").write_text("- hosts: all\n")
            Path(tmp, "k8s.yaml").write_text("kind: A\n---\nkind: B\n")
            Path(tmp, "compose.yml").write_text("services: {}\n")
            code, out, _ = run_cli("lint", tmp)
            self.assertEqual(code, 0, out)
            self.assertIn("No workflow files found.", out)
            Path(tmp, "ci.yml").write_text(CI_YML)          # a plain folder of workflows still works
            self.assertIn("Findings (6)", run_cli("lint", tmp)[1])
        self.write("bad.yml", "on: [")                      # and the real folder still reports a broken one
        self.assertEqual(run_cli("lint", str(self.root / ".github" / "workflows"))[0], 2)

    def test_rules_and_version(self):
        code, out, _ = run_cli("rules")
        self.assertIn("superseded-runs", out)
        with self.assertRaises(SystemExit):
            run_cli("--version")


if __name__ == "__main__":
    unittest.main()

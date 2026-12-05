import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from pare.pro import ed25519
from pare.pro.fix import fix_workflow, verify
from pare.pro.guard import guard
from pare.pro.license import LicenseError, issue, parse, require
from pare.rules import Context, run_rules
from pare.workflow import load_workflow, parse_yaml

from .helpers import CI_YML, CLEAN_YML, RELEASE_YML

P = ".github/workflows/ci.yml"


class Ed25519(unittest.TestCase):
    # RFC 8032 section 7.1
    VECTORS = [
        ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
         "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
         "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
        ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
         "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
         "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
        ("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
         "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
         "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
    ]

    def test_rfc8032_vectors(self):
        for secret, public, msg, sig in self.VECTORS:
            sk, m = bytes.fromhex(secret), bytes.fromhex(msg)
            self.assertEqual(ed25519.public_key(sk).hex(), public)
            self.assertEqual(ed25519.sign(sk, m).hex(), sig)
            self.assertTrue(ed25519.verify(bytes.fromhex(public), m, bytes.fromhex(sig)))

    def test_rejects_tampering(self):
        secret, public, msg, sig = self.VECTORS[2]
        pk, s = bytes.fromhex(public), bytearray.fromhex(sig)
        self.assertFalse(ed25519.verify(pk, b"other", bytes(s)))
        s[5] ^= 1
        self.assertFalse(ed25519.verify(pk, bytes.fromhex(msg), bytes(s)))
        self.assertFalse(ed25519.verify(pk, bytes.fromhex(msg), b"short"))
        self.assertFalse(ed25519.verify(b"\xff" * 32, bytes.fromhex(msg), bytes.fromhex(sig)))


class Licensing(unittest.TestCase):
    def setUp(self):
        self.secret = bytes(range(32))
        self.public = ed25519.public_key(self.secret)
        self._env = dict(os.environ)
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["XDG_CONFIG_HOME"] = self.tmp.name
        os.environ.pop("PARE_LICENSE", None)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()

    def key(self, plan="team", expires="2999-01-01"):
        return issue(self.secret, customer="Acme", plan=plan, expires=expires, key_id="k1", repos=25)

    def test_round_trip(self):
        lic = parse(self.key(), self.public)
        self.assertEqual((lic.customer, lic.plan, lic.repos, lic.expired), ("Acme", "team", 25, False))

    def test_tampered_payload_is_rejected(self):
        head, body, sig = self.key().split(".")
        forged = json.dumps({"id": "k1", "customer": "Acme", "plan": "enterprise", "exp": "2999-01-01"}).encode()
        import base64
        bad = f"{head}.{base64.urlsafe_b64encode(forged).rstrip(b'=').decode()}.{sig}"
        with self.assertRaises(LicenseError):
            parse(bad, self.public)
        with self.assertRaises(LicenseError):
            parse(self.key(), ed25519.public_key(b"\x01" * 32))          # signed by someone else
        for junk in ("", "PARE1.a.b", "nonsense", "PARE1.%%%.%%%"):
            with self.assertRaises(LicenseError):
                parse(junk, self.public)

    def test_gate(self):
        import pare.pro.license as lic_mod
        original = lic_mod.PUBLIC_KEY
        lic_mod.PUBLIC_KEY = self.public
        try:
            self.assertIsNone(require("fix --write", public=True))        # free on public repositories
            with self.assertRaises(LicenseError):
                require("fix --write", public=False)
            with self.assertRaises(LicenseError):
                require("fix --write", public=None)                       # unknown visibility is not free
            os.environ["PARE_LICENSE"] = self.key()
            self.assertEqual(require("guard", public=False).plan, "team")
            with self.assertRaises(LicenseError):
                require("org", org=True)                                  # team plan has no org scans
            os.environ["PARE_LICENSE"] = self.key(plan="business")
            self.assertEqual(require("org", org=True).plan, "business")
            os.environ["PARE_LICENSE"] = self.key(expires="2020-01-01")
            with self.assertRaises(LicenseError):
                require("guard", public=False)
        finally:
            lic_mod.PUBLIC_KEY = original

    def test_shipped_public_key_matches_no_test_key(self):
        with self.assertRaises(LicenseError):
            parse(self.key())


class Fixing(unittest.TestCase):
    def ctx(self, **kw):
        return Context(default_branch="main", files={"package-lock.json"}, **kw)

    def test_full_fix_is_minimal_verified_and_idempotent(self):
        res = fix_workflow(P, CI_YML, self.ctx(), include_review=True)
        self.assertEqual({a.finding.rule for a in res.applied},
                         {"superseded-runs", "duplicate-runs", "missing-timeout", "uncached-dependencies", "artifact-retention"})
        after = res.after
        # Nothing the author wrote was removed or reformatted, apart from the rewritten `on:` line.
        removed = [l for l in res.diff().splitlines() if l.startswith("-") and not l.startswith("---")]
        self.assertEqual(removed, ["-on: [push, pull_request]"])
        for comment in ("# build and test", "# the main test job", "node-version: 20   # LTS"):
            self.assertIn(comment, after)
        data = parse_yaml(after)
        self.assertEqual(data["on"]["push"], {"branches": ["main"]})
        self.assertIn("pull_request", data["on"])
        self.assertEqual(data["jobs"]["test"]["timeout-minutes"], 60)
        self.assertEqual(data["jobs"]["test"]["steps"][1]["with"], {"cache": "npm", "node-version": 20})
        self.assertEqual(data["jobs"]["test"]["steps"][4]["with"]["retention-days"], 7)
        self.assertIn("cancel-in-progress", data["concurrency"])
        # The only thing left is the one rule Pare never patches.
        left = {f.rule for f in run_rules([load_workflow(P, after)], self.ctx())}
        self.assertEqual(left, {"expensive-os-on-prs"})
        again = fix_workflow(P, after, self.ctx(), include_review=True)
        self.assertFalse(again.changed)

    def test_default_applies_only_safe_fixes(self):
        res = fix_workflow(P, CI_YML, self.ctx())
        self.assertEqual({a.finding.rule for a in res.applied}, {"superseded-runs", "uncached-dependencies"})
        self.assertEqual({f.rule for f, _ in res.skipped}, {"duplicate-runs", "missing-timeout", "artifact-retention"})
        self.assertIn("on: [push, pull_request]", res.after)

    def test_concurrency_block_keeps_comments_attached_to_jobs(self):
        res = fix_workflow(P, "on: pull_request\n\n# all the jobs\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n",
                           self.ctx())
        lines = res.after.splitlines()
        self.assertEqual(lines[lines.index("# all the jobs") + 1], "jobs:")
        self.assertLess(lines.index("concurrency:"), lines.index("# all the jobs"))
        self.assertIn("github.event_name == 'pull_request'", res.after)

    def test_branch_pushes_get_a_ref_based_condition(self):
        res = fix_workflow(P, "on:\n  push:\n  pull_request_target:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n",
                           self.ctx(), include_review=True, only={"superseded-runs"})
        self.assertIn("github.ref != 'refs/heads/main' || github.event_name == 'pull_request_target'", res.after)

    def test_push_mapping_forms(self):
        bare = fix_workflow(P, "on:\n  push:\n  pull_request:\njobs: {}\n", self.ctx(), True, {"duplicate-runs"})
        self.assertEqual(parse_yaml(bare.after)["on"]["push"], {"branches": ["main"]})
        paths = fix_workflow(P, "on:\n  push:\n    paths: ['src/**']\n  pull_request:\njobs: {}\n", self.ctx(), True, {"duplicate-runs"})
        self.assertEqual(parse_yaml(paths.after)["on"]["push"], {"branches": ["main"], "paths": ["src/**"]})
        block = fix_workflow(P, "on:\n  - push\n  - pull_request\njobs: {}\n", self.ctx(), True, {"duplicate-runs"})
        self.assertEqual(parse_yaml(block.after)["on"], {"push": {"branches": ["main"]}, "pull_request": None})

    def test_unusual_layouts_are_skipped_not_mangled(self):
        flow = "on: {push: {}, pull_request: {}}\njobs:\n  a: {runs-on: ubuntu-latest, steps: [{uses: actions/checkout@v4}]}\n"
        res = fix_workflow(P, flow, self.ctx(), include_review=True)
        self.assertNotIn("duplicate-runs", {a.finding.rule for a in res.applied})
        self.assertNotIn("missing-timeout", {a.finding.rule for a in res.applied})
        parse_yaml(res.after)
        commented = fix_workflow(P, "on: [push, pull_request]  # both\njobs: {}\n", self.ctx(), True, {"duplicate-runs"})
        self.assertFalse(commented.changed)

    def test_crlf_and_missing_final_newline_survive(self):
        crlf = CLEAN_YML.replace("    timeout-minutes: 10\n", "").replace("\n", "\r\n")
        res = fix_workflow(P, crlf, self.ctx(), include_review=True)
        self.assertTrue(res.changed)
        self.assertNotIn("\n", res.after.replace("\r\n", ""))
        bare = fix_workflow(P, "on: pull_request\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps: []", self.ctx(), True)
        self.assertFalse(bare.after.endswith("\n"))
        self.assertEqual(parse_yaml(bare.after)["jobs"]["a"]["timeout-minutes"], 60)

    def test_release_workflow_gets_no_cache(self):
        res = fix_workflow(".github/workflows/release.yml", RELEASE_YML, self.ctx(), include_review=True)
        self.assertFalse(res.changed)

    def test_verifier_rejects_collateral_changes(self):
        before = "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n"
        ok = before + "    timeout-minutes: 5\n"
        allowed = [("jobs", "a", "timeout-minutes")]
        self.assertIsNone(verify(before, ok, allowed))
        self.assertIn("runs-on", verify(before, ok.replace("ubuntu-latest", "macos-latest"), allowed))
        self.assertIn("does not parse", verify(before, before + "  bad: [\n", allowed))
        self.assertIn("changed nothing", verify(before, before + "# comment\n", allowed))
        self.assertIsNotNone(verify(before, before + "    env: {A: 1}\n    timeout-minutes: 5\n", allowed))


class Guarding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.write("clean.yml", CLEAN_YML)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", "-C", self.root, *args], check=True, capture_output=True)

    def write(self, name, text):
        d = Path(self.root, ".github", "workflows")
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(text)

    def test_only_new_waste_is_reported(self):
        self.assertEqual(guard(self.root, "main").new, [])
        self.write("ci.yml", CI_YML)
        result = guard(self.root, "main")
        self.assertIn("superseded-runs", {f.rule for f in result.new})
        self.assertIn("::warning file=.github/workflows/ci.yml", result.annotations())
        self.assertIn("adds **6** new sources", result.markdown())
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "add ci")
        self.assertEqual(guard(self.root, "main").new, [])               # now it is the baseline

    def test_fixes_are_credited(self):
        self.write("ci.yml", CI_YML)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "ci")
        fixed = fix_workflow(P, CI_YML, Context(files={"package-lock.json"}), include_review=True).after
        self.write("ci.yml", fixed)
        result = guard(self.root, "main")
        self.assertEqual(result.new, [])
        self.assertEqual(len(result.fixed), 5)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "fixed")
        self.assertEqual(len(guard(self.root, "HEAD~1", "HEAD").fixed), 5)

    def test_unknown_ref(self):
        from pare.pro.guard import GuardError
        with self.assertRaises(GuardError):
            guard(self.root, "no-such-ref")


if __name__ == "__main__":
    unittest.main()

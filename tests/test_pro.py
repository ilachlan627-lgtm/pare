from __future__ import annotations

import contextlib
import difflib
import io
import json
import os
import re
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


def expression(text, github):
    """What GitHub makes of the few expressions Pare writes, given the `github` context as {"github.ref": ...}."""
    def value(m):
        code = m[1].replace("&&", " and ").replace("||", " or ").replace("!startsWith", " not startsWith")
        code = re.sub(r"github\.[a-z_.]+", lambda name: f"github.get({name[0]!r})", code)
        return str(eval(code, {"github": github, "startsWith": str.startswith}))
    return re.sub(r"\$\{\{(.*?)\}\}", value, text)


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

    def test_installed_key_is_never_readable_by_others(self):
        import contextlib, io
        import pare.pro.license as lic_mod
        from pare.cli import main
        original, old_umask = lic_mod.PUBLIC_KEY, os.umask(0o022)
        lic_mod.PUBLIC_KEY = self.public
        try:
            path = lic_mod.config_path()
            path.parent.mkdir(parents=True)
            path.write_text("old\n")
            path.chmod(0o644)                     # an earlier install left it world-readable
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["license", self.key()]), 0)
            self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
            self.assertEqual(path.read_text().strip(), self.key())
            new = path.with_name("fresh")
            lic_mod.write_private(new, "x")       # created with 0600, not the umask's 0644
            self.assertEqual(oct(new.stat().st_mode & 0o777), "0o600")
        finally:
            os.umask(old_umask)
            lic_mod.PUBLIC_KEY = original

    def test_fix_write_without_history_is_free_on_a_public_repo_in_ci(self):
        import contextlib, io
        from pare.cli import main
        repo = Path(self.tmp.name) / "repo"
        (repo / ".github" / "workflows").mkdir(parents=True)
        wf = repo / ".github" / "workflows" / "ci.yml"
        wf.write_text("on: pull_request\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n"
                      "    steps:\n      - run: echo hi\n")
        event = Path(self.tmp.name) / "event.json"
        os.environ["GITHUB_EVENT_PATH"] = str(event)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            event.write_text(json.dumps({"repository": {"private": True}}))
            self.assertEqual(main(["fix", str(repo), "--no-history", "--write"]), 3)   # private: needs a key
            self.assertNotIn("concurrency", wf.read_text())
            event.write_text(json.dumps({"repository": {"private": False}}))
            self.assertEqual(main(["fix", str(repo), "--no-history", "--write"]), 0)   # public: free
        self.assertIn("concurrency", wf.read_text())

    def test_fix_write_keeps_line_endings_on_disk(self):
        from pare.cli import main
        repo = Path(self.tmp.name) / "repo"
        (repo / ".github" / "workflows").mkdir(parents=True)
        wf = repo / ".github" / "workflows" / "ci.yml"
        event = Path(self.tmp.name) / "event.json"
        event.write_text(json.dumps({"repository": {"private": False}}))
        os.environ["GITHUB_EVENT_PATH"] = str(event)
        lf = b"on: pull_request\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"
        for before in (lf, lf.replace(b"\n", b"\r\n"), lf.replace(b"\n", b"\r\n", 1)):
            with self.subTest(before=before):
                wf.write_bytes(before)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main(["fix", str(repo), "--no-history", "--write"]), 0)
                after = wf.read_bytes().splitlines(keepends=True)
                self.assertGreater(len(after), 6)
                self.assertEqual([l for l in before.splitlines(keepends=True) if l not in after], [])

    def test_starter_key_covers_private_repositories_but_not_org_scans(self):
        import pare.pro.license as lic_mod
        original = lic_mod.PUBLIC_KEY
        lic_mod.PUBLIC_KEY = self.public
        try:
            os.environ["PARE_LICENSE"] = issue(self.secret, customer="Acme", plan="starter", expires="2999-01-01",
                                               key_id="k2", repos=5)
            lic = require("fix --write", public=False)
            self.assertEqual((lic.plan, lic.repos), ("starter", 5))
            self.assertEqual(lic.describe(), "Starter plan for Acme, up to 5 repositories, valid until 2999-01-01")
            with self.assertRaisesRegex(LicenseError, r"Business plan \(you have Starter\)"):
                require("org", org=True)
        finally:
            lic_mod.PUBLIC_KEY = original

    def test_shipped_public_key_matches_no_test_key(self):
        with self.assertRaises(LicenseError):
            parse(self.key())


# Keys the licence server (worker/) must reproduce byte for byte from the same inputs.
# worker/test/server.test.js holds the same three strings.
TEST_SEED = bytes(range(32))
FIXTURE_TEAM = (
    "PARE1.eyJjdXN0b21lciI6IkFjbWUgUHR5IEx0ZCIsImV4cCI6IjIwMjctMDEtMTIiLCJpZCI6ImxpY18wMTIzNDU2Nzg5YWJjZGVmIiwicGxh"
    "biI6InRlYW0iLCJyZXBvcyI6MjUsInN1YiI6InN1Yl8wMXRlc3RzdWJzY3JpcHRpb24wMDAwMDAifQ.N4DL_vlxnBGF54GllgqWINsdCrXaZUyy"
    "6_b25Y0fkWpH0R92ZBSl3-v4URTAHFi5FJ1CLlHaN2t98ZDwF4MeDQ")
FIXTURE_BUSINESS = (
    "PARE1.eyJjdXN0b21lciI6IlpvXHUwMGViIE1cdTAwZmNsbGVyIFx1MjAxNCBcdWQ4M2RcdWRlMDAiLCJleHAiOiIyMDI3LTAyLTAxIiwiaWQi"
    "OiJsaWNfZmVkY2JhOTg3NjU0MzIxMCIsInBsYW4iOiJidXNpbmVzcyIsInN1YiI6InN1Yl8wMWFub3RoZXJzdWJzY3JpcHRpb24wMDAwIn0.xSgf"
    "1-wfNXHmEEMYoc9wBTPP7gQ4VQWwMHM0_PQn9leVjrclwB8PO9k0GS52p1fStRlN9FZrpOWCLt445aTzCg")
FIXTURE_FORGED = (   # same subscription, signed with the wrong key
    "PARE1.eyJjdXN0b21lciI6Ik1hbGxvcnkiLCJleHAiOiIyMDk5LTAxLTAxIiwiaWQiOiJsaWNfZm9yZ2VkIiwicGxhbiI6ImJ1c2luZXNzIiwi"
    "c3ViIjoic3ViXzAxdGVzdHN1YnNjcmlwdGlvbjAwMDAwMCJ9.h0spcMI-BnMDNFZjL16NPOPs_EfAZHY33fwANNSMyplNa02OLez6tVkFZ9QEqmHK"
    "ESQ4Ji-3-3aR_cxSlVGbAg")
SUB = "sub_01testsubscription000000"


class Renewal(unittest.TestCase):
    def setUp(self):
        import pare.pro.license as mod
        self.mod = mod
        self.public = ed25519.public_key(TEST_SEED)
        self._env = dict(os.environ)
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["XDG_CONFIG_HOME"] = os.path.join(self.tmp.name, "config")
        os.environ["XDG_CACHE_HOME"] = os.path.join(self.tmp.name, "cache")
        os.environ.pop("PARE_LICENSE", None)
        self._saved = (mod.PUBLIC_KEY, mod.request_renewal)
        mod.PUBLIC_KEY = self.public
        self.calls = []

    def tearDown(self):
        self.mod.PUBLIC_KEY, self.mod.request_renewal = self._saved
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()

    @staticmethod
    def day(offset: int) -> str:
        import datetime as dt
        return (dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=offset)).isoformat()

    def key(self, offset: int, sub: str | None = SUB, plan="team") -> str:
        return issue(TEST_SEED, customer="Acme", plan=plan, expires=self.day(offset), key_id="k", repos=25, sub=sub)

    def server(self, reply):
        """Stand in for the licence server: `reply` is a key, a function of the old key, or an exception."""
        def fake(key, timeout=None):
            self.calls.append(key)
            if isinstance(reply, Exception):
                raise reply
            return reply(key) if callable(reply) else reply
        self.mod.request_renewal = fake

    def install(self, key: str):
        os.environ["PARE_LICENSE"] = key

    def test_fixtures_match_the_licence_server(self):
        self.assertEqual(issue(TEST_SEED, customer="Acme Pty Ltd", plan="team", expires="2027-01-12",
                               key_id="lic_0123456789abcdef", repos=25, sub=SUB), FIXTURE_TEAM)
        self.assertEqual(issue(TEST_SEED, customer="Zoë Müller — \U0001F600", plan="business",
                               expires="2027-02-01", key_id="lic_fedcba9876543210",
                               sub="sub_01anothersubscription0000"), FIXTURE_BUSINESS)
        lic = parse(FIXTURE_TEAM, self.public)
        self.assertEqual((lic.sub, lic.repos, lic.plan, lic.renews), (SUB, 25, "team", True))
        self.assertIn("renews automatically", lic.describe())
        with self.assertRaises(LicenseError):
            parse(FIXTURE_FORGED, self.public)

    def test_no_network_while_the_key_has_time_left(self):
        self.server(AssertionError("must not be called"))
        self.install(self.key(30))
        self.assertEqual(require("guard", public=False).plan, "team")
        self.assertEqual(self.calls, [])

    def test_keys_without_a_subscription_never_call_out(self):
        self.server(AssertionError("must not be called"))
        self.install(self.key(-1, sub=None))
        with self.assertRaises(LicenseError) as cm:
            require("guard", public=False)
        self.assertNotIsInstance(cm.exception, self.mod.LicenseServerUnavailable)
        self.assertEqual(self.calls, [])

    def test_renews_near_expiry_then_uses_the_cached_renewal(self):
        old, new = self.key(2), self.key(37)
        self.server(new)
        self.install(old)
        lic = require("guard", public=False)
        self.assertEqual(lic.expires, self.day(37))
        self.assertEqual(self.calls, [old])
        self.assertEqual(self.mod.cache_path().read_text().strip(), new)
        self.assertEqual(oct(self.mod.cache_path().stat().st_mode & 0o777), "0o600")
        # Next run: the cached renewal has plenty of time left, so nothing is sent.
        self.assertEqual(require("guard", public=False).expires, self.day(37))
        self.assertEqual(self.mod.current().expires, self.day(37))
        self.assertEqual(len(self.calls), 1)

    def test_expired_key_and_unreachable_server(self):
        self.server(self.mod.LicenseServerUnavailable("connection refused"))
        self.install(self.key(-1))
        with self.assertRaises(self.mod.LicenseServerUnavailable) as cm:
            require("guard", public=False)
        self.assertIn("connection refused", str(cm.exception))

    def test_valid_key_keeps_working_when_the_server_is_down(self):
        self.server(self.mod.LicenseServerUnavailable("timed out"))
        self.install(self.key(1))
        self.assertEqual(require("guard", public=False).expires, self.day(1))
        self.assertEqual(len(self.calls), 1)

    def test_refusal(self):
        self.server(self.mod.LicenseRefused("The subscription was canceled."))
        self.install(self.key(2))
        self.assertEqual(require("guard", public=False).expires, self.day(2))   # paid-for days still count
        self.install(self.key(-2))
        with self.assertRaises(LicenseError) as cm:
            require("guard", public=False)
        self.assertNotIsInstance(cm.exception, self.mod.LicenseServerUnavailable)
        self.assertIn("canceled", str(cm.exception))

    def test_bad_replies_are_not_trusted(self):
        self.install(self.key(-1))
        for reply in (self.key(30, sub="sub_01someoneelse0000000000"), FIXTURE_FORGED, "garbage"):
            self.server(reply)
            with self.assertRaises(self.mod.LicenseServerUnavailable):
                require("guard", public=False)
        self.assertFalse(self.mod.cache_path().exists())

    def test_cache_for_another_subscription_is_ignored(self):
        path = self.mod.cache_path()
        path.parent.mkdir(parents=True)
        path.write_text(self.key(300, sub="sub_01someoneelse0000000000"))
        installed = self.key(30)
        self.assertEqual(self.mod.best(installed)[0], installed)

    def test_renewing_after_an_upgrade_takes_effect_at_once(self):
        # An upgrade in the middle of a billing period leaves the key's expiry date where it was.
        team = self.key(30)
        business = issue(TEST_SEED, customer="Acme", plan="business", expires=self.day(30), key_id="k2", sub=SUB)
        self.server(business)
        self.install(team)
        self.mod.renew(team, parse(team))                 # what `pare license --renew` does
        self.assertEqual(self.mod.current().plan, "business")
        self.assertEqual(require("org", org=True).plan, "business")
        # The other way round, a cached Team key must not hide a Business key installed since.
        self.mod.cache_path().write_text(team)
        self.install(business)
        self.assertEqual(self.mod.current().plan, "business")

    def test_unreadable_key_files(self):
        cache = self.mod.cache_path()
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"\xff\xfe\x00")
        self.install(self.key(30))
        self.assertEqual(require("guard", public=False).expires, self.day(30))   # a damaged cache is ignored
        del os.environ["PARE_LICENSE"]
        path = self.mod.config_path()
        path.parent.mkdir(parents=True)
        path.write_bytes(self.key(30).encode("utf-16"))   # `echo KEY > file` in Windows PowerShell
        with self.assertRaisesRegex(LicenseError, "not plain text"):
            require("guard", public=False)

    def test_ci_steps_aside_only_when_the_server_is_unreachable(self):
        import contextlib
        import io
        from pare.pro import licence_exit
        down = self.mod.LicenseServerUnavailable("could not reach the licence server")
        os.environ["GITHUB_ACTIONS"] = "true"
        summary = Path(self.tmp.name) / "summary.md"
        os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(licence_exit(down, "guard"), 0)
            self.assertEqual(licence_exit(LicenseError("expired"), "guard"), 3)
        self.assertTrue(out.getvalue().startswith("::warning title=Pare licence::could not reach"))
        self.assertIn("Skipped `guard`", summary.read_text())
        del os.environ["GITHUB_ACTIONS"]
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(licence_exit(down, "guard"), 3)


class RenewalHTTP(unittest.TestCase):
    """request_renewal against a real local HTTP server."""

    def setUp(self):
        import http.server
        import threading
        import pare.pro.license as mod
        self.mod = mod
        self.reply = (200, b'{"key": "PARE1.new.key"}')
        self.seen = []
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                test.seen.append((self.path, self.headers.get("User-Agent"), json.loads(self.rfile.read(length))))
                status, body = test.reply
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self._env = dict(os.environ)
        os.environ["PARE_LICENSE_SERVER"] = f"http://127.0.0.1:{self.httpd.server_address[1]}/"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        os.environ.clear()
        os.environ.update(self._env)

    def test_success(self):
        self.assertEqual(self.mod.request_renewal("PARE1.old.key", timeout=5), "PARE1.new.key")
        path, agent, body = self.seen[0]
        self.assertEqual((path, body), ("/v1/renew", {"key": "PARE1.old.key"}))
        self.assertTrue(agent.startswith("pare/"))

    def test_uses_the_same_tls_context_as_the_scanner(self):
        # python.org builds on macOS have no CA bundle until "Install Certificates" is run;
        # ssl_context() falls back to a system or certifi bundle. Renewal must not skip it.
        import ssl
        import urllib.request
        seen = []
        real = urllib.request.urlopen

        def spy(req, *args, **kwargs):
            seen.append(kwargs.get("context"))
            return real(req, *args, **kwargs)

        urllib.request.urlopen = spy
        try:
            self.mod.request_renewal("PARE1.old.key", timeout=5)
        finally:
            urllib.request.urlopen = real
        self.assertIsInstance(seen[0], ssl.SSLContext)

    def test_refusal_carries_the_servers_message(self):
        self.reply = (403, b'{"error": "This subscription was canceled.", "code": "inactive"}')
        with self.assertRaises(self.mod.LicenseRefused) as cm:
            self.mod.request_renewal("PARE1.old.key", timeout=5)
        self.assertEqual(str(cm.exception), "This subscription was canceled.")

    def test_server_trouble_is_unavailable_not_refused(self):
        for reply in ((503, b'{"error": "upstream"}'), (429, b"{}"), (500, b"oops"), (200, b"not json"), (200, b"{}")):
            self.reply = reply
            with self.assertRaises(self.mod.LicenseServerUnavailable):
                self.mod.request_renewal("PARE1.old.key", timeout=5)

    def test_an_error_page_from_something_else_is_not_a_refusal(self):
        # A proxy's block page or Cloudflare's own 404 says nothing about the subscription.
        for reply in ((403, b"<html>Blocked by your network</html>"), (404, b"error code: 1042"),
                      (403, b'{"message": "Forbidden"}'), (400, b"[]")):
            self.reply = reply
            with self.assertRaises(self.mod.LicenseServerUnavailable):
                self.mod.request_renewal("PARE1.old.key", timeout=5)

    def test_a_reply_that_is_not_http_is_unavailable(self):
        import socket
        import threading
        with socket.create_server(("127.0.0.1", 0)) as sock:
            def answer():
                conn, _ = sock.accept()
                with conn:
                    conn.recv(65536)
                    conn.sendall(b"not http at all\r\n\r\n")
            threading.Thread(target=answer, daemon=True).start()
            os.environ["PARE_LICENSE_SERVER"] = f"http://127.0.0.1:{sock.getsockname()[1]}"
            with self.assertRaises(self.mod.LicenseServerUnavailable):
                self.mod.request_renewal("PARE1.old.key", timeout=5)

    def test_nothing_listening(self):
        port = self.httpd.server_address[1]
        self.httpd.shutdown()
        self.httpd.server_close()
        os.environ["PARE_LICENSE_SERVER"] = f"http://127.0.0.1:{port}"
        with self.assertRaises(self.mod.LicenseServerUnavailable):
            self.mod.request_renewal("PARE1.old.key", timeout=2)
        self.httpd = type("Stub", (), {"shutdown": lambda s: None, "server_close": lambda s: None})()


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

    def test_job_reused_through_an_anchor_gets_one_timeout_line(self):
        src = ("on: pull_request\njobs:\n  a: &j\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"
               "  b: *j\n")
        res = fix_workflow(P, src, self.ctx(), include_review=True, only={"missing-timeout"})
        self.assertEqual(res.after.count("timeout-minutes"), 1)   # twice would be a key GitHub rejects
        data = parse_yaml(res.after)
        self.assertEqual(data["jobs"]["a"]["timeout-minutes"], data["jobs"]["b"]["timeout-minutes"])

    def test_verify_refuses_a_patch_that_repeats_a_key(self):
        before = "on: pull_request\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n"
        after = before + "    timeout-minutes: 5\n"
        self.assertIn("repeat the key jobs.a.timeout-minutes", verify(before, after, [("jobs", "a", "timeout-minutes")]))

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
        cond = ("(github.ref != 'refs/heads/main' && !startsWith(github.ref, 'refs/tags/')) || "
                "github.event_name == 'pull_request_target'")
        conc = parse_yaml(res.after)["concurrency"]
        self.assertEqual(conc["cancel-in-progress"], "${{ " + cond + " }}")
        # Pushes to main fall through to github.run_id: a group of their own, never queued or dropped.
        self.assertEqual(conc["group"], "${{ github.workflow }}-${{ (" + cond + ") && "
                                        "(github.event.pull_request.number || github.ref) || github.run_id }}")

    def test_a_release_and_its_tag_push_never_cancel_each_other(self):
        # Publishing a release starts a `push` run and a `release` run on the same refs/tags/... ref.
        res = fix_workflow(P, "on: [push, pull_request, release]\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n",
                           self.ctx(), only={"superseded-runs"})
        cond = "github.ref != 'refs/heads/main' && !startsWith(github.ref, 'refs/tags/')"
        conc = parse_yaml(res.after)["concurrency"]
        self.assertEqual(conc["cancel-in-progress"], "${{ " + cond + " }}")
        self.assertIn("(" + cond + ") && ", conc["group"])

    def test_limiting_push_keeps_tag_builds_the_workflow_relies_on(self):
        jobs = "jobs:\n  a:\n    if: startsWith(github.ref, 'refs/tags/')\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n"
        want = {"branches": ["main"], "tags": ["**"]}
        for on in ("on: [push, pull_request]\n", "on:\n  - push\n  - pull_request\n", "on:\n  push:\n  pull_request:\n",
                   "on:\n  push:\n    paths: ['src/**']\n  pull_request:\n"):
            with self.subTest(on=on):
                res = fix_workflow(P, on + jobs, self.ctx(), True, {"duplicate-runs"})
                push = parse_yaml(res.after)["on"]["push"]
                self.assertEqual({k: push[k] for k in want}, want)

    def test_runs_that_are_never_cancelled_get_a_group_of_their_own(self):
        # Sharing one group per branch would hold each push to main pending behind the last, and GitHub drops a
        # pending run when a newer one queues, so a merged commit could go untested.
        res = fix_workflow(P, "on:\n  push:\n    branches: [main]\n  pull_request:\n  schedule:\n    - cron: '0 3 * * *'\n"
                              "jobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n", self.ctx())
        conc = parse_yaml(res.after)["concurrency"]
        self.assertEqual(conc["group"], "${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}")
        self.assertEqual(conc["cancel-in-progress"], "${{ github.event_name == 'pull_request' }}")

    def concurrency(self, on, *events, job=""):
        """(group, cancels) for each run the events start. An event is (name, ref, pull request number)."""
        src = f"on: [{on}]\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n{job}"
        conc = parse_yaml(fix_workflow(P, src, self.ctx(), only={"superseded-runs"}).after)["concurrency"]
        return [(expression(conc["group"], g), expression(conc["cancel-in-progress"], g) == "True")
                for i, (name, ref, number) in enumerate(events)
                for g in [{"github.workflow": "CI", "github.run_id": 900 + i, "github.event_name": name,
                           "github.ref": ref, "github.event.pull_request.number": number}]]

    def test_events_that_do_not_replace_each_other_never_share_a_group(self):
        merge, branch, queue = "refs/pull/7/merge", "refs/heads/x", "refs/heads/gh-readonly-queue/main/pr-7-abc"
        for on, one, two in (
            # A review would hold itself behind the pull request's build, or cancel it.
            ("pull_request, pull_request_review", ("pull_request", merge, 7), ("pull_request_review", merge, 7)),
            ("push, pull_request, pull_request_review", ("pull_request", merge, 7), ("pull_request_review", merge, 7)),
            ("push, pull_request, pull_request_review_comment",
             ("pull_request", merge, 7), ("pull_request_review_comment", merge, 7)),
            # Each of these pairs starts together, for the same commit.
            ("pull_request, pull_request_target",
             ("pull_request", merge, 7), ("pull_request_target", "refs/heads/main", 7)),
            ("push, pull_request, pull_request_target",
             ("pull_request", merge, 7), ("pull_request_target", "refs/heads/main", 7)),
            ("push, pull_request, create", ("push", branch, None), ("create", branch, None)),
            ("push, pull_request, merge_group", ("push", queue, None), ("merge_group", queue, None)),
        ):
            with self.subTest(on=on, two=two[0]):
                (first, cancels), (second, _) = self.concurrency(on, one, two)
                self.assertNotEqual(first, second)
                self.assertTrue(cancels)
                again = self.concurrency(on, one, one)                   # a newer commit still replaces the older run
                self.assertEqual(again[0], again[1])
                if two[0] != "pull_request_target":
                    (a, cancel_a), (b, _) = self.concurrency(on, two, two)
                    self.assertNotEqual(a, b)
                    self.assertFalse(cancel_a)

    def test_workflow_group_differs_from_a_group_a_job_already_has(self):
        # A job that waits for the group its own workflow run holds is a deadlock: GitHub cancels the run.
        for group, event in (("${{ github.workflow }}-${{ github.ref }}", ("push", "refs/heads/x", None)),
                             ("${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}",
                              ("pull_request", "refs/pull/7/merge", 7))):
            with self.subTest(group=group):
                (ours, cancels), = self.concurrency("push, pull_request", event, job=f"    concurrency:\n      group: {group}\n")
                name, ref, number = event
                self.assertNotEqual(ours, expression(group, {"github.workflow": "CI", "github.ref": ref,
                                                             "github.event.pull_request.number": number}))
                self.assertTrue(cancels)

    def test_comments_stay_with_the_line_they_describe(self):
        step = ("on: pull_request\nconcurrency: {group: x, cancel-in-progress: true}\njobs:\n  a:\n    runs-on:\n"
                "      - ubuntu-latest\n    # everything it does\n    steps:\n      - uses: actions/checkout@v4\n"
                "      - uses: actions/setup-node@v4\n        with:\n          # LTS\n          node-version: 20\n"
                "      - run: npm ci\n")
        push = "on:\n  push:\n    # only code\n    paths: ['src/**']\n  pull_request:\njobs: {}\n"
        off = "on:\n  pull_request:\n  # schedule:\n  #   - cron: '0 3 * * *'\njobs:\n  a:\n    runs-on: u\n    timeout-minutes: 5\n"
        for src, rules, pairs in (
            (step, {"uncached-dependencies", "missing-timeout"},
             [("          # LTS", "          node-version: 20"), ("    # everything it does", "    steps:")]),
            (push, {"duplicate-runs"}, [("    # only code", "    paths: ['src/**']")]),
            (off, {"superseded-runs"}, [("  pull_request:", "  # schedule:")]),
        ):
            res = fix_workflow(P, src, self.ctx(), True, rules)
            self.assertEqual({a.finding.rule for a in res.applied}, rules)
            lines = res.after.splitlines()
            for line, following in pairs:
                with self.subTest(line=line):
                    self.assertEqual(lines[lines.index(line) + 1], following)

    def test_settings_that_come_only_from_a_merge_key_do_not_crash(self):
        src = ("on: pull_request\nx: &node {node-version: 20}\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n"
               "    steps:\n      - uses: actions/checkout@v4\n      - uses: actions/setup-node@v4\n        with:\n"
               "          <<: *node\n      - run: npm ci\n")
        res = fix_workflow(P, src, self.ctx(), only={"uncached-dependencies"})
        self.assertEqual(parse_yaml(res.after)["jobs"]["a"]["steps"][1]["with"], {"cache": "npm", "node-version": 20})
        anchored = src.replace("        with:\n          <<: *node\n", "        with: &w\n          node-version: 20\n")
        res = fix_workflow(P, anchored, self.ctx(), only={"uncached-dependencies"})
        self.assertEqual(parse_yaml(res.after)["jobs"]["a"]["steps"][1]["with"], {"cache": "npm", "node-version": 20})

    def test_every_job_of_a_long_workflow_is_fixed(self):
        job = ("    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    steps:\n      - uses: actions/checkout@v4\n"
               "      - uses: actions/setup-node@v4\n      - run: npm ci\n")
        res = fix_workflow(P, "on: pull_request\njobs:\n" + "".join(f"  j{i}:\n{job}" for i in range(45)), self.ctx())
        self.assertEqual(res.after.count("cache: npm"), 45)

    def test_preview_of_a_long_workflow_shows_only_what_changed(self):
        job = ("    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    steps:\n      - uses: actions/checkout@v4\n"
               "      - uses: actions/setup-node@v4\n        with:\n          node-version: 20\n      - run: npm ci\n")
        src = "on: pull_request\njobs:\n" + "".join(f"  j{i}:\n{job}" for i in range(30))
        lines = fix_workflow(P, src, self.ctx()).diff().splitlines()[2:]
        self.assertEqual([l for l in lines if l.startswith("-")], [])
        self.assertEqual(sum(l.startswith("+") for l in lines), 30 + 4)   # a cache for each job, one concurrency block
        end = fix_workflow(P, "on: pull_request\njobs:\n  a:\n    steps: []\n    runs-on: ubuntu-latest", self.ctx(), True)
        self.assertTrue(end.diff().endswith("-    runs-on: ubuntu-latest\n\\ No newline at end of file\n"
                                            "+    runs-on: ubuntu-latest\n+    timeout-minutes: 60\n"
                                            "\\ No newline at end of file\n"))

    def test_a_step_reused_through_an_anchor_gets_one_retention_line(self):
        job = "    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    steps:\n"
        src = (f"on: pull_request\njobs:\n  a:\n{job}      - &up\n        uses: actions/upload-artifact@v7\n"
               f"  b:\n{job}      - *up\n")
        res = fix_workflow(P, src, self.ctx(), True, {"artifact-retention"})
        self.assertEqual(res.after.count("retention-days"), 1)
        self.assertEqual(parse_yaml(res.after)["jobs"]["b"]["steps"][0]["with"], {"retention-days": 7})

    def test_reusable_workflows_are_left_for_review(self):
        res = fix_workflow(P, "on:\n  pull_request:\n  workflow_call:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n",
                           self.ctx(), only={"superseded-runs"})
        self.assertFalse(res.changed)
        self.assertIn("workflow_call", dict((f.rule, why) for f, why in res.skipped)["superseded-runs"])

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

    def test_lines_the_patch_does_not_touch_keep_their_endings(self):
        # A file with mixed line endings: only the inserted lines may differ.
        mixed = "on: pull_request\r\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"
        res = fix_workflow(P, mixed, self.ctx(), True, {"superseded-runs"})
        self.assertTrue(res.changed)
        removed = [l for l in difflib.ndiff(mixed.splitlines(True), res.after.splitlines(True)) if l.startswith("- ")]
        self.assertEqual(removed, [])
        # A patch at the very end of a file with no final newline keeps it that way.
        end = fix_workflow(P, "on: pull_request\njobs:\n  a:\n    steps: []\n    runs-on: ubuntu-latest", self.ctx(), True)
        self.assertFalse(end.after.endswith("\n"))
        self.assertEqual(parse_yaml(end.after)["jobs"]["a"]["timeout-minutes"], 60)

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

    def test_renaming_a_workflow_adds_no_new_waste(self):
        self.write("ci.yml", CI_YML)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "ci")
        self.git("mv", ".github/workflows/ci.yml", ".github/workflows/build.yml")
        result = guard(self.root, "main")
        self.assertEqual((result.new, result.fixed), ([], []))
        self.git("commit", "-q", "-m", "rename")
        self.assertEqual(guard(self.root, "main~1", "main").new, [])      # between two commits too

    def test_a_new_job_is_reported_when_the_workflow_already_had_the_finding(self):
        head = "on:\n  pull_request:\nconcurrency: {group: x, cancel-in-progress: true}\njobs:\n"
        upload = "      - uses: actions/upload-artifact@v7\n"

        def job(name, os="ubuntu-latest", timeout="", steps="      - run: make\n"):
            return f"  {name}:\n    runs-on: {os}\n{timeout}    steps:\n{steps}"

        limit = "    timeout-minutes: 5\n"
        for rule, old, new in (
            ("missing-timeout", job("a"), job("b")),
            ("expensive-os-on-prs", job("a", "windows-latest", limit), job("b", "macos-latest", limit)),
            ("artifact-retention", job("a", timeout=limit, steps=upload), job("b", timeout=limit, steps=upload)),
        ):
            with self.subTest(rule=rule):
                self.write("ci.yml", head + old)
                self.git("add", "-A")
                self.git("commit", "-q", "-m", rule)
                self.assertEqual(guard(self.root, "main").new, [])
                for text in (head + old + new, head + new + old):       # wherever in the file it goes
                    self.write("ci.yml", text)
                    found = guard(self.root, "main").new
                    self.assertEqual([f.rule for f in found], [rule])
                    self.assertIn("This change adds it to `b`.", found[0].detail)
                    if rule != "artifact-retention":
                        self.assertEqual(text.splitlines()[found[0].line - 1], "  b:")
                self.write("ci.yml", head + old.replace("  a:", "  renamed:"))
                self.assertEqual(guard(self.root, "main").new, [])       # the same job under another name

    def test_taking_a_timeout_away_is_reported(self):
        text = ("on:\n  push: {branches: [main]}\njobs:\n  a:\n    runs-on: ubuntu-latest\n"
                "  b:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n")
        self.write("ci.yml", text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "ci")
        self.write("ci.yml", text.replace("    timeout-minutes: 5\n", ""))
        self.assertEqual([(f.rule, f.line) for f in guard(self.root, "main").new], [("missing-timeout", 6)])

    def test_a_workflow_that_cannot_be_read_is_mentioned(self):
        self.write("ci.yml", CI_YML)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "ci")
        self.write("ci.yml", "on: [")
        self.git("commit", "-qam", "break it")
        for result in (guard(self.root, "main~1"), guard(self.root, "main~1", "main")):
            self.assertEqual((result.new, result.fixed), ([], []))       # and its waste does not count as fixed
            self.assertEqual(len(result.unread), 1)
            for out in (result.text(), result.markdown(), result.annotations()):
                self.assertIn(".github/workflows/ci.yml: ", out)
        self.assertEqual(guard(self.root, "main~1", "main~1").unread, [])

    def test_unusual_file_names_are_compared(self):
        # git quotes paths with non-ASCII characters unless asked not to.
        self.write("tést.yml", CI_YML)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "ci")
        self.assertEqual(guard(self.root, "main").new, [])
        self.git("mv", ".github/workflows/tést.yml", ".github/workflows/bâtir.yml")
        self.assertEqual((guard(self.root, "main").new, guard(self.root, "main").fixed), ([], []))

    def test_a_base_workflow_that_is_not_utf8_does_not_crash(self):
        Path(self.root, ".github", "workflows", "old.yml").write_bytes(b"name: caf\xe9\non: push\njobs: {}\n")
        self.write("ci.yml", CI_YML)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "ci")
        self.assertEqual(guard(self.root, "main").new, [])
        between = guard(self.root, "main", "main")
        self.assertEqual((between.new, len(between.unread)), ([], 1))

    def test_a_file_name_that_is_not_utf8_does_not_crash(self):
        try:
            self.write(os.fsdecode(b"caf\xe9.yml"), CI_YML)
        except OSError:
            self.skipTest("this file system only takes UTF-8 names")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "ci")
        self.assertEqual(guard(self.root, "main").new, [])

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

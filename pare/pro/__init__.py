"""Pare Pro: auto-fix, PR guard, org-wide scans.

Code in this package is covered by the Pare Commercial License (see
pare/pro/LICENSE), not the MIT licence that covers the rest of Pare. It is
free to use on public repositories.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from ..github import GitHub, GitHubError, default_cache_dir, find_token
from ..report.terminal import Style, money, use_color
from ..rules import Context
from ..scan import Options, checkout_root, load_local_workflows, local_default_branch, local_files, repo_from_git, scan
from .license import (LicenseError, LicenseServerUnavailable, best, config_path, find_key, parse, renew,
                      require, write_private)


def licence_exit(exc: LicenseError, feature: str) -> int:
    """Report a failed licence check and return the exit code.

    In GitHub Actions, a licence server we could not reach never fails the build: the paid step
    is skipped with a warning instead. Every other licence problem exits 3.
    """
    if isinstance(exc, LicenseServerUnavailable) and os.environ.get("GITHUB_ACTIONS") == "true":
        message = f"{exc} Skipped `{feature}` so this build is not blocked."
        data = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::warning title=Pare licence::{data}")
        print(f"pare: {message}", file=sys.stderr)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(f"**Pare:** {message}\n")
        return 0
    print(f"pare: {exc}", file=sys.stderr)
    return 3


def _gh(args) -> GitHub:
    cache = None if args.no_cache else (args.cache_dir or default_cache_dir())
    return GitHub(token=args.token or find_token(), cache_dir=cache, offline=args.offline)


def _say(args):
    return (lambda _m: None) if args.quiet else (lambda m: print(f"· {m}", file=sys.stderr))


def cmd_fix(args) -> int:
    from ..cli import _rates
    from .fix import fix_all

    st = Style(use_color())
    target = args.target or "."
    remote = target.count("/") == 1 and not os.path.exists(target)
    repo = target if remote else (args.repo or os.environ.get("GITHUB_REPOSITORY") or repo_from_git(target))
    public = None
    rates = _rates(args.rate)
    if repo and not args.no_history:
        try:
            opts = Options(days=args.days, max_runs=args.max_runs, sample=args.sample, rates=rates, now=args.now)
            report = scan(repo, _gh(args), opts, local_root=None if remote else target, progress=_say(args))
            ctx, workflows, public, errors = report.context, report.workflows, report.public, report.errors
        except GitHubError as exc:
            if remote:
                print(f"pare: {exc}", file=sys.stderr)
                return 2
            print(f"pare: {exc}\n      Continuing without run history.", file=sys.stderr)
            repo = None
    if not repo or args.no_history:
        if remote:
            print("pare: --no-history needs a local checkout", file=sys.stderr)
            return 2
        workflows, errors = load_local_workflows(target)
        ctx = Context(default_branch=args.default_branch or local_default_branch(target), files=local_files(target),
                      rates=rates)
    for err in errors:
        print(f"pare: could not parse {err}", file=sys.stderr)

    results = fix_all(workflows, ctx, include_review=args.include_review, only=set(args.only) if args.only else None)
    changed = [r for r in results if r.changed]
    for r in changed:
        for line in r.diff().splitlines():
            if line.startswith("+") and not line.startswith("+++"):
                print(st.green(line))
            elif line.startswith("-") and not line.startswith("---"):
                print(st.red(line))
            else:
                print(st.dim(line) if line.startswith("@@") else line)
        print()
    total = 0.0
    for r in results:
        for a in r.applied:
            usd = a.finding.monthly_usd or 0
            total += usd
            tail = f"  {money(usd)}/mo" if usd else ""
            print(f"  {st.green('fixed')}    {r.path}: {a.summary}{tail}", file=sys.stderr)
        for f, why in r.skipped:
            print(f"  {st.yellow('skipped')}  {r.path}: {f.rule} — {why}", file=sys.stderr)
    if not changed:
        print("Nothing to fix automatically.", file=sys.stderr)
        return 0
    if total:
        print(f"\n  These patches remove about {st.bold(money(total) + '/month')} of waste found in run history.",
              file=sys.stderr)
    if not args.write:
        print(f"\n  Preview only. Re-run with {st.bold('--write')} to apply.", file=sys.stderr)
        return 0
    if remote:
        print("pare: --write needs a local checkout", file=sys.stderr)
        return 2
    if public is None:
        public = _is_public_from_event()   # no run history (--no-history, or the API failed): ask the CI event
    try:
        require("fix --write", public=public)
    except LicenseError as exc:
        print(file=sys.stderr)
        return licence_exit(exc, "fix --write")
    root = checkout_root(target)
    root = root.parent if root.is_file() else root   # one workflow file, kept somewhere else, may be named
    for r in changed:
        (root / r.path).write_bytes(r.after.encode("utf-8"))   # bytes: line endings stay as they are
    print(f"\n  Wrote {len(changed)} file(s). Review with `git diff`, then commit.", file=sys.stderr)
    return 0


def _is_public_from_event() -> bool | None:
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not os.path.exists(path):
        return None
    try:
        return not json.load(open(path)).get("repository", {}).get("private", True)
    except (OSError, ValueError):
        return None


def cmd_guard(args) -> int:
    from .guard import GuardError, guard

    try:
        require("guard", public=_is_public_from_event())
    except LicenseError as exc:
        return licence_exit(exc, "guard")
    try:
        root = args.target or "."
        result = guard(root, args.base, args.head, args.default_branch or local_default_branch(root),
                       set(args.disable or []))
    except GuardError as exc:
        print(f"pare: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(result.markdown() if args.format == "md" else result.text())
    if os.environ.get("GITHUB_ACTIONS") == "true":
        sys.stdout.write(result.annotations())
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(result.markdown())
    if args.comment_file:
        Path(args.comment_file).write_text(result.markdown(), encoding="utf-8")
    return 1 if result.new and not args.warn_only else 0


def cmd_org(args) -> int:
    from ..cli import _rates
    from .org import scan_org

    rates = _rates(args.rate)
    try:
        lic = require("org", org=True)
    except LicenseError as exc:
        return licence_exit(exc, "org")
    if lic and lic.repos:
        args.max_repos = min(args.max_repos, lic.repos)
    opts = Options(days=args.days, max_runs=args.max_runs, sample=args.sample if args.sample is not None else 40,
                   rates=rates, now=args.now)
    try:
        result = scan_org(args.org, _gh(args), opts, max_repos=args.max_repos, progress=_say(args))
    except GitHubError as exc:
        print(f"pare: {exc}", file=sys.stderr)
        return 2
    if args.format == "json":
        text = json.dumps(result.to_dict(), indent=2) + "\n"
    elif args.format == "md":
        text = result.markdown()
    else:
        text = result.text(color=use_color() and not args.output)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


def cmd_license(args) -> int:
    if args.key:
        try:
            lic = parse(args.key)
        except LicenseError as exc:
            print(f"pare: {exc}", file=sys.stderr)
            return 3
        path = config_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_private(path, args.key.strip() + "\n")
        except OSError as exc:
            print(f"pare: can't save the licence to {path} ({exc.strerror or exc}). "
                  "Set PARE_LICENSE to the key instead.", file=sys.stderr)
            return 3
        print(f"Licence saved to {path}\n{lic.describe()}" + (" (EXPIRED)" if lic.expired else ""))
        return 0
    try:
        key = find_key()
    except LicenseError as exc:
        print(f"pare: {exc}", file=sys.stderr)
        return 3
    if not key:
        print("No licence installed. Scans, lint and fix previews are free; Pro features are free on public "
              "repositories.\nInstall a key with `pare license <KEY>` or set PARE_LICENSE.")
        return 0
    try:
        key, lic = best(key)
    except LicenseError as exc:
        print(f"pare: {exc}", file=sys.stderr)
        return 3
    if args.renew:
        if not lic.renews:
            print("pare: this key does not renew automatically. Email us for a new one.", file=sys.stderr)
            return 3
        try:
            lic = renew(key, lic)
        except LicenseError as exc:
            print(f"pare: {exc}", file=sys.stderr)
            return 3
        print("Renewed.")
    print(lic.describe() + (" (EXPIRED)" if lic.expired else ""))
    return 0


def register(sub, add_github, add_output) -> None:
    from ..cli import _whole

    f = sub.add_parser("fix", help="patch workflow files to remove waste (preview is free; --write is Pro)")
    f.add_argument("target", nargs="?", help="local checkout (default: .), or owner/repo for a preview")
    f.add_argument("--repo", help="owner/repo to learn timeouts from, when the checkout has no GitHub remote")
    f.add_argument("--write", action="store_true", help="apply the patch to the files")
    f.add_argument("--include-review", action="store_true", help="also apply fixes that change behaviour you should review")
    f.add_argument("--only", action="append", metavar="RULE", help="limit to one rule (repeatable)")
    f.add_argument("--no-history", action="store_true", help="skip the run-history scan")
    f.add_argument("--default-branch", help="default: the checkout's own, or main when it can't be told")
    add_github(f)
    f.set_defaults(func=cmd_fix)

    g = sub.add_parser("guard", help="fail a pull request that adds CI waste (Pro)")
    g.add_argument("target", nargs="?", help="repository root (default: .)")
    g.add_argument("--base", required=True, help="git ref to compare against, e.g. origin/main")
    g.add_argument("--head", help="git ref to check (default: the working tree)")
    g.add_argument("--default-branch", help="default: the checkout's own, or main when it can't be told")
    g.add_argument("--warn-only", action="store_true", help="report but always exit 0")
    g.add_argument("--comment-file", help="write a Markdown PR comment to this file")
    g.add_argument("-f", "--format", choices=["text", "md"], default="text")
    g.add_argument("--disable", action="append", metavar="RULE")
    g.set_defaults(func=cmd_guard)

    o = sub.add_parser("org", help="scan every active repository in an organisation (Pro, Business plan)")
    o.add_argument("org")
    o.add_argument("--max-repos", type=_whole(1), default=50, help="most repositories to scan (default 50)")
    o.add_argument("-f", "--format", choices=["text", "json", "md"], default="text")
    o.add_argument("-o", "--output")
    add_github(o)
    o.set_defaults(func=cmd_org)

    l = sub.add_parser("license", help="show or install a licence key")
    l.add_argument("key", nargs="?")
    l.add_argument("--renew", action="store_true", help="renew a subscription key now instead of waiting")
    l.set_defaults(func=cmd_license)

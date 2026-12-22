"""Command line interface."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

from . import __version__
from .github import GitHub, GitHubError, default_cache_dir, find_token
from .pricing import RATES
from .report import render_html, render_markdown, render_terminal
from .report.terminal import use_color
from .rules import RULE_DOCS
from .scan import Options, Report, lint, local_default_branch, repo_from_git, scan


def _looks_like_repo(arg: str) -> bool:
    return arg.count("/") == 1 and not arg.startswith((".", "/", "~")) and not os.path.exists(arg)


def _rates(pairs: list[str] | None) -> dict[str, float]:
    rates = dict(RATES)
    for pair in pairs or []:
        if "=" not in pair:
            raise SystemExit(f"--rate expects sku=price, got {pair!r}")
        sku, price = pair.split("=", 1)
        try:
            value = float(price)
        except ValueError:
            value = float("nan")
        if not sku.strip() or not math.isfinite(value) or value < 0:
            raise SystemExit(f"--rate expects sku=price with a price in USD per minute, got {pair!r}")
        rates[sku.strip()] = value
    return rates


def _whole(minimum: int):
    """An argparse type for a whole number no smaller than `minimum`."""
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"expected a whole number, got {text!r}") from None
        if value < minimum:
            raise argparse.ArgumentTypeError(f"must be at least {minimum}, got {value}")
        return value
    return parse


def _dollars(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = float("nan")
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError(f"expected an amount in USD, got {text!r}")
    return value


def _client(args) -> GitHub:
    token = args.token or find_token()
    cache = None if args.no_cache else (args.cache_dir or default_cache_dir())
    return GitHub(token=token, cache_dir=cache, offline=args.offline)


def _emit(report: Report, args) -> None:
    fmt = args.format
    if fmt == "json":
        text = json.dumps(report.to_dict(), indent=2) + "\n"
    elif fmt == "md":
        text = render_markdown(report)
    elif fmt == "html":
        text = render_html(report)
    else:
        text = render_terminal(report, color=use_color() and not args.output,
                               verbose=True if getattr(args, 'verbose', False) else None)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"Wrote {args.output}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    for attr, render in (("html", render_html), ("json", lambda r: json.dumps(r.to_dict(), indent=2) + "\n"),
                         ("md", render_markdown)):
        target = getattr(args, attr, None)
        if target:
            Path(target).write_text(render(report), encoding="utf-8")
            print(f"Wrote {target}", file=sys.stderr)
    if getattr(args, "summary", False):
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(render_markdown(report))
        outputs = os.environ.get("GITHUB_OUTPUT")
        if outputs:
            with open(outputs, "a", encoding="utf-8") as fh:
                fh.write(f"monthly-spend={report.monthly_usd:.2f}\nmeasured-waste={report.measured_usd:.2f}\n"
                         f"findings={len(report.findings)}\n")


def cmd_scan(args) -> int:
    target = args.target or "."
    local_root = None
    if _looks_like_repo(target):
        repo = target
    else:
        local_root = target
        repo = args.repo or os.environ.get("GITHUB_REPOSITORY") or repo_from_git(target)
        if not repo:
            print("Could not work out the GitHub repository for this folder. Pass owner/repo, or use "
                  "`pare lint` for a check without run history.", file=sys.stderr)
            return 2
    gh = _client(args)
    opts = Options(days=args.days, max_runs=args.max_runs, sample=args.sample,
                   disabled=set(args.disable or []), rates=_rates(args.rate), now=args.now)
    quiet = args.format != "text" and not args.output
    progress = (lambda _m: None) if args.quiet or quiet and not sys.stderr.isatty() else (
        lambda m: print(f"· {m}", file=sys.stderr))
    try:
        report = scan(repo, gh, opts, local_root=local_root, progress=progress)
    except GitHubError as exc:
        print(f"pare: {exc}", file=sys.stderr)
        return 2
    _emit(report, args)
    if args.fail_over is not None and report.measured_usd > args.fail_over:
        print(f"pare: measured waste ${report.measured_usd:,.2f}/month is over the ${args.fail_over:,.2f} budget",
              file=sys.stderr)
        return 1
    return 0


def cmd_lint(args) -> int:
    target = args.target or "."
    if not os.path.exists(target):
        print(f"pare: no such path: {target}", file=sys.stderr)
        return 2
    report = lint(target, default_branch=args.default_branch or local_default_branch(target),
                  disabled=set(args.disable or []))
    _emit(report, args)
    if report.errors:
        return 2
    return 1 if args.strict and report.findings else 0


def cmd_rules(_args) -> int:
    for rule, doc in RULE_DOCS.items():
        print(f"{rule:<24} {doc}")
    return 0


def _add_output(p: argparse.ArgumentParser) -> None:
    p.add_argument("-f", "--format", choices=["text", "json", "md", "html"], default="text")
    p.add_argument("-o", "--output", help="write the report to a file instead of stdout")
    p.add_argument("--html", help="also write an HTML report to this file")
    p.add_argument("--json", help="also write a JSON report to this file")
    p.add_argument("--md", help="also write a Markdown report to this file")
    p.add_argument("--summary", action="store_true", help="append the report to $GITHUB_STEP_SUMMARY")
    p.add_argument("--disable", action="append", metavar="RULE", help="turn a rule off (repeatable)")
    p.add_argument("-v", "--verbose", action="store_true", help="show full detail for every finding")


def _add_github(p: argparse.ArgumentParser) -> None:
    p.add_argument("--token", help="GitHub token (default: $GITHUB_TOKEN, $GH_TOKEN or `gh auth token`)")
    p.add_argument("--cache-dir", help=f"API response cache (default: {default_cache_dir()})")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--offline", action="store_true", help="use only cached API responses")
    p.add_argument("--days", type=_whole(1), default=30, help="how far back to read run history (default 30)")
    p.add_argument("--max-runs", type=_whole(1), default=1000, help="most runs to read (default 1000)")
    p.add_argument("--sample", type=_whole(0), help="runs to cost at job level (default 250 with a token, 40 without)")
    p.add_argument("--rate", action="append", metavar="SKU=USD", help="override a per-minute rate, e.g. self-hosted=0.004")
    p.add_argument("--now", type=float, help=argparse.SUPPRESS)
    p.add_argument("-q", "--quiet", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pare", description="Find and fix wasted GitHub Actions spend.")
    p.add_argument("--version", action="version", version=f"pare {__version__}")
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("scan", help="price a repository's CI from run history and find the waste")
    s.add_argument("target", nargs="?", help="owner/repo, or a local checkout (default: .)")
    s.add_argument("--repo", help="owner/repo when scanning a local checkout without a GitHub remote")
    s.add_argument("--fail-over", type=_dollars, metavar="USD", help="exit 1 when measured waste exceeds this per month")
    _add_github(s)
    _add_output(s)
    s.set_defaults(func=cmd_scan)

    l = sub.add_parser("lint", help="check workflow files without run history (no network)")
    l.add_argument("target", nargs="?", help="repository root or workflow file (default: .)")
    l.add_argument("--default-branch", help="default: the checkout's own, or main when it can't be told")
    l.add_argument("--strict", action="store_true", help="exit 1 when anything is found")
    _add_output(l)
    l.set_defaults(func=cmd_lint)

    r = sub.add_parser("rules", help="list the rules")
    r.set_defaults(func=cmd_rules)

    from .pro import register as register_pro
    register_pro(sub, _add_github, _add_output)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 0

"""Org-wide scan: every active repository, one ranked bill."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from ..github import GitHub, GitHubError, RateLimited
from ..history import parse_time
from ..report.terminal import Style, money
from ..scan import Options, Report, scan


@dataclass
class OrgReport:
    org: str
    reports: list[Report] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def monthly_usd(self) -> float:
        return sum(r.monthly_usd for r in self.reports)

    @property
    def measured_usd(self) -> float:
        return sum(r.measured_usd for r in self.reports)

    @property
    def estimated_usd(self) -> float:
        return sum(r.estimated_usd for r in self.reports)

    def ranked(self) -> list[Report]:
        return sorted(self.reports, key=lambda r: (r.measured_usd, r.monthly_usd), reverse=True)

    def to_dict(self) -> dict:
        return {
            "org": self.org,
            "monthly_usd": round(self.monthly_usd, 2),
            "measured_monthly_usd": round(self.measured_usd, 2),
            "estimated_monthly_usd": round(self.estimated_usd, 2),
            "repositories": [r.to_dict() for r in self.ranked()],
            "skipped": [{"repo": r, "reason": why} for r, why in self.skipped],
            "notes": self.notes,
        }

    def text(self, color: bool = False) -> str:
        st = Style(color)
        out = [st.bold(f"Pare · {self.org} · {len(self.reports)} repositories"), ""]
        spend = self.monthly_usd
        pct = f"{self.measured_usd / spend:.0%} of spend" if spend else ""
        out.append(f"  CI spend          {st.bold(money(spend) + ' / month')}")
        out.append(f"  Measured waste    {st.red(st.bold(money(self.measured_usd) + ' / month'))}  {pct}")
        out.append(f"  Further estimate  {st.yellow(money(self.estimated_usd) + ' / month')}")
        out.append("")
        out.append(st.bold(f"  {'Repository':<38} {'Spend/mo':>10} {'Waste/mo':>10} {'Findings':>9} {'Auto-fix':>9}"))
        for r in self.ranked():
            auto = sum(1 for f in r.findings if f.fix == "auto")
            vis = "" if r.public is False else st.dim(" (public)")
            out.append(f"  {r.repo[:38]:<38} {money(r.monthly_usd):>10} {st.red(f'{money(r.measured_usd):>10}')} "
                       f"{len(r.findings):>9} {auto:>9}{vis}")
        for repo, why in self.skipped:
            out.append(st.dim(f"  skipped {repo}: {why}"))
        for note in self.notes:
            out.append(st.dim(f"  note: {note}"))
        return "\n".join(out) + "\n"

    def markdown(self) -> str:
        out = [f"## Pare org report — `{self.org}`", "",
               f"**{money(self.monthly_usd)}/month** CI spend at list price · "
               f"**{money(self.measured_usd)}/month** measured waste · {money(self.estimated_usd)}/month further estimate", "",
               "| Repository | Spend/month | Measured waste/month | Findings | Auto-fixable |", "|---|---:|---:|---:|---:|"]
        for r in self.ranked():
            auto = sum(1 for f in r.findings if f.fix == "auto")
            out.append(f"| {r.repo} | {money(r.monthly_usd)} | {money(r.measured_usd)} | {len(r.findings)} | {auto} |")
        rest = [f"- Skipped {repo}: {why}" for repo, why in self.skipped] + [f"- Note: {note}" for note in self.notes]
        if rest:
            out += ["", *rest]
        return "\n".join(out) + "\n"


def list_repos(gh: GitHub, org: str, days: int) -> list[dict]:
    try:
        repos = list(gh.paginate(f"/orgs/{org}/repos", {"type": "all", "sort": "pushed"}, "", 1000))
    except GitHubError as exc:
        if exc.status != 404:
            raise
        repos = list(gh.paginate(f"/users/{org}/repos", {"sort": "pushed"}, "", 1000))
    cutoff = time.time() - days * 86400
    active = [r for r in repos if not r.get("archived") and not r.get("disabled")
              and (parse_time(r.get("pushed_at")) or 0) >= cutoff]
    active.sort(key=lambda r: r.get("pushed_at") or "", reverse=True)
    return active


def scan_org(org: str, gh: GitHub, opts: Options, max_repos: int = 50,
             progress: Callable[[str], None] | None = None) -> OrgReport:
    say = progress or (lambda _m: None)
    result = OrgReport(org)
    active = list_repos(gh, org, opts.days)
    repos = active[:max_repos]
    if len(repos) < len(active):
        result.notes.append(f"This covers {len(repos)} of {len(active)} active repositories, the most recently pushed "
                            f"first. Use --max-repos {len(active)} to scan them all.")
    say(f"{len(repos)} repositories pushed to in the last {opts.days} days")
    for i, meta in enumerate(repos, 1):
        full = meta["full_name"]
        say(f"[{i}/{len(repos)}] {full}")
        try:
            report = scan(full, gh, opts)
        except RateLimited as exc:
            result.notes.append(f"Stopped at {full}: {exc}")
            break
        except GitHubError as exc:
            result.skipped.append((full, str(exc)))
            continue
        if report.coverage.get("runs", 0) == 0 and not report.workflows:
            continue  # no Actions here
        result.reports.append(report)
    return result

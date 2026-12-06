"""Plain-text report for the terminal."""

from __future__ import annotations

import os
import sys
import textwrap

from ..plans import link_text, next_step
from ..scan import Report

KIND_LABEL = {"measured": "MEASURED", "estimate": "ESTIMATE", "hygiene": "HYGIENE "}
FIX_LABEL = {"auto": "auto-fix", "review": "fix with review", "manual": "manual"}


class Style:
    def __init__(self, enabled: bool):
        self.on = enabled

    def _w(self, code: str, s: str) -> str:
        return f"\033[{code}m{s}\033[0m" if self.on else s

    def bold(self, s): return self._w("1", s)
    def dim(self, s): return self._w("2", s)
    def red(self, s): return self._w("31", s)
    def green(self, s): return self._w("32", s)
    def yellow(self, s): return self._w("33", s)
    def cyan(self, s): return self._w("36", s)


def use_color(stream=None) -> bool:
    stream = stream or sys.stdout
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return hasattr(stream, "isatty") and stream.isatty()


def money(n: float) -> str:
    return f"${n:,.2f}" if abs(n) < 1000 else f"${n:,.0f}"


def render_terminal(report: Report, color: bool = False, width: int = 100, verbose: bool | None = None) -> str:
    st = Style(color)
    out: list[str] = []
    h = report.history
    head = f"Pare · {report.repo}"
    if h:
        head += f" · last {report.window_days:.0f} days"
    out.append(st.bold(head))
    out.append("")
    if h:
        spend, measured, est = report.monthly_usd, report.measured_usd, report.estimated_usd
        pct = f"{measured / spend:.0%} of spend" if spend > 0 else ""
        label = "list price" if report.public else "billed"
        out.append(f"  CI spend          {st.bold(money(spend) + ' / month'):<28} "
                   f"{report.monthly_minutes:,.0f} billed min · {label}")
        out.append(f"  Measured waste    {st.red(st.bold(money(measured) + ' / month')):<28} {pct}")
        out.append(f"  Further estimate  {st.yellow(money(est) + ' / month'):<28} needs a stated assumption")
        cov = report.coverage
        out.append(st.dim(f"  {cov['runs']:,} runs read, {cov['sampled_runs']} sampled down to job level "
                          f"({cov['sampled_jobs']} jobs)"))
        out.append("")
        rows = report.spend_rows
        if rows:
            out.append(st.bold("Spend by workflow"))
            top = max(r["monthly_usd"] for r in rows) or 1.0
            for r in rows[:12]:
                bar = "█" * max(1, int(round(18 * r["monthly_usd"] / top))) if r["monthly_usd"] > 0 else ""
                conf = "" if r["confidence"] == "high" else st.dim(f" ({r['confidence']} confidence)")
                gone = ""
                if not r["active"]:
                    gone = st.dim(" (GitHub-managed)" if r["path"].startswith("dynamic/") else " (not on default branch)")
                out.append(f"  {r['name'][:30]:<30} {money(r['monthly_usd']):>10}  {st.cyan(bar):<18} "
                           f"{r['runs_per_month']:>6.0f} runs/mo{conf}{gone}")
            if len(rows) > 12:
                out.append(st.dim(f"  … and {len(rows) - 12} more"))
            out.append("")
    if not report.workflows and not report.errors:
        out.append("No workflow files found.")
    if report.findings:
        # With run history, lead with the money and fold zero-dollar hygiene into a compact list.
        compact = bool(h) and not verbose if verbose is not None else bool(h) and len(report.findings) > 8
        out.append(st.bold(f"Findings ({len(report.findings)})"))
        folded = []
        for i, f in enumerate(report.findings, 1):
            if compact and f.kind == "hygiene":
                folded.append((i, f))
                continue
            kind = KIND_LABEL[f.kind]
            kind = {"measured": st.red, "estimate": st.yellow, "hygiene": st.dim}[f.kind](kind)
            amount = f"{money(f.monthly_usd)}/mo" if f.monthly_usd else ""
            out.append(f"{i:>2}. {kind}  {st.bold(f.title)}  {st.bold(amount)}  {st.dim('[' + FIX_LABEL[f.fix] + ']')}")
            where = f.workflow or report.repo
            if f.line:
                where += f":{f.line}"
            if f.job:
                where += f"  job `{f.job}`"
            out.append(f"    {st.cyan(where)}  {st.dim(f.rule)}")
            for line in textwrap.wrap(f.detail, width - 4):
                out.append(f"    {line}")
            for line in textwrap.wrap("Fix: " + f.remedy, width - 4):
                out.append(f"    {st.green(line)}")
            for url in f.evidence[:2]:
                out.append(st.dim(f"    e.g. {url}"))
            out.append("")
        if folded:
            out.append(st.bold(f"Hygiene: {len(folded)} patterns with no dollars attached in this window") +
                       st.dim("  (--verbose for detail)"))
            for i, f in folded:
                where = (f.workflow or "").rsplit("/", 1)[-1] + (f":{f.line}" if f.line else "")
                out.append(f"{i:>2}. {where:<28} {f.rule:<22} {st.dim('[' + FIX_LABEL[f.fix] + ']')}")
            out.append("")
    elif report.workflows:
        out.append(st.green("No waste found in these workflows."))
        out.append("")
    for err in report.errors:
        out.append(st.red(f"Could not parse {err}"))
    for note in report.notes:
        for j, line in enumerate(textwrap.wrap(note, width - 8)):
            out.append(st.dim(("  note: " if j == 0 else "        ") + line))
    auto = sum(1 for f in report.findings if f.fix == "auto")
    review = sum(1 for f in report.findings if f.fix == "review")
    step = next_step(report.public, auto + review)
    if step:
        text, url = step
        out.append("")
        out.append(st.bold(f"{auto} finding(s) can be fixed automatically and {review} with review."))
        out.extend(textwrap.wrap(text.replace("`", ""), width))
        if url:
            out.append(f"{link_text(url)}: {st.cyan(url)}")
    return "\n".join(out) + "\n"

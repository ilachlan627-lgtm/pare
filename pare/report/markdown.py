"""Markdown report: GitHub job summaries, PR comments, issues."""

from __future__ import annotations

from html import escape

from ..plans import CREDIT, REPO, link_text, next_step
from ..scan import Report
from .terminal import FIX_LABEL, money

KIND = {"measured": "Measured", "estimate": "Estimate", "hygiene": "Hygiene"}


def _cell(text: str) -> str:
    """A workflow's own name, safe inside a table cell: a `|` would split the row, and tags render as HTML."""
    return escape(str(text), quote=False).replace("|", "\\|")


def render_markdown(report: Report, title: str | None = None) -> str:
    h = report.history
    out = [f"## {title or 'Pare report'} — `{report.repo}`", ""]
    if h:
        spend, measured, est = report.monthly_usd, report.measured_usd, report.estimated_usd
        pct = f" ({measured / spend:.0%} of spend)" if spend > 0 else ""
        basis = "list price; this repository is public, so standard runners are not billed" if report.public else "list price"
        out += [
            f"| | per month |", "|---|---:|",
            f"| CI spend ({basis}) | **{money(spend)}** · {report.monthly_minutes:,.0f} billed min |",
            f"| Measured waste | **{money(measured)}**{pct} |",
            f"| Further estimate | {money(est)} |", "",
            f"<sub>{report.coverage['runs']:,} runs over {report.window_days:.0f} days, "
            f"{report.coverage['sampled_runs']} sampled to job level.</sub>", "",
        ]
        rows = report.spend_rows
        if rows:
            out += ["### Spend by workflow", "", "| Workflow | $/month | Billed min/month | Runs/month |", "|---|---:|---:|---:|"]
            for r in rows[:15]:
                out.append(f"| {_cell(r['name'])} <br><sub>`{r['path']}`</sub> | {money(r['monthly_usd'])} | "
                           f"{r['monthly_minutes']:,.0f} | {r['runs_per_month']:.0f} |")
            out.append("")
    if report.findings:
        out += [f"### Findings ({len(report.findings)})", ""]
        for f in report.findings:
            amount = f" — **{money(f.monthly_usd)}/month**" if f.monthly_usd else ""
            where = f"`{f.workflow}`" if f.workflow else "repository"
            if f.line and f.workflow:
                where = f"`{f.workflow}:{f.line}`"
            out.append(f"<details><summary><b>{KIND[f.kind]}</b> · {f.title}{amount} · <i>{FIX_LABEL[f.fix]}</i></summary>")
            out += ["", f"{where} · `{f.rule}`" + (f" · job `{f.job}`" if f.job else ""), "", f.detail, "", f"**Fix:** {f.remedy}", ""]
            for url in f.evidence[:3]:
                out.append(f"- {url}")
            out += ["", "</details>", ""]
    elif report.workflows:
        out += ["No waste found in these workflows.", ""]
    step = next_step(report.public, sum(1 for f in report.findings if f.fix in ("auto", "review")))
    if step:
        text, url = step
        out += [f"**Next step.** {text}" + (f" [{link_text(url)}]({url})" if url else ""), ""]
    for err in report.errors:
        out.append(f"> Could not parse `{err}`")
    for note in report.notes:
        out.append(f"> {note}")
    out += ["", f"<sub>Priced by [Pare]({REPO}), {CREDIT}.</sub>"]
    return "\n".join(out).rstrip() + "\n"

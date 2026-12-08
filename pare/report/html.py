"""Self-contained HTML report: one file, no scripts, no network."""

from __future__ import annotations

import time
from html import escape as e

from .. import __version__
from ..plans import CREDIT, REPO, link_text, next_step
from ..pricing import PRICING_AS_OF
from ..scan import Report
from .terminal import FIX_LABEL, money

KIND = {"measured": "Measured", "estimate": "Estimate", "hygiene": "Hygiene"}
KIND_HELP = {
    "measured": "Read directly from run history. This happened.",
    "estimate": "Run history plus one stated assumption.",
    "hygiene": "A wasteful or risky pattern with no dollars attached yet.",
}

CSS = """
:root{color-scheme:light;--bg:#f6f6f4;--surface:#fff;--text:#191919;--muted:#666;--line:#e4e4e0;
--series:#257de0;--accent:#b3261e;--chip:#f0f0ec;--code:#f3f3ef}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){color-scheme:dark;--bg:#111;--surface:#191919;
--text:#efefef;--muted:#9c9c9c;--line:#2e2e2e;--series:#338ced;--accent:#ff8a80;--chip:#262626;--code:#222}}
:root[data-theme="dark"]{color-scheme:dark;--bg:#111;--surface:#191919;--text:#efefef;--muted:#9c9c9c;
--line:#2e2e2e;--series:#338ced;--accent:#ff8a80;--chip:#262626;--code:#222}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:980px;margin:0 auto;padding:32px 16px 64px}
header{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:baseline;justify-content:space-between;margin-bottom:24px}
h1{font-size:20px;margin:0;font-weight:650}
h2{font-size:15px;margin:32px 0 12px;font-weight:650;letter-spacing:.01em}
.sub{color:var(--muted);font-size:13px}
.card{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:20px}
.tiles{display:grid;grid-template-columns:1.4fr 1fr 1fr;gap:12px}
@media (max-width:720px){.tiles{grid-template-columns:1fr}}
.tile .label{color:var(--muted);font-size:13px}
.tile .value{font-size:26px;font-weight:650;line-height:1.2;margin-top:4px}
.tile.hero .value{font-size:52px;letter-spacing:-.02em}
.tile .value small{font-size:14px;font-weight:400;color:var(--muted)}
.tile .waste{color:var(--accent)}
.tile .foot{color:var(--muted);font-size:13px;margin-top:6px}
table{width:100%;border-collapse:collapse}
th{font-weight:500;color:var(--muted);font-size:12px;text-align:left;padding:0 8px 8px 0;border-bottom:1px solid var(--line)}
td{padding:9px 8px 9px 0;border-bottom:1px solid var(--line);vertical-align:middle}
tr:last-child td{border-bottom:0}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.wf{font-weight:550}.path{color:var(--muted);font-size:12px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;word-break:break-all}
.barcell{width:34%;min-width:120px}
.bar{height:12px;background:var(--series);border-radius:0 4px 4px 0;min-width:2px}
tr:hover .bar{filter:brightness(1.12)}
.scroll{overflow-x:auto}
details{background:var(--surface);border:1px solid var(--line);border-radius:10px;margin-bottom:10px}
summary{cursor:pointer;padding:14px 18px;display:flex;gap:12px;align-items:center;flex-wrap:wrap;list-style:none}
summary::-webkit-details-marker{display:none}
summary .title{font-weight:600;flex:1 1 260px}
summary .amount{font-weight:650;font-variant-numeric:tabular-nums;white-space:nowrap}
.chip{font-size:11.5px;padding:2px 8px;border-radius:999px;background:var(--chip);color:var(--text);white-space:nowrap;border:1px solid var(--line)}
.chip.measured{border-color:var(--accent);color:var(--accent);background:transparent;font-weight:600}
.body{padding:0 18px 16px;border-top:1px solid var(--line)}
.body p{margin:12px 0}
.fix{border-left:3px solid var(--series);padding-left:12px}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.9em;background:var(--code);padding:1px 5px;border-radius:4px}
a{color:var(--series)}
.notes{color:var(--muted);font-size:13px}.notes li{margin:6px 0}
.legend{display:flex;gap:18px;flex-wrap:wrap;color:var(--muted);font-size:12.5px;margin:-4px 0 12px}
footer{margin-top:40px;color:var(--muted);font-size:12.5px}
"""


def _md_inline(text: str) -> str:
    """Escape, then turn `code` spans into <code>."""
    out, parts = [], e(text).split("`")
    for i, part in enumerate(parts):
        out.append(f"<code>{part}</code>" if i % 2 == 1 and i < len(parts) - 1 else part)
    return "".join(out)


def _link(url: str) -> str:
    if not url.startswith("https://github.com/"):
        return e(url)
    return f'<a href="{e(url, quote=True)}" rel="noopener noreferrer">{e(url.split("github.com/", 1)[1])}</a>'


def render_html(report: Report) -> str:
    h = report.history
    when = time.strftime("%d %b %Y", time.gmtime(report.generated_at))
    p: list[str] = []
    p.append(f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
             f'<meta name="viewport" content="width=device-width,initial-scale=1">'
             f"<title>Pare report · {e(report.repo)}</title><style>{CSS}</style></head><body><main>")
    window = f"last {report.window_days:.0f} days · " if h else ""
    p.append(f"<header><div><h1>CI spend report · {e(report.repo)}</h1>"
             f'<div class="sub">{window}generated {when} · GitHub list prices as of {PRICING_AS_OF}</div></div>'
             f'<div class="sub">Pare {__version__}</div></header>')

    if h:
        spend, measured, est = report.monthly_usd, report.measured_usd, report.estimated_usd
        pct = f"{measured / spend:.0%} of spend" if spend > 0 else "no spend in this window"
        basis = "at private-repository list prices" if report.public else "at list price"
        cov = report.coverage
        p.append('<section class="tiles">')
        p.append(f'<div class="card tile hero"><div class="label">CI spend, {basis}</div>'
                 f'<div class="value">{money(spend)} <small>/ month</small></div>'
                 f'<div class="foot">{report.monthly_minutes:,.0f} billed minutes · {cov["runs"]:,} runs read, '
                 f'{cov["sampled_runs"]} priced job by job</div></div>')
        p.append(f'<div class="card tile"><div class="label">Measured waste</div>'
                 f'<div class="value waste">{money(measured)} <small>/ month</small></div>'
                 f'<div class="foot">{pct}. Read straight from run history.</div></div>')
        p.append(f'<div class="card tile"><div class="label">Further estimate</div>'
                 f'<div class="value">{money(est)} <small>/ month</small></div>'
                 f'<div class="foot">Likely savings that rest on a stated assumption.</div></div>')
        p.append("</section>")

        rows = report.spend_rows
        if rows:
            top = max(r["monthly_usd"] for r in rows) or 1.0
            p.append('<h2>Spend by workflow</h2><div class="card scroll"><table><thead><tr><th>Workflow</th>'
                     '<th class="barcell"><span class="sub">Share of monthly spend</span></th><th class="num">$ / month</th>'
                     '<th class="num">Billed min</th><th class="num">Runs / month</th></tr></thead><tbody>')
            for r in rows[:25]:
                width = 100 * r["monthly_usd"] / top
                tip = f'{r["name"]}: {money(r["monthly_usd"])} a month, {r["monthly_minutes"]:,.0f} billed minutes'
                note = "" if r["confidence"] == "high" else f' · {r["confidence"]} confidence'
                p.append(f'<tr title="{e(tip, quote=True)}"><td><div class="wf">{e(r["name"])}</div>'
                         f'<div class="path">{e(r["path"])}{e(note)}</div></td>'
                         f'<td class="barcell"><div class="bar" style="width:{width:.1f}%"></div></td>'
                         f'<td class="num">{money(r["monthly_usd"])}</td><td class="num">{r["monthly_minutes"]:,.0f}</td>'
                         f'<td class="num">{r["runs_per_month"]:,.0f}</td></tr>')
            p.append("</tbody></table></div>")

    if report.findings:
        p.append(f"<h2>Findings ({len(report.findings)})</h2>")
        kinds = [k for k in KIND if any(f.kind == k for f in report.findings)]
        p.append('<div class="legend">' + "".join(
            f'<span><span class="chip {k}">{KIND[k]}</span> {KIND_HELP[k]}</span>' for k in kinds) + "</div>")
        for i, f in enumerate(report.findings):
            amount = f'<span class="amount">{money(f.monthly_usd)} / month</span>' if f.monthly_usd else ""
            where = e(f.workflow or report.repo) + (f":{f.line}" if f.line and f.workflow else "")
            job = f" · job <code>{e(f.job)}</code>" if f.job else ""
            p.append(f'<details{" open" if i == 0 else ""}><summary><span class="chip {f.kind}">{KIND[f.kind]}</span>'
                     f'<span class="title">{e(f.title)}</span>{amount}'
                     f'<span class="chip">{FIX_LABEL[f.fix]}</span></summary><div class="body">'
                     f'<p class="sub"><code>{where}</code>{job} · rule <code>{e(f.rule)}</code></p>'
                     f"<p>{_md_inline(f.detail)}</p><p class=\"fix\"><strong>Fix.</strong> {_md_inline(f.remedy)}</p>")
            if f.evidence:
                p.append('<p class="sub">Evidence: ' + " · ".join(_link(u) for u in f.evidence[:3]) + "</p>")
            p.append("</div></details>")
    elif report.workflows:
        p.append('<h2>Findings</h2><div class="card">No waste found in these workflows.</div>')

    step = next_step(report.public, sum(1 for f in report.findings if f.fix in ("auto", "review")))
    if step:
        text, url = step
        link = f' <a href="{e(url, quote=True)}">{e(link_text(url))}</a>' if url else ""
        p.append(f'<h2>Next step</h2><div class="card">{_md_inline(text)}{link}</div>')

    notes = list(report.notes) + [f"Could not parse {x}" for x in report.errors]
    if notes:
        p.append('<h2>Notes</h2><ul class="notes">' + "".join(f"<li>{_md_inline(n)}</li>" for n in notes) + "</ul>")
    p.append(f'<footer>Priced by <a href="{REPO}">Pare</a>, {CREDIT}. ')
    p.append("How the numbers are made: every run in the window is read from the GitHub API. A sample of runs "
             "per workflow is priced job by job (each job rounded up to a whole minute, at the runner's list rate); "
             "the rest are priced from their own wall-clock time at their workflow's sampled rate, then scaled to "
             "30 days. Measured waste counts only minutes that run history shows were thrown away.</footer>")
    p.append("</main></body></html>")
    return "".join(p)

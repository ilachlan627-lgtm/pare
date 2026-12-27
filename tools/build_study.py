"""Build the open-source CI bills write-up (docs/oss-ci-bills.html) from study scan results.

    python tools/build_study.py DATA_DIR [--out docs/oss-ci-bills.html]

DATA_DIR holds one `pare scan --format json` result per repository (the study-2026-12 branch's
`data/` folder). Every number on the page is computed here from those files.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from html import escape as e
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pare.plans import SITE  # noqa: E402
from site_beacon import BEACON  # noqa: E402

DATA_URL = "https://github.com/ilachlan627-lgtm/pare/tree/study-2026-12/data"

PATTERNS = [  # rule, how the page describes it
    ("missing-timeout", "jobs with no <code>timeout-minutes</code>, so a hung job bills toward GitHub's six-hour limit"),
    ("superseded-runs", "nothing cancels a pull request run when a newer commit replaces it"),
    ("duplicate-runs", "the same commit built twice, for <code>push</code> and for <code>pull_request</code>"),
    ("uncached-dependencies", "dependencies downloaded from scratch on every run"),
    ("expensive-os-on-prs", "macOS or Windows jobs on every pull request commit"),
    ("artifact-retention", "artifacts kept for the 90-day default"),
    ("stale-scheduled-runs", "scheduled runs re-testing a commit that hasn't changed"),
    ("rerun-tax", "minutes spent re-running failed workflows"),
]

ESTIMATES = [  # rule, label, the assumption the estimate rests on
    ("rerun-tax", "Re-running failed workflows",
     "assuming each earlier attempt cost what the final one did; re-running only the failed jobs costs less"),
    ("expensive-os-on-prs", "macOS and Windows jobs on every pull request commit",
     "the most that testing those systems only on the default branch could save; most projects would keep some of it"),
]


def money(n: float) -> str:
    return f"${n:,.2f}" if abs(n) < 1000 else f"${n:,.0f}"


def load(data_dir: Path) -> tuple[list[dict], list[str]]:
    rows, failed = [], []
    for path in sorted(data_dir.glob("*.json")):
        d = json.loads(path.read_text())
        if "error" in d or "spend" not in d:
            failed.append(d.get("repo", path.stem.replace("__", "/")))
            continue
        spend = d["spend"]
        findings = d.get("findings", [])
        measured = [f for f in findings if f["kind"] == "measured" and f.get("monthly_usd")]
        top = max(measured, key=lambda f: f["monthly_usd"], default=None)
        by_os = spend.get("by_os", {})
        total = spend.get("monthly_usd") or 0.0
        minutes = spend.get("monthly_minutes") or 0.0
        notes = d.get("notes", [])
        rows.append({
            "repo": d["repo"],
            "window": d.get("window_days") or 0,
            "runs": d.get("coverage", {}).get("runs", 0),
            "truncated": bool(d.get("coverage", {}).get("truncated")),
            "usd": total,
            "minutes": minutes,
            "priced": total > 0 or not minutes,
            "measured": d.get("savings", {}).get("measured_monthly_usd") or 0.0,
            "mac_win": (by_os.get("macos", 0) + by_os.get("windows", 0)) / total if total else 0.0,
            "top": top,
            "measured_findings": measured,
            "estimates": [f for f in findings if f["kind"] == "estimate" and f.get("monthly_usd")],
            "rules": {f["rule"] for f in findings},
            "rule_counts": {rule: sum(1 for f in findings if f["rule"] == rule) for rule in {f["rule"] for f in findings}},
            "unpriced_runners": any("runners GitHub does not bill" in n for n in notes),
            "version": (d.get("tool") or {}).get("version", "") if isinstance(d.get("tool"), dict) else "",
            "scanned": str(d.get("generated_at") or "")[:10],
        })
    rows.sort(key=lambda r: r["usd"], reverse=True)
    return rows, failed


def window_label(r: dict) -> str:
    w = r["window"]
    days = f"{w:.0f} days" if w >= 1.5 else ("1 day" if w >= 0.75 else f"{w * 24:.0f} hours")
    return days + (" (scaled)" if r["truncated"] else "")


def build(rows: list[dict], failed: list[str]) -> str:
    n = len(rows)
    priced = [r for r in rows if r["priced"]]
    unpriced = [r for r in rows if not r["priced"]]
    total = sum(r["usd"] for r in priced)
    measured = sum(r["measured"] for r in rows)
    median = statistics.median(r["usd"] for r in priced) if priced else 0.0
    biggest = priced[0] if priced else None
    scaled = sum(1 for r in rows if r["truncated"])
    counts = {rule: (text, sum(1 for r in rows if rule in r["rules"]), sum(r["rule_counts"].get(rule, 0) for r in rows))
              for rule, text in PATTERNS}
    ordered = sorted(PATTERNS, key=lambda p: counts[p[0]][1], reverse=True)
    heavy_os = sum(1 for r in priced if r["mac_win"] >= 0.5)
    superseded_share = (sum(f["monthly_usd"] for r in rows for f in r["measured_findings"] if f["rule"] == "superseded-runs")
                        / measured) if measured else 0.0
    # The date of the newest scan, so rebuilding the page later doesn't make the data look newer than it is.
    newest = max((r["scanned"] for r in rows if r["scanned"]), default="")
    when = time.strftime("%-d %B %Y", time.strptime(newest, "%Y-%m-%d") if newest else time.localtime())
    version = next((r["version"] for r in rows if r["version"]), "")

    if unpriced:
        names = ", ".join(f"<code>{e(r['repo'])}</code>" for r in unpriced)
        unpriced_note = (f" ({names} isn't priced: its jobs run on third-party and custom-named runners whose "
                         f"price Pare doesn't guess)" if len(unpriced) == 1 else
                         f" ({names} aren't priced: their jobs run on third-party and custom-named runners whose "
                         f"price Pare doesn't guess)")
    else:
        unpriced_note = ""
    if total and measured / total >= 0.01:
        proven = (f'Run history showed <span class="waste">{money(measured)} a month</span> of minutes that were '
                  f'thrown away outright ({measured / total:.1%} of the total).')
    else:
        nearly = ", nearly all of it runs that kept going after a newer commit replaced them" if superseded_share >= 0.9 else ""
        proven = (f'Run history proved only <span class="waste">{money(measured)} a month</span> of minutes thrown away '
                  f'outright{nearly}. That is a floor: busy projects were read over short windows, often a single day, '
                  f'and Pare only counts minutes it can point to a run for.')
    sup_text, sup_repos, sup_wf = counts["superseded-runs"]
    to_text, to_repos, to_wf = counts["missing-timeout"]
    structural = (f"The exposure is wider than the waste. In {sup_repos} of {n} repositories at least one workflow lets "
                  f"a pull request run keep going after a newer commit replaces it ({sup_wf} workflows in all), and "
                  f"{to_repos} of {n} have jobs with no <code>timeout-minutes</code> ({to_wf} workflows), so one hung "
                  f"job bills for up to six hours.")

    p: list[str] = []
    p.append(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>What {n} open-source projects' CI would cost · Pare</title>
<meta name="description" content="We priced the GitHub Actions run history of {n} companies' open-source repositories at private-repository list prices, and counted the patterns that waste it.">
<meta property="og:type" content="article">
<meta property="og:title" content="What {n} open-source projects' CI would cost on GitHub Actions">
<meta property="og:description" content="{money(total)} a month combined at list price. The patterns that waste it, counted across {n} repositories.">
<meta property="og:image" content="{SITE}og-study.png">
<meta name="twitter:card" content="summary_large_image">
<link rel="canonical" href="{SITE}oss-ci-bills.html">
<style>
:root{{color-scheme:light;--paper:#f4f1ea;--card:#fffdf8;--ink:#1b1a17;--muted:#6b675e;--rule:#d9d4c7;--waste:#b3261e;--link:#1d4ed8;--code:#ebe7dc}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--paper);color:var(--ink);font-family:Charter,Georgia,serif;font-size:18px;line-height:1.6}}
main{{max-width:880px;margin:0 auto;padding:32px 20px 64px}}
nav{{display:flex;justify-content:space-between;font-size:14px;margin-bottom:28px}}
nav a,a{{color:var(--link)}}
.brand{{font-family:ui-monospace,Menlo,monospace;font-weight:700;color:var(--ink);text-decoration:none}}
h1{{font-size:clamp(30px,4.6vw,44px);line-height:1.12;margin:0 0 14px;letter-spacing:-.01em}}
h2{{font-size:24px;margin:40px 0 10px}}
.lede{{font-size:20px;color:var(--muted);margin:0 0 8px}}
.meta{{font-size:14px;color:var(--muted)}}
code{{font-family:ui-monospace,Menlo,monospace;font-size:.86em;background:var(--code);padding:1px 5px;border-radius:4px}}
.card{{background:var(--card);border:1px solid var(--rule);border-radius:10px;padding:4px 0;overflow-x:auto}}
table{{border-collapse:collapse;width:100%;font-size:14.5px}}
th,td{{text-align:left;padding:8px 12px;border-bottom:1px solid var(--rule);vertical-align:top}}
th{{font-family:ui-monospace,Menlo,monospace;font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);font-weight:600}}
td.num,th.num{{text-align:right;font-variant-numeric:tabular-nums}}
td.num{{white-space:nowrap}}
tr:last-child td{{border-bottom:0}}
.waste{{color:var(--waste);font-weight:700}}
.small{{font-size:13px;color:var(--muted)}}
td.small{{white-space:nowrap}}
ul.patterns li{{margin:6px 0}}
.cmd{{background:var(--ink);color:var(--paper);font-family:ui-monospace,Menlo,monospace;font-size:14px;padding:12px 16px;border-radius:6px;overflow-x:auto;white-space:pre}}
footer{{margin-top:48px;font-size:13px;color:var(--muted)}}
</style></head><body><main>
<nav><a class="brand" href="./">pare</a><span><a href="./#pricing">Pricing</a> · <a href="https://github.com/ilachlan627-lgtm/pare">GitHub</a></span></nav>
<h1>What {n} open-source projects' CI would cost on GitHub Actions</h1>
<p class="lede">We ran Pare on the public repositories of {n} companies that build on GitHub Actions, priced
their recent run history at private-repository list prices, and counted the patterns that waste minutes.</p>
<p class="meta">{when} · Pare {e(version)} · data and method below</p>
""")
    if biggest:
        p.append(f"""<h2>The short version</h2>
<p>Run in a private repository at GitHub's list prices, the CI behind {len(priced)} of these projects would cost about
<b>{money(total)} a month</b> combined{unpriced_note}. The median project would pay <b>{money(median)}</b>; the largest,
<code>{e(biggest["repo"])}</code>, about <b>{money(biggest["usd"])}</b>.</p>
<p>{proven}</p>
<p>{structural}</p>
<p>Public repositories don't pay for GitHub's standard runners, so most of this is never billed (larger runners,
which some of these projects use, are billed everywhere). The point is the shape: the same workflows in a private
repository would pay all of it.</p>
""")
    p.append(f"""<h2>The bills</h2>
<p>Each project's CI for a month at GitHub's list prices, with the share of that cost spent on macOS and Windows
runners.</p>
<div class="card"><table>
<thead><tr><th>Repository</th><th class="num">Per month</th><th class="num">Minutes a month</th>
<th class="num">Measured waste</th><th class="num">macOS + Windows</th><th>History read</th></tr></thead><tbody>""")
    for r in rows:
        bill = money(r["usd"]) if r["priced"] else '<span class="small">not priced</span>'
        share = f'{r["mac_win"]:.0%}' if r["priced"] else "–"
        p.append(f'<tr><td><a href="https://github.com/{e(r["repo"])}/actions">{e(r["repo"])}</a></td>'
                 f'<td class="num">{bill}</td><td class="num">{r["minutes"]:,.0f}</td>'
                 f'<td class="num{" waste" if r["measured"] else ""}">{money(r["measured"])}</td>'
                 f'<td class="num">{share}</td>'
                 f'<td class="small">{r["runs"]:,} runs over {window_label(r)}</td></tr>')
    p.append("</tbody></table></div>")
    p.append(f'<p class="small">"Scaled" means the repository ran more than 1,500 workflow runs in the window '
             f"we read, so we read the most recent 1,500 and scaled them to 30 days ({scaled} of {n} "
             "repositories). Busy projects are therefore estimates from a short, recent slice.</p>")

    p.append("<h2>The patterns</h2><p>How many of the repositories have each pattern somewhere in their workflows "
             "(measured, estimated or with no dollars attached in this window):</p><ul class=\"patterns\">")
    for rule, _ in ordered:
        text, c, w = counts[rule]
        if c:
            p.append(f"<li><b>{c} of {n}</b> repositories ({w} workflow{'s' if w != 1 else ''}): {text}.</li>")
    p.append("</ul>")
    if heavy_os:
        p.append(f"<p>In {heavy_os} of {len(priced)} priced repositories, macOS and Windows jobs make up at least half of "
                 "the list-price cost. A macOS minute costs about ten times a Linux minute, so where those jobs run (every "
                 "pull request commit, or only the default branch) moves the bill more than anything else.</p>")

    tops = sorted((r for r in rows if r["top"]), key=lambda r: r["top"]["monthly_usd"], reverse=True)[:8]
    if tops:
        p.append("<h2>Biggest measured items</h2><p>Each of these is a run (or several) that history shows kept billing "
                 "after its result stopped mattering. The scan links every one.</p><div class=\"card\"><table><thead><tr>"
                 "<th>Repository</th><th>Finding</th><th class=\"num\">Per month</th></tr></thead><tbody>")
        for r in tops:
            f = r["top"]
            p.append(f'<tr><td>{e(r["repo"])}</td><td>{e(f["title"])}<br><span class="small">{e(f.get("workflow") or "")}</span></td>'
                     f'<td class="num waste">{money(f["monthly_usd"])}</td></tr>')
        p.append("</tbody></table></div>")

    est_lines = []
    for rule, label, assumption in ESTIMATES:
        items = [(r, f) for r in rows for f in r["estimates"] if f["rule"] == rule]
        if items:
            usd = sum(f["monthly_usd"] for _, f in items)
            repos = len({r["repo"] for r, _ in items})
            est_lines.append(f"<li><b>{label}:</b> about {money(usd)} a month in the {repos} repositories where run "
                             f"history puts a price on it, {assumption}.</li>")
    if est_lines:
        p.append("<h2>What the estimates add</h2><p>Some waste can't be proved run by run, so Pare estimates it and "
                 "states the assumption each time:</p><ul class=\"patterns\">" + "".join(est_lines) + "</ul>")

    third = sum(1 for r in rows if r["unpriced_runners"])
    p.append(f"""<h2>How the numbers were made</h2>
<ul>
<li>For each repository Pare read up to 1,500 of the most recent workflow runs from the last 30 days, priced 80 of them
job by job (each job rounded up to a whole minute at its runner's list rate) and priced the rest from their own
duration at their workflow's sampled rate, then scaled to 30 days.</li>
<li>Rates are GitHub's published per-minute list prices (Linux $0.006, Windows $0.010, macOS $0.062 for standard
runners, more for larger runners). Public repositories don't pay for standard runners; larger runners are billed
everywhere.</li>
<li>Runners Pare can't price (third-party services, self-hosted machines, custom-named runners) are counted in minutes
but priced at $0{f". {third} of the {n} projects run some jobs on them, so their totals lean low" if third else ""}.</li>
<li><b>Measured waste</b> counts only minutes that run history shows were thrown away: a run that kept going after
a newer commit replaced it, the same commit built twice, a job that hung far past anything a successful run needed.
Nothing is extrapolated from YAML alone.</li>
<li>Artifact storage is left out. The Pare version used here scaled storage by every artifact GitHub lists,
including expired ones, which overstates busy repositories; that was fixed after the study ran.</li>
<li>The study ran in December 2026 with Pare's default rules. Each project's raw results are published
<a href="{DATA_URL}">as JSON</a>{f"; {len(failed)} repositories could not be scanned and are left out" if failed else ""}.</li>
</ul>

<h2>Price your own</h2>
<p>The scan is free and runs on your machine with a read-only token:</p>
<div class="cmd">pipx install pare-ci
pare scan your-org/your-repo</div>
<p>Or add it to a workflow with <code>uses: ilachlan627-lgtm/pare@v1</code>. It lists each wasted minute with the run that
proves it, and writes the patch. Fixes are free on public repositories; on private ones they're part of
<a href="./#pricing">every paid plan</a>, from $30 a month.</p>
<p class="small">Guides: <a href="cancel-superseded-runs.html">cancel superseded runs without breaking <code>main</code></a> ·
<a href="github-actions-timeouts.html">what a hung job costs</a> · <a href="github-actions-macos-cost.html">what macOS and Windows minutes cost</a> ·
<a href="github-actions-cost-calculator.html">GitHub Actions cost calculator</a>.</p>
<p class="small">Maintainers of any project here: if a number looks wrong, email the address on the
<a href="./">Pare website</a> and it'll be corrected.</p>
<footer>Pare · prices as published by GitHub · not affiliated with GitHub or any project listed.</footer>
</main>{BEACON}</body></html>
""")
    return "".join(p)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("data", type=Path)
    ap.add_argument("--out", type=Path, default=Path("docs/oss-ci-bills.html"))
    args = ap.parse_args()
    rows, failed = load(args.data)
    if not rows:
        raise SystemExit("no usable results")
    args.out.write_text(build(rows, failed), encoding="utf-8")
    print(f"wrote {args.out}: {len(rows)} repositories, {len(failed)} failed")


if __name__ == "__main__":
    main()

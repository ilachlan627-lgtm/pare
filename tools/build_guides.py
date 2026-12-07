"""Build the guide pages on the website from Pare's own price table.

    python tools/build_guides.py          # write the pages into docs/
    python tools/build_guides.py --check  # exit 1 if a committed page is out of date

Every price on these pages comes from `pare.pricing`, so when a rate changes there, re-run this
and the calculator, the timeout table and the price list all follow. `tests/test_site.py` fails
if the committed pages don't match what this script builds.
"""

from __future__ import annotations

import argparse
import json
import sys
from html import escape as e
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pare.pricing import PRICING_AS_OF, RATES  # noqa: E402
from site_beacon import BEACON  # noqa: E402

SITE = "https://ilachlan627-lgtm.github.io/pare/"
REPO = "https://github.com/ilachlan627-lgtm/pare"
STUDY = "oss-ci-bills.html"
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
AS_OF = "{d} {m} {y}".format(d=int(PRICING_AS_OF[8:10]), m=MONTHS[int(PRICING_AS_OF[5:7]) - 1], y=PRICING_AS_OF[:4])
HANG = 360  # GitHub's default job timeout, in minutes


def label(sku: str) -> str:
    named = {
        "linux-slim": "Linux 1-core (ubuntu-slim)",
        "linux": "Linux 2-core (ubuntu-latest)",
        "linux-arm": "Linux arm64 2-core",
        "windows": "Windows 2-core (windows-latest)",
        "windows-arm": "Windows arm64 2-core",
        "macos": "macOS (macos-latest)",
        "macos-large": "macOS large, 12-core",
        "macos-xlarge": "macOS xlarge, M2 Pro",
    }
    if sku in named:
        return named[sku]
    os_, cores, *rest = sku.split("-")
    return f"{'Linux' if os_ == 'linux' else 'Windows'}{' arm64' if rest[-1:] == ['arm'] else ''} {cores}-core"


def ordered() -> list[tuple[str, str, float]]:
    """Standard runners first, then larger runners by OS, architecture and size."""
    standard = ["linux-slim", "linux", "linux-arm", "windows", "windows-arm", "macos"]
    def key(sku: str) -> tuple:
        if sku in standard:
            return (0, standard.index(sku), 0)
        if sku.startswith("macos"):
            return (3, 0, RATES[sku])
        os_, cores, *rest = sku.split("-")
        return (1 if os_ == "linux" else 2, 1 if rest[-1:] == ["arm"] else 0, int(cores))
    return [(sku, label(sku), RATES[sku]) for sku in sorted(RATES, key=key)]


def per_min(rate: float) -> str:
    return f"${rate:.3f}"


def usd(n: float) -> str:
    return f"${n:,.2f}"


CSS = """:root{color-scheme:light;--paper:#f4f1ea;--card:#fffdf8;--ink:#1b1a17;--muted:#6b675e;--rule:#d9d4c7;--waste:#b3261e;--link:#1d4ed8;--code:#ebe7dc}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font-family:Charter,Georgia,serif;font-size:18px;line-height:1.6}
main{max-width:820px;margin:0 auto;padding:32px 20px 64px}
nav{display:flex;justify-content:space-between;gap:16px;font-size:14px;margin-bottom:28px}
nav a,a{color:var(--link)}
.brand{font-family:ui-monospace,Menlo,monospace;font-weight:700;color:var(--ink);text-decoration:none}
h1{font-size:clamp(30px,4.6vw,42px);line-height:1.12;margin:0 0 14px;letter-spacing:-.01em}
h2{font-size:24px;margin:40px 0 10px}
.lede{font-size:20px;color:var(--muted);margin:0 0 8px}
.meta{font-size:14px;color:var(--muted)}
code{font-family:ui-monospace,Menlo,monospace;font-size:.86em;background:var(--code);padding:1px 5px;border-radius:4px}
pre,.cmd{background:var(--ink);color:var(--paper);font-family:ui-monospace,Menlo,monospace;font-size:14px;line-height:1.55;padding:12px 16px;border-radius:6px;overflow-x:auto;white-space:pre}
pre code{background:none;padding:0;font-size:inherit;color:inherit}
.card{background:var(--card);border:1px solid var(--rule);border-radius:10px;padding:4px 0;overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:15px}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--rule);vertical-align:top}
th{font-family:ui-monospace,Menlo,monospace;font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);font-weight:600}
td.num,th.num{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
tr:last-child td{border-bottom:0}
.waste{color:var(--waste);font-weight:700}
.small{font-size:14px;color:var(--muted)}
li{margin:6px 0}
.calc{background:var(--card);border:1px solid var(--rule);border-radius:10px;padding:16px 18px;margin:14px 0}
.calc .row{display:grid;grid-template-columns:1fr 150px 110px 34px;gap:10px;align-items:center;margin:8px 0}
.calc select,.calc input{font:inherit;font-size:15px;padding:6px 8px;border:1px solid var(--rule);border-radius:6px;background:#fff;color:var(--ink);width:100%}
.calc .out{text-align:right;font-variant-numeric:tabular-nums}
.calc button{font:inherit;font-size:14px;border:1px solid var(--rule);background:#fff;border-radius:6px;padding:6px 10px;cursor:pointer}
.calc .row button{justify-self:end;width:34px;padding:6px 0}
.calc .total{display:flex;justify-content:space-between;border-top:1px solid var(--rule);margin-top:12px;padding-top:12px;font-weight:700;font-size:20px}
.calc label{font-size:15px}
.calc .pair{display:grid;grid-template-columns:1fr 150px;gap:10px;align-items:center;margin:8px 0}
@media (max-width:560px){.calc .row{grid-template-columns:1fr 1fr}.calc .row .out{grid-column:1}.calc .pair{grid-template-columns:1fr}}
footer{margin-top:48px;font-size:13px;color:var(--muted)}"""


def page(slug: str, title: str, description: str, body: str, script: str = "") -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)} · Pare</title>
<meta name="description" content="{e(description)}">
<meta property="og:type" content="article">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(description)}">
<meta property="og:image" content="{SITE}og.png">
<meta name="twitter:card" content="summary_large_image">
<link rel="canonical" href="{SITE}{slug}">
<style>
{CSS}
</style></head><body><main>
<nav><a class="brand" href="./">pare</a><span><a href="github-actions-cost-calculator.html">Cost calculator</a> · <a href="./#pricing">Pricing</a> · <a href="{REPO}">GitHub</a></span></nav>
{body}
<h2>Find out what it costs you</h2>
<p>Pare reads your repository's real run history, prices every job at GitHub's list rates, and lists the waste with links to the runs that prove it. The scan is free and runs on your machine with a read-only token:</p>
<div class="cmd">pipx install pare-ci
pare scan your-org/your-repo</div>
<p><code>pare fix</code> then writes the patch, leaving your comments and formatting alone. Previews are free, and so is applying fixes on public repositories; on private ones it's part of <a href="./#pricing">every paid plan</a>, from $30 a month.</p>
<p class="small">More: <a href="cancel-superseded-runs.html">Cancel superseded runs</a> · <a href="github-actions-timeouts.html">What a hung job costs</a> · <a href="github-actions-macos-cost.html">macOS and Windows minutes</a> · <a href="github-actions-cost-calculator.html">Cost calculator</a> · <a href="{STUDY}">What 30 open-source projects' CI would cost</a></p>
<footer>Pare · prices as published by GitHub on {AS_OF} · not affiliated with GitHub.</footer>
</main>{script}{BEACON}</body></html>
"""


def superseded() -> str:
    body = f"""<h1>Stop paying for GitHub Actions runs nobody will read</h1>
<p class="lede">Every push to a pull request starts a fresh run. GitHub lets the previous one carry on to the end, and bills every minute of it. Four lines of YAML stop that. Here they are, and the two ways the usual version goes wrong.</p>
<p class="meta">December 2026</p>

<h2>The block</h2>
<p>Put this at the top level of the workflow file, next to <code>on:</code> and <code>jobs:</code>:</p>
<pre><code>concurrency:
  group: ${{{{ github.workflow }}}}-${{{{ github.event.pull_request.number || github.run_id }}}}
  cancel-in-progress: ${{{{ github.event_name == 'pull_request' }}}}</code></pre>
<ul>
<li><code>github.workflow</code> keeps workflows out of each other's way: a new lint run never cancels a test run.</li>
<li>On pull request events, <code>github.event.pull_request.number</code> puts every run of one pull request in the same group, so the newest push cancels the run before it.</li>
<li>Every other event (pushes to <code>main</code>, tags, schedules, manual runs, merge queues) has no pull request number and falls through to <code>github.run_id</code>, which no other run has. Those runs share a group with nothing, so nothing cancels them and nothing makes them wait.</li>
<li><code>cancel-in-progress</code> is true only for pull requests. With the group above that is belt and braces: only pull request runs are ever cancelled.</li>
</ul>

<h2>What leaving it out costs</h2>
<p>In December 2026 we scanned 30 companies' open-source repositories. In 29 of them, at least one workflow lets a pull request run keep going after a newer commit replaces it: 231 workflows in all (<a href="{STUDY}">the study</a>). In <code>pydantic/pydantic</code>, run history showed 16 runs in 15 days that kept going after a newer commit, 1,881 minutes in all. At private-repository list prices that is about $77 a month, mostly macOS and Windows minutes. Public repositories don't pay for standard runners, so pydantic isn't billed for it; a private repository with the same workflow would be.</p>

<h2>The version most people copy, and why it bites</h2>
<p>The block you will find most often groups runs by branch:</p>
<pre><code>concurrency:
  group: ${{{{ github.workflow }}}}-${{{{ github.ref }}}}
  cancel-in-progress: true</code></pre>
<p>On a pull request that works. On your default branch it causes two problems:</p>
<ol>
<li><b>It cancels pushes to <code>main</code>.</b> A merge that lands while the previous merge's run is still going cancels that run. The earlier commit never finishes its checks, and a deploy in that run stops halfway.</li>
<li><b>A shared group queues and drops runs even when nothing is cancelled.</b> Setting <code>cancel-in-progress</code> to false for <code>main</code> isn't enough. GitHub allows one running and one pending run per group: a new run waits for the running one to finish, and when another arrives, the waiting run is cancelled before it starts. Merge three pull requests in quick succession and the middle commit is never tested on <code>main</code>.</li>
</ol>
<p>Giving every run that shouldn't be cancelled a group of its own, with <code>github.run_id</code>, avoids both.</p>

<h2>Three more things to check</h2>
<ul>
<li><b>Reusable workflows.</b> Inside a workflow called with <code>workflow_call</code>, <code>github.workflow</code> and <code>github.run_id</code> are the caller's. A workflow-level <code>concurrency</code> block in the called workflow that builds the same group as its caller collides with it, and GitHub cancels the run to break the deadlock. Put the block in the caller, or give the called workflow's group a prefix of its own.</li>
<li><b>Deployments.</b> Don't let a cancellation stop a deploy halfway. Keep deploy jobs on events that are never cancelled, such as pushes to <code>main</code> and tags, or give the deploy job its own job-level group with <code>cancel-in-progress: false</code>.</li>
<li><b><code>pull_request_target</code>.</b> Those runs have a pull request number too, so they share the pull request's group, but the condition above never cancels them. Add <code>|| github.event_name == 'pull_request_target'</code> to it if you want it to.</li>
</ul>
"""
    return page("cancel-superseded-runs.html", "Cancel superseded GitHub Actions runs without breaking main",
                "Every push to a pull request starts a new run while the old one keeps billing. The concurrency block "
                "that stops it, and how to keep it from cancelling or queueing your main-branch builds.", body)


def timeouts() -> str:
    rows = [(lbl, rate) for sku, lbl, rate in ordered()
            if sku in ("linux", "linux-arm", "windows", "macos", "macos-large", "macos-xlarge",
                       "linux-16-core", "linux-64-core", "windows-16-core")]
    table = "".join(f'<tr><td>{e(lbl)}</td><td class="num">{per_min(rate)}</td>'
                    f'<td class="num">{usd(rate * HANG)}</td></tr>' for lbl, rate in rows)
    mac = RATES["macos"] * HANG
    body = f"""<h1>What a hung GitHub Actions job costs you</h1>
<p class="lede">A job without <code>timeout-minutes</code> can run for six hours before GitHub stops it. If a test hangs or a network call never returns, you pay for all six. One line per job prevents it.</p>
<p class="meta">December 2026</p>

<h2>The default</h2>
<p>A job on a GitHub-hosted runner stops after {HANG} minutes unless you set <code>timeout-minutes</code>, and GitHub bills every minute a job runs, rounded up to a whole minute per job. A job that normally takes eight minutes and hangs once bills {HANG} minutes.</p>

<h2>One hung job, by runner</h2>
<div class="card"><table>
<thead><tr><th>Runner</th><th class="num">Per minute</th><th class="num">One {HANG}-minute hang</th></tr></thead>
<tbody>{table}</tbody></table></div>
<p class="small">GitHub's list prices on {AS_OF}. Public repositories don't pay for standard runners; larger runners are billed in public repositories too. <a href="github-actions-cost-calculator.html">Every runner's price</a>.</p>
<p>A matrix multiplies it. When one cause hangs every leg, such as a package registry or a test service that stops answering, a 12-leg macOS matrix bills 12 × {usd(mac)} = <span class="waste">{usd(12 * mac)}</span> for a single push.</p>

<h2>How common it is</h2>
<p>In our December 2026 scan of 30 companies' open-source repositories, 29 had jobs with no <code>timeout-minutes</code>, in 819 workflows (<a href="{STUDY}">the study</a>).</p>

<h2>Picking a limit</h2>
<p>Too tight and you fail runs that would have passed; too loose and a hang still bills for hours. A rule that works: twice the slowest successful run of that job in the last month, and never less than 10 minutes.</p>
<pre><code>jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 20      # slowest success last month: 9 minutes
    steps:
      - run: npm ci
      - run: npm test
        timeout-minutes: 15  # a step can have its own limit too</code></pre>
<p>Past durations are in the Actions tab of each run, or let <code>pare fix</code> work them out: it learns each job's limit from your run history and only writes limits that no past successful run would have hit.</p>

<h2>Where a timeout can't go</h2>
<ul>
<li><b>Jobs that call a reusable workflow</b> (<code>uses:</code> at the job level) don't accept <code>timeout-minutes</code>. Set it on the jobs inside the called workflow.</li>
<li><b>Self-hosted runners</b> have the same {HANG}-minute default, but GitHub doesn't bill for them: a hang there costs you the machine's time instead.</li>
</ul>
"""
    return page("github-actions-timeouts.html", "GitHub Actions timeout-minutes: what the six-hour default costs",
                f"A job with no timeout-minutes runs for up to {HANG} minutes before GitHub stops it. What one hung "
                "job costs on each runner, how to pick a limit, and where a timeout can't go.", body)


def calculator() -> str:
    runners = ordered()
    data = json.dumps([[sku, lbl, rate] for sku, lbl, rate in runners], separators=(",", ":"))
    table = "".join(f'<tr><td>{e(lbl)}</td><td class="num">{per_min(rate)}</td>'
                    f'<td class="num">{usd(rate * 1000)}</td></tr>' for _, lbl, rate in runners)
    body = f"""<h1>GitHub Actions cost calculator</h1>
<p class="lede">What your GitHub Actions minutes cost at GitHub's list prices, runner by runner, and what common waste adds on top.</p>
<p class="meta">Prices as published by GitHub on {AS_OF}</p>

<h2>Your minutes</h2>
<div class="calc" id="calc">
  <div id="rows"></div>
  <button type="button" id="add">Add a runner</button>
  <div class="total"><span>Per month at list price</span><span id="total">$0.00</span></div>
</div>
<p class="small">Before your plan's included minutes and any discount. Public repositories don't pay for standard runners; larger runners are billed in public repositories too.</p>

<h2>What waste adds</h2>
<div class="calc">
  <div class="pair"><label for="pr">Share of these minutes spent on pull requests (%)</label><input id="pr" type="number" min="0" max="100" step="5" value="60"></div>
  <div class="pair"><label for="sup">Share of pull request minutes billed after a newer push replaced the run (%)</label><input id="sup" type="number" min="0" max="100" step="1" value="5"></div>
  <div class="pair"><label for="hung">Jobs a month that hang until GitHub's {HANG}-minute limit</label><input id="hung" type="number" min="0" step="1" value="2"></div>
  <div class="pair"><label for="hungon">Runner those jobs hang on</label><select id="hungon"></select></div>
  <div class="total"><span>Waste per month</span><span id="waste" class="waste">$0.00</span></div>
  <p class="small" id="year"></p>
</div>
<p>These figures are guesses you type in. <a href="cancel-superseded-runs.html">Cancelling superseded runs</a> and <a href="github-actions-timeouts.html">setting timeouts</a> remove most of them, and Pare measures your real ones from your run history.</p>

<h2>Every runner's price</h2>
<div class="card"><table>
<thead><tr><th>Runner</th><th class="num">Per minute</th><th class="num">Per 1,000 minutes</th></tr></thead>
<tbody>{table}</tbody></table></div>
<p class="small">GitHub rounds each job up to a whole minute. Self-hosted runners aren't billed by GitHub. Prices from GitHub's <a href="https://docs.github.com/en/billing/reference/actions-runner-pricing">runner pricing reference</a>.</p>
"""
    script = """
<script type="application/json" id="rates">""" + data + """</script>
<script>
(function () {
  var RATES = JSON.parse(document.getElementById("rates").textContent);
  var rate = {}; RATES.forEach(function (r) { rate[r[0]] = r[2]; });
  var rows = document.getElementById("rows");
  function money(n) { return "$" + n.toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2}); }
  function options(selected) {
    return RATES.map(function (r) {
      return '<option value="' + r[0] + '"' + (r[0] === selected ? " selected" : "") + ">" + r[1] + "</option>";
    }).join("");
  }
  function addRow(sku, minutes) {
    var row = document.createElement("div");
    row.className = "row";
    row.innerHTML = '<select aria-label="Runner">' + options(sku) + "</select>" +
      '<input type="number" min="0" step="100" aria-label="Minutes a month" value="' + minutes + '">' +
      '<span class="out"></span><button type="button" aria-label="Remove">×</button>';
    row.querySelector("button").onclick = function () { row.remove(); update(); };
    row.querySelector("select").onchange = update;
    row.querySelector("input").oninput = update;
    rows.appendChild(row);
  }
  function num(id) { var v = parseFloat(document.getElementById(id).value); return isFinite(v) && v > 0 ? v : 0; }
  function update() {
    var total = 0;
    [].forEach.call(rows.children, function (row) {
      var m = parseFloat(row.querySelector("input").value);
      var cost = (isFinite(m) && m > 0 ? m : 0) * rate[row.querySelector("select").value];
      row.querySelector(".out").textContent = money(cost);
      total += cost;
    });
    document.getElementById("total").textContent = money(total);
    var waste = total * Math.min(num("pr"), 100) / 100 * Math.min(num("sup"), 100) / 100 +
      Math.floor(num("hung")) * """ + str(HANG) + """ * rate[document.getElementById("hungon").value];
    document.getElementById("waste").textContent = money(waste);
    document.getElementById("year").textContent = waste ? money(waste * 12) + " a year." : "";
  }
  document.getElementById("hungon").innerHTML = options("macos");
  ["pr", "sup", "hung"].forEach(function (id) { document.getElementById(id).oninput = update; });
  document.getElementById("hungon").onchange = update;
  document.getElementById("add").onclick = function () { addRow("linux", 0); update(); };
  addRow("linux", 30000); addRow("windows", 3000); addRow("macos", 2000);
  update();
})();
</script>"""
    return page("github-actions-cost-calculator.html", "GitHub Actions cost calculator: every runner's price per minute",
                f"Work out what your GitHub Actions minutes cost at GitHub's list prices ({AS_OF}), runner by runner, "
                "and what superseded runs and hung jobs add.", body, script)


def macos() -> str:
    lin, win, mac = RATES["linux"], RATES["windows"], RATES["macos"]
    mins = 10                # one test job of this length on each system
    prs, merges = 600, 150   # pushes to pull requests and merges to main in a month
    run = (lin + win + mac) * mins
    before = (prs + merges) * run
    after = prs * lin * mins + merges * run
    rows = "".join(f'<tr><td>{e(label(sku))}</td><td class="num">{per_min(RATES[sku])}</td>'
                   f'<td class="num">{usd(RATES[sku] * mins)}</td></tr>' for sku in ("linux", "windows", "macos"))
    body = f"""<h1>macOS minutes cost {mac / lin:.0f}× Linux. Spend them where they catch something.</h1>
<p class="lede">GitHub bills a macOS runner at {per_min(mac)} a minute and Linux at {per_min(lin)}. Test on macOS and Windows at every push to every pull request and they can be most of the bill while running a minority of the minutes. Here is how to keep the coverage and drop most of the cost.</p>
<p class="meta">December 2026</p>

<h2>The arithmetic</h2>
<div class="card"><table>
<thead><tr><th>Runner</th><th class="num">Per minute</th><th class="num">A {mins}-minute job</th></tr></thead>
<tbody>{rows}</tbody></table></div>
<p class="small">GitHub's list prices on {AS_OF}. Public repositories don't pay for standard runners. <a href="github-actions-cost-calculator.html">Every runner's price</a>.</p>
<p>Run a {mins}-minute test job on each of the three and the run costs {usd(run)}: macOS and Windows are two thirds of the minutes and {(win + mac) / (lin + win + mac):.0%} of the money.</p>
<p>Say a team pushes {prs} commits to pull requests in a month and merges {merges}. With all three systems on every push, that is {prs + merges} × {usd(run)} = {usd(before)}. Test pull requests on Linux and run all three on <code>main</code>: {prs} × {usd(lin * mins)} + {merges} × {usd(run)} = {usd(after)}, which is <span class="waste">{usd(before - after)} a month less</span>. Every merged commit is still tested on every system. The price is that a macOS-only failure turns up after the merge instead of before it. A merge queue removes that, and a label lets a reviewer ask for the full set on a change that looks risky.</p>

<h2>What we found in 30 projects</h2>
<p>In our December 2026 scan of 30 companies' open-source repositories, macOS and Windows jobs were at least half the list-price cost in 4 of the 29 we could price (<a href="{STUDY}">the study</a>). In <code>pydantic/pydantic</code>'s main CI workflow they were 47% of the minutes and 85% of the cost; in <code>denoland/deno</code>'s, 63% of the minutes and 91% of the cost. At private-repository list prices, Pare puts the most that taking them off pull requests could save at about $1,264 a month for pydantic and $1,068 for deno. Both repositories are public, so neither pays for standard runners, and much of that testing is there for good reason: cross-platform code breaks one system at a time.</p>

<h2>Option 1: a job of its own, with a condition</h2>
<p>If macOS (or Windows) has a job of its own, an <code>if</code> on the job skips it on pull requests unless someone asks for it:</p>
<pre><code>on:
  push:
    branches: [main]
  pull_request:
    types: [opened, synchronize, reopened, labeled]

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - run: make test
  test-macos:
    if: >-
      github.event_name != 'pull_request' ||
      contains(github.event.pull_request.labels.*.name, 'full-ci')
    runs-on: macos-latest
    steps:
      - uses: actions/checkout@v7
      - run: make test</code></pre>
<ul>
<li>Pushes to <code>main</code> run it, and so does any pull request with the <code>full-ci</code> label.</li>
<li><code>labeled</code> is in the activity types so that adding the label starts a run straight away; by default only <code>opened</code>, <code>synchronize</code> and <code>reopened</code> do. Adding any label starts a run, so pair this with the <a href="cancel-superseded-runs.html">concurrency block</a> that cancels the run it replaces.</li>
<li>GitHub reports a job skipped by its <code>if</code> as a success, so this works even when <code>test-macos</code> is a required status check.</li>
</ul>

<h2>Option 2: a matrix that depends on the event</h2>
<p>If macOS and Windows are legs of one matrix, a job-level <code>if</code> can't single them out, because the <code>matrix</code> context isn't available to it. A step-level <code>if</code> can see the matrix, but the job has already started a macOS machine by then and bills at least a minute for it. Build the list of systems from the event instead:</p>
<pre><code>jobs:
  test:
    strategy:
      matrix:
        os: >-
          ${{{{ fromJSON(github.event_name == 'pull_request'
          &amp;&amp; '["ubuntu-latest"]'
          || '["ubuntu-latest", "macos-latest", "windows-latest"]') }}}}
    runs-on: ${{{{ matrix.os }}}}
    steps:
      - uses: actions/checkout@v7
      - run: make test</code></pre>
<p>One catch: a leg that isn't created never reports a status. If <code>test (macos-latest)</code> is a required status check, a pull request waits for it and can't merge. Use the first option for jobs that are required checks.</p>

<h2>With a merge queue, test every system before the merge</h2>
<p>If you use GitHub's merge queue, add <code>merge_group:</code> under <code>on:</code>. Both options run the full set on every event that isn't a pull request, so each change is then tested on every system before it reaches <code>main</code>: once, in the queue, instead of at every push to its pull request. The catch about required checks applies here too.</p>

<h2>What Pare does about it</h2>
<p><code>pare scan</code> lists every workflow that runs macOS or Windows on pull requests and, where there is enough run history, prices what those systems cost on pull requests. It doesn't patch this one: which commits to test on which systems is your call.</p>
"""
    return page("github-actions-macos-cost.html", f"GitHub Actions macOS minutes cost {mac / lin:.0f}× Linux: where to run them",
                f"A macOS minute on GitHub Actions costs about {mac / lin:.0f} times a Linux minute, and Windows about "
                f"{win / lin:.1f} times. What that does to a CI bill, and how to run them only where they catch something.",
                body)


PAGES = {
    "cancel-superseded-runs.html": superseded,
    "github-actions-timeouts.html": timeouts,
    "github-actions-macos-cost.html": macos,
    "github-actions-cost-calculator.html": calculator,
}


def build() -> dict[str, str]:
    return {name: make() for name, make in PAGES.items()}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if a page in docs/ is out of date")
    args = ap.parse_args()
    stale = []
    for name, html in build().items():
        path = ROOT / "docs" / name
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != html:
                stale.append(name)
        else:
            path.write_text(html, encoding="utf-8")
            print(f"wrote docs/{name}")
    if stale:
        raise SystemExit("out of date (run python tools/build_guides.py): " + ", ".join(stale))


if __name__ == "__main__":
    main()

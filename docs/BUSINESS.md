# Pare: the business

Written 5 December 2026. Numbers marked *assumption* have not been tested with customers.

## What is true today

- The product works. `pare scan` has priced real public repositories end to end from the GitHub API. Two measured findings have been checked by hand against raw API data: a job in encode/httpx that hung for 2 h 55 min (correct), and superseded wheel builds in psf/black, where the check exposed two bugs that inflated the figure about twenty-fold on busy repositories. Both are fixed; the corrected figure ($11.75/month from a 600-run sample) is within a few dollars of the job-level truth.
- 113 automated tests pass on Python 3.9 and 3.14, covering the cost model, every rule, the patcher, licence keys and their renewal, the org scan and the CLI. 20 more cover the licence server.
- It is listed on GitHub Marketplace and PyPI, but has no users and no revenue. Nothing here is evidence that anyone will pay.

## Who pays, and why

The buyer is whoever owns the GitHub bill at a company with private repositories: a platform or DevEx lead, or an engineering manager who has just been asked why CI costs what it does.

They pay for three things the free scan does not do:

1. **Applying the fix** (`fix --write`). The scan shows the waste; the patch removes it without anyone hand-editing 40 workflow files.
2. **Keeping it fixed** (`guard`). Waste comes back one pull request at a time. The guard fails the PR that reintroduces it.
3. **Seeing all of it** (`org`). One ranked table across every repository, which is the thing a manager forwards.

The free scan is the sales pitch. It ends with a dollar figure taken from the customer's own run history, each line linked to the runs that prove it, next to a price that is a fraction of it.

## Why this could be worth paying for

GitHub's list prices on 2026-12-05: Linux $0.006/min, Windows $0.010/min, macOS $0.062/min. A team running 600,000 Linux-equivalent minutes a month spends about $3,600. The rules Pare measures (superseded runs, duplicate push/PR builds, hung jobs) are common in workflows that were never tuned; how common, and how much of the bill they are, is exactly what the free scan measures per customer. *Assumption:* an untuned organisation has 10–25% measured waste. The public repositories scanned so far do not support it. encode/httpx showed 42%, all from one hung job in a $2.41 bill. psf/black, the largest at $806/month, showed 3% ($21.86). pypa/pip, python-poetry/poetry, sharkdp/bat and BurntSushi/ripgrep ($87 to $668/month) each showed under $3/month of measured waste. Well-maintained open-source projects may simply be tidier than private company repositories, but until a private repository is scanned the measured-waste pitch is unproven, and the larger numbers Pare finds are estimates (macOS and Windows on every PR: up to $384/month on black).

The original plan assumed 15% waste, at which a customer with $3,600/month of spend saves $540/month. The evidence since points lower: 3% measured on black, and $211/month of measured waste across 29 large projects whose CI would cost $97,685/month (the December 2026 study, `docs/oss-ci-bills.html`), although those busy projects were read over windows of about a day. At 3% measured waste, Team pays for itself from about $1,000/month of CI spend. That is why it costs $29.

## Pricing

| Plan | Price | For |
|---|---|---|
| Free | $0 | scans, reports, fix previews; everything on public repos |
| Team | $29/month | `fix --write` and PR guard, up to 25 private repos |
| Business | $199/month | unlimited repos, org-wide scan and ranking |

Prices were cut on 6 December 2026, before any sale, from $99 and $499. At 3% measured waste the old Team price only paid for itself above about $3,300/month of CI spend, and Business above about $16,600. Both new prices are also below the amount most companies let an engineer expense without sign-off. Raise them again only with evidence: private-repository scans showing more waste, or customers paying for the guard and org scan rather than the one-off fix.

Licences are Ed25519-signed keys, verified on the customer's machine. Delivery is automatic: when checkout completes, the website asks the licence server (`worker/`, a Cloudflare Worker that stores nothing) for a key, and the server checks the purchase with Paddle and signs one that expires a week after the paid month. Pare renews it from the same server near expiry for as long as the subscription is active, so cancelled and refunded subscriptions lapse on their own and nobody has to send keys by hand. `tools/issue_license.py` still mints keys manually, for invoiced contracts or a lost key (`--sub` makes such a key renew too). The check is honour-system for anyone willing to edit the source, as with most open-core tools; the paying customer is a company that wants to be licensed.

## What $100,000 a month requires

One mix that reaches it at today's prices: **1,600 Team + 250 Business + $3,850 of larger contracts = $100,000 MRR**, about 1,850 paying organisations. At the old prices it took about 510; the cut trades revenue per customer for a better chance of the first customers, who are what the plan needs now.

Working backwards, with every rate an *assumption*:

| Step | Rate | Needed |
|---|---|---|
| Paying organisations | | 1,850 |
| Organisations that scan and have >$1,000/month of CI spend | 5% convert | ~37,000 |
| Organisations that run a scan at all | 1 in 4 is that size | ~148,000 |

That is a very large audience for an open-source tool, and the honest reading is that $100,000/month needs higher prices later, larger contracts, or both. Even the first few hundred customers will take a year or more of distribution work, and the conversion rates above could easily be off by 5x in either direction. This is a plan to test, not a forecast.

## First 90 days

1. **Publish.** Push the repository public, release to PyPI, tag `v1`, list the Action on GitHub Marketplace (free listing).
2. **Get 20 real scans of private organisations.** Ask platform engineers directly; offer the Business plan free for the scan data and a conversation. This tests the 10–25% waste assumption, which everything else depends on.
3. **Sell 10 Team plans by hand** with a Stripe payment link and manually issued keys. No billing automation until ten people have paid.
4. **Then** build what the first customers ask for. Likely candidates: scheduled org reports by email/Slack, a GitHub App so guard needs no workflow file, fix pull requests opened automatically.

Kill criteria: if 20 private-organisation scans show median measured waste under 5%, the product is a free linter, not a business.

## Risks

- **GitHub ships it.** GitHub already shows Actions usage metrics. If it adds waste detection, the scan loses its novelty; the patcher and guard would have to carry the product.
- **The waste is smaller than assumed.** Mature teams already set `concurrency` and timeouts. About half of the 22 well-known open-source CI workflows checked while building this already cancelled superseded runs.
- **Price cuts.** GitHub has cut runner prices before (standard Linux is $0.006/min today, down from $0.008); cheaper minutes mean smaller savings.
- **Soft licence enforcement.** Source-available code can be patched. Revenue depends on companies choosing to be licensed.
- **Single-platform.** GitHub Actions only. GitLab CI and Buildkite are separate products to build.

# Pare: notes for Claude

Pare prices GitHub Actions waste from a repository's real run history and patches the
workflows that cause it. It is open core: scan, lint, reports and fix previews are free
(MIT); `fix --write`, `guard` and `org` are Pro (`pare/pro/`, commercial licence) and are
free on public repositories. Paddle is the merchant of record. Plans: Starter $30/month (up
to 5 private repositories), Team $99/month (up to 25) and Business $499/month (unlimited,
plus the org-wide scan). They cover 1, 3 and 12 organisations; the terms say so and nothing enforces it.
Each plan is also sold yearly at 20% off: $288, $950 and $4,790 (a Monthly / Yearly switch on the pricing page).

## What is live

| Piece | Where |
|---|---|
| Repository | github.com/ilachlan627-lgtm/pare (public). `main` is what is live. |
| Website | https://pare.ilachlan627.workers.dev/, served from `docs/` on `main` by the Cloudflare Worker `pare` (`site/wrangler.jsonc`). The address is `SITE` in `pare/plans.py`; `tests/test_site.py` checks every copy |
| Old website address | https://ilachlan627-lgtm.github.io/pare/ forwards every page to the new address. GitHub Pages serves it from the `old-site-forwarding` branch, `/ (root)`. Published copies of Pare link to it, so keep that branch and setting. |
| CLI | PyPI package `pare-ci`; the command is `pare`. (`pare` on PyPI is an unrelated project.) |
| GitHub Action | Marketplace listing "Pare CI cost audit". Users pin `ilachlan627-lgtm/pare@v1`. |
| Licence server | https://pare-licence.ilachlan627.workers.dev, a Cloudflare Worker built from `worker/` |
| Web analytics | Cloudflare Web Analytics (no cookies) in the owner's Cloudflare account. Every `docs/` page carries the beacon from `tools/site_beacon.py`; `tests/test_site.py` checks |

Pushing to `main` publishes the website and redeploys the licence server. The CLI and the
Action only change when a release is made (see `RELEASING.md`), which also moves `v1`.

`.github/workflows/health.yml` checks all of this every day (pages, checkout wiring, licence
server and its Paddle access, PyPI, the `@v1` Action) and GitHub emails the owner when it fails.
Run it by hand from the Actions tab after anything risky.

## Layout

- `pare/`: the CLI (`cli.py`), what reports say about the paid plan (`plans.py`), GitHub REST client (`github.py`: stdlib only, cached,
  rate-limit aware; `ssl_context()` falls back to certifi or the system CA bundle), run
  history and pricing (`history.py`, `pricing.py`, `scan.py`), waste rules (`rules.py`),
  workflow parsing (`workflow.py`), reports (`report/`).
- `pare/pro/`: Pro features. `fix.py` (patcher), `guard.py`, `org.py`, `license.py` (keys
  and renewal), `ed25519.py` (pure-Python signature verification).
- `worker/`: the licence server (`src/index.js`), its tests (`test/server.test.js`), a
  local end-to-end environment (`dev/server.mjs`) and non-secret config (`wrangler.jsonc`).
- `site/`: Cloudflare settings that publish `docs/` as static files (`docs/_redirects` and `docs/.assetsignore` go with it).
- `docs/`: the website (`index.html` holds the Paddle checkout and the licence-key dialog; `pay.html` is
  Paddle's default payment link, which its emails open for Pare and Priced Properly alike),
  `sample-report.html`, generated legal pages, and `BUSINESS.md` (plan and assumptions).
- `tools/`: `issue_license.py` mints keys by hand; `build_legal.py` generates the legal pages;
  `build_study.py` builds `docs/oss-ci-bills.html` (the 30-project study) from the JSON results on
  the `study-2026-12` branch; `build_guides.py` builds the guide pages and the cost calculator in
  `docs/` from `pare/pricing.py` (re-run it after changing a rate: `tests/test_site.py` checks).
  The three builders add the analytics beacon from `site_beacon.py`; hand-written pages carry it
  too. Never put it in `pare/report/`: reports are the user's own files.
- `action.yml` and `scripts/action.sh`: the composite Action.

## Commands

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/python -m unittest discover -s tests -t .   # run on Python 3.9 as well as the newest
.venv/bin/python -m pare lint . --strict
cd worker && npm test                                 # Node 22 or newer; no npm dependencies
node worker/dev/server.mjs                            # site with a fake checkout on :8766,
                                                      # worker with a fake Paddle on :8787
```

CI (`.github/workflows/ci.yml`) runs the tests on Python 3.9 and 3.14, exercises the Action,
and runs the worker tests. Keep it green.

## Rules for changes

- Python 3.9+, standard library only apart from PyYAML. Don't add runtime dependencies. The
  worker has no npm dependencies either.
- Figures in the README, website and `docs/BUSINESS.md` come from real scans. `BUSINESS.md`
  marks untested numbers as *assumption*: keep it that honest, and update its test counts
  when tests are added.
- Legal pages: edit `tools/build_legal.py`, then regenerate with
  `python3 tools/build_legal.py --seller "Pare" --contact "<the contact address on docs/terms.html>" --law "Australia" --days 14`.

## Licences and the licence server

- Key format: `PARE1.<base64url JSON payload>.<base64url Ed25519 signature>`, payload fields
  `id`, `customer`, `plan`, `exp`, `repos`, `sub`. The public key appears in
  `pare/pro/license.py` and as `PARE_PUBLIC_KEY` in `worker/wrangler.jsonc`; they must match.
- Purchase: when Paddle checkout completes, `docs/index.html` POSTs
  `{transaction_id, email}` to `/v1/claim`. The worker checks the transaction, the
  customer's email and the subscription with Paddle, and signs a key that expires
  `GRACE_DAYS` (7) after the paid period ends, or after `KEY_DAYS` (31) at most, so a yearly key
  also renews about monthly and a refunded year stops. It stores nothing.
- Renewal: within `RENEW_DAYS` (3) of expiry the CLI POSTs the key to `/v1/renew` and caches
  the result at `~/.cache/pare/license-renewed`. Keys without `sub` never contact the server.
  If the server can't be reached and the key has expired, the Action skips paid steps with a
  warning and exits 0.
- Cancelled, past due or paused: `/v1/renew` still answers until `GRACE_DAYS` after the last month
  that was paid for and not refunded, as the website's cancel FAQ promises. That date comes from the
  subscription's payments, because Paddle clears a cancelled subscription's billing period and
  moves a past due one on to the unpaid month.
- `GET /v1/health?paddle=1` reports configuration and Paddle access without revealing any
  secret. Check it after changing the worker or its secrets.
- Deploys: Cloudflare Workers Builds runs `npx wrangler deploy` in `worker/` on every push
  to `main`. Plain variables live in `wrangler.jsonc`. The secrets `PARE_SIGNING_KEY` and
  `PADDLE_API_KEY` are set in the Cloudflare dashboard and survive deploys. The Worker must
  stay named `pare-licence`.
- Paddle (live account): price IDs, monthly and yearly, are in `wrangler.jsonc` and `docs/index.html`; the
  client-side token in `docs/index.html` is public by design. The worker's API key is
  read-only (transaction, customer and subscription read) and **expires 4 December 2027**:
  create a new one in Paddle and replace `PADDLE_API_KEY` in Cloudflare before then.
  Customers manage or cancel their subscription in Paddle's customer portal,
  https://customer-portal.paddle.com/cpl_01m92e7kk5mtv7cfg3pfffxgm1 (linked from the site footer,
  the cancel FAQ, the licence dialog, the README and the policies).

## Secrets

- Never print, log, commit or paste a secret: the licence signing key, the Paddle API key,
  or the deploy key. Check them with booleans or lengths only. `.secrets/` is gitignored
  for local copies.
- Don't type secrets into web forms. The owner pastes them; if needed, put one on the
  clipboard for them with `pbcopy < file` without displaying it.
- The signing key's only readable copy is in the owner's password manager (Cloudflare's copy
  can't be read back). If it is lost, every customer key has to be reissued under a new key.

## Pushing and GitHub access

`gh` is not authenticated. Pushes use a deploy key with write access to this repository,
kept at `~/.ssh/pare_deploy_key` on the owner's Mac. In a fresh clone, run once:

```bash
git remote set-url origin git@github.com:ilachlan627-lgtm/pare.git
git config core.sshCommand "ssh -i ~/.ssh/pare_deploy_key -o IdentitiesOnly=yes -o UserKnownHostsFile=~/.ssh/pare_known_hosts -o StrictHostKeyChecking=yes"
```

Read-only checks (CI runs, job annotations, releases) work through the public REST API with
`curl`. Releases are made in the GitHub web UI; follow `RELEASING.md`.

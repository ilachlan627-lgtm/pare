"""Build the site's terms, privacy and refund pages from one template.

    python tools/build_legal.py --seller "Legal Name" --contact you@example.com --law "Country"

Run without arguments to build drafts with visible placeholders. The pages are
plain-language drafts and have not been reviewed by a lawyer.
"""

from __future__ import annotations

import argparse
from html import escape
from pathlib import Path

from site_beacon import BEACON

DOCS = Path(__file__).resolve().parent.parent / "docs"
UPDATED = {"terms": "15 December 2026", "privacy": "27 December 2026", "refunds": "15 December 2026"}
REPO = "https://github.com/ilachlan627-lgtm/pare"

CSS = """
:root{color-scheme:light;--paper:#f4f1ea;--card:#fffdf8;--ink:#1b1a17;--muted:#6b675e;--rule:#d9d4c7;--waste:#b3261e;--link:#1d4ed8}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--paper:#141311;--card:#1c1b18;--ink:#eeeae0;--muted:#a09a8c;--rule:#33312b;--waste:#ff8a80;--link:#8ab4ff}}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:17px/1.65 Charter,"Iowan Old Style","Palatino Linotype",Georgia,serif}
a{color:var(--link)}
.wrap{max-width:720px;margin:0 auto;padding:0 16px 72px}
nav{display:flex;flex-wrap:wrap;gap:8px 20px;justify-content:space-between;align-items:center;padding:20px 0;font:14px ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,monospace}
nav .brand{font-weight:700;font-size:18px;letter-spacing:.02em;color:var(--ink);text-decoration:none}
nav .links{display:flex;flex-wrap:wrap;gap:6px 18px}
nav .links a{color:var(--muted);text-decoration:none}
nav .links a:hover,nav .links a[aria-current]{color:var(--ink)}
h1{font-size:34px;line-height:1.15;margin:28px 0 4px;text-wrap:balance}
h2{font-size:20px;margin:36px 0 8px}
.updated{color:var(--muted);font-size:14px;margin:0 0 28px}
.short{background:var(--card);border:1px solid var(--rule);border-radius:6px;padding:16px 20px;margin:0 0 8px}
.short p{margin:0}
.draft{border:1px solid var(--waste);color:var(--waste);border-radius:6px;padding:10px 14px;font-size:14px;margin:16px 0}
.todo{background:var(--waste);color:var(--paper);padding:0 6px;border-radius:3px;font-size:.9em}
li{margin:6px 0}
footer{border-top:1px solid var(--rule);margin-top:48px;padding-top:16px;color:var(--muted);font-size:14px}
"""

PAGES = {
    "terms": "Terms of service",
    "privacy": "Privacy policy",
    "refunds": "Refund policy",
}


def terms(v: dict) -> str:
    return f"""
<div class="short"><p><strong>In short.</strong> Pare's core is free and open source. Paid plans unlock its Pro features on private repositories, billed monthly or yearly through Paddle. You can cancel at any time. The dollar figures Pare reports are estimates from list prices, not an invoice.</p></div>

<h2>1. Who we are</h2>
<p>{v['who']} You can reach us at {v['contact_link']}. These terms apply when you buy or use a paid Pare plan. By buying a plan you agree to them.</p>

<h2>2. What you get</h2>
<p>Pare is a command-line tool and GitHub Action that analyses GitHub Actions usage. Its core is open source under the MIT licence and is free to use. The Pro features (applying fixes, the pull request guard and organisation-wide scans) are covered by the <a href="{REPO}/blob/main/pare/pro/LICENSE">Pare Commercial License</a>. They are free on public repositories and need a paid plan on private ones.</p>
<ul>
<li><strong>Starter</strong>, $30 per month or $288 per year: Pro features on up to 5 private repositories in one organisation.</li>
<li><strong>Team</strong>, $99 per month or $950 per year: Pro features on up to 25 private repositories, across up to 3 organisations.</li>
<li><strong>Business</strong>, $499 per month or $4,790 per year: Pro features on unlimited private repositories, across up to 12 organisations, plus organisation-wide scans.</li>
</ul>
<p>As soon as checkout finishes, our website shows your licence key. Keep it safe: if you lose it, email us from the address you bought with. The key is checked on your own machine or CI runner and renews itself while your subscription is active. Shortly before it expires, Pare exchanges it with our licence server for a fresh key. If the licence server can't be reached, Pare keeps using the key it has, and once that key has expired, paid steps in GitHub Actions are skipped with a warning instead of failing your build.</p>

<h2>3. Payment and renewal</h2>
<p>Our order process is conducted by our online reseller Paddle.com. Paddle is the merchant of record for all orders: it takes the payment, issues the invoice and collects any sales tax, VAT or GST that applies. Prices are in US dollars and exclude those taxes. Paddle's own <a href="https://www.paddle.com/legal/checkout-buyer-terms">buyer terms</a> also apply to your purchase.</p>
<p>Plans renew automatically at the end of each month or year, depending on the billing period you chose, until cancelled. If we change a plan's price, we will tell you by email at least 30 days before the change applies to you, and on a yearly plan the new price applies from your next renewal.</p>

<h2>4. Cancelling and refunds</h2>
<p>You can cancel at any time in <a href="https://customer-portal.paddle.com/cpl_01m92e7kk5mtv7cfg3pfffxgm1">Paddle's customer portal</a> (sign in with the email address you bought with), from the link in your Paddle receipt, or by emailing us. Your plan stays active until the end of the period you have paid for and does not renew. Refunds are covered by our <a href="refunds.html">refund policy</a>.</p>

<h2>5. Your responsibilities</h2>
<ul>
<li>Use your licence key only for your own organisations, up to the number your plan covers, and keep it out of public repositories and logs.</li>
<li>Do not remove or bypass the licence check, resell Pare Pro, or offer it to others as a hosted service.</li>
<li>Review the changes Pare proposes before you merge them. You remain responsible for your own workflows and for what you deploy.</li>
</ul>

<h2>6. What Pare's numbers are</h2>
<p>Pare prices your usage from GitHub's published list prices and your run history. It does not know your negotiated rates or your plan's included minutes, and some figures are extrapolated from a sample. Treat its output as an estimate to guide engineering decisions, not as a statement of what GitHub has billed or will bill you.</p>

<h2>7. No warranty and limits on liability</h2>
<p>Pare is provided "as is", without warranties of any kind, to the fullest extent the law allows. We are not liable for indirect or consequential losses, lost profits, or lost data. Our total liability for any claim relating to Pare is limited to the amount you paid us for it in the 12 months before the claim arose. Nothing in these terms limits liability that cannot be limited by law, or removes rights you have as a consumer under the law where you live.</p>

<h2>8. Ending a licence</h2>
<p>We may end your licence if you seriously or repeatedly break these terms. If we do, we will tell you why by email. When a licence ends or expires, the free features keep working and the Pro features stop working on private repositories.</p>

<h2>9. Changes to these terms</h2>
<p>We may update these terms. The date at the top shows the latest version, and we will email subscribers before a change that materially affects them takes effect.</p>

<h2>10. Governing law</h2>
<p>These terms are governed by the laws of {v['law']}.</p>

<h2>11. Not affiliated with GitHub</h2>
<p>Pare is an independent product. It is not affiliated with, endorsed by or sponsored by GitHub.</p>
"""


def privacy(v: dict) -> str:
    return f"""
<div class="short"><p><strong>In short.</strong> Pare runs on your machine or your CI runner. It sends us nothing about your code or how you use it: no telemetry, no usage analytics. The only thing it ever sends us is a paid licence key, to renew it. This website counts page views with Cloudflare Web Analytics, which uses no cookies. We only hold personal data about people who buy a plan or contact us.</p></div>

<h2>1. Who is responsible</h2>
<p>{v['controller']} is responsible for the personal data described here. Contact: {v['contact_link']}.</p>

<h2>2. The software</h2>
<p>Pare runs where you run it. It talks to the GitHub API using the token you give it, to read workflow files and run history, and it keeps a cache of those responses on your own disk. None of that is sent to us, and Pare has no telemetry. Licence keys are verified on your machine against a public key built into the software.</p>
<p>The one exception is renewal. When a subscription's licence key is a few days from expiring, or has expired, Pare sends that key and its own version number to our licence server, which checks the subscription with Paddle and replies with a fresh key. Our licence server keeps no record of the request. It runs on Cloudflare, which, like any web host, sees your IP address in order to deliver it, under <a href="https://www.cloudflare.com/privacypolicy/">Cloudflare's privacy policy</a>. Keys that aren't tied to a subscription never contact the licence server.</p>

<h2>3. This website</h2>
<p>This site is static and hosted on Cloudflare, which, like any web host, sees your IP address in order to deliver it, under <a href="https://www.cloudflare.com/privacypolicy/">Cloudflare's privacy policy</a>. The site's earlier address, on ilachlan627-lgtm.github.io, is hosted on GitHub Pages. If you open a link to it, GitHub may log technical details such as your IP address for security purposes, as described in <a href="https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement">GitHub's privacy statement</a>.</p>
<p>To count visits, each page loads a small script from Cloudflare Web Analytics (cloudflareinsights.com). It uses no cookies or other storage in your browser, and Cloudflare says it doesn't fingerprint visitors. It reports to Cloudflare which page you viewed, the site that linked you here, how quickly the page loaded, and, worked out by Cloudflare, your country, browser, operating system and type of device. Like any web request, it reaches Cloudflare with your IP address, under <a href="https://www.cloudflare.com/privacypolicy/">Cloudflare's privacy policy</a>. We see only totals, never individual visitors. Ad blockers often block the script; the site works the same either way. We set no cookies ourselves.</p>
<p>If you click a Buy button, or open a checkout link from one of Paddle's emails, the page loads Paddle's checkout from paddle.com. From that point Paddle handles your details under its own privacy policy (see below). Until then, the site sends nothing to Paddle.</p>
<p>When checkout finishes, the page sends the transaction ID and the email address you entered at checkout to our licence server, which checks them with Paddle and returns your licence key. The licence server keeps no record of either.</p>

<h2>4. If you buy a plan</h2>
<p>Payments are handled by Paddle.com, our reseller and merchant of record. Paddle collects your payment details and handles them under <a href="https://www.paddle.com/legal/privacy">its own privacy policy</a>. We never see your card number.</p>
<p>Paddle shares with us what we need to provide the plan:</p>
<ul>
<li>your name, email address, company name and country;</li>
<li>which plan you bought, and the status and dates of your subscription.</li>
</ul>
<p>We use this to issue your licence key, to provide support, to tell you about changes to your plan, and to keep the business records the law requires. Your licence key itself contains the name on your Paddle account (or, if there is none, your email address), your plan, its expiry date and your subscription's ID.</p>

<h2>5. If you contact us</h2>
<p>If you email us or open an issue on GitHub, we keep the message and your contact details so we can reply. Issues on GitHub are public.</p>

<h2>6. Sharing</h2>
<p>We do not sell personal data or use it for advertising. We share it only with the providers needed to run Pare (Paddle for payments, Cloudflare to host our licence server and count website visits, our email provider for correspondence) and when the law requires it.</p>

<h2>7. How long we keep it</h2>
<p>We keep customer records while your subscription is active and for as long afterwards as tax and accounting law requires, then delete them. We delete support correspondence when it is no longer needed.</p>

<h2>8. Your rights</h2>
<p>You can ask us for a copy of the personal data we hold about you, ask us to correct or delete it, or object to how we use it. Email {v['contact_link']} and we will respond within 30 days. You also have the right to complain to the data protection authority where you live.</p>

<h2>9. Changes</h2>
<p>If this policy changes we will update the date at the top, and email subscribers about any change that materially affects them.</p>
"""


def refunds(v: dict) -> str:
    return f"""
<div class="short"><p><strong>In short.</strong> If Pare is not right for you, ask within {v['days']} days of a payment and you get that payment back in full. No questions asked.</p></div>

<h2>{v['days']}-day refund</h2>
<p>You can ask for a full refund within {v['days']} days of any payment for a Pare plan, whether it is your first payment or a renewal. You do not need to give a reason.</p>
<p>This includes yearly payments and yearly renewals. After {v['days']} days, a yearly plan is not refunded in part: it stays active until the end of the year you paid for and does not renew.</p>

<h2>Pare audit</h2>
<p>If the yearly waste a Pare audit finds is less than the audit's price, we refund the difference. Ask within {v['days']} days of getting your report, in the way described below. For the audit this guarantee takes the place of the {v['days']}-day full refund, because the work is done by the time you have the report.</p>

<h2>How to ask</h2>
<p>Email {v['contact_link']} from the address you used at checkout, or reply to your Paddle receipt. Include your order number if you have it.</p>

<h2>How you are paid back</h2>
<p>Our payments are handled by Paddle.com, our reseller and merchant of record, so Paddle issues the refund to your original payment method. It usually shows on your statement within 5 to 10 business days, depending on your bank.</p>

<h2>What happens to your plan</h2>
<p>When a payment is refunded, the subscription it paid for is cancelled and its licence key stops renewing. Once the key expires, it no longer unlocks Pro features on private repositories. The free features keep working, and you are welcome to subscribe again later.</p>

<h2>Cancelling without a refund</h2>
<p>You can cancel at any time in <a href="https://customer-portal.paddle.com/cpl_01m92e7kk5mtv7cfg3pfffxgm1">Paddle's customer portal</a>. Outside the {v['days']}-day window, cancelling stops future renewals and your plan stays active until the end of the period you have already paid for.</p>

<h2>Your legal rights</h2>
<p>This policy is in addition to any refund or cancellation rights you have under the law where you live.</p>
"""


BODIES = {"terms": terms, "privacy": privacy, "refunds": refunds}


def page(slug: str, v: dict) -> str:
    title = PAGES[slug]
    current = ' aria-current="page"'
    links = "".join(f'<a href="{s}.html"{current if s == slug else ""}>{t.split()[0]}</a>' for s, t in PAGES.items())
    draft = ("" if v["final"] else
             '<p class="draft">Draft, not yet in force. Details marked like <span class="todo">this</span> are still to be filled in.</p>')
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · Pare</title>
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
  <nav>
    <a class="brand" href="./">pare</a>
    <div class="links">{links}<a href="./#pricing">Pricing</a></div>
  </nav>
  <h1>{title}</h1>
  <p class="updated">Last updated {UPDATED[slug]}</p>
  {draft}
{BODIES[slug](v)}
  <footer>Pare · <a href="terms.html">Terms</a> · <a href="privacy.html">Privacy</a> · <a href="refunds.html">Refunds</a> · Not affiliated with GitHub.</footer>
</div>
{BEACON}
</body>
</html>
"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seller", help="legal name of the seller as registered with Paddle, or 'Pare' for the brand only")
    ap.add_argument("--contact", help="public contact email address")
    ap.add_argument("--law", help="governing law, e.g. 'New South Wales, Australia'")
    ap.add_argument("--days", type=int, default=14, help="refund window in days (default 14)")
    a = ap.parse_args()

    def todo(text: str) -> str:
        return f'<span class="todo">{text}</span>'

    brand_only = bool(a.seller) and a.seller.strip().lower() == "pare"
    seller = escape(a.seller) if a.seller else todo("seller's legal name")
    v = {
        "seller": seller,
        "who": ('These terms are between you and Pare ("we", "us"), an independent software business.' if brand_only
                else f'Pare is provided by {seller} ("we", "us").'),
        "controller": 'Pare ("we", "us")' if brand_only else seller,
        "contact_link": (f'<a href="mailto:{escape(a.contact, quote=True)}">{escape(a.contact)}</a>'
                         if a.contact else todo("contact email")),
        "law": escape(a.law) if a.law else todo("country or state"),
        "days": a.days,
        "final": bool(a.seller and a.contact and a.law),
    }
    for slug in PAGES:
        (DOCS / f"{slug}.html").write_text(page(slug, v), encoding="utf-8")
        print(f"wrote docs/{slug}.html" + ("" if v["final"] else "  (draft: placeholders remain)"))


if __name__ == "__main__":
    main()

import json
import re
import sys
import unittest
from pathlib import Path

from pare.plans import SITE
from pare.pricing import RATES
from pare.pro.license import LICENSE_SERVER

ROOT = Path(__file__).resolve().parents[1]
OLD_ORIGIN = "https://ilachlan627-lgtm.github.io"   # GitHub Pages, until the move to Cloudflare


class GuidePages(unittest.TestCase):
    def test_committed_pages_match_the_generator(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import build_guides
        for name, html in build_guides.build().items():
            self.assertEqual((ROOT / "docs" / name).read_text(encoding="utf-8"), html,
                             f"docs/{name} is out of date: run python tools/build_guides.py")

    def test_calculator_uses_pares_rates(self):
        html = (ROOT / "docs" / "github-actions-cost-calculator.html").read_text(encoding="utf-8")
        data = json.loads(re.search(r'<script type="application/json" id="rates">(.*?)</script>', html, re.S).group(1))
        self.assertEqual({sku: rate for sku, _label, rate in data}, RATES)


class Checkout(unittest.TestCase):
    def test_site_and_licence_server_sell_the_same_paddle_prices(self):
        # A plan the site sells but the licence server doesn't know is paid for and then refused a key.
        html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
        site = dict(re.findall(r'(\w+): "(pri_\w+)"', re.search(r"var PRICES = \{(.*?)\};", html, re.S).group(1)))
        wrangler = (ROOT / "worker" / "wrangler.jsonc").read_text(encoding="utf-8")
        server = {plan.lower(): price for plan, price in re.findall(r'"PRICE_(\w+)": "([^"]*)"', wrangler)}
        self.assertEqual(site, server)
        plans = {"starter", "team", "business"}
        self.assertEqual(set(site), plans | {f"{plan}_yearly" for plan in plans})
        for plan, price in site.items():
            self.assertRegex(price, r"^pri_[a-z0-9]{26}$", f"{plan} needs its real Paddle price ID")
        self.assertEqual(len(set(site.values())), len(site), "each plan and billing period needs its own price")
        for plan in plans:
            self.assertIn(f'data-plan="{plan}"', html)

    def test_payment_link_page_matches_the_checkout(self):
        # pay.html is where Paddle's emails lead: it needs the same Paddle account and licence server as index.html.
        index, pay = ((ROOT / "docs" / name).read_text(encoding="utf-8") for name in ("index.html", "pay.html"))
        for name in ("TOKEN", "CLAIM_URL", "CONTACT"):
            pattern = rf'var {name} = "([^"]+)"'
            self.assertEqual(re.search(pattern, pay).group(1), re.search(pattern, index).group(1), name)

    def test_licence_server_accepts_both_websites(self):
        # A website it doesn't accept can take a payment and then never show the key. Buyers have 7 days to
        # collect a key, so the old address stays on the list for at least that long after the move.
        site, server = ((ROOT / name / "wrangler.jsonc").read_text(encoding="utf-8") for name in ("site", "worker"))
        origins = re.search(r'"ALLOWED_ORIGINS": "([^"]*)"', server).group(1).split(",")
        name = re.search(r'"name": "([^"]*)"', site).group(1)
        account = re.fullmatch(r"https://[^.]+(\..+)", LICENSE_SERVER).group(1)   # the same Cloudflare account
        self.assertEqual(SITE, f"https://{name}{account}/")
        self.assertEqual(origins, [SITE.rstrip("/"), OLD_ORIGIN])

    def test_plan_limits_agree_everywhere(self):
        # The terms once limited plans to one organisation while the pricing tables said nothing about it.
        html, terms, readme = ((ROOT / name).read_text(encoding="utf-8")
                               for name in ("docs/index.html", "docs/terms.html", "README.md"))
        for row in ("Private repositories", "Organisations"):
            site = re.search(rf"<tr><td>{row}</td><td></td><td>(\w+)</td><td>(\w+)</td><td>(\w+)</td></tr>", html)
            self.assertEqual(site.groups(), re.search(rf"^\| {row} \| \| (\w+) \| (\w+) \| (\w+) \|$", readme, re.M).groups())
            for plan, limit in zip(("Starter", "Team", "Business"), site.groups()):
                promise = re.search(rf"<li><strong>{plan}</strong>(.*?)</li>", terms).group(1)
                words = {"1": "one organisation"}.get(limit, f"{limit} organisations") if row == "Organisations" \
                    else f"{limit} private repositories"
                self.assertIn(words, promise)
        # Narrow screens show cards instead of the table: the same prices, limits and buttons.
        prices = re.findall(r"<th>(\w+)<small([^>]*)>([^<]+)</small></th>", html)
        cards = re.findall(r'<div class="plan"><h3>(\w+)<small([^>]*)>([^<]+)</small></h3><ul>(.*?)</ul>(.*?)</div>', html)
        self.assertEqual([card[:3] for card in cards], prices)
        # The yearly prices the switch shows are the ones the terms promise.
        for plan, yearly, monthly in prices[1:]:
            year = re.fullmatch(r' data-yearly="(\$[\d,]+) / year"', yearly).group(1)
            month = re.fullmatch(r"(\$\d+) / month", monthly).group(1)
            self.assertIn(f"<li><strong>{plan}</strong>, {month} per month or {year} per year:", terms)
        for i, (plan, _yearly, _price, items, button) in enumerate(cards[1:], 1):
            self.assertIn(f'data-plan="{plan.lower()}"', button)
            for row, unit in (("Private repositories", "private repositories"), ("Organisations", "organisation")):
                limit = re.search(rf"<tr><td>{row}</td>(.*?)</tr>", html).group(1).split("</td>")[i].replace("<td>", "")
                self.assertIn(f"<b>{limit}</b> {unit}", items.replace("<b>Unlimited", "<b>unlimited"))



class Address(unittest.TestCase):
    def test_every_copy_of_the_address_matches(self):
        # Files that can't import SITE carry their own copy of it.
        def read(name):
            return (ROOT / name).read_text(encoding="utf-8")
        self.assertIn(f'Homepage = "{SITE}"', read("pyproject.toml"))
        self.assertIn(f'const BUY_URL = "{SITE}#pricing";', read("worker/src/index.js"))
        self.assertIn(f"  SITE: {SITE.rstrip('/')}\n", read(".github/workflows/health.yml"))
        self.assertIn(f"Sitemap: {SITE}sitemap.xml\n", read("docs/robots.txt"))
        for page in re.findall(r"<loc>(.*?)</loc>", read("docs/sitemap.xml")):
            self.assertTrue(page.startswith(SITE), page)
            self.assertTrue((ROOT / "docs" / (page[len(SITE):] or "index.html")).is_file(), page)
        for path in sorted((ROOT / "docs").glob("*.html")):
            page = SITE + ("" if path.name == "index.html" else path.name)
            for link in re.findall(r'<link rel="canonical" href="([^"]*)">', path.read_text(encoding="utf-8")):
                self.assertEqual(link, page)

    def test_nothing_links_to_the_old_address(self):
        files = [ROOT / "README.md", ROOT / "pyproject.toml", ROOT / "action.yml"]
        for folder, kinds in (("docs", ("*.html", "*.txt", "*.xml")), ("pare", ("*.py",)), ("worker/src", ("*.js",))):
            files += [path for kind in kinds for path in (ROOT / folder).rglob(kind)]
        for path in files:
            self.assertNotIn(OLD_ORIGIN, path.read_text(encoding="utf-8"), str(path.relative_to(ROOT)))


class Analytics(unittest.TestCase):
    def test_every_page_carries_the_beacon_once(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from site_beacon import BEACON, TOKEN
        self.assertRegex(TOKEN, r"^[0-9a-f]{32}$", "TOKEN needs the site tag from Cloudflare Web Analytics")
        pages = sorted((ROOT / "docs").glob("*.html"))
        self.assertGreater(len(pages), 5)
        for page in pages:
            html = page.read_text(encoding="utf-8")
            self.assertEqual(html.count("static.cloudflareinsights.com"), 1, f"docs/{page.name}")
            self.assertEqual(html.count(BEACON), 1, f"docs/{page.name}")
            self.assertLess(html.index(BEACON), html.index("</body>"), f"docs/{page.name}")

    def test_reports_never_carry_the_beacon(self):
        # A report is the user's own file: opening one must not contact anyone.
        for path in (ROOT / "pare").rglob("*.py"):
            self.assertNotIn("cloudflareinsights", path.read_text(encoding="utf-8"), str(path))


if __name__ == "__main__":
    unittest.main()

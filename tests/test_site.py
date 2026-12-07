import json
import re
import sys
import unittest
from pathlib import Path

from pare.pricing import RATES

ROOT = Path(__file__).resolve().parents[1]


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
        self.assertEqual(set(site), {"starter", "team", "business"})
        for plan, price in site.items():
            self.assertRegex(price, r"^pri_[a-z0-9]{26}$", f"{plan} needs its real Paddle price ID")
        for plan in site:
            self.assertIn(f'data-plan="{plan}"', html)


if __name__ == "__main__":
    unittest.main()

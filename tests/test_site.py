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


if __name__ == "__main__":
    unittest.main()

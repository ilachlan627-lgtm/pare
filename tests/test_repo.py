"""The repository's own YAML must be valid: a broken action.yml only shows up on a runner."""

import re
import unittest
from pathlib import Path

import yaml

from pare.scan import lint

ROOT = Path(__file__).resolve().parent.parent


class RepoFiles(unittest.TestCase):
    def test_action_manifest_parses_and_matches_the_script(self):
        manifest = yaml.safe_load((ROOT / "action.yml").read_text())
        self.assertEqual(manifest["runs"]["using"], "composite")
        env = manifest["runs"]["steps"][0]["env"]
        script = (ROOT / "scripts" / "action.sh").read_text()
        for var in env:
            self.assertIn(var, script, f"{var} is passed by action.yml but never read")
        for var in set(re.findall(r"PARE_INPUT_[A-Z_]+", script)):
            self.assertIn(var, env, f"{var} is read by the script but not passed")
        for name, spec in manifest["inputs"].items():
            self.assertIsInstance(spec["description"], str, name)
        for name, out in manifest["outputs"].items():
            self.assertIn(f"steps.pare.outputs.{name}", out["value"])

    def test_own_workflows_parse_and_are_waste_free(self):
        for path in (ROOT / ".github" / "workflows").glob("*.yml"):
            yaml.safe_load(path.read_text())
        report = lint(ROOT)
        self.assertEqual(report.errors, [])
        self.assertEqual([f.rule for f in report.findings], [])

    def test_readme_workflow_examples_are_valid_and_waste_free(self):
        from pare.rules import Context, run_rules
        from pare.workflow import load_workflow
        blocks = re.findall(r"```yaml\n(.*?)```", (ROOT / "README.md").read_text(), re.S)
        self.assertGreaterEqual(len(blocks), 2)
        for i, block in enumerate(blocks):
            wf = load_workflow(f".github/workflows/example{i}.yml", block)
            self.assertEqual([f.rule for f in run_rules([wf], Context())], [], block)


if __name__ == "__main__":
    unittest.main()

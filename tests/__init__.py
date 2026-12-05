"""Tests run the same on a laptop and on a CI runner.

GitHub Actions sets GITHUB_REPOSITORY, GITHUB_STEP_SUMMARY, GITHUB_OUTPUT and
friends, and Pare reads them on purpose. Drop them here so no test depends on
where it runs or reaches the network; a test that wants one sets it itself.
"""

import os

for _name in list(os.environ):
    if _name.startswith(("GITHUB_", "PARE_")) or _name in ("GH_TOKEN", "GH_ENTERPRISE_TOKEN"):
        del os.environ[_name]

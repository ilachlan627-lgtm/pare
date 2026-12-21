# Releasing Pare

One GitHub release does both jobs: it lists the Action on GitHub Marketplace,
and `.github/workflows/release.yml` uploads the same version to PyPI as
`pare-ci` (the name `pare` is taken on PyPI by an unrelated project). The
command people run is still `pare`.

## One-time setup (owner only)

1. **Make the repository public** if it is not already. Marketplace only lists
   actions from public repositories.
2. **Turn on two-factor authentication** on the GitHub account
   (Settings → Password and authentication). Marketplace publishing needs it.
3. **Create a PyPI account** at https://pypi.org/account/register/ and turn on
   two-factor authentication there (PyPI requires it to publish).
4. **Add a pending trusted publisher on PyPI** at
   https://pypi.org/manage/account/publishing/ with:
   - PyPI project name: `pare-ci`
   - Owner: `ilachlan627-lgtm`
   - Repository name: `pare`
   - Workflow name: `release.yml`
   - Environment name: `pypi`

   This reserves the name and lets the workflow upload without any API token.
   The project is created on the first upload.
5. **Create the `pypi` environment on GitHub** (repository Settings →
   Environments → New environment → `pypi`). Optional but recommended: add
   yourself under "Required reviewers" so every upload waits for your click.

## Every release

1. Bump `__version__` in `pare/__init__.py` (for example to `0.1.6`) and
   merge it to `main`. `pyproject.toml` reads the version from there.
2. On GitHub, open `action.yml` on `main` and click **Draft a release** in the
   banner (or go to Releases → Draft a new release).
3. Tick **Publish this Action to the GitHub Marketplace**. The first time,
   accept the Marketplace Developer Agreement when asked.
4. Fix anything the metadata check flags until it says "Everything looks
   good!". If it says the name is taken, change `name:` in `action.yml` and
   try again.
5. Choose categories. Suggested: primary **Continuous integration**,
   secondary **Utilities**.
6. Tag: `v0.1.6` (must be `v` + the exact version in `pare/__init__.py`, or
   the PyPI upload stops before publishing). Target: `main`.
7. Title `Pare 0.1.6`, write short notes, click **Publish release**, and
   confirm with 2FA.
8. Watch the **Release** workflow under Actions. If you set required
   reviewers, approve the `publish` job.
9. The Release workflow's last job, **move-v1**, then points the `v1` tag at
   the new release, so `uses: ilachlan627-lgtm/pare@v1` gets the new version.
   It runs only after the PyPI upload succeeds, and skips pre-releases. If it
   fails or was skipped, move the tag by hand:

   ```bash
   git fetch --tags
   git tag -f v1 v0.1.6
   git push -f origin v1
   ```

10. Check: `pipx install pare-ci && pare --version` shows the new version,
    and the Marketplace page shows it.

## History

0.1.3 (5 December 2026) was the first release uploaded to PyPI. Its first
upload attempt failed with `invalid-publisher` because the pending publisher
(setup step 4) had not been added yet; after adding it, "Re-run failed jobs"
on the Release run uploaded the already-built package. The `pypi` environment
was created automatically by that run, without required reviewers. The
Marketplace checkbox and categories (Continuous integration, Reporting) are
remembered between releases.

0.1.11 (20 December 2026) was released without moving `v1` (then a manual
step), so the next day's health check failed with "The v1 tag does not point
at the latest release". The **move-v1** job was added to `release.yml` so this
happens automatically.

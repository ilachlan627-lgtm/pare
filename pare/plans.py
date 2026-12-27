"""What the free reports say about the paid plans, kept in one place."""

from __future__ import annotations

SITE = "https://pare.ilachlan627.workers.dev/"  # the website's one address: tests/test_site.py checks every copy
REPO = "https://github.com/ilachlan627-lgtm/pare"
CREDIT = "an open-source GitHub Actions cost scanner"  # reports end "Priced by Pare, <CREDIT>."
PRICING_URL = SITE + "#pricing"
BUY_STARTER_URL = SITE + "?buy=starter"    # opens the Starter checkout straight away
PAID = "Pare Starter ($30/month for up to 5 private repositories) or Team ($99/month for up to 25)"


def next_step(public: bool | None, fixable: int) -> tuple[str, str | None] | None:
    """The sentence a report ends with when it has fixable findings, and the link that goes with it.

    Fixes are free on public repositories. On private ones, previewing is free and applying is paid.
    ``public`` is None when the repository's visibility isn't known (a local checkout).
    """
    if not fixable:
        return None
    if public:
        return ("Fixes are free on public repositories: `pare fix` previews the patch and "
                "`pare fix --write` applies it.", None)
    if public is False:
        return ("`pare fix` previews the patch for free. Applying it to a private repository with "
                f"`pare fix --write`, and the pull request guard that stops the waste coming back, "
                f"need {PAID}.", BUY_STARTER_URL)
    return ("`pare fix` previews the patch. Applying it is free on public repositories; "
            f"private ones need {PAID}.", PRICING_URL)


def link_text(url: str) -> str:
    return "Buy Pare Starter" if url == BUY_STARTER_URL else "See plans"

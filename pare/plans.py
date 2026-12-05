"""What the free reports say about the paid plan, kept in one place."""

from __future__ import annotations

SITE = "https://ilachlan627-lgtm.github.io/pare/"
PRICING_URL = SITE + "#pricing"
BUY_TEAM_URL = SITE + "?buy=team"          # opens the Team checkout straight away
TEAM = "Pare Team ($99/month for up to 25 private repositories)"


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
                f"need {TEAM}.", BUY_TEAM_URL)
    return ("`pare fix` previews the patch. Applying it is free on public repositories; "
            f"private ones need {TEAM}.", PRICING_URL)


def link_text(url: str) -> str:
    return "Buy Pare Team" if url == BUY_TEAM_URL else "See plans"

"""PR guard: catch waste before it merges.

Compares the workflow files on a base ref with the working tree (or another
ref) and reports only the findings the change introduces.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from ..rules import Context, Finding, run_rules
from ..scan import WORKFLOW_DIR, load_local_workflows
from ..workflow import Workflow, WorkflowError, load_workflow


class GuardError(Exception):
    pass


def _git(root: str, *args: str) -> str:
    try:
        out = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=30,
                             errors="surrogateescape")   # how Python spells file names that are not UTF-8
    except (OSError, subprocess.SubprocessError) as exc:
        raise GuardError(f"git failed: {exc}") from None
    if out.returncode != 0:
        raise GuardError(out.stderr.strip() or f"git {' '.join(args)} failed")
    return out.stdout


def workflows_at(root: str, ref: str) -> list[Workflow]:
    _git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    try:
        listing = _git(root, "ls-tree", "-z", "--name-only", ref, f"{WORKFLOW_DIR}/")
    except GuardError:
        return []
    out = []
    for path in listing.split("\0"):   # -z: paths come unquoted, whatever characters they hold
        if path.endswith((".yml", ".yaml")):
            try:
                out.append(load_workflow(path, _git(root, "show", f"{ref}:{path}")))
            except WorkflowError:
                continue
    return out


def renamed_workflows(root: str, base: str, head: str | None = None) -> dict[str, str]:
    """Workflow files moved between base and head (or the working tree), old path -> new path."""
    try:
        out = _git(root, "diff", "-M", "-z", "--name-status", base, *([head] if head else []), "--", f"{WORKFLOW_DIR}/")
    except GuardError:
        return {}
    # -z: "status\0path\0" per file, with a second path after a rename or copy; paths are unquoted.
    moves = {}
    fields = out.split("\0")
    i = 0
    while i < len(fields) and fields[i]:
        status = fields[i]
        if status[:1] in ("R", "C"):
            if status.startswith("R") and i + 2 < len(fields):
                moves[fields[i + 1]] = fields[i + 2]
            i += 3
        else:
            i += 2
    return moves


@dataclass
class GuardResult:
    base: str
    new: list[Finding]
    fixed: list[Finding]
    unchanged: int

    def markdown(self) -> str:
        if not self.new:
            tail = f" It also fixes {len(self.fixed)}." if self.fixed else ""
            return f"### Pare guard\n\nThis change adds no new CI waste.{tail}\n"
        lines = ["### Pare guard", "", f"This change adds **{len(self.new)}** new source{'s' if len(self.new) != 1 else ''} "
                 f"of CI waste compared with `{self.base}`:", ""]
        for f in self.new:
            where = f"`{f.workflow}:{f.line}`" if f.line else f"`{f.workflow}`"
            lines += [f"- **{f.title}** ({where}, `{f.rule}`)", f"  {f.detail}", f"  **Fix:** {f.remedy}"]
        if self.fixed:
            lines += ["", f"It also fixes {len(self.fixed)} existing finding{'s' if len(self.fixed) != 1 else ''}."]
        return "\n".join(lines) + "\n"

    def text(self) -> str:
        if not self.new:
            return f"pare guard: no new CI waste compared with {self.base}" + (
                f" ({len(self.fixed)} fixed)" if self.fixed else "") + "\n"
        out = [f"pare guard: {len(self.new)} new finding(s) compared with {self.base}"]
        for f in self.new:
            out.append(f"  {f.workflow}:{f.line or 1}  {f.rule}  {f.title}")
            out.append(f"      Fix: {f.remedy}")
        return "\n".join(out) + "\n"

    def annotations(self) -> str:
        """GitHub Actions workflow commands, so findings show inline on the PR diff."""
        return "".join(
            f"::warning file={f.workflow},line={f.line or 1},title=Pare: {f.title}::{f.remedy}\n" for f in self.new)


def guard(root: str, base: str, head: str | None = None, default_branch: str = "main",
          disabled: set[str] | None = None) -> GuardResult:
    ctx = Context(default_branch=default_branch)
    before = run_rules(workflows_at(root, base), ctx, disabled)
    if head:
        after = run_rules(workflows_at(root, head), ctx, disabled)
    else:
        workflows, _errors = load_local_workflows(root)
        after = run_rules(workflows, ctx, disabled)
    # A renamed workflow keeps its findings: they are not new just because the path changed.
    moves = renamed_workflows(root, base, head)
    def moved(f: Finding) -> tuple:
        return (f.rule, moves.get(f.workflow, f.workflow), f.job)
    before_keys = {moved(f) for f in before}
    after_keys = {f.key for f in after}
    return GuardResult(
        base=base,
        new=[f for f in after if f.key not in before_keys],
        fixed=[f for f in before if moved(f) not in after_keys],
        unchanged=len(before_keys & after_keys),
    )

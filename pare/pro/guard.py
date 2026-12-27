"""PR guard: catch waste before it merges.

Compares the workflow files where the branch left a base ref with the working
tree (or another ref) and reports only the findings the change introduces.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field, replace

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


def workflows_at(root: str, ref: str) -> tuple[list[Workflow], list[str]]:
    """The workflows at a ref, and a "path: reason" line for each file that could not be read."""
    _git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    try:
        listing = _git(root, "ls-tree", "-z", "--name-only", ref, f"{WORKFLOW_DIR}/")
    except GuardError:
        return [], []
    out, errors = [], []
    for path in listing.split("\0"):   # -z: paths come unquoted, whatever characters they hold
        if path.endswith((".yml", ".yaml")):
            try:
                out.append(load_workflow(path, _git(root, "show", f"{ref}:{path}")))
            except WorkflowError as exc:
                errors.append(f"{path}: {exc}")
    return out, errors


def fork_point(root: str, base: str, head: str | None = None) -> str:
    """The commit a branch left `base` at, so waste that `base` has fixed since is not blamed on the branch.

    A shallow clone may not reach back that far; then `base` itself is the best there is.
    """
    try:
        return _git(root, "merge-base", base, head or "HEAD").strip() or base
    except GuardError:
        return base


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
    unread: list[str] = field(default_factory=list)   # "path: reason" for each workflow that could not be checked

    def _unread_markdown(self) -> str:
        if not self.unread:
            return ""
        return "\n**Not checked**, because the file could not be read as a workflow:\n\n" + "".join(
            f"- {e}\n" for e in self.unread)

    def markdown(self) -> str:
        if not self.new:
            tail = f" It also fixes {len(self.fixed)}." if self.fixed else ""
            return f"### Pare guard\n\nThis change adds no new CI waste.{tail}\n" + self._unread_markdown()
        lines = ["### Pare guard", "", f"This change adds **{len(self.new)}** new source{'s' if len(self.new) != 1 else ''} "
                 f"of CI waste compared with `{self.base}`:", ""]
        for f in self.new:
            where = f"`{f.workflow}:{f.line}`" if f.line else f"`{f.workflow}`"
            lines += [f"- **{f.title}** ({where}, `{f.rule}`)", f"  {f.detail}", f"  **Fix:** {f.remedy}"]
        if self.fixed:
            lines += ["", f"It also fixes {len(self.fixed)} existing finding{'s' if len(self.fixed) != 1 else ''}."]
        return "\n".join(lines) + "\n" + self._unread_markdown()

    def text(self) -> str:
        unread = "".join(f"pare guard: could not check {e}\n" for e in self.unread)
        if not self.new:
            return f"pare guard: no new CI waste compared with {self.base}" + (
                f" ({len(self.fixed)} fixed)" if self.fixed else "") + "\n" + unread
        out = [f"pare guard: {len(self.new)} new finding(s) compared with {self.base}"]
        for f in self.new:
            out.append(f"  {f.workflow}:{f.line or 1}  {f.rule}  {f.title}")
            out.append(f"      Fix: {f.remedy}")
        return "\n".join(out) + "\n" + unread

    def annotations(self) -> str:
        """GitHub Actions workflow commands, so findings show inline on the PR diff."""
        return "".join(
            f"::warning file={f.workflow},line={f.line or 1},title=Pare: {f.title}::{f.remedy}\n" for f in self.new
        ) + "".join(f"::warning title=Pare could not check a workflow::{e}\n" for e in self.unread)


def _places(f: Finding) -> set[tuple] | None:
    """Where in the workflow a finding applies, job first, for the rules that report a whole workflow at once."""
    if f.rule == "missing-timeout":
        return {(job,) for job in f.data["timeouts"]}
    if f.rule == "expensive-os-on-prs":
        return {(job, os) for job, oses in f.data["jobs"].items() for os in oses}
    if f.rule == "artifact-retention":
        jobs = [job for job, _step in f.data["steps"]]
        return {(job, jobs[:i].count(job)) for i, job in enumerate(jobs)}
    return None


def _added(old: Finding, new: Finding, wf: Workflow | None) -> list[str]:
    """Jobs where a finding the workflow already had now applies to something it did not before."""
    before, after = _places(old), _places(new)
    if not before or not after or wf is None:
        return []
    ids = [j.id for j in wf.jobs]
    fresh = {p[0] for p in after - before}
    # A renamed job is not new waste: each job that left the workflow accounts for one that joined it.
    left = {p[0] for p in before} - set(ids)
    joined = {job for job in fresh if job not in {p[0] for p in before}}
    if len(joined) <= len(left):
        fresh -= joined
    return [job for job in ids if job in fresh]


def guard(root: str, base: str, head: str | None = None, default_branch: str = "main",
          disabled: set[str] | None = None) -> GuardResult:
    ctx = Context(default_branch=default_branch)
    start = fork_point(root, base, head)
    old_files, _ = workflows_at(root, start)   # a file that was already broken has no baseline to compare with
    new_files, unread = workflows_at(root, head) if head else load_local_workflows(root)
    before, after = run_rules(old_files, ctx, disabled), run_rules(new_files, ctx, disabled)
    # A renamed workflow keeps its findings: they are not new just because the path changed.
    moves = renamed_workflows(root, start, head)
    def key(f: Finding, workflow: str | None) -> tuple:
        return f.rule, workflow, f.job if _places(f) is None else None
    baseline = {key(f, moves.get(f.workflow, f.workflow)): f for f in before}
    current = {key(f, f.workflow) for f in after}
    by_path = {w.path: w for w in new_files}
    new, unchanged = [], 0
    for f in after:
        old = baseline.get(key(f, f.workflow))
        if old is None:
            new.append(f)
            continue
        wf = by_path.get(f.workflow)
        jobs = _added(old, f, wf)
        if not jobs:
            unchanged += 1
            continue
        first = next(j for j in wf.jobs if j.id == jobs[0])
        names = ", ".join(f"`{j}`" for j in jobs)
        new.append(replace(f, line=first.line + 1, detail=f"This change adds it to {names}. {f.detail}"))
    # Findings in a file that can no longer be read have not been fixed.
    fixed = [f for k, f in baseline.items()
             if k not in current and not any(e.startswith(f"{k[1]}: ") for e in unread)]
    return GuardResult(base=base, new=new, fixed=fixed, unchanged=unchanged, unread=unread)

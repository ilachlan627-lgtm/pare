"""Auto-fix: patch workflow files without reformatting them.

Fixes are plain line insertions placed from the parser's source positions, so
comments, quoting and layout stay exactly as the author wrote them. Every patch
is then verified: the result must parse, and its parsed content may differ from
the original only at the keys the fix declared. A patch that fails that check
is dropped, never written.
"""

from __future__ import annotations

import difflib
import io
from dataclasses import dataclass, field
from typing import Any

from ..rules import Context, Finding, run_rules
from ..workflow import PR_EVENTS, Map, Seq, Workflow, WorkflowError, load_workflow, parse_yaml

Path = tuple


@dataclass
class Patch:
    start: int                 # 0-based line index; lines[start:end] are replaced
    end: int
    lines: list[str]
    allowed: list[Path]        # parsed-content paths this patch may change


@dataclass
class Applied:
    finding: Finding
    summary: str


@dataclass
class FileResult:
    path: str
    before: str
    after: str
    applied: list[Applied] = field(default_factory=list)
    skipped: list[tuple[Finding, str]] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.before != self.after

    def diff(self) -> str:
        """A unified diff. `difflib.unified_diff` ignores common lines in files of 200 lines or more, and then
        shows untouched lines as removed and added again; it has no way to turn that off."""
        if not self.changed:
            return ""
        a, b = (list(io.StringIO(text, newline="\n")) for text in (self.before, self.after))

        def span(start: int, end: int) -> str:
            return f"{start + 1 if end > start else start},{end - start}"

        def show(mark: str, lines: list[str]) -> list[str]:
            return [mark + (l if l.endswith("\n") else l + "\n\\ No newline at end of file\n") for l in lines]

        out = [f"--- a/{self.path}\n", f"+++ b/{self.path}\n"]
        for group in difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(3):
            out.append(f"@@ -{span(group[0][1], group[-1][2])} +{span(group[0][3], group[-1][4])} @@\n")
            for op, i1, i2, j1, j2 in group:
                out += show(" ", a[i1:i2]) if op == "equal" else show("-", a[i1:i2]) + show("+", b[j1:j2])
        return "".join(out)


# ---------------------------------------------------------------------------
# verification
# ---------------------------------------------------------------------------
def _normalise(data: Any) -> Any:
    """Plain structures, with `on` in mapping form so list->map rewrites compare cleanly."""
    def plain(x):
        if isinstance(x, dict):
            return {k: plain(v) for k, v in x.items()}
        if isinstance(x, list):
            return [plain(v) for v in x]
        return x
    out = plain(data)
    if isinstance(out, dict) and "on" in out:
        on = out["on"]
        if isinstance(on, str):
            on = {on: {}}
        elif isinstance(on, list):
            on = {str(e): {} for e in on}
        elif isinstance(on, dict):
            on = {k: ({} if v is None else v) for k, v in on.items()}
        out["on"] = on
    return out


def _diff(a: Any, b: Any, path: Path = ()) -> list[Path]:
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[Path] = []
        for k in list(a.keys()) + [k for k in b if k not in a]:
            if k not in a:
                out += _diff({} if isinstance(b[k], dict) else _Missing, b[k], path + (k,))
            elif k not in b:
                out.append(path + (k,))
            else:
                out += _diff(a[k], b[k], path + (k,))
        return out
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out += _diff(x, y, path + (i,))
        return out
    return [] if a == b and type(a) is type(b) else [path]


class _Missing:
    pass


def _duplicate_keys(data: Any, path: Path = (), seen: set | None = None) -> set[Path]:
    """Every mapping key written twice, by path. An anchor's node is visited once."""
    seen = set() if seen is None else seen
    out: set[Path] = set()
    if id(data) in seen:
        return out
    if isinstance(data, (dict, list)):
        seen.add(id(data))
    if isinstance(data, Map):
        out |= {path + (k,) for k in data.duplicates}
    if isinstance(data, dict):
        for k, v in data.items():
            out |= _duplicate_keys(v, path + (k,), seen)
    elif isinstance(data, list):
        for i, v in enumerate(data):
            out |= _duplicate_keys(v, path + (i,), seen)
    return out


def verify(before: str, after: str, allowed: list[Path]) -> str | None:
    """None when `after` differs from `before` only at allowed paths; else the reason."""
    try:
        raw_old, raw_new = parse_yaml(before), parse_yaml(after)
    except WorkflowError as exc:
        return f"patched file does not parse ({exc})"
    added = _duplicate_keys(raw_new) - _duplicate_keys(raw_old)
    if added:
        return "patch would repeat the key " + ".".join(str(p) for p in sorted(added, key=str)[0])
    old, new = _normalise(raw_old), _normalise(raw_new)
    changes = _diff(old, new)
    if not changes:
        return "patch changed nothing"
    for change in changes:
        if not any(change[: len(a)] == a for a in allowed):
            return "patch would change " + ".".join(str(p) for p in change)
    return None


# ---------------------------------------------------------------------------
# patch builders
# ---------------------------------------------------------------------------
def _indent(col: int) -> str:
    return " " * col


def _one_line_value(m: Map, key: str) -> bool:
    kl, _ = m.key_pos[key]
    sl, _sc, el, _ec = m.val_pos[key]
    return kl == sl == el and not isinstance(m[key], (dict, list))


def _key_col(m: Map) -> int:
    """The column a block mapping's keys start in. Its own `col` is the anchor's when it has one."""
    return min(m.key_pos.values())[1] if m.key_pos else m.col


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _above_comments(lines: list[str], line: int, col: int) -> int:
    """The line to insert at so that comments about the key at `line`, written above it, stay with it."""
    while line > 0 and lines[line - 1].startswith(_indent(col) + "#"):
        line -= 1
    return line


# Events that run on the ref, or carry the number, of a pull request or push without replacing its run.
SAME_REF_EVENTS = ("pull_request_review", "pull_request_review_comment", "merge_group", "create", "deployment",
                   "deployment_status")


def patch_concurrency(wf: Workflow, f: Finding, ctx: Context) -> Patch | str:
    """Cancel superseded runs, and give every run that must not be cancelled a group of its own.

    A run that shares a group is not just at risk of cancellation: GitHub holds it pending while
    another run in the group is in progress, and drops it if a newer one queues behind it. So pushes
    to the default branch, tags, schedules and merge queues get `github.run_id`, which no other run
    has, and only the runs that should be cancelled share a group. Tags need saying: publishing a
    release starts a `push` run and a `release` run on the same tag ref, and one would cancel the other.
    So do SAME_REF_EVENTS: a review must not cancel the build of the pull request it is about.
    """
    if wf.concurrency is not None:
        return "workflow already has a `concurrency` block; edit it by hand"
    if "workflow_call" in wf.triggers:
        return ("workflow is also reusable (`workflow_call`): inside a call, `github.workflow` is the caller's "
                "name, so a group here can collide with the caller's and GitHub cancels it; edit it by hand")
    jobs_line = wf.raw.key_line("jobs")
    if jobs_line is None or wf.raw.flow:
        return "no top-level block `jobs:` key"
    at = _above_comments(wf.lines, jobs_line, wf.raw.key_pos["jobs"][1])
    pr_events = [e for e in PR_EVENTS if e in wf.triggers]
    push = wf.triggers.get("push") if "push" in wf.triggers else False
    branch_pushes = push is not False and not (isinstance(push, dict) and ("branches" in push or "branches-ignore" in push))
    if branch_pushes or not pr_events:
        cond = f"github.ref != 'refs/heads/{ctx.default_branch}' && !startsWith(github.ref, 'refs/tags/')"
        cond += "".join(f" && github.event_name != '{e}'" for e in SAME_REF_EVENTS if e in wf.triggers)
        if "pull_request_target" in pr_events:
            cond = f"({cond}) || github.event_name == 'pull_request_target'"
        key = f"({cond}) && (github.event.pull_request.number || github.ref) || github.run_id"
    else:
        cond = " || ".join(f"github.event_name == '{e}'" for e in pr_events)
        key = "github.event.pull_request.number || github.run_id"  # every PR event has a number
        if wf.has_trigger(*SAME_REF_EVENTS):                          # and so does a review
            key = f"({cond}) && {key}"
    name = "${{ github.workflow }}"
    if len(pr_events) > 1:
        name += "-${{ github.event_name }}"   # both start for the same commit, with the same number
    if any(j.raw.get("concurrency") for j in wf.jobs):
        name += "-run"   # a job waiting for a group its own run holds is a deadlock, and GitHub cancels the run
    block = [
        "concurrency:",
        f"  group: {name}-${{{{ {key} }}}}",
        f"  cancel-in-progress: ${{{{ {cond} }}}}",
        "",
    ]
    return Patch(at, at, block, [("concurrency",)])


def patch_duplicates(wf: Workflow, f: Finding, ctx: Context) -> Patch | str:
    branch = f.data.get("branch") or ctx.default_branch
    on = wf.raw.get("on")
    key_line, key_col = wf.raw.key_pos["on"]
    lines = wf.lines
    allowed = [("on", "push", "branches")]
    filters = [f"branches: [{branch}]"]
    if f.data.get("tags"):   # a branch filter alone would also stop tag pushes
        filters.append("tags: ['**']")
        allowed.append(("on", "push", "tags"))
    if isinstance(on, Seq) or isinstance(on, str):
        events = [on] if isinstance(on, str) else list(on)
        if not all(isinstance(e, str) for e in events):
            return "`on` list has non-string entries"
        last = wf.raw.val_pos["on"][2] if (isinstance(on, str) or on.flow) else max(l for l, _ in on.item_pos)
        if any("#" in lines[i] for i in range(key_line, last + 1)):
            return "`on` has inline comments; edit it by hand"
        ind = _indent(key_col)
        new = [f"{ind}on:"]
        for e in events:
            new.append(f"{ind}  {e}:")
            if e == "push":
                new += [f"{ind}    {line}" for line in filters]
        return Patch(key_line, last + 1, new, allowed)
    if isinstance(on, Map) and not on.flow:
        push = on.get("push")
        p_line, p_col = on.key_pos["push"]
        if push is None:
            if lines[p_line].split("#")[0].rstrip().endswith("push:"):
                return Patch(p_line + 1, p_line + 1, [_indent(p_col + 2) + line for line in filters], allowed)
            return "`push:` has an inline value; edit it by hand"
        if isinstance(push, Map) and ("branches" in push or "branches-ignore" in push):
            return "`push` already filters branches; edit it by hand"
        if isinstance(push, Map) and not push.flow and push:
            return Patch(p_line + 1, p_line + 1, [_indent(_key_col(push)) + line for line in filters], allowed)
    return "`on` is written in a form Pare does not rewrite"


def patch_timeouts(wf: Workflow, f: Finding, ctx: Context) -> list[Patch] | str:
    patches: list[Patch] = []
    for job in wf.jobs:
        t = f.data.get("timeouts", {}).get(job.id)
        if not t or job.timeout is not None or job.raw.flow:
            continue
        m = job.raw
        if "runs-on" in m.key_pos and _one_line_value(m, "runs-on"):
            line, col = m.key_pos["runs-on"]
            at = line + 1
        elif "steps" in m.key_pos:
            line, col = m.key_pos["steps"]
            at = _above_comments(wf.lines, line, col)
        else:
            continue
        lines = [f"{_indent(col)}timeout-minutes: {int(t['minutes'])}"]
        same = next((p for p in patches if p.start == at and p.lines == lines), None)
        if same:   # a job reused through a YAML anchor: one insertion covers both
            same.allowed.append(("jobs", job.id, "timeout-minutes"))
            continue
        patches.append(Patch(at, at, lines, [("jobs", job.id, "timeout-minutes")]))
    return patches or "no job could be patched safely"


def _patch_step_input(wf: Workflow, job_id: str, step_index: int, key: str, value: Any) -> Patch | str:
    job = next((j for j in wf.jobs if j.id == job_id), None)
    step = next((s for s in job.steps if s.index == step_index), None) if job else None
    if not step or step.raw.flow:
        return "step not found or written inline"
    m = step.raw
    allowed = [("jobs", job_id, "steps", step_index, "with", key)]
    w = m.get("with")
    if isinstance(w, Map) and w and not w.flow and "with" in m.key_pos:
        at = m.key_pos["with"][0] + 1   # straight after `with:`, above any comment on its first input
        return Patch(at, at, [f"{_indent(_key_col(w))}{key}: {value}"], allowed)
    if w is None and "with" not in m and "uses" in m.key_pos and _one_line_value(m, "uses"):
        line, col = m.key_pos["uses"]
        return Patch(line + 1, line + 1, [f"{_indent(col)}with:", f"{_indent(col + 2)}{key}: {value}"], allowed)
    return "step layout is unusual; edit it by hand"


def patch_cache(wf: Workflow, f: Finding, ctx: Context) -> Patch | str:
    return _patch_step_input(wf, f.job or "", f.data["step"], f.data["input"], f.data["manager"])


def patch_retention(wf: Workflow, f: Finding, ctx: Context) -> list[Patch] | str:
    out: list[Patch] = []
    for job_id, idx in f.data.get("steps", []):
        p = _patch_step_input(wf, job_id, idx, "retention-days", f.data.get("days", 7))
        if not isinstance(p, Patch):
            continue
        same = next((q for q in out if q.start == p.start), None)
        if same:   # a step reused through a YAML anchor: one insertion covers both
            same.allowed += p.allowed
        else:
            out.append(p)
    return out or "no upload-artifact step could be patched safely"


BUILDERS = {
    "superseded-runs": (patch_concurrency, "cancel superseded runs"),
    "duplicate-runs": (patch_duplicates, "stop building pull request commits twice"),
    "missing-timeout": (patch_timeouts, "add job timeouts"),
    "uncached-dependencies": (patch_cache, "cache dependencies"),
    "artifact-retention": (patch_retention, "shorten artifact retention"),
}


def _apply(text: str, patches: list[Patch]) -> str:
    """Splice the patches in. Lines the patches don't replace keep their own line endings."""
    nl = _newline(text)
    lines = text.splitlines(keepends=True)
    trailing = bool(lines) and lines[-1] != lines[-1].splitlines()[0]
    if lines and not trailing:
        lines[-1] += nl
    for p in sorted(patches, key=lambda p: p.start, reverse=True):
        lines[p.start:p.end] = [line + nl for line in p.lines]
    out = "".join(lines)
    return out[: -len(nl)] if out and not trailing else out


def fix_workflow(path: str, text: str, ctx: Context, include_review: bool = False,
                 only: set[str] | None = None) -> FileResult:
    """Apply every eligible fix to one workflow, one verified patch at a time."""
    result = FileResult(path, text, text)
    levels = {"auto", "review"} if include_review else {"auto"}
    tried: set[tuple] = set()
    while True:   # ends because each finding is tried once
        try:
            wf = load_workflow(path, result.after)
        except WorkflowError:
            break
        pending = [f for f in run_rules([wf], ctx) if f.rule in BUILDERS and f.key not in tried
                   and (only is None or f.rule in only)]
        if not pending:
            break
        f = pending[0]
        tried.add(f.key)
        if f.fix not in levels:
            if f.fix == "review":
                result.skipped.append((f, "needs review; re-run with --include-review"))
            elif f.data.get("blocked"):
                result.skipped.append((f, f.data["blocked"]))
            continue
        builder, summary = BUILDERS[f.rule]
        built = builder(wf, f, ctx)
        if isinstance(built, str):
            result.skipped.append((f, built))
            continue
        patches = built if isinstance(built, list) else [built]
        candidate = _apply(result.after, patches)
        problem = verify(result.after, candidate, [a for p in patches for a in p.allowed])
        if problem:
            result.skipped.append((f, f"not applied: {problem}"))
            continue
        result.after = candidate
        result.applied.append(Applied(f, summary))
    return result


def fix_all(workflows: list[Workflow], ctx: Context, include_review: bool = False,
            only: set[str] | None = None) -> list[FileResult]:
    return [fix_workflow(w.path, w.text, ctx, include_review, only) for w in workflows]

"""Parse GitHub Actions workflow files, keeping source positions.

PyYAML gives us a node tree with line/column marks. We turn it into plain
dicts and lists that remember where every key and value sits in the file, so
rules can point at a line and the fixer can edit text without reformatting
anything the author wrote.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import yaml

try:  # libyaml is ~10x faster when present
    from yaml import CSafeLoader as _Loader
except ImportError:  # pragma: no cover
    from yaml import SafeLoader as _Loader


class WorkflowError(ValueError):
    pass


class Map(dict):
    """A YAML mapping that remembers where its keys and values are."""

    def __init__(self):
        super().__init__()
        self.line = 0          # first line of the mapping (0-based)
        self.col = 0
        self.flow = False      # written as {a: b}
        self.key_pos: dict[str, tuple[int, int]] = {}
        self.val_pos: dict[str, tuple[int, int, int, int]] = {}  # start line/col, end line/col
        self.duplicates: list[str] = []   # keys written twice; GitHub rejects such a workflow

    def key_line(self, key: str) -> int | None:
        p = self.key_pos.get(key)
        return p[0] if p else None


class Seq(list):
    def __init__(self):
        super().__init__()
        self.line = 0
        self.col = 0
        self.flow = False
        self.item_pos: list[tuple[int, int]] = []


def _convert(node: yaml.Node, loader) -> Any:
    if isinstance(node, yaml.MappingNode):
        out = Map()
        out.line, out.col = node.start_mark.line, node.start_mark.column
        out.flow = bool(node.flow_style)
        for k_node, v_node in node.value:
            if k_node.tag == "tag:yaml.org,2002:merge":
                merged = _convert(v_node, loader)
                sources = merged if isinstance(merged, list) else [merged]
                for src in sources:
                    if isinstance(src, dict):
                        for mk, mv in src.items():
                            out.setdefault(mk, mv)
                continue
            # Keep keys as written: YAML 1.1 would turn `on:` into True.
            key = k_node.value if isinstance(k_node, yaml.ScalarNode) else str(_convert(k_node, loader))
            if key in out.key_pos:
                out.duplicates.append(key)
            out[key] = _convert(v_node, loader)
            out.key_pos[key] = (k_node.start_mark.line, k_node.start_mark.column)
            out.val_pos[key] = (
                v_node.start_mark.line, v_node.start_mark.column,
                v_node.end_mark.line, v_node.end_mark.column,
            )
        return out
    if isinstance(node, yaml.SequenceNode):
        out = Seq()
        out.line, out.col = node.start_mark.line, node.start_mark.column
        out.flow = bool(node.flow_style)
        for item in node.value:
            out.append(_convert(item, loader))
            out.item_pos.append((item.start_mark.line, item.start_mark.column))
        return out
    if isinstance(node, yaml.ScalarNode):
        # Expressions and version-like strings stay strings; real bools/ints convert.
        if node.style in ("'", '"', "|", ">"):
            return node.value
        try:
            return loader.construct_object(node, deep=True)
        except Exception:
            return node.value
    return None


def parse_yaml(text: str) -> Any:
    loader = _Loader(text)
    try:
        node = loader.get_single_node()
        return _convert(node, loader) if node is not None else None
    except yaml.YAMLError as exc:
        raise WorkflowError(str(exc).replace("\n", " ")) from exc
    finally:
        loader.dispose()


# --------------------------------------------------------------------------
# Workflow model
# --------------------------------------------------------------------------

_EXPR = re.compile(r"\$\{\{.*?\}\}", re.S)

PR_EVENTS = ("pull_request", "pull_request_target")

# setup-* actions that can cache dependencies with a single input. Next to each manager's install
# commands are the file names the action keys its cache on: with none of them, it fails the job.
# `root_only`: the action looks for them at the top of the workspace, not in every folder.
SETUP_CACHE = {
    "actions/setup-node": {
        "input": "cache",
        "root_only": True,
        "managers": {
            "pnpm": (r"\bpnpm\s+(i|install|ci)\b|\bpnpm\s+-r\b", ["pnpm-lock.yaml"]),
            "yarn": (r"\byarn(\s+install|\s+--frozen-lockfile|\s+--immutable|\s*$)", ["yarn.lock"]),
            "npm": (r"\bnpm\s+(ci|i|install)\b(?![^&|;\n]*\s(-g|--global)\b)", ["package-lock.json", "npm-shrinkwrap.json", "yarn.lock"]),
        },
    },
    "actions/setup-python": {
        "input": "cache",
        "root_only": False,
        "managers": {
            "poetry": (r"\bpoetry\s+install\b", ["poetry.lock"]),
            "pipenv": (r"\bpipenv\s+(install|sync)\b", ["Pipfile.lock"]),
            "pip": (r"\bpip3?\s+install\b|\bpython3?\s+-m\s+pip\s+install\b",
                    ["requirements.txt", "pyproject.toml"]),
        },
    },
    "actions/setup-java": {
        "input": "cache",
        "root_only": False,
        "managers": {
            "gradle": (r"\bgradlew?\b", ["*.gradle", "*.gradle.kts", "gradle-wrapper.properties"]),
            "maven": (r"\bmvnw?\b", ["pom.xml"]),
            "sbt": (r"\bsbt\b", ["*.sbt"]),
        },
    },
}

# Actions that already cache on their own, or that are a cache.
CACHING_ACTIONS = (
    "actions/cache", "swatinem/rust-cache", "astral-sh/setup-uv",
    "gradle/actions/setup-gradle", "gradle/gradle-build-action", "ruby/setup-ruby",
    "actions/setup-go", "bahmutov/npm-install", "mozilla-actions/sccache-action",
    "docker/build-push-action", "jdx/mise-action", "oven-sh/setup-bun", "prefix-dev/setup-pixi",
    "pypa/cibuildwheel", "hendrikmuhs/ccache-action", "moonrepo/setup-rust",
)


@dataclass
class Step:
    index: int
    raw: Map
    uses: str | None
    run: str | None
    name: str | None
    line: int

    @property
    def action(self) -> str | None:
        """`actions/setup-node` from `actions/setup-node@v4`."""
        if not self.uses:
            return None
        return self.uses.split("@", 1)[0].strip().lower()

    @property
    def inputs(self) -> dict:
        w = self.raw.get("with")
        return w if isinstance(w, dict) else {}

    def display_names(self) -> list[str]:
        """Names this step can have in the API's job step list."""
        if self.name:
            return [self.name]
        if self.uses:
            return [f"Run {self.uses}"]
        if self.run:
            return [f"Run {self.run.strip().splitlines()[0]}"] if self.run.strip() else []
        return []


@dataclass
class Job:
    id: str
    raw: Map
    line: int
    name: str | None
    runs_on: Any
    steps: list[Step] = field(default_factory=list)

    @property
    def is_reusable_call(self) -> bool:
        return isinstance(self.raw.get("uses"), str)

    @property
    def timeout(self) -> Any:
        return self.raw.get("timeout-minutes")

    @property
    def matrix(self) -> Any:
        strategy = self.raw.get("strategy")
        return strategy.get("matrix") if isinstance(strategy, dict) else None

    def name_pattern(self) -> re.Pattern:
        """Regex that matches this job's display name in run history."""
        if self.name:
            parts = _EXPR.split(str(self.name))
            body = ".*?".join(re.escape(p) for p in parts)
            # GitHub appends the matrix values to a name with no expression in it:
            # `name: Build` with a matrix runs as "Build (ubuntu-latest)".
            matrix = r"(?: \(.*\))?" if len(parts) == 1 else ""
            # Callers of reusable workflows show as "caller / callee".
            return re.compile(rf"^(?:{body}){matrix}(?: / .*)?$", re.S)
        return re.compile(rf"^{re.escape(self.id)}(?: \(.*\))?(?: / .*)?$", re.S)

    def runner_labels(self) -> list[str]:
        """Runner labels this job can use, including matrix-driven ones."""
        ro = self.runs_on
        labels: list[str] = []
        if isinstance(ro, str):
            labels.append(ro)
        elif isinstance(ro, list):
            labels.extend(str(x) for x in ro)
        elif isinstance(ro, dict):
            lab = ro.get("labels")
            if isinstance(lab, str):
                labels.append(lab)
            elif isinstance(lab, list):
                labels.extend(str(x) for x in lab)
        out: list[str] = []
        for lab in labels:
            if "${{" in lab:
                out.extend(_matrix_values_for(lab, self.matrix))
                # literal fallbacks inside the expression, e.g. matrix.os || 'ubuntu-latest'
                out.extend(re.findall(r"'([^']+)'", lab))
            else:
                out.append(lab)
        return [o for o in out if isinstance(o, str)]


def _matrix_values_for(expr: str, matrix: Any) -> list[str]:
    if not isinstance(matrix, dict):
        return []
    found: list[str] = []
    for path in re.findall(r"matrix\.([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)", expr):
        key, *inner = path.split(".")
        vals, inc = matrix.get(key), matrix.get("include")
        rows = list(vals) if isinstance(vals, list) else []
        if isinstance(inc, list):
            rows += [row[key] for row in inc if isinstance(row, dict) and key in row]
        for v in rows:
            for part in inner:       # `matrix.config.os` with `config: [{os: windows-latest}]`
                v = v.get(part) if isinstance(v, dict) else None
            if isinstance(v, (str, int, float)):
                found.append(str(v))
    return found


@dataclass
class Workflow:
    path: str
    text: str
    raw: Map
    name: str
    triggers: dict[str, Any]      # event -> config (None when bare)
    on_style: str                 # "string" | "list" | "map"
    jobs: list[Job]

    @property
    def lines(self) -> list[str]:
        return self.text.splitlines()

    def has_trigger(self, *events: str) -> bool:
        return any(e in self.triggers for e in events)

    @property
    def concurrency(self) -> Any:
        return self.raw.get("concurrency")

    def cancels_in_progress(self) -> bool:
        """True when the workflow (or every job) cancels superseded runs."""
        if _cancels(self.concurrency):
            return True
        real = [j for j in self.jobs]
        return bool(real) and all(_cancels(j.raw.get("concurrency")) for j in real)

    def job_for_api_name(self, api_name: str) -> Job | None:
        best: Job | None = None
        for job in self.jobs:
            if job.name_pattern().match(api_name or ""):
                # Prefer the most specific (longest literal) match.
                if best is None or len(str(job.name or job.id)) > len(str(best.name or best.id)):
                    best = job
        return best


def _cancels(conc: Any) -> bool:
    if not isinstance(conc, dict):
        return False
    cip = conc.get("cancel-in-progress")
    if cip is True:
        return True
    return isinstance(cip, str) and "${{" in cip  # conditional cancellation still counts


def load_workflow(path: str, text: str) -> Workflow:
    data = parse_yaml(text)
    if not isinstance(data, Map):
        raise WorkflowError("workflow file is not a mapping")
    on = data.get("on")
    triggers: dict[str, Any] = {}
    style = "map"
    if isinstance(on, str):
        triggers[on] = None
        style = "string"
    elif isinstance(on, list):
        for ev in on:
            if isinstance(ev, str):
                triggers[ev] = None
        style = "list"
    elif isinstance(on, dict):
        for ev, cfg in on.items():
            triggers[str(ev)] = cfg
    jobs_raw = data.get("jobs")
    jobs: list[Job] = []
    if isinstance(jobs_raw, Map):
        for job_id, body in jobs_raw.items():
            if not isinstance(body, Map):
                continue
            steps: list[Step] = []
            steps_raw = body.get("steps")
            if isinstance(steps_raw, Seq):
                for i, s in enumerate(steps_raw):
                    if not isinstance(s, Map):
                        continue
                    uses = s.get("uses") if isinstance(s.get("uses"), str) else None
                    run = s.get("run") if isinstance(s.get("run"), str) else None
                    name = str(s["name"]) if s.get("name") is not None else None
                    steps.append(Step(i, s, uses, run, name, steps_raw.item_pos[i][0]))
            jobs.append(Job(
                id=str(job_id), raw=body, line=jobs_raw.key_pos.get(job_id, (body.line,))[0],   # merged in: no key
                name=str(body["name"]) if body.get("name") is not None else None,
                runs_on=body.get("runs-on"), steps=steps,
            ))
    name = str(data.get("name") or path.rsplit("/", 1)[-1])
    return Workflow(path=path, text=text, raw=data, name=name, triggers=triggers, on_style=style, jobs=jobs)

"""Report GitHub Actions compatibility using a bounded YAML syntax tree."""
from math import prod
import re

import yaml

from .workflow import (
    MAX_JOBS,
    MAX_MATRIX_AXES,
    _ARTIFACT_NAME,
    _MATRIX_AXIS,
    _MATRIX_REFERENCE,
    _WorkflowLoader,
    _yaml_text,
)


_STR = "tag:yaml.org,2002:str"
_NULL = "tag:yaml.org,2002:null"
_UNSUPPORTED = "unsupported"
_INTEGRATION = "requires_integration"
_TRANSLATED = "translated"
_NATIVE = "native"
_EVENTS = {"push": "push", "pull_request": "pull_request", "workflow_dispatch": "manual"}
_LINUX_RUNNER = re.compile(r"ubuntu-(?:latest|\d{2}\.\d{2})")
_WINDOWS_RUNNER = re.compile(r"windows-(?:latest|\d{4})")
_GITHUB_COMMAND = re.compile(
    r"\bGITHUB_(?:STATE|TOKEN|WORKSPACE|EVENT_PATH)\b"
    r"|::(?:add-mask|set-output|save-state|warning|error|notice|group|endgroup)\b"
)

_UNKNOWN = (_UNSUPPORTED, "Kazeni has no equivalent for this field.",
            "Review the field and replicate the required behavior in a native workflow.")
_ENV = (_UNSUPPORTED, "GitHub environment scoping and precedence are unavailable.",
        "Set non-secret variables explicitly in the relevant native command.")
_DEFAULTS = (_UNSUPPORTED, "GitHub shell and working directory defaults are unavailable.",
             "Use the platform shell and set the directory inside each affected command.")
_PERMISSIONS = (_INTEGRATION, "GitHub token permissions and OIDC are unavailable.",
                "Move API operations to a separately authorized integration.")
_CONCURRENCY = (_UNSUPPORTED, "The GitHub run or job concurrency group will not take effect.",
                "Coordinate admission and cancellation outside the workflow.")
_OUTPUTS = (_TRANSLATED, "Native jobs can declare outputs built from the outputs of their steps.",
            "Declare outputs on the native job, or let kazeni ci import translate them.")
_ACTION_OUTPUTS = (_UNSUPPORTED, "Outputs of GitHub actions are unavailable.",
                   "Write the value to KAZENI_OUTPUT in a native step.")
_CACHE = (_UNSUPPORTED, "GitHub cache lookup and restore semantics are unavailable.",
          "Use an owner-approved dependency or a tool already available on the platform.")
_GATES = (_UNSUPPORTED, "GitHub environment gates and deployments are unavailable.",
          "Keep approvals and deployment in independent tooling.")
_SECRETS = (_INTEGRATION, "GitHub secret injection is unavailable.",
            "Move credentialed operations to a separately authorized integration.")
_CONDITION = (_TRANSLATED, "Native jobs and steps can have conditions on earlier results and outputs.",
              "Write a native condition, or let kazeni ci import translate it. Other GitHub contexts are unavailable.")
_LOCAL_SCRIPT = (_NATIVE, "Kazeni can run shell commands in the platform guest.",
                 "Check that the command and its toolchain match the target platform shell.")

_ROOT_FIELDS = {
    "name": (_NATIVE, "Kazeni workflows can carry a display name.", "Copy the workflow name."),
    "run-name": (_UNSUPPORTED, "Dynamic run names are unavailable.", "Use a static workflow name."),
    "env": _ENV, "defaults": _DEFAULTS, "permissions": _PERMISSIONS,
    "concurrency": _CONCURRENCY, "cache-mode": _CACHE,
}
_JOB_FIELDS = {
    "name": (_TRANSLATED, "Kazeni identifies jobs by their mapping keys.",
             "Use a stable native job ID."),
    "needs": (_TRANSLATED, "Kazeni can wait on declared jobs and all their matrix variants.",
              "Specify native needs as a list of job IDs."),
    "timeout-minutes": (_TRANSLATED, "Kazeni job deadlines include admission and startup.",
                        "Set timeout_minutes between 1 and 60."),
    "uses": (_UNSUPPORTED, "Reusable GitHub workflows cannot be called.",
             "Write the required jobs as native jobs in the calling workflow."),
    "environment": _GATES, "env": _ENV, "defaults": _DEFAULTS, "outputs": _OUTPUTS,
    "permissions": _PERMISSIONS, "concurrency": _CONCURRENCY, "cache-mode": _CACHE,
    "if": _CONDITION, "secrets": _SECRETS,
    "container": (_TRANSLATED, "Linux jobs can run their steps in a container offline, from an image that the owner approved.",
                  "Specify a native container and approve its image with kazeni ci containers pull."),
    "services": (_TRANSLATED, "Linux jobs can run service containers offline, from images that the owner approved.",
                 "Specify native services and approve each image with kazeni ci containers pull."),
    "continue-on-error": (_UNSUPPORTED, "A failed native step fails its job.",
                          "Handle any acceptable failures explicitly in the command."),
    "with": (_UNSUPPORTED, "Reusable workflow inputs are unavailable.",
             "Use explicit native jobs and fixed command arguments."),
}
_STEP_FIELDS = {
    "name": (_NATIVE, "Kazeni steps can carry display names.", "Copy the step name."),
    "id": (_NATIVE, "Kazeni steps can have an ID, and later steps can use their outputs.", "Copy the step ID."),
    "if": _CONDITION, "env": _ENV, "shell": _DEFAULTS, "working-directory": _DEFAULTS,
    "continue-on-error": _JOB_FIELDS["continue-on-error"],
    "timeout-minutes": (_UNSUPPORTED, "GitHub per-step timeout overrides are unavailable.",
                        "Use a native job deadline and choose commands within the runner limit."),
    "with": (_UNSUPPORTED, "GitHub action inputs are unavailable.",
             "Adapt the action parameters to explicit command or dependency settings."),
}


class _ActionsLoader(_WorkflowLoader):
    # GitHub's on key is a string. Preserve it without treating true/false as strings.
    yaml_implicit_resolvers = {
        first: [(tag, pattern) for tag, pattern in rules if tag != "tag:yaml.org,2002:bool"]
        for first, rules in _WorkflowLoader.yaml_implicit_resolvers.items()
    }


_ActionsLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), "tTfF"
)


def _string(node):
    if isinstance(node, yaml.ScalarNode) and node.tag == _STR:
        return node.value
    return ""


def _field(path, key):
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key):
        return f"{path}.{key}"
    return f"{path}[{key[:64]!r}]"


class _Report:
    def __init__(self):
        self.findings = []

    def add(self, node, path, feature, rule):
        status, impact, remedy = rule
        self.findings.append({
            "feature": feature, "status": status, "path": path,
            "line": node.start_mark.line + 1, "column": node.start_mark.column + 1,
            "impact": impact, "remedy": remedy,
        })

    def mapping(self, node, path):
        if isinstance(node, yaml.MappingNode):
            return node.value
        self.add(node, path, "invalid_structure",
                 (_UNSUPPORTED, "This field needs a mapping.", "Check the GitHub Actions YAML shape."))
        return ()

    def on(self, node, path):
        if isinstance(node, yaml.MappingNode):
            events = ((key.value, key, value) for key, value in node.value)
        else:
            nodes = node.value if isinstance(node, yaml.SequenceNode) else [node]
            events = ((_string(item), item, None) for item in nodes)
        for event, location, options in events:
            event_path = _field(path, event)
            if event in _EVENTS:
                self.add(location, event_path, "trigger",
                         (_TRANSLATED, "Kazeni can run for the equivalent trigger.",
                          f"Declare {_EVENTS[event]} in the native triggers list."))
            else:
                self.add(location, event_path, "trigger",
                         (_UNSUPPORTED, "Kazeni does not subscribe to this GitHub event.",
                          "Dispatch a supported trigger through an independently configured integration."))
            if isinstance(options, yaml.MappingNode):
                for key, _ in options.value:
                    self.add(key, _field(event_path, key.value), "trigger_options",
                             (_UNSUPPORTED, "GitHub trigger options do not carry over.",
                              "Apply the required filters or inputs outside the native workflow."))
            elif options is not None and options.tag != _NULL:
                self.add(options, event_path, "trigger_options",
                         (_UNSUPPORTED, "GitHub trigger options do not carry over.",
                          "Configure the trigger outside the native workflow."))

    def runner(self, node, path):
        label = _string(node)
        target = None
        if label == "linux-x64" or _LINUX_RUNNER.fullmatch(label):
            target = "linux-x64"
        elif label == "windows-x64" or _WINDOWS_RUNNER.fullmatch(label):
            target = "windows-x64"
        if target:
            rule = (_TRANSLATED, "GitHub hosted images and their installed tools differ from Kazeni.",
                    f"Select {target} and verify the owner-configured image and tools.")
        elif _MATRIX_REFERENCE.fullmatch(label):
            rule = (_TRANSLATED, "Kazeni can select a target from a simple matrix axis.",
                    "Map every referenced value to linux-x64 or windows-x64.")
        else:
            rule = (_UNSUPPORTED, "This GitHub runner selector has no direct Kazeni equivalent.",
                    "Choose a native x86-64 platform and verify the required tools.")
        self.add(node, path, "runner", rule)

    def strategy(self, node, path):
        for key_node, value in self.mapping(node, path):
            key = key_node.value
            child_path = _field(path, key)
            if key != "matrix":
                self.add(key_node, child_path, f"strategy.{key[:64]}",
                         (_UNSUPPORTED, "GitHub matrix scheduling options do not carry over.",
                          "Use the native scheduler and explicitly model the required jobs."))
                continue
            if not isinstance(value, yaml.MappingNode):
                self.add(value, child_path, "matrix",
                         (_UNSUPPORTED, "Computed matrices are unavailable.",
                          "Declare the matrix axes and their values explicitly."))
                continue
            if not 1 <= len(value.value) <= MAX_MATRIX_AXES:
                self.add(value, child_path, "matrix",
                         (_UNSUPPORTED, "This matrix has an unsupported number of axes.",
                          f"Use 1 to {MAX_MATRIX_AXES} native axes."))
            axis_sizes = []
            for axis, entries in value.value:
                axis_path = _field(child_path, axis.value)
                item_values = [_string(item) for item in entries.value] if isinstance(
                    entries, yaml.SequenceNode
                ) else []
                if axis.value in {"include", "exclude"}:
                    rule = (_UNSUPPORTED, "Kazeni expands full Cartesian products.",
                            "Declare exceptional combinations as separate native jobs.")
                elif (not _MATRIX_AXIS.fullmatch(axis.value)
                      or not item_values
                      or len(set(item_values)) != len(item_values)
                      or any(not _ARTIFACT_NAME.fullmatch(item) for item in item_values)):
                    rule = (_UNSUPPORTED, "This matrix axis cannot be copied to Kazeni as written.",
                            "Use a simple axis name and a list of safe quoted string values.")
                else:
                    axis_sizes.append(len(item_values))
                    rule = (_TRANSLATED, "Kazeni expands bounded lists of string values.",
                            "Move axes to job.matrix and use Kazeni platform labels for an os axis.")
                self.add(axis, axis_path, "matrix_axis", rule)
            if prod(axis_sizes) > MAX_JOBS:
                self.add(value, child_path, "matrix_size",
                         (_UNSUPPORTED, f"This matrix expands beyond {MAX_JOBS} native jobs.",
                          "Reduce the axes or split the workflow into independently run workflows."))

    def action_use(self, node, path):
        value = _string(node)
        action, _, ref = value.partition("@")
        if not ref:
            action = ""
        if action == "actions/checkout":
            feature = "checkout"
            rule = (_TRANSLATED, "Kazeni jobs already receive the pinned source checkout.",
                    "Remove checkout and review any custom ref, history, submodule or path options.")
        elif action == "actions/upload-artifact":
            feature = "artifact_upload"
            rule = (_TRANSLATED, "Kazeni collects named regular files from successful jobs.",
                    "Declare explicit native artifacts and adapt any globs, directories or retention.")
        elif action == "actions/download-artifact":
            feature = "artifact_download"
            rule = (_TRANSLATED, "Native jobs can receive the artifacts of the jobs they need.",
                    "Declare inputs on the native job, or let kazeni ci import translate the step.")
        elif action == "actions/cache" or action.startswith("actions/cache/"):
            feature = "cache"
            rule = (_TRANSLATED, "Native jobs can keep files between runs. Entries of unmerged branches stay separate.",
                    "Declare cache on the native job, or let kazeni ci import translate the step.")
        elif action.startswith("actions/setup-"):
            feature = "toolchain_setup"
            rule = (_INTEGRATION, "GitHub toolchain downloads do not run in Kazeni.",
                    "Use a toolchain in the runner image or request an owner-approved dependency.")
        elif value.startswith("docker://"):
            feature = "container_action"
            rule = (_UNSUPPORTED, "GitHub Docker actions do not run in Kazeni.",
                    "Use a native command and a runner image with the required tools.")
        elif value.startswith("./"):
            feature = "local_action"
            rule = (_UNSUPPORTED, "Referenced local action metadata is not interpreted.",
                    "Review the action and write its required behavior as native steps.")
        else:
            feature = "external_action"
            rule = (_INTEGRATION, "Kazeni does not execute external GitHub action references.",
                    "Review the action and replace it with a native command or a separate integration.")
        self.add(node, path, feature, rule)

    def steps(self, node, path):
        if not isinstance(node, yaml.SequenceNode):
            self.add(node, path, "invalid_structure",
                     (_UNSUPPORTED, "Steps must be a sequence.", "Check the GitHub Actions YAML shape."))
            return
        for index, step in enumerate(node.value, 1):
            step_path = f"{path}[{index}]"
            for key, value in self.mapping(step, step_path):
                field = key.value
                child = _field(step_path, field)
                if field == "uses":
                    self.action_use(value, child)
                elif field == "run":
                    rule = _LOCAL_SCRIPT if _string(value).strip() else (
                        _UNSUPPORTED, "A native step needs a nonempty shell command.",
                        "Supply a shell command as a string."
                    )
                    self.add(key, child, "run", rule)
                    if _GITHUB_COMMAND.search(_string(value)):
                        self.add(value, child, "runner_protocol",
                                 (_INTEGRATION, "These GitHub runtime variables or workflow commands are unavailable.",
                                  "Use native paths, logs or artifacts, and move credentialed operations outside CI."))
                else:
                    self.add(key, child, field[:64], _STEP_FIELDS.get(field, _UNKNOWN))

    def workflow(self, fields):
        for key, value in fields:
            field = key.value
            path = _field("$", field)
            if field == "on":
                self.on(value, path)
            elif field == "jobs":
                for job, spec in self.mapping(value, path):
                    job_path = _field(path, job.value)
                    for key_node, arg in self.mapping(spec, job_path):
                        option = key_node.value
                        child = _field(job_path, option)
                        if option == "runs-on":
                            self.runner(arg, child)
                        elif option == "strategy":
                            self.strategy(arg, child)
                        elif option == "steps":
                            self.steps(arg, child)
                        else:
                            self.add(key_node, child, option[:64], _JOB_FIELDS.get(option, _UNKNOWN))
            else:
                self.add(key, path, field[:64], _ROOT_FIELDS.get(field, _UNKNOWN))

    def action(self, fields):
        for key, value in fields:
            field = key.value
            path = _field("$", field)
            if field in {"name", "description", "author", "branding"}:
                continue
            if field == "runs":
                for key_node, arg in self.mapping(value, path):
                    option = key_node.value
                    child = _field(path, option)
                    if option == "using":
                        runtime = _string(arg)
                        feature = {"composite": "composite_action", "docker": "container_action"}.get(
                            runtime, "javascript_action" if re.fullmatch(r"node\d+", runtime) else "action_runtime"
                        )
                        self.add(arg, child, feature,
                                 (_UNSUPPORTED, "Kazeni has no GitHub action runtime.",
                                  "Review the action and move supported operations into native steps."))
                    elif option == "steps":
                        self.steps(arg, child)
                    else:
                        self.add(key_node, child, option[:64], _UNKNOWN)
            else:
                self.add(key, path, field[:64], _ACTION_OUTPUTS if field == "outputs" else _UNKNOWN)

    def contexts(self, node, path):
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                self.contexts(value, _field(path, key.value))
        elif isinstance(node, yaml.SequenceNode):
            for index, value in enumerate(node.value, 1):
                self.contexts(value, f"{path}[{index}]")
        elif "${{" in _string(node):
            if "${{" in _MATRIX_REFERENCE.sub("", node.value):
                rule = (_UNSUPPORTED, "Kazeni does not evaluate this expression as written.",
                        "Put needs, steps and env values in the environment of a native step. "
                        "Let kazeni ci import translate other expressions.")
            else:
                rule = (_TRANSLATED, "Kazeni can substitute simple matrix references in selected fields.",
                        "Keep only declared matrix axes in runner, step or artifact fields.")
            self.add(node, path, "expression", rule)


def analyze(raw: bytes) -> dict:
    """Return a line-annotated compatibility inventory without evaluating the input."""
    try:
        node = yaml.compose(_yaml_text(raw), Loader=_ActionsLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid GitHub Actions YAML: {exc}") from exc
    if not isinstance(node, yaml.MappingNode) or not node.value:
        raise ValueError("GitHub Actions YAML must be a nonempty mapping")
    report = _Report()
    fields = {key.value for key, _ in node.value}
    if fields & {"on", "jobs"}:
        kind = "workflow"
        report.workflow(node.value)
    elif "runs" in fields:
        kind = "action"
        report.action(node.value)
    else:
        kind = "unknown"
        report.add(node, "$", "document_type",
                   (_UNSUPPORTED, "No workflow or action entry point was found.",
                    "Supply a GitHub workflow or an action metadata file."))
    report.contexts(node, "$")
    report.findings.sort(key=lambda finding: (finding["line"], finding["column"]))
    return {"report_only": True, "kind": kind, "findings": report.findings}

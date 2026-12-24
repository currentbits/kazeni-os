"""Parse the bounded native Kazeni CI workflow format."""
from itertools import product
from math import prod
import re

import yaml

from . import ci_expressions as expressions

MAX_WORKFLOW_BYTES = 128 * 1024
MAX_COMMAND_BYTES = 12 * 1024
MAX_JOBS = 32
MAX_STEPS = 32
MAX_ARTIFACTS = 32
MAX_DEPENDENCIES = 16
MAX_INPUTS = 32
MAX_ENVIRONMENT = 64
MAX_SERVICES = 8
MAX_PORTS = 8
MAX_CACHES = 8
MAX_CACHE_ENTRIES = 8        # paths, restore keys, or files of one hash
MAX_CACHE_KEY = 256
MAX_OUTPUTS = 32
MAX_ENVIRONMENT_BYTES = 4 * 1024
MAX_MATRIX_AXES = 8
DEFAULT_TIMEOUT_MINUTES = 15
MAX_TIMEOUT_MINUTES = 60
_TRIGGERS = {"manual", "push", "pull_request"}
_PLATFORMS = {"linux-x64", "windows-x64"}
_JOB_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
_ARTIFACT_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
_ENVIRONMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_MATRIX_AXIS = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,31}")
_MATRIX_REFERENCE = re.compile(r"\$\{\{[ \t]*matrix\.([A-Za-z_][A-Za-z0-9_-]{0,31})[ \t]*\}\}")
_COMMAND_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_SERVICE_ID = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_CONTAINER = re.compile(r"(?:(?P<host>[a-z0-9](?:[a-z0-9.-]{0,252}[a-z0-9])?(?::[0-9]{1,5})?)/)?"
                        r"(?P<path>[a-z0-9]+(?:(?:\.|__?|-+)[a-z0-9]+)*(?:/[a-z0-9]+(?:(?:\.|__?|-+)[a-z0-9]+)*)*)"
                        r"(?::(?P<tag>[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}))?(?:@(?P<digest>sha256:[a-f0-9]{64}))?")
_CONTAINER_USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,31})?")
_PORT = re.compile(r"([0-9]{1,5}):([0-9]{1,5})(?:/tcp)?")
_HASH_FILES = re.compile(r"\$\{\{[ \t]*hashFiles\(([^()]{0,1024})\)[ \t]*\}\}")
_QUOTED = re.compile(r"[ \t]*'([^']*)'[ \t]*")
_WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])")


class _WorkflowLoader(yaml.SafeLoader):
    def __init__(self, stream):
        super().__init__(stream)
        self.depth = 0
        self.node_count = 0

    # YAML 1.1 reads 1080:53 as a number in base 60. A port mapping must stay text without quotes too.
    yaml_implicit_resolvers = {
        first: [(tag, pattern) for tag, pattern in rules if tag != "tag:yaml.org,2002:int"]
        for first, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def process_directives(self):
        if self.check_token(yaml.tokens.DirectiveToken):
            raise ValueError("YAML directives are unsupported")
        return super().process_directives()

    def compose_node(self, parent, index):
        event = self.peek_event()
        if event.anchor is not None:
            raise ValueError("YAML anchors and aliases are unsupported")
        if event.tag is not None:
            raise ValueError("Explicit YAML tags are unsupported")
        self.node_count += 1
        self.depth += 1
        if self.node_count > 16_384 or self.depth > 12:
            raise ValueError("Workflow exceeds YAML structure limits")
        try:
            return super().compose_node(parent, index)
        finally:
            self.depth -= 1

    def compose_mapping_node(self, anchor):
        node = super().compose_mapping_node(anchor)
        keys = set()
        for key_node, _ in node.value:
            if key_node.tag != "tag:yaml.org,2002:str":
                raise ValueError("Workflow mapping keys must be strings")
            key = key_node.value
            if key in keys:
                raise ValueError(f"Duplicate workflow key {key[:64]!r}")
            keys.add(key)
        return node


def _yaml_text(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_WORKFLOW_BYTES:
        raise ValueError(f"Workflow must be UTF-8 bytes of at most {MAX_WORKFLOW_BYTES} bytes")
    return raw.decode("utf-8")


def _fields(value, field, required, optional=()):
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be a mapping")
    for key in value:
        if key not in required and key not in optional:
            raise ValueError(f"{field} has an unsupported key {key[:64]!r}")
    for key in required:
        if key not in value:
            raise ValueError(f"{field} requires {key!r}")


def _sequence(value, field, minimum, maximum):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError(f"{field} must be a list with {minimum} to {maximum} entries")
    return value


def _text(value, field, limit):
    if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > limit:
        raise ValueError(f"{field} must be nonempty text of at most {limit} UTF-8 bytes")
    if "${{" in value:
        raise ValueError(f"{field} cannot use workflow expressions")
    return value


def _label(value, field):
    value = _text(value, field, 128)
    if not value.isprintable():
        raise ValueError(f"{field} must contain printable characters")
    return value


def _unique(values, field):
    if len(set(values)) != len(values):
        raise ValueError(f"{field} contains duplicate entries")


def _render(value, field, matrix, scope=None):
    if not isinstance(value, str):
        return value

    def substitute(match):
        axis = match[1]
        if axis not in matrix:
            raise ValueError(f"{field} refers to undeclared matrix axis {axis!r}")
        return matrix[axis]

    rendered = _MATRIX_REFERENCE.sub(substitute, value)
    if "${{" in rendered:
        if scope:
            return expressions.template(rendered, field, scope)
        hint = ". Put other values in env and use the variable" if field.endswith(".run") else ""
        raise ValueError(f"{field} can only use simple matrix references{hint}")
    return rendered


def _environment(value, field, matrix, outer=(), scope=None):
    """Validate one level. Names that differ only by case are one variable on Windows and two on Linux."""
    if not isinstance(value, dict) or len(value) > MAX_ENVIRONMENT:
        raise ValueError(f"{field} must be a mapping with at most {MAX_ENVIRONMENT} names")
    seen = {name.upper(): name for name in outer}
    environment = {}
    for name, text in value.items():
        if not _ENVIRONMENT_NAME.fullmatch(name):
            raise ValueError(f"{field} has an invalid name {name[:64]!r}")
        if name.upper() == "PATH" or name.upper().startswith("KAZENI_"):
            raise ValueError(f"{field} cannot set the reserved name {name!r}")
        if seen.setdefault(name.upper(), name) != name:
            raise ValueError(f"{field}.{name} differs only by case from {seen[name.upper()]!r}")
        text = _render(text, f"{field}.{name}", matrix, scope)
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_ENVIRONMENT_BYTES:
            raise ValueError(f"{field}.{name} must be a quoted string of at most {MAX_ENVIRONMENT_BYTES} UTF-8 bytes")
        if _COMMAND_CONTROL.search(text):
            raise ValueError(f"{field}.{name} contains an unsupported control character")
        environment[name] = text
    return environment


def _timeout(value, field):
    if type(value) is not int or not 1 <= value <= MAX_TIMEOUT_MINUTES:
        raise ValueError(f"{field} must be an integer from 1 to {MAX_TIMEOUT_MINUTES}")
    return value


def _step(value, field, number, matrix, platform, outer, ids):
    _fields(value, field, ("run",),
            ("name", "env", "working_directory", "if", "continue_on_error", "timeout_minutes", "id"))
    scope = expressions.Scope("steps", "needs", "env", matrix=matrix, steps=tuple(ids), status=True)
    name = f"{field}.name"
    run = f"{field}.run"
    name_value = _label(_render(value.get("name", f"Step {number}"), name, matrix), name)
    command = _text(_render(value["run"], run, matrix), run, MAX_COMMAND_BYTES)
    if _COMMAND_CONTROL.search(command):
        raise ValueError(f"{run} contains an unsupported control character")
    step = {"name": name_value, "run": command}
    # Record only what differs from the defaults, so plans of earlier workflows stay identical.
    if "id" in value:
        step["id"] = _identifier(value["id"], f"{field}.id", ids)
    if environment := _environment(value.get("env", {}), f"{field}.env", matrix, outer, scope):
        step["env"] = environment
    if "working_directory" in value:
        step["working_directory"] = _path(value["working_directory"], f"{field}.working_directory", matrix, platform)
    condition = expressions.condition(value.get("if", "success"), f"{field}.if", scope)
    if condition != "success":
        step["if"] = condition
    tolerated = value.get("continue_on_error", False)
    if type(tolerated) is not bool:
        raise ValueError(f"{field}.continue_on_error must be true or false")
    if tolerated:
        step["continue_on_error"] = True
    if "timeout_minutes" in value:
        step["timeout_minutes"] = _timeout(value["timeout_minutes"], f"{field}.timeout_minutes")
    return step


def _identifier(value, field, seen):
    """Check the ID of a step or the name of an output and add it to seen. References ignore letter case."""
    if not isinstance(value, str) or not expressions.NAME.fullmatch(value):
        raise ValueError(f"{field} must start with a letter or _, use letters, digits, _ and -, "
                         "and have at most 64 characters")
    if value.lower() in map(str.lower, seen):
        raise ValueError(f"{field} {value!r} is used twice")
    seen.append(value)
    return value


def _outputs(value, field, matrix, ids):
    if not isinstance(value, dict) or len(value) > MAX_OUTPUTS:
        raise ValueError(f"{field} must be a mapping with at most {MAX_OUTPUTS} names")
    scope = expressions.Scope("steps", "needs", "env", matrix=matrix, steps=tuple(ids))
    names, outputs = [], {}
    for name, text in value.items():
        _identifier(name, f"{field} name", names)
        text = _render(text, f"{field}.{name}", matrix, scope)
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_ENVIRONMENT_BYTES or _COMMAND_CONTROL.search(text):
            raise ValueError(f"{field}.{name} must be a quoted string of at most {MAX_ENVIRONMENT_BYTES} UTF-8 bytes "
                             "without control characters")
        outputs[name] = text
    return outputs


def _windows_component(text):
    stem = text.partition(".")[0].rstrip(" ").upper()
    return (not text.endswith((".", " ")) and not _WINDOWS_DEVICE.fullmatch(stem)
            and not any(character in text for character in '"<>|'))


def _artifact_name(value, field, matrix, platform):
    name = _render(value, field, matrix)
    if (not isinstance(name, str) or not _ARTIFACT_NAME.fullmatch(name)
            or platform == "windows-x64" and not _windows_component(name)):
        raise ValueError(f"{field} must be a safe filename")
    return name


def _path(value, field, matrix, platform):
    path = _text(_render(value, field, matrix), field, 512)
    if not path.isprintable() or any(character in path for character in "\\:*?[]"):
        raise ValueError(f"{field} must be a literal relative file path")
    for part in path.split("/"):
        if (part in {"", ".", ".."} or len(part.encode("utf-8")) > 255
                or platform == "windows-x64" and not _windows_component(part)):
            raise ValueError(f"{field} must be a literal relative file path")
    return path


def _artifact(value, field, matrix, platform):
    _fields(value, field, ("name", "path"))
    return {"name": _artifact_name(value["name"], f"{field}.name", matrix, platform),
            "path": _path(value["path"], f"{field}.path", matrix, platform)}


def _inputs(value, field, matrix, platform):
    inputs = []
    for number, entry in enumerate(_sequence(value, field, 0, MAX_INPUTS), 1):
        item = f"{field}[{number}]"
        _fields(entry, item, ("job", "name", "path"))
        job = _render(entry["job"], f"{item}.job", matrix)
        if not isinstance(job, str) or not _JOB_ID.fullmatch(job):
            raise ValueError(f"{item}.job must be a job ID")
        # The producer's platform decides which artifact names are valid.
        name = _artifact_name(entry["name"], f"{item}.name", matrix, "linux-x64")
        path = _path(entry["path"], f"{item}.path", matrix, platform)
        if path.split("/")[0].casefold() in {".git", ".kazeni-deps"}:
            raise ValueError(f"{item}.path uses a reserved directory")
        inputs.append({"job": job, "name": name, "path": path})
    # A file cannot also be the directory of another input. Windows ignores case.
    paths = sorted(entry["path"].casefold().split("/") for entry in inputs)
    if any(second[:len(first)] == first for first, second in zip(paths, paths[1:])):
        raise ValueError(f"{field} paths overlap")
    return inputs


def container_reference(text):
    """Return the full form of a container image reference, as Docker reads it. Raise ValueError if it is invalid."""
    match = _CONTAINER.fullmatch(text) if isinstance(text, str) and len(text) <= 512 else None
    if not match:
        raise ValueError("must be a container image such as postgres:17")
    host, path, tag, digest = match.group("host", "path", "tag", "digest")
    if host and not (host == "localhost" or "." in host or ":" in host):
        host, path = None, f"{host}/{path}"  # The first part of a Docker Hub name is not a registry.
    if host in (None, "docker.io", "index.docker.io"):
        host, path = "docker.io", path if "/" in path else f"library/{path}"
    return f"{host}/{path}" + (f":{tag}" if tag else "" if digest else ":latest") + (f"@{digest}" if digest else "")


def _integer(value, field, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{field} must be an integer from {minimum} to {maximum}")
    return value


def _port(value, field):
    match = _PORT.fullmatch(value) if isinstance(value, str) else None
    if not match and type(value) is not int:
        raise ValueError(f"{field} must be a port number or quoted text such as \"5433:5432\"")
    guest, container = map(int, match.groups()) if match else (value, value)
    return [_integer(guest, field, 1024, 65535), _integer(container, field, 1, 65535)]


def _image(value, field, matrix):
    text = _render(value, field, matrix)
    try:
        return container_reference(text)
    except ValueError as exc:
        raise ValueError(f"{field} {exc}") from None


def _container(value, field, matrix, platform):
    """Return the container that runs every step of a job. A text names only its image."""
    if platform != "linux-x64":
        raise ValueError(f"{field} needs a job that runs on linux-x64")
    if isinstance(value, str):
        return {"image": _image(value, field, matrix)}
    _fields(value, field, ("image",), ("env", "user"))
    container = {"image": _image(value["image"], f"{field}.image", matrix)}
    if environment := _environment(value.get("env", {}), f"{field}.env", matrix):
        container["env"] = environment
    if "user" in value:
        user = _render(value["user"], f"{field}.user", matrix)
        if not isinstance(user, str) or not _CONTAINER_USER.fullmatch(user):
            raise ValueError(f"{field}.user must be quoted text such as \"root\" or \"1000:1000\"")
        container["user"] = user
    return container


def _service(value, field, matrix):
    _fields(value, field, ("image",), ("env", "ports", "command", "health"))
    service = {"image": _image(value["image"], f"{field}.image", matrix)}
    if environment := _environment(value.get("env", {}), f"{field}.env", matrix):
        service["env"] = environment
    ports = [_port(port, f"{field}.ports[{number}]") for number, port in
             enumerate(_sequence(value.get("ports", []), f"{field}.ports", 0, MAX_PORTS), 1)]
    service["ports"] = ports
    if "command" in value:
        command = _sequence(value["command"], f"{field}.command", 1, 32)
        service["command"] = [_text(_render(part, f"{field}.command", matrix), f"{field}.command", 4096)
                              for part in command]
        if any(_COMMAND_CONTROL.search(part) for part in service["command"]):
            raise ValueError(f"{field}.command contains an unsupported control character")
    if "health" in value:
        health = value["health"]
        _fields(health, f"{field}.health", ("command",),
                ("interval_seconds", "timeout_seconds", "retries", "start_seconds"))
        command = _text(_render(health["command"], f"{field}.health.command", matrix), f"{field}.health.command", 4096)
        if _COMMAND_CONTROL.search(command):
            raise ValueError(f"{field}.health.command contains an unsupported control character")
        service["health"] = {"command": command}
        # Docker's defaults, apart from the start period.
        for name, default, minimum, maximum in (("interval_seconds", 30, 1, 300), ("timeout_seconds", 30, 1, 300),
                                                ("retries", 3, 1, 100), ("start_seconds", 0, 0, 600)):
            service["health"][name] = _integer(health.get(name, default), f"{field}.health.{name}", minimum, maximum)
    return service


def _services(value, field, matrix, platform):
    """Return {service ID: service}. Ports are [port on the guest's localhost, port in the container]."""
    if not isinstance(value, dict) or len(value) > MAX_SERVICES:
        raise ValueError(f"{field} must be a mapping with at most {MAX_SERVICES} services")
    if value and platform != "linux-x64":
        raise ValueError(f"{field} needs a job that runs on linux-x64")
    services = {}
    for name, service in value.items():
        if not _SERVICE_ID.fullmatch(name):
            raise ValueError(f"{field} has an invalid ID {name[:64]!r}")
        services[name] = _service(service, f"{field}.{name}", matrix)
    _unique([port[0] for service in services.values() for port in service["ports"]], f"{field} guest ports")
    return services


def _cache_key(value, field, matrix):
    """Return the parts of a key: text, or {"files": [patterns]} for the hash of committed files."""
    text = _render_key(value, field, matrix)
    parts, position = [], 0
    for match in _HASH_FILES.finditer(text):
        patterns = []
        for item in match[1].split(","):
            quoted = _QUOTED.fullmatch(item)
            pattern = quoted[1] if quoted else ""
            if (not pattern or not pattern.isprintable() or pattern.startswith(("/", "!")) or "\\" in pattern
                    or any(part in {"", ".", ".."} for part in pattern.split("/")) or set(pattern) & set("[]{}")):
                raise ValueError(f"{field}: hashFiles needs quoted relative patterns that use only *, ** and ?")
            patterns.append(pattern)
        if len(patterns) > MAX_CACHE_ENTRIES:
            raise ValueError(f"{field}: hashFiles accepts at most {MAX_CACHE_ENTRIES} patterns")
        parts += [text[position:match.start()], {"files": patterns}]
        position = match.end()
    parts = [part for part in [*parts, text[position:]] if part]
    if any("${{" in part for part in parts if isinstance(part, str)):
        raise ValueError(f"{field} can only use matrix references and hashFiles")
    if "," in "".join(part for part in parts if isinstance(part, str)):
        raise ValueError(f"{field} cannot contain a comma")
    return parts


def _render_key(value, field, matrix):
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value.encode()) > MAX_CACHE_KEY * 4:
        raise ValueError(f"{field} must be nonempty printable text")
    # Hide each hashFiles call from the matrix check. Matrix values cannot contain expressions.
    calls = _HASH_FILES.findall(value)
    text = _render(_HASH_FILES.sub("\0", value), field, matrix)
    for call in calls:
        text = text.replace("\0", "${{ hashFiles(" + call + ") }}", 1)
    if len(_HASH_FILES.sub("x" * 64, text).encode()) > MAX_CACHE_KEY:
        raise ValueError(f"{field} must be at most {MAX_CACHE_KEY} bytes")
    return text


def _caches(value, field, matrix, platform):
    caches = []
    for number, entry in enumerate(_sequence(value, field, 0, MAX_CACHES), 1):
        item = f"{field}[{number}]"
        _fields(entry, item, ("key", "paths"), ("restore_keys",))
        paths = []
        for path in _sequence(entry["paths"], f"{item}.paths", 1, MAX_CACHE_ENTRIES):
            home = isinstance(path, str) and path.startswith("~/")
            path = _path(path[2:] if home else path, f"{item}.paths", matrix, platform)
            first = path.split("/")[0].casefold()
            if first.startswith("~") or not home and first in {".git", ".kazeni-deps"}:
                raise ValueError(f"{item}.paths uses a reserved directory")
            paths.append("~/" + path if home else path)
        restore = _sequence(entry.get("restore_keys", []), f"{item}.restore_keys", 0, MAX_CACHE_ENTRIES)
        caches.append({"key": _cache_key(entry["key"], f"{item}.key", matrix), "paths": paths,
                       "restore_keys": [_cache_key(key, f"{item}.restore_keys", matrix) for key in restore]})
    paths = sorted(path.casefold().split("/") for entry in caches for path in entry["paths"])
    if any(second[:len(first)] == first for first, second in zip(paths, paths[1:])):
        raise ValueError(f"{field} paths overlap")
    return caches


def _job(job_id, value, matrix, outer):
    field = f"jobs.{job_id}"
    platform = _render(value["runs_on"], f"{field}.runs_on", matrix)
    if not isinstance(platform, str) or platform not in _PLATFORMS:
        raise ValueError(f"{field}.runs_on must be linux-x64 or windows-x64")
    needs = _sequence(value.get("needs", []), f"{field}.needs", 0, MAX_JOBS - 1)
    if any(not isinstance(need, str) or not _JOB_ID.fullmatch(need) for need in needs):
        raise ValueError(f"{field}.needs must contain job IDs")
    _unique(needs, f"{field}.needs")
    timeout = _timeout(value.get("timeout_minutes", DEFAULT_TIMEOUT_MINUTES), f"{field}.timeout_minutes")
    environment = _environment(value.get("env", {}), f"{field}.env", matrix, outer,
                               expressions.Scope("needs", matrix=matrix))
    steps = _sequence(value["steps"], f"{field}.steps", 1, MAX_STEPS)
    artifacts = _sequence(value.get("artifacts", []), f"{field}.artifacts", 0, MAX_ARTIFACTS)
    artifacts = [_artifact(artifact, f"{field}.artifacts[{number}]", matrix, platform)
                 for number, artifact in enumerate(artifacts, 1)]
    _unique([artifact["name"] for artifact in artifacts], f"{field}.artifacts names")
    ids = []
    job = {"runs_on": platform, "needs": needs, "timeout_minutes": timeout,
           "steps": [_step(step, f"{field}.steps[{number}]", number, matrix, platform, {*outer, *environment}, ids)
                     for number, step in enumerate(steps, 1)],
           "artifacts": artifacts}
    if environment:
        job["env"] = environment
    # The condition applies to all variants of a matrix together, so it cannot use their values.
    condition = expressions.condition(value.get("if", "success"), f"{field}.if", expressions.Scope("needs", status=True))
    if condition != "success":
        job["if"] = condition
    if outputs := _outputs(value.get("outputs", {}), f"{field}.outputs", matrix, ids):
        job["outputs"] = outputs
    if inputs := _inputs(value.get("inputs", []), f"{field}.inputs", matrix, platform):
        job["inputs"] = inputs
    if services := _services(value.get("services", {}), f"{field}.services", matrix, platform):
        job["services"] = services
    if "container" in value:
        job["container"] = _container(value["container"], f"{field}.container", matrix, platform)
    if caches := _caches(value.get("cache", []), f"{field}.cache", matrix, platform):
        job["cache"] = caches
    if matrix:
        job["matrix"] = matrix
    if "dependencies" in value:
        job["dependencies"] = _dependencies(value["dependencies"], f"{field}.dependencies")
    return job


def _dependencies(value, field):
    dependencies = _sequence(value, field, 0, MAX_DEPENDENCIES)
    if any(not isinstance(name, str) or not _ARTIFACT_NAME.fullmatch(name)
           or not _windows_component(name) for name in dependencies):
        raise ValueError(f"{field} must contain safe dependency names")
    _unique([name.lower() for name in dependencies], field)
    return dependencies


def _matrix(value, field):
    if not isinstance(value, dict) or not 1 <= len(value) <= MAX_MATRIX_AXES:
        raise ValueError(f"{field} must be a mapping with 1 to {MAX_MATRIX_AXES} axes")
    for axis, values in value.items():
        if axis in {"include", "exclude"} or not _MATRIX_AXIS.fullmatch(axis):
            raise ValueError(f"{field} has an unsupported axis {axis[:64]!r}")
        axis_field = f"{field}.{axis}"
        values = _sequence(values, axis_field, 1, MAX_JOBS)
        if any(not isinstance(text, str) or not _ARTIFACT_NAME.fullmatch(text) for text in values):
            raise ValueError(f"{axis_field} must contain safe string values")
        _unique(values, axis_field)
        if axis == "os" and any(text not in _PLATFORMS for text in values):
            raise ValueError(f"{axis_field} must contain linux-x64 or windows-x64")
    if prod(map(len, value.values())) > MAX_JOBS:
        raise ValueError(f"{field} exceeds the {MAX_JOBS}-job expansion limit")
    return value


def _check_inputs(jobs, variants):
    for job_id, job in jobs.items():
        for number, entry in enumerate(job.get("inputs", []), 1):
            field, producer = f"jobs.{job_id}.inputs[{number}]", entry["job"]
            if producer not in job["needs"]:
                expanded = [key for key in variants.get(producer, []) if key != producer]
                hint = f". Use an expanded ID such as {expanded[0]!r}" if expanded else ""
                raise ValueError(f"{field}.job {producer!r} is not in the job's needs{hint}")
            if all(artifact["name"] != entry["name"] for artifact in jobs[producer]["artifacts"]):
                raise ValueError(f"{field}.name {entry['name']!r} is not an artifact of job {producer!r}")


def _check_values(jobs, variants):
    """Check every use of another job. Record the variants of a matrix job whose combined result is used."""
    for job_id, job in jobs.items():
        groups = {}
        for context, name, *rest in sorted(expressions.references(job)):
            if context != "needs":
                continue
            field = f"jobs.{job_id} uses {'.'.join((context, name, *rest))}, but"
            members = variants.get(name, [])
            if name in job["needs"]:
                if rest[0] == "outputs" and rest[1].lower() not in map(str.lower, jobs[name].get("outputs", {})):
                    raise ValueError(f"{field} that job does not declare this output")
            elif members and set(members) <= set(job["needs"]):
                if rest[0] == "outputs":
                    raise ValueError(f"{field} {name} is a matrix job and its variants would overwrite each other's "
                                     f"outputs. Name one variant, such as {members[0]!r}")
                groups[name] = members
            else:
                raise ValueError(f"{field} {name!r} is not in its needs")
        if groups:
            job["need_groups"] = groups


def _expand_jobs(values, outer):
    jobs = {}
    variants = {}
    for job_id, value in values.items():
        if not _JOB_ID.fullmatch(job_id):
            raise ValueError(f"Invalid job ID {job_id[:64]!r}")
        field = f"jobs.{job_id}"
        _fields(value, field, ("runs_on", "steps"),
                ("needs", "timeout_minutes", "artifacts", "matrix", "dependencies", "env", "inputs",
                 "services", "cache", "if", "outputs", "container"))
        variants[job_id] = []
        if "matrix" in value:
            axes = _matrix(value["matrix"], f"{field}.matrix")
            choices = ((f"{job_id}-{number}", dict(zip(axes, entry)))
                       for number, entry in enumerate(product(*axes.values()), 1))
        else:
            choices = ((job_id, {}),)
        for expanded_id, matrix in choices:
            if not _JOB_ID.fullmatch(expanded_id):
                raise ValueError(f"Expanded job ID {expanded_id!r} exceeds 64 characters")
            if matrix and (expanded_id in values or expanded_id in jobs):
                raise ValueError(f"Expanded job ID {expanded_id!r} collides with another job")
            if len(jobs) >= MAX_JOBS:
                raise ValueError(f"workflow.jobs exceeds the {MAX_JOBS}-job expansion limit")
            jobs[expanded_id] = _job(expanded_id, value, matrix, outer)
            variants[job_id].append(expanded_id)

    for job_id, job in jobs.items():
        needs = []
        for need in job["needs"]:
            if need not in variants:
                raise ValueError(f"jobs.{job_id}.needs contains unknown job {need!r}")
            needs.extend(variants[need])
        job["needs"] = needs
    _check_inputs(jobs, variants)
    _check_values(jobs, variants)
    return jobs


def _ordered_jobs(jobs):
    ordered = {}
    while len(ordered) < len(jobs):
        for job_id, job in jobs.items():
            if job_id not in ordered and all(need in ordered for need in job["needs"]):
                ordered[job_id] = job
                break
        else:
            raise ValueError("Workflow job dependencies contain a cycle")
    return ordered


_WorkflowLoader.add_implicit_resolver(
    "tag:yaml.org,2002:int",
    re.compile(r"^(?:[-+]?0b[0-1_]+|[-+]?0[0-7_]+|[-+]?(?:0|[1-9][0-9_]*)|[-+]?0x[0-9a-fA-F_]+)$"),
    list("-+0123456789"))


def parse(raw: bytes) -> dict:
    """Return a version 1 execution plan, or raise ValueError for invalid input."""
    try:
        value = yaml.load(_yaml_text(raw), Loader=_WorkflowLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid workflow YAML: {exc}") from exc
    _fields(value, "workflow", ("version", "name", "triggers", "jobs"), ("env",))
    if type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("workflow.version must be the integer 1")
    name = _label(value["name"], "workflow.name")
    triggers = _sequence(value["triggers"], "workflow.triggers", 1, len(_TRIGGERS))
    if any(not isinstance(trigger, str) or trigger not in _TRIGGERS for trigger in triggers):
        raise ValueError("workflow.triggers supports manual, push and pull_request")
    _unique(triggers, "workflow.triggers")
    if not isinstance(value["jobs"], dict) or not 1 <= len(value["jobs"]) <= MAX_JOBS:
        raise ValueError(f"workflow.jobs must be a mapping with 1 to {MAX_JOBS} jobs")
    environment = _environment(value.get("env", {}), "workflow.env", {})
    plan = {"version": 1, "name": name, "triggers": triggers,
            "jobs": _ordered_jobs(_expand_jobs(value["jobs"], environment))}
    if environment:
        plan["env"] = environment
    return plan

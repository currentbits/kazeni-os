"""Translate what a GitHub workflow passes on during a run: results, outputs, variables and conditions.

The parts of an expression that are known before the run are replaced with their value. The rest
becomes a native expression. A command never receives a value as text. The import puts the value in
a variable and writes a reference to that variable, quoted as its place in the script requires.
"""
from dataclasses import dataclass, field
import re

from . import ci_expressions as native
from .actions_expr import (MAX_EXPRESSION, Unknown, _Evaluator, _compare, _truthy, condition_tree, mentions_status,
                           reference, show, to_text)

LIVE = "It is only known during the run."
_STATUS = {"success", "failure", "always", "cancelled"}


def _ref(*parts):
    return "property", ("context", parts[0]), [("value", part) for part in parts[1:]]


@dataclass
class Need:
    """What later jobs can use of a translated job."""
    ids: list = field(default_factory=list)  # native jobs. Empty if the job was left out.
    group: str = ""                          # the native matrix job that they come from
    outputs: dict | None = None              # name in lower case: native name, or why it is unavailable

    def result(self):
        if not self.ids:
            return "value", "skipped"
        if self.group or len(self.ids) == 1:
            return _ref("needs", self.group or self.ids[0], "result")
        tree = "value", "skipped"
        for state in ("success", "cancelled", "failure"):
            found = [("chain", ["=="], [_ref("needs", name, "result"), ("value", state)]) for name in self.ids]
            some = "chain", ["||"] * (len(found) - 1), found
            tree = "chain", ["||"], [("chain", ["&&"], [some, ("value", state)]), tree]
        return tree

    def output(self, job, name):
        if not self.ids:
            return "value", ""
        if len(self.ids) > 1:
            raise Unknown("job_outputs", f"{show(job)} is a matrix job. On GitHub its last combination decides the "
                                         "output. Pass a file as an artifact instead.")
        if self.outputs is None:
            raise Unknown("job_outputs", f"The outputs of {show(job)} were not translated.")
        found = self.outputs.get(name.lower())
        if isinstance(found, Unknown):
            raise Unknown(found.feature, f"The output {show(name)} of {show(job)} was not translated. {found}")
        return _ref("needs", self.ids[0], "outputs", found) if found else ("value", "")


class Values:
    """What the expressions in one job can refer to during the run."""

    def __init__(self, needs=None):
        self.needs = {name.lower(): (name, need) for name, need in (needs or {}).items()}
        self.steps = {}       # ID in lower case: (native ID, whether it has outputs), or None if it never runs
        self.loose = False    # a step wrote to GITHUB_ENV, so it may have changed any variable

    def hidden(self, env, own=()):
        """Replace the values of variables that are not certain before the run."""
        return {name: Unknown("expression_other", LIVE) if isinstance(value, str) and (
            "${{" in value or self.loose and name not in own) else value for name, value in env.items()}


class Finder:
    """Find the native form of a reference.

    env holds the variables of the job and own those of the step itself. separate says that the
    result goes into another variable of the step, which cannot refer to the step's own variables.
    """

    def __init__(self, values, env, own=(), separate=False):
        self.values, self.env, self.own, self.separate = values, {**env, **dict(own)}, own, separate

    def __call__(self, parts):
        """Return a tree, or None if the reference is not to something that the run decides."""
        context, *rest = parts
        if context == "env" and len(rest) == 1:
            value, own = self.env.get(rest[0]), rest[0] in self.own
            if not (isinstance(value, str) and "${{" in value or self.values.loose and not own):
                return None
            if own and self.separate:
                raise Unknown("expression_other", LIVE)
            return self.named("env", rest[0])
        if context not in {"needs", "steps"} or len(rest) < 2:
            return None
        name, kind = rest[0], rest[1].lower()
        if context == "needs" and name.lower() in self.values.needs:
            job, need = self.values.needs[name.lower()]
            if len(rest) == 2 and kind == "result":
                return need.result()
            if len(rest) == 3 and kind == "outputs":
                return need.output(job, rest[2])
        if context == "steps" and name.lower() in self.values.steps:
            step = self.values.steps[name.lower()]
            if len(rest) == 2 and kind in native.RESULTS:
                return _ref("steps", step[0], kind) if step else ("value", "skipped")
            if len(rest) == 3 and kind == "outputs":
                if step and not step[1]:
                    raise Unknown("expression_other", f"The step {show(name)} has no outputs in Kazeni.")
                return self.named("steps", step[0], "outputs", rest[2]) if step else ("value", "")
        return None

    @staticmethod
    def named(*parts):
        if not native.NAME.fullmatch(parts[-1]):
            raise Unknown("expression_other", f"The name {show(parts[-1])} is too long or not allowed in Kazeni.")
        return _ref(*parts)


class _Reducer:
    """Replace every part of a tree that is known before the run with its value."""

    def __init__(self, contexts, find, status):
        self.contexts, self.find, self.status = contexts, find, status

    def reduce(self, tree):
        if tree[0] == "not":
            inner = self.reduce(tree[1])
            return ("value", not _truthy(inner[1])) if inner[0] == "value" else ("not", inner)
        if tree[0] == "chain":
            operators, items = tree[1:]
            return self.join(operators[0], map(self.reduce, items)) if operators[0] in ("&&", "||") else \
                self.compare(operators, map(self.reduce, items))
        if tree[0] == "call":
            return self.call(*tree[1:])
        parts = reference(tree) if tree[0] == "property" else None
        found = self.find(parts) if parts else None
        return found or ("value", _Evaluator(self.contexts, None).value(tree))

    @staticmethod
    def join(operator, items):
        """Join reduced parts. Leave out those that cannot be the result, and what a known part makes irrelevant."""
        rest = []
        for item in items:
            if rest and rest[-1][0] == "value":
                rest.pop()
            rest.append(item)
            if item[0] == "value" and _truthy(item[1]) == (operator == "||"):
                break
        return rest[0] if len(rest) == 1 else ("chain", [operator] * (len(rest) - 1), rest)

    @staticmethod
    def compare(operators, items):
        left = next(items)
        for operator, right in zip(operators, items):
            left = ("value", _compare(operator, left[1], right[1])) if left[0] == right[0] == "value" else (
                "chain", [operator], [left, right])
        return left

    def call(self, name, arguments):
        if self.status is not None and name in _STATUS and not arguments:
            return ("value", self.status[name]) if name in self.status else ("call", name, [])
        if name not in {"contains", "startswith", "endswith"} or len(arguments) != 2:
            return "value", _Evaluator(self.contexts, None).value(("call", name, arguments))
        whole, part = arguments
        if whole == ("property", ("context", "needs"), [("filter",), ("value", "result")]) and name == "contains":
            part = self.reduce(part)
            found = [self.compare(["=="], iter([need.result(), part])) for _, need in self.find.values.needs.values()]
            return self.join("||", [*found, ("value", False)])
        whole, part = self.reduce(whole), self.reduce(part)
        if whole[0] == part[0] == "value":
            return "value", _Evaluator({}, None).value(("call", name, [whole, part]))
        return "call", name, [("value", to_text(item[1])) if item[0] == "value" else item for item in (whole, part)]


class _Checked:
    """Accept every reference. This module made them."""
    status = True

    def check(self, tree):
        pass


def _native(tree):
    try:
        native.kind(tree, _Checked())
    except ValueError as exc:
        raise Unknown("expression_other", f"The expression {exc}.") from None
    text = native.unparse(tree)
    if len(text) > MAX_EXPRESSION or "${{" in text or "}}" in text:
        raise Unknown("limit", "The expression is too long or contains expression text after substitution.")
    return text


def _plain(tree):
    """Drop the last part of a condition if it does not decide anything."""
    if tree[0] == "chain" and tree[1][0] in ("&&", "||") and tree[2][-1] == ("value", tree[1][0] == "&&"):
        rest = tree[2][:-1]
        return _plain(rest[0]) if len(rest) == 1 else _plain(("chain", tree[1][:-1], rest))
    return tree


def condition(value, contexts, find, status):
    """Return success, failure, always, never or a native expression, and whether it may hold after a cancellation.

    status holds the results of status functions that are known before the run.
    """
    source = condition_tree(value)
    explicit = mentions_status(source)
    tree = _plain(_Reducer(contexts, find, status).reduce(source))
    after = dict(success=False, failure=False, always=True, cancelled=True)
    lasting = explicit and _Reducer(contexts, find, after).reduce(source)
    lost = bool(lasting) and (lasting[0] != "value" or _truthy(lasting[1]))
    if tree[0] == "value":
        return "never" if not _truthy(tree[1]) else "always" if explicit else "success", lost
    if explicit and not mentions_status(tree):
        tree = "chain", ["&&"], [("call", "always", []), tree]
    text = _native(tree)
    return text[:-2] if text[:-2] in native.WORDS else text, lost


def live(tree, contexts, find):
    """Return the native text of an expression that depends on the run, or None if its value is known."""
    found = _Reducer(contexts, find, None).reduce(tree)
    return None if found[0] == "value" else _native(found)


def variable(text, taken):
    """Return a readable name for the variable that holds the value of a native expression."""
    base = re.sub(r"\W+", "_", re.sub(r"[^\x00-\x7f]", "_", text)).strip("_").upper()[:56]
    if not base or base[0].isdigit() or base.startswith(("KAZENI_", "GITHUB_", "RUNNER_", "ACTIONS_")):
        base = "VALUE_" + base[:50]
    name, number = base, 2
    taken = {text.upper() for text in taken}
    while name in taken:
        name, number = f"{base}_{number}", number + 1
    return name


# ---------------------------------------------------------------- commands

def _unsure(text):
    return Unknown("expression_run", f"{text} Put the value in `env` and use the variable in the command.")


_ASSIGNED = re.compile(r"\w*(?:\[[^\]\n]*\])?\+?=")
_NEAR = "The expression directly after a `$` or an escape character is not translated."
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n\\$`]+)\"|(\\?)([\w.-]+))(?=[\s;&|)<>]|\Z)")


def bash(script, names):
    """Replace each marker in a Bash script with a reference to its variable. Refuse where that is not certain."""
    marker = re.compile("|".join(map(re.escape, names)))
    out, stack, waiting, place = [], [], [], 0
    escaped = -1  # the place after an escaped character, which never separates words

    def emit(count):
        nonlocal place
        out.append(script[place:place + count])
        place += count

    def heredocs():
        """Copy the documents that start after this line."""
        nonlocal place
        for strip, end, quoted in waiting:
            start = place
            while True:
                stop = script.find("\n", place)
                line = script[place:] if stop < 0 else script[place:stop]
                if (line.lstrip("\t") if strip else line) == end:
                    break
                if stop < 0:
                    raise _unsure("A here-document has no end.")
                place = stop + 1
            body = script[start:place]
            if marker.search(body):
                if quoted:
                    raise _unsure("A quoted here-document cannot contain a variable.")
                if "$(" in body or "`" in body:
                    raise _unsure("The here-document contains both a command and an expression.")
                if re.search(r"[$\\](?:" + marker.pattern + ")", body):
                    raise _unsure(_NEAR)
            out.append(marker.sub(lambda match: "${" + names[match[0]] + "}", body))
            emit(len(line))
        waiting.clear()

    while place < len(script):
        where, char = stack[-1] if stack else "", script[place]
        two, before = script[place:place + 2], script[place - 1:place] if place else "\n"
        if match := marker.match(script, place):
            if where == "$'" or where != "'" and before in {"$", "\\"}:
                raise _unsure(_NEAR)
            if where in {"", "("} and _ASSIGNED.match(script, match.end()) and re.search(
                    r"(?:\A|[\s;&|(])\w*\Z", script[max(0, place - 99):place]):
                raise _unsure("The expression is part of the name of a variable.")
            name = "${" + names[match[0]] + "}"
            out.append(f"'\"{name}\"'" if where == "'" else name)
            place = match.end()
            continue
        if where == "'":
            if char == "'":
                stack.pop()
            emit(1)
            continue
        if char == "\\":
            if marker.match(script, place + 1):
                raise _unsure(_NEAR)
            if script.startswith("\n#", place + 1):
                raise _unsure("A line that starts with `#` continues the line before it.")
            emit(2)
            escaped = place
            continue
        if where == "$'":
            if char == "'":
                stack.pop()
            emit(1)
            continue
        if char == "`":
            raise _unsure("The command contains backticks.")
        if script.startswith("$((", place):
            stack.append("((")
            emit(3)
        elif two in {"$(", "${"}:
            stack.append(two[1])
            emit(2)
        elif char == '"':
            stack.pop() if where == '"' else stack.append('"')
            emit(1)
        elif where == '"':
            emit(1)
        elif where == "{":
            if char == "'":
                raise _unsure("The command contains single quotes inside `${...}`.")
            if char == "}":
                stack.pop()
            emit(1)
        elif where in {"((", "(a"}:
            if char == "'" or where == "((" and char == ")" and two != "))":
                raise _unsure("The command contains arithmetic that is hard to read.")
            if char == ")":
                stack.pop()
            if char == "(":
                stack.append("(a")
            emit(2 if where == "((" and char == ")" else 1)
        elif two in {"$'", '$"'}:
            stack.append(two if two == "$'" else '"')
            emit(2)
        elif char == "'":
            stack.append("'")
            emit(1)
        elif char == "#" and place != escaped and before in " \t\n;&|()<>":
            stop = script.find("\n", place)
            stop = len(script) if stop < 0 else stop
            out.append(marker.sub(lambda match: names[match[0]], script[place:stop]))
            place = stop
        elif script.startswith("((", place) and before in " \t\n;&|(!":
            stack.append("((")
            emit(2)
        elif script.startswith("<<<", place):
            emit(3)
        elif two == "<<":
            if not (match := _HEREDOC.match(script, place)):
                raise _unsure("The command contains a here-document that is hard to read.")
            waiting.append((bool(match[1]), match[2] or match[3] or match[5], not match[5] or bool(match[4])))
            emit(len(match[0]))
        elif char == "\n" and waiting:
            emit(1)
            heredocs()
        elif char in "()":
            if char == "(":
                stack.append("(")
            elif where == "(":
                stack.pop()
            emit(1)
        elif where == "(" and before in " \t\n;&|(" and re.match(r"case\b", script[place:place + 5]):
            raise _unsure("The command contains `case` inside parentheses.")
        else:
            emit(1)
    if waiting or set(stack) - {"("}:
        raise _unsure("The command has an open quote.")
    return "".join(out)


def powershell(script, names):
    """Do the same for PowerShell, where a variable is only used inside a string."""
    marker = re.compile("|".join(map(re.escape, names)))
    if re.search("[‘’‚‛“”„]|--%", script):
        raise _unsure("The command contains typographic quotes or `--%`.")
    out, stack, place = [], [], 0

    def put(text):
        if re.search(r"[$`](?:" + marker.pattern + ")", text):
            raise _unsure(_NEAR)
        out.append(marker.sub(lambda match: "${env:" + names[match[0]] + "}", text))

    while place < len(script):
        where, char, two = stack[-1] if stack else "", script[place], script[place:place + 2]
        size = 1
        if match := marker.match(script, place):
            if where != '"':
                raise _unsure("In PowerShell an expression is only translated inside quotes.")
            if script[place - 1] in "$`":
                raise _unsure(_NEAR)
            out.append("${env:" + names[match[0]] + "}")
            place = match.end()
            continue
        if char == "`":
            size = 2
            if marker.match(script, place + 1):
                raise _unsure(_NEAR)
        elif where == '"':
            if two == '""':
                size = 2
            elif two == "$(":
                stack.append("(")
                size = 2
            elif char == '"':
                stack.pop()
        elif two in {"@'", '@"'} and (start := re.compile(r"@['\"][ \t]*\n").match(script, place)):
            stop = script.find("\n" + two[1] + "@", start.end() - 1)
            if stop < 0:
                raise _unsure("A here-string has no end.")
            text = script[place:stop + 3]
            if marker.search(text) and (two == "@'" or "$(" in text):
                raise _unsure("This here-string cannot contain a variable.")
            put(text)
            place = stop + 3
            continue
        elif char == "'":
            match = re.compile(r"'(?:[^']|'')*'").match(script, place)
            if not match:
                raise _unsure("The command has an open quote.")
            text = match[0]
            if marker.search(text):
                text = '"' + re.sub(r'([`"$])', r"`\1", text[1:-1].replace("''", "'")) + '"'
                text = marker.sub(lambda found: "${env:" + names[found[0]] + "}", text)
            out.append(text)
            place = match.end()
            continue
        elif char == '"':
            stack.append('"')
        elif two == "<#" or char == "#" and (not place or script[place - 1] in " \t\n;(){}|&,="):
            stop = script.find("#>", place + 2) + 2 if two == "<#" else script.find("\n", place)
            if stop <= (1 if two == "<#" else -1):
                stop = len(script)
            out.append(marker.sub(lambda match: names[match[0]], script[place:stop]))
            place = stop
            continue
        elif char == "(":
            stack.append("(")
        elif char == ")" and where == "(":
            stack.pop()
        out.append(script[place:place + size])
        place += size
    if '"' in stack:
        raise _unsure("The command has an open quote.")
    return "".join(out)


def insert(script, names, shell, windows):
    """Return the script with a reference to a variable for every marker in it."""
    if shell == "python" or windows and shell == "cmd" or shell not in {"", "bash", "sh", "pwsh", "powershell"}:
        raise _unsure(f"An expression in a command for {show(shell)} is not translated.")
    return (powershell if windows and shell != "bash" else bash)(script, names)

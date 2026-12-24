"""Conditions and values that a native workflow takes from earlier steps and jobs.

Planning parses every expression, checks each name in it and stores its text in one form. The
host evaluates it during the run. A value from a guest is only ever an operand: it is compared
or copied, and never parsed as an expression or a command.
"""
import re

from .actions_expr import (MAX_EXPRESSION, Unknown, _Evaluator, _INTERPOLATION, _Parser, _truthy, interpolate,
                           mentions_status, reference, show, to_text)

WORDS = ("success", "failure", "always")
RESULTS = ("outcome", "conclusion")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_FUNCTIONS = {"contains": "contains", "startswith": "startsWith", "endswith": "endsWith"}
_LEVEL = {"||": 0, "&&": 1, "==": 2, "!=": 2}


class Scope:
    """What an expression in one place of the workflow may refer to."""

    def __init__(self, *contexts, matrix=None, steps=(), status=False):
        self.contexts = contexts
        self.matrix = matrix
        self.steps = steps
        self.status = status

    def check(self, tree):
        """Check one reference. The jobs in needs are checked once every job is known."""
        parts = reference(tree) or ()
        context = parts[0] if parts else tree[1][1] if tree[0] == "property" and tree[1][0] == "context" else ""
        if context not in self.contexts:
            known = ", ".join([*self.contexts, *(["matrix"] if self.matrix else [])])
            raise ValueError(f"cannot use {show(describe(tree))} here. Available: {known}")
        if context == "env" and len(parts) == 2:
            return
        if context == "needs" and (len(parts) == 3 and parts[2] == "result" or _output(parts)):
            return
        if context == "steps" and (len(parts) == 3 and parts[2] in RESULTS or _output(parts)):
            if parts[1] not in self.steps:
                raise ValueError(f"refers to {show(parts[1])!r}, which is not the id of an earlier step")
            return
        raise ValueError(f"cannot read {show(describe(tree))}. Use " + {
            "env": "env.NAME", "needs": "needs.JOB.outputs.NAME or needs.JOB.result",
            "steps": "steps.ID.outputs.NAME, steps.ID.outcome or steps.ID.conclusion"}[context])


def _output(parts):
    return len(parts) == 4 and parts[2] == "outputs" and NAME.fullmatch(parts[3])


def describe(tree):
    if tree[0] == "context":
        return tree[1]
    if tree[0] == "property" and tree[1][0] == "context":
        return ".".join([tree[1][1], *(str(key[1]) if key[0] == "value" else "*" for key in tree[2])])
    return "a computed name"


def kind(tree, scope):
    """Return text, bool or mixed. Refuse every construct whose result Kazeni would have to guess."""
    if tree[0] == "value":
        if isinstance(tree[1], (str, bool)):
            return "bool" if isinstance(tree[1], bool) else "text"
        raise ValueError("compares text only. Put numbers in quotes, such as '3'")
    if tree[0] == "not":
        kind(tree[1], scope)
        return "bool"
    if tree[0] == "chain":
        operators, items = tree[1:]
        if any(operator not in _LEVEL for operator in operators):
            raise ValueError("cannot use <, <=, > or >=")
        kinds = [kind(item, scope) for item in items]
        if operators[0] in ("&&", "||"):
            return kinds[0] if len(set(kinds)) == 1 else "mixed"
        if len(kinds) > 2:
            raise ValueError("compares more than two values at once")
        if kinds[0] != kinds[1] and "bool" in kinds:
            raise ValueError("compares text with true or false, which is never equal. Write 'true' in quotes")
        return "bool"
    if tree[0] == "call":
        name, arguments = tree[1:]
        if name in WORDS and scope.status and not arguments:
            return "bool"
        if name == "cancelled":
            raise ValueError("cannot use cancelled(). Nothing runs after a cancellation, so use always() instead")
        if name in WORDS:
            raise ValueError(f"cannot use {name}() here" if not scope.status else f"needs {name}() without arguments")
        if name not in _FUNCTIONS or len(arguments) != 2:
            raise ValueError(f"cannot use the function {show(name)}. Available: contains, startsWith and endsWith, "
                             "each with two arguments")
        if any(kind(argument, scope) == "bool" for argument in arguments):
            raise ValueError(f"needs text for {_FUNCTIONS[name]}")
        return "bool"
    scope.check(tree)
    return "text"


def bind(tree, matrix):
    """Replace matrix references with the values of one variant."""
    if tree[0] == "property" and tree[1] == ("context", "matrix"):
        parts = reference(tree) or ()
        if matrix is None or len(parts) != 2:
            raise ValueError("cannot use the matrix here")
        if parts[1] not in matrix:
            raise ValueError(f"refers to undeclared matrix axis {show(parts[1])!r}")
        return "value", matrix[parts[1]]
    if tree[0] == "not":
        return "not", bind(tree[1], matrix)
    if tree[0] in ("chain", "call"):
        return tree[0], tree[1], [bind(item, matrix) for item in tree[2]]
    return tree


def unparse(tree, above=-1):
    """Return the text of a checked tree with only the parentheses it needs."""
    if tree[0] == "value":
        if isinstance(tree[1], bool):
            return "true" if tree[1] else "false"
        return "'" + tree[1].replace("'", "''") + "'"
    if tree[0] == "not":
        return "!" + unparse(tree[1], 3)
    if tree[0] == "chain":
        level = _LEVEL[tree[1][0]]
        text = unparse(tree[2][0], level) + "".join(
            f" {operator} {unparse(item, level)}" for operator, item in zip(tree[1], tree[2][1:]))
        return f"({text})" if level <= above else text
    if tree[0] == "call":
        return _FUNCTIONS.get(tree[1], tree[1]) + "(" + ", ".join(map(unparse, tree[2])) + ")"
    context, *names = reference(tree)
    return context + "".join(f".{name}" if NAME.fullmatch(name) else f"[{unparse(('value', name))}]" for name in names)


def _checked(tree, scope):
    tree = bind(tree, scope.matrix)
    kind(tree, scope)
    text = unparse(tree)
    if len(text) > MAX_EXPRESSION:
        raise ValueError(f"is longer than {MAX_EXPRESSION} characters")
    return text


def _parse(text):
    try:
        return _Parser(text).parse()
    except Unknown:
        raise ValueError("is not an expression that Kazeni can read") from None


def condition(value, field, scope):
    """Return one of the three words or the text of an expression."""
    if type(value) is bool:
        return "true" if value else "false"
    text = value.strip() if isinstance(value, str) else ""
    if text in WORDS:
        return text
    match = _INTERPOLATION.fullmatch(text)
    if not text or not match and "${{" in text:
        raise ValueError(f"{field} must be success, failure, always or one expression")
    try:
        text = _checked(_parse(match[1] if match else text), scope)
    except ValueError as exc:
        raise ValueError(f"{field} {exc}") from None
    return text[:-2] if text[:-2] in WORDS and text.endswith("()") else text


def template(text, field, scope):
    """Check every expression in a value and return the value with their stored form."""
    try:
        return interpolate(text, {}, lambda tree: "${{ " + _checked(tree, scope) + " }}")
    except Unknown:
        raise ValueError(f"{field} contains an expression that Kazeni cannot read") from None
    except ValueError as exc:
        raise ValueError(f"{field} {exc}") from None


def references(job):
    """Return every reference in a planned job, for example ("needs", "build", "result")."""
    found = set()

    def walk(tree):
        if tree[0] == "property":
            found.add(reference(tree))
        elif tree[0] == "not":
            walk(tree[1])
        elif tree[0] in ("chain", "call"):
            for item in tree[2]:
                walk(item)
        return ""

    for part in (job, *job["steps"]):
        if part.get("if", "success") not in WORDS:
            walk(_Parser(part["if"]).parse())
        for text in (*part.get("env", {}).values(), *part.get("outputs", {}).values()):
            interpolate(text, {}, walk)
    return found


# ---------------------------------------------------------------- during a run

class _Values(_Evaluator):
    """Evaluate checked trees. contexts is a function from the parts of a reference to its text."""

    def property_(self, tree, keys):
        return self.contexts(*reference(("property", tree, keys)))


def holds(text, lookup, status):
    """Return whether a condition holds. status is success, failure or neither."""
    if text in WORDS:
        return text in ("always", status)
    if status != "success" and not explicit(text):
        return False
    return _truthy(_Values(lookup, status).value(_Parser(text).parse()))


def explicit(text):
    """Return whether a condition says itself what happens after a failure or a skipped job."""
    return text in ("failure", "always") or text not in WORDS and mentions_status(_Parser(text).parse())


def render(text, lookup):
    """Replace the expressions in a value. The results are not searched for more expressions."""
    if "${{" not in text:
        return text
    try:
        return interpolate(text, {}, lambda tree: to_text(_Values(lookup, None).value(tree)))
    except Unknown:
        raise ValueError("A value is too long") from None

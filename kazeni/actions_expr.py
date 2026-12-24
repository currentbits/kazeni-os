"""Evaluate the parts of GitHub Actions expressions whose value is known before a run.

Only literals, operators, a few pure functions and supplied contexts are
evaluated. Everything else raises Unknown, so a caller never sees a guess.
"""
import re


MAX_EXPRESSION = 4096
MAX_NESTING = 24
MAX_TEXT = 128 * 1024
STATES = ("success", "failure", "cancelled")
_TOKEN = re.compile(r"""\s*(?:
    (?P<number>-?(?:0x[0-9a-fA-F]+|[0-9]+(?:\.[0-9]+)?))(?![\w.])
    |(?P<text>'(?:[^']|'')*+')
    |(?P<name>[A-Za-z_][A-Za-z0-9_-]*)
    |(?P<op>\|\||&&|[=!<>]=|[!<>()\[\].,*])
)""", re.X)
_INTERPOLATION = re.compile(r"\$\{\{((?:'[^']*+'|[^'}]|\}(?!\}))*+)\}\}")
_STATUS = {"success", "failure", "cancelled", "always"}


class Unknown(ValueError):
    """This value cannot be determined without GitHub."""

    def __init__(self, feature, text):
        super().__init__(text)
        self.feature = feature


def show(text, limit=80):
    """Return untrusted text as one short printable line without expression markers."""
    text = "".join(char if char.isprintable() else " " for char in str(text)[:limit * 4])
    text = " ".join(text.replace("${{", "{{").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def scalar(node):
    """Return a YAML 1.2 scalar the way GitHub reads it. PyYAML follows YAML 1.1."""
    text = node.value
    if node.style is not None:
        return text
    if text in {"", "~", "null", "Null", "NULL"}:
        return None
    if text.lower() in {"true", "false"} and text in {text.lower(), text.title(), text.upper()}:
        return text.lower() == "true"
    if re.fullmatch(r"0x[0-9a-fA-F]+", text):
        value = float(int(text, 16)) if len(text) < 14 else None
    elif re.fullmatch(r"0o[0-7]+", text):
        value = float(int(text[2:], 8)) if len(text) < 17 else None
    elif re.fullmatch(r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?", text):
        value = float(text) if len(text) <= 15 and "e" not in text.lower() else None
    elif re.fullmatch(r"[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)", text):
        value = None
    else:
        return text
    if value is None:
        raise Unknown("expression_other", f"GitHub reformats the unquoted number {show(text)}. Quote the value.")
    return value


def to_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        text = format(value, ".15g")
        if "e" in text or "n" in text:
            raise Unknown("expression_other", "A number is too large or too small to convert to text exactly.")
        return "0" if text == "-0" else text
    if isinstance(value, str):
        return value
    raise Unknown("expression_other", "A list or mapping cannot be used as text.")


def _bad(text="GitHub would not accept this expression, or Kazeni cannot read it."):
    return Unknown("expression_other", text)


class _Parser:
    def __init__(self, text):
        if len(text) > MAX_EXPRESSION:
            raise _bad("The expression is too long to evaluate.")
        self.tokens = []
        position = 0
        text = text.rstrip()
        while position < len(text):
            match = _TOKEN.match(text, position)
            if not match:
                raise _bad()
            self.tokens.append((match.lastgroup, match[match.lastgroup]))
            position = match.end()
        self.position = self.depth = 0

    def peek(self):
        return self.tokens[self.position] if self.position < len(self.tokens) else (None, None)

    def take(self, *values):
        kind, value = self.peek()
        if kind == "op" and value in values:
            self.position += 1
            return value
        return None

    def expect(self, value):
        if not self.take(value):
            raise _bad()

    def parse(self):
        tree = self.binary(0)
        if self.position != len(self.tokens):
            raise _bad()
        return tree

    LEVELS = (("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="))

    def binary(self, level):
        if level == len(self.LEVELS):
            return self.unary()
        self.depth += 1
        if self.depth > MAX_NESTING * len(self.LEVELS):
            raise _bad("The expression is nested too deeply to evaluate.")
        left = self.binary(level + 1)
        # GitHub's && and || are associative, so a flat list avoids deep recursion.
        items, operators = [left], []
        while operator := self.take(*self.LEVELS[level]):
            operators.append(operator)
            items.append(self.binary(level + 1))
        self.depth -= 1
        return ("chain", operators, items) if operators else left

    def unary(self):
        negations = 0
        while self.take("!"):
            negations += 1
        tree = self.primary()
        return ("not", tree) if negations % 2 else ("not", ("not", tree)) if negations else tree

    def primary(self):
        if self.take("("):
            tree = self.binary(0)
            self.expect(")")
            return self.properties(tree)
        kind, value = self.peek()
        self.position += 1
        if kind == "number":
            return "value", float(int(value, 16)) if "x" in value else float(value)
        if kind == "text":
            return "value", value[1:-1].replace("''", "'")
        if kind != "name":
            raise _bad()
        if value in {"true", "false", "null"}:
            return "value", {"true": True, "false": False, "null": None}[value]
        if self.take("("):
            arguments = []
            if not self.take(")"):
                arguments.append(self.binary(0))
                while self.take(","):
                    arguments.append(self.binary(0))
                self.expect(")")
            return self.properties(("call", value.lower(), arguments))
        return self.properties(("context", value.lower()))

    def properties(self, tree):
        keys = []
        while operator := self.take(".", "["):
            if operator == ".":
                if self.take("*"):
                    keys.append(("filter",))
                    continue
                kind, value = self.peek()
                if kind != "name":
                    raise _bad()
                self.position += 1
                keys.append(("value", value))
            else:
                keys.append(self.binary(0))
                self.expect("]")
        return ("property", tree, keys) if keys else tree


def _truthy(value):
    return not (value is None or value is False or value == "" or value == 0
                or isinstance(value, float) and value != value)


def _number(value):
    if value is None or value == "":
        return 0.0
    if isinstance(value, (bool, int, float)):
        return float(value)
    if isinstance(value, str) and re.fullmatch(r"\s*[-+]?[0-9]+(?:\.[0-9]+)?\s*", value):
        return float(value)
    if isinstance(value, str) and re.search(r"[0-9]", value) and re.fullmatch(r"\s*[-+.0-9a-fA-FxoeE]+\s*", value):
        raise Unknown("expression_other", "This expression compares unusual number formats.")
    return float("nan")


def _fold(text):
    """Ignore case as GitHub does: one character at a time, so ß is not SS and ı is not I."""
    return "".join(upper if len(upper := char.upper()) == 1 and char not in "ıſ" else char for char in text)


def _compare(operator, left, right):
    if isinstance(left, (dict, list)) or isinstance(right, (dict, list)):
        raise Unknown("expression_other", "Lists and mappings are not compared.")
    if type(left) is not type(right):
        left, right = _number(left), _number(right)
    elif isinstance(left, str):
        left, right = _fold(left), _fold(right)
    elif left is None:
        left = right = 0
    return {"==": left == right, "!=": left != right, "<": left < right, "<=": left <= right,
            ">": left > right, ">=": left >= right}[operator]


def _describe(tree):
    if tree[0] == "context":
        return tree[1]
    if tree[0] == "property" and tree[1][0] == "context":
        return ".".join([tree[1][1], *(str(key[1]) if key[0] == "value" else "[…]" for key in tree[2])])
    return "a computed value"


class _Evaluator:
    def __init__(self, contexts, status):
        self.contexts = contexts
        self.status = status

    def value(self, tree):
        return getattr(self, tree[0] + "_")(*tree[1:])

    def value_(self, value):
        return value

    def filter_(self):
        raise _bad("Object filters are not evaluated.")

    def not_(self, tree):
        return not _truthy(self.value(tree))

    def chain_(self, operators, items):
        result = self.value(items[0])
        for operator, item in zip(operators, items[1:]):
            if operator == "||":
                result = result if _truthy(result) else self.value(item)
            elif operator == "&&":
                result = self.value(item) if _truthy(result) else result
            else:
                result = _compare(operator, result, self.value(item))
        return result

    def context_(self, name):
        if name == "secrets":
            raise Unknown("secrets", "Kazeni guests receive no secrets.")
        if name not in self.contexts:
            raise Unknown("expression_other", f"The value of `{show(name)}` is only known on GitHub.")
        return self.contexts[name]

    def property_(self, tree, keys):
        name = _describe(("property", tree, keys))
        if name.lower() in {"github.token", "github.[…]"}:
            raise Unknown("secrets", "Kazeni guests receive no GitHub token.")
        if tree[0] == "context" and tree[1] not in self.contexts:
            if tree[1] == "secrets":
                self.context_("secrets")
            raise Unknown("expression_other", f"The value of `{show(name)}` is only known on GitHub.")
        value = self.value(tree)
        # Only a matrix may lack a key. GitHub gives such a reference an empty value.
        optional = tree == ("context", "matrix")
        for key in keys:
            key = self.value(key)
            if value is None and optional:
                continue
            if isinstance(value, dict) and isinstance(key, float):
                key = to_text(key)  # ports[5432] and ports['5432'] are the same.
            if isinstance(value, dict) and isinstance(key, str):
                matches = [found for found in value if found.lower() == key.lower()]
                if len(matches) == 1 and (matches[0] == key or tree != ("context", "env")):
                    value = value[matches[0]]
                    if isinstance(value, Unknown):
                        raise Unknown(value.feature, f"`{show(name)}` was not translated. {value}")
                    continue
                if not matches and optional:
                    value = None
                    continue
            raise Unknown("expression_other", f"The value of `{show(name)}` is not known before the run.")
        return value

    def call_(self, name, arguments):
        if name in _STATUS:
            if self.status is None or arguments:
                raise _bad(f"`{name}()` cannot be evaluated here.")
            return name == "always" or name == self.status
        if name not in {"contains", "startswith", "endswith"} or len(arguments) != 2:
            raise Unknown("expression_other", f"The function `{show(name)}` is not evaluated.")
        whole, part = (self.value(argument) for argument in arguments)
        if name == "contains" and isinstance(whole, list):
            return any(_compare("==", item, part) for item in whole)
        whole, part = _fold(to_text(whole)), _fold(to_text(part))
        return {"contains": part in whole, "startswith": whole.startswith(part),
                "endswith": whole.endswith(part)}[name]


def evaluate(text, contexts, status=None):
    return _Evaluator(contexts, status).value(_Parser(text).parse())


def mentions_status(tree):
    if isinstance(tree, tuple) and tree[0] == "call" and tree[1] in _STATUS:
        return True
    return isinstance(tree, (tuple, list)) and any(mentions_status(item) for item in tree)


def condition_tree(value):
    """Return the expression of an `if`. An empty one is success()."""
    if value is None or isinstance(value, str) and not value.strip():
        return "call", "success", []
    if not isinstance(value, str):
        return "value", value
    text = value.strip()
    match = _INTERPOLATION.fullmatch(text)
    if not match and "${{" in text:
        raise _bad("GitHub treats a condition that mixes text and expressions as always true.")
    return _Parser(match[1] if match else text).parse()


def condition(value, contexts, states=STATES):
    """Return whether an `if` holds after success, after a failure and after cancellation."""
    tree = condition_tree(value)
    checked = mentions_status(tree)
    return tuple(_truthy(_Evaluator(contexts, state).value(tree)) if checked or state == "success" else False
                 for state in states)


def interpolate(text, contexts, keep=None):
    """Replace every expression in text. `keep(tree)` may supply replacement text for one."""
    size = len(text)

    def replace(match):
        nonlocal size
        tree = _Parser(match[1]).parse()
        replacement = keep(tree) if keep else None
        if replacement is None:
            replacement = to_text(_Evaluator(contexts, None).value(tree))
        size += len(replacement)
        if size > MAX_TEXT:
            raise Unknown("limit", "The text is too long after substitution.")
        return replacement

    parts, place = [], 0
    while (start := text.find("${{", place)) >= 0:
        match = _INTERPOLATION.match(text, start)
        if not match:
            raise _bad("An expression is not closed.")
        parts += text[place:start], replace(match)
        place = match.end()
    return "".join(parts) + text[place:]


def arguments(tree, name, contexts):
    """Return the arguments of a call to one function as text, or None for any other expression."""
    if tree[0] != "call" or tree[1] != name:
        return None
    return [to_text(_Evaluator(contexts, None).value(argument)) for argument in tree[2]]


def reference(tree):
    """Return the parts of a plain reference such as matrix.os, or None."""
    if tree[0] == "property" and tree[1][0] == "context" and all(
            key[0] == "value" and isinstance(key[1], str) for key in tree[2]):
        return (tree[1][1], *(key[1] for key in tree[2]))
    return None

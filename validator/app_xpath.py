"""XPath rules as the App evaluates them (Readori/Core/Engine/XPathEngine.swift).

The App reads an expression with a grammar of its own: XPath 1.0 without `@*`, namespaces and `id()`, with JsoupXpath's `allText()` / `html()` /
`outerHtml()` / `num()` as last steps and `^=` `$=` `*=` `~=` `!~` between values. What that grammar takes is evaluated on the page as an HTML parser
builds it, and an empty result is final (`select`). Everything else, and every XML document, goes the App's older way (`select_the_old_way`): a path
matcher that knows only `[@name]` and `[@name='value']` and overlooks any other condition, then the path rewritten as a CSS selector.

tests/fixtures/app_xpath_truth.json holds what the App really answered.
"""

from __future__ import annotations

import functools
import math
import re
import threading
from bisect import bisect_left, bisect_right
from typing import Any, Callable, Iterator, NamedTuple


class XPathSyntaxError(ValueError):
    """The App's XPath grammar has no such thing."""


class Engine(NamedTuple):
    """What the validator lends: how it reads text and markup of an lxml element, regular expressions and CSS selectors."""

    text: Callable[[Any], str]
    markup: Callable[[Any, bool], str]  # (element, outer)
    item: Callable[[Any], str]  # an element of a list rule
    finds: Callable[[str, str], bool]  # (pattern, value)
    css: Callable[[str, str, "str | None"], list[str]]
    xhtml: Callable[[str], str]
    check: Callable[[], None] = lambda: None  # called now and then; raises when the time of the source is up


# --- grammar --------------------------------------------------------------------------------------------
_NODE_TYPES = frozenset(("text", "node", "comment"))
_STEP_FUNCTIONS = frozenset(("allText", "alltext", "html", "outerHtml", "outerhtml", "num"))
_FUNCTIONS = frozenset((
    "last", "position", "count", "string", "concat", "contains", "starts-with", "ends-with", "substring-before", "substring-after", "substring",
    "string-length", "normalize-space", "translate", "not", "true", "false", "boolean", "number", "sum", "floor", "ceiling", "round", "name",
    "local-name", "lower-case", "upper-case", "matches"))
_AXES = frozenset(("child", "descendant", "descendant-or-self", "parent", "ancestor", "ancestor-or-self", "following-sibling", "preceding-sibling",
                   "following", "preceding", "attribute", "self"))
_REVERSE = frozenset(("ancestor", "ancestor-or-self", "preceding", "preceding-sibling"))
_STRING_OPERATORS = frozenset(("^=", "$=", "*=", "~=", "!~"))
_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]*)?|\.[0-9]+")
_NAME = re.compile(r"[^\W\d][\w-]*")
_AFTER_NAME = re.compile(r"\s*(::|:|\()")
_SIGNS = "()[],@"


class Step(NamedTuple):
    axis: str
    test: tuple[str, str]  # ("name", "a"), ("element", ""), ("node", ""), ("text", ""), ("comment", ""), ("function", "html")
    predicates: tuple[Any, ...]


_BELOW_OR_SELF = Step("descendant-or-self", ("node", ""), ())


_YES_OR_NO = frozenset(("not", "true", "false", "boolean", "contains", "starts-with", "ends-with", "matches"))


@functools.lru_cache(maxsize=512)
def _joined(steps: tuple[Step, ...]) -> tuple[Step, ...]:
    """`//a` in one go instead of every node first and then its children."""
    joined: list[Step] = []
    for step in steps:
        if joined and joined[-1] == _BELOW_OR_SELF and step.axis == "child" and step.test[0] != "function" and all(map(_same_anywhere, step.predicates)):
            joined[-1] = Step("descendant", step.test, step.predicates)
        else:
            joined.append(step)
    return tuple(joined)


def _same_anywhere(predicate: Any) -> bool:
    """A condition on the node alone: it is no number, which would be a place, and asks for none."""
    return (predicate[0] in ("path", "or", "and", "compare") or predicate[0] == "call" and predicate[1] in _YES_OR_NO) and not _asks_for_the_place(predicate)


@functools.lru_cache(maxsize=512)
def _asks_for_the_place(expression: Any) -> bool:
    """Whether `position()` or `last()` of the node itself occurs; those inside a predicate of a path are about other nodes."""
    if not isinstance(expression, tuple) or not expression or expression[0] == "path":
        return False
    if expression[0] == "call" and expression[1] in ("last", "position"):
        return True
    return any(_asks_for_the_place(part) for part in (expression[2] if expression[0] == "call" else expression[1:]))


def _tokens(text: str) -> list[tuple[str, Any]]:
    tokens: list[tuple[str, Any]] = []
    at = 0

    def after_a_value() -> bool:  # then `*` multiplies and `and`, `or`, `div`, `mod` are operators
        return bool(tokens) and tokens[-1][0] not in ("@", "(", "[", ",", "axis", "op")

    while at < len(text):
        char, two = text[at], text[at:at + 2]
        if char.isspace():
            at += 1
        elif char in _SIGNS:
            tokens.append((char, None))
            at += 1
        elif two in ("//", "<=", ">=", "!=", "!~", "^=", "$=", "~=") or two == "*=" and after_a_value():
            tokens.append(("op", two))
            at += 2
        elif char in "|+-=<>/":
            tokens.append(("op", char))
            at += 1
        elif char == "*":
            tokens.append(("op", "*") if after_a_value() else ("*", None))
            at += 1
        elif char in "'\"":
            end = text.find(char, at + 1)
            if end < 0:
                raise XPathSyntaxError("quote")
            tokens.append(("literal", text[at + 1:end]))
            at = end + 1
        elif two == "..":
            tokens.append(("..", None))
            at += 2
        elif number := _NUMBER.match(text, at):
            tokens.append(("number", float(number.group(0))))
            at = number.end()
        elif char == ".":
            tokens.append((".", None))
            at += 1
        elif name := _NAME.match(text, at):
            word, at = name.group(0), name.end()
            if after_a_value() and word in ("and", "or", "div", "mod"):
                tokens.append(("op", word))
                continue
            sign = _AFTER_NAME.match(text, at)
            if sign and sign.group(1) == ":":
                raise XPathSyntaxError("namespace")
            if sign and sign.group(1) == "::":
                at = sign.end()
            tokens.append(({"::": "axis", "(": "function"}[sign.group(1)] if sign else "name", word))
        else:
            raise XPathSyntaxError("character")
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple[str, Any]]) -> None:
        self.tokens = tokens
        self.at = 0

    def kind(self) -> str:
        return self.tokens[self.at][0] if self.at < len(self.tokens) else ""

    def operator(self, *names: str) -> str:
        """The operator at the cursor when it is one of `names`; the cursor goes behind it."""
        if self.kind() == "op" and self.tokens[self.at][1] in names:
            self.at += 1
            return self.tokens[self.at - 1][1]
        return ""

    def expect(self, kind: str) -> Any:
        if self.kind() != kind:
            raise XPathSyntaxError("bracket" if kind in ")]" else "end")
        self.at += 1
        return self.tokens[self.at - 1][1]

    def complete(self) -> Any:
        expression = self.binary(0)
        if self.at != len(self.tokens):
            raise XPathSyntaxError("rest")
        return expression

    _LEVELS = (("or",), ("and",), ("=", "!="), ("<=", ">=", "<", ">", "^=", "$=", "*=", "~=", "!~"), ("+", "-"), ("*", "div", "mod"))

    def binary(self, level: int) -> Any:
        if level == len(self._LEVELS):
            return self.unary()
        left = self.binary(level + 1)
        while operator := self.operator(*self._LEVELS[level]):
            left = ("or" if level == 0 else "and" if level == 1 else "compare" if level < 4 else "arithmetic", operator, left, self.binary(level + 1))
        return left

    def unary(self) -> Any:
        if self.operator("-"):
            return ("negate", self.unary())
        left = self.path()
        while self.operator("|"):
            left = ("union", left, self.path())
        return left

    def path(self) -> Any:
        kind, value = self.tokens[self.at] if self.at < len(self.tokens) else ("", None)
        if kind in ("(", "literal", "number") or kind == "function" and value not in _NODE_TYPES and value not in _STEP_FUNCTIONS:
            primary = self.primary()
            predicates = self.predicates()
            steps = self.steps([])
            return ("filter", primary, predicates, steps) if predicates or steps else primary
        start = self.operator("/", "//")
        if start == "/" and self.kind() not in ("name", "*", "@", ".", "..", "axis", "function"):
            return ("path", True, ())
        steps = [_BELOW_OR_SELF] if start == "//" else []
        steps.append(self.step())
        return ("path", bool(start), self.steps(steps))

    def steps(self, steps: list[Step]) -> tuple[Step, ...]:
        while separator := self.operator("/", "//"):
            if separator == "//":
                steps.append(_BELOW_OR_SELF)
            steps.append(self.step())
        return tuple(steps)

    def step(self) -> Step:
        kind = self.kind()
        if kind in (".", ".."):
            self.at += 1
            return Step("self" if kind == "." else "parent", ("node", ""), self.predicates())
        axis = "child"
        if kind == "@":
            self.at += 1
            axis = "attribute"
        elif kind == "axis":
            axis = self.expect("axis")
            if axis not in _AXES:
                raise XPathSyntaxError("axis")
        kind = self.kind()
        if kind == "*":
            if axis == "attribute":
                raise XPathSyntaxError("any attribute")
            self.at += 1
            test = ("element", "")
        elif kind == "name":
            test = ("name", self.expect("name").lower())
        elif kind == "function":
            name = self.expect("function")
            self.expect("(")
            self.expect(")")
            if name not in _NODE_TYPES and (name not in _STEP_FUNCTIONS or axis != "child"):
                raise XPathSyntaxError("function")
            test = (name, "") if name in _NODE_TYPES else ("function", name.lower())
        else:
            raise XPathSyntaxError("step")
        return Step(axis, test, self.predicates())

    def predicates(self) -> tuple[Any, ...]:
        found = []
        while self.kind() == "[":
            self.at += 1
            found.append(self.binary(0))
            self.expect("]")
        return tuple(found)

    def primary(self) -> Any:
        kind = self.kind()
        if kind == "(":
            self.at += 1
            inner = self.binary(0)
            self.expect(")")
            return inner
        if kind in ("literal", "number"):
            return (kind, self.expect(kind))
        name = self.expect("function")
        if name not in _FUNCTIONS:
            raise XPathSyntaxError("function")
        self.expect("(")
        arguments = []
        while self.kind() != ")" or arguments:
            arguments.append(self.binary(0))
            if self.kind() != ",":
                break
            self.at += 1
        self.expect(")")
        return ("call", name, tuple(arguments))


@functools.lru_cache(maxsize=256)
def _compiled(text: str) -> Any:
    try:
        return _Parser(_tokens(text)).complete()
    except XPathSyntaxError as error:
        return error
    except RecursionError:
        return XPathSyntaxError("depth")


def parse(text: str) -> Any:
    """The expression as nested tuples; raises `XPathSyntaxError` for what the App's grammar does not take."""
    found = _compiled(text.strip())
    if isinstance(found, XPathSyntaxError):
        raise XPathSyntaxError(*found.args)
    return found


def goes_on_behind_a_text(expression: Any) -> bool:
    """`…/html()/text()`: what `html()` and the like give is a text, no step finds anything in it."""
    if not isinstance(expression, tuple):
        return False
    last = expression[-1] if expression else None
    if isinstance(last, tuple) and last and isinstance(last[0], Step):
        behind = False
        for step in last:
            if behind and (step.axis, step.test[0]) != ("self", "node"):
                return True
            behind = behind or step.test[0] == "function"
    return any(goes_on_behind_a_text(part) for part in expression)


# --- page -----------------------------------------------------------------------------------------------
_XML_STARTS = ("<?xml", "<rss", "<feed", "<rdf")
_PAGE_STARTS = ("<!doctype", "<html", "<head", "<body", "<!--")
_FIRST_TAG = re.compile(r"<([A-Za-z][A-Za-z0-9:_-]*)")


def _is_xml(html: str) -> bool:
    return html.strip()[:16].lower().startswith(_XML_STARTS)


def _add_tbody(root: Any) -> None:
    """An HTML parser puts the rows of a `<table>` into a `<tbody>`; libxml2 does not."""
    for table in list(root.iter("table")):
        rows: list[Any] = []
        for child in [*table, None]:
            if child is not None and child.tag == "tr":
                rows.append(child)
            elif rows:
                body = root.makeelement("tbody", {})
                rows[0].addprevious(body)
                body.extend(rows)
                rows = []


class _Page:
    """Elements and texts in the order of the page. Number 0 is the document itself."""

    def __init__(self, html: str) -> None:
        from lxml import html as lxml_html

        text = html.strip()
        head = text[:2048].lower()
        source = text
        if source.endswith("</td>"):
            source = "<tr>%s</tr>" % source
        if source.endswith(("</tr>", "</tbody>")):
            source = "<table>%s</table>" % source
        whole = not text.startswith("<") or head[:16].startswith(_PAGE_STARTS) or "<html" in head or "<body" in head
        if not whole or not text.startswith("<"):
            source = "<html><body>%s</body></html>" % source
        self.elements: list[Any] = [None]
        self.texts: list[str | None] = [None]
        self.tags = [""]
        self.parents = [-1]
        self.children: list[list[int]] = [[]]
        root = lxml_html.document_fromstring(source)
        _add_tbody(root)
        self._add(root)
        self.ends = [index + 1 for index in range(len(self.tags))]
        for index in range(len(self.tags) - 1, -1, -1):
            if self.children[index]:
                self.ends[index] = self.ends[self.children[index][-1]]
        self._by_test: dict[tuple[str, str], list[int]] = {}
        self._siblings: dict[tuple[int, tuple[str, str]], list[int]] = {}
        self.absolute_root = self.context = 0
        self.fragment = not whole and "body" in self.tags
        if self.fragment:
            body = self.absolute_root = self.context = self.tags.index("body")
            first = _FIRST_TAG.match(text)
            if first and first.group(1).lower() in self.tags[body + 1:self.ends[body]]:
                self.context = self.tags.index(first.group(1).lower(), body + 1)

    def passes(self, test: tuple[str, str], node: int) -> bool:
        kind, name = test
        if kind == "name":
            return self.tags[node] == name
        if kind == "element":
            return self.elements[node] is not None
        return kind == "node" or kind == "text" and self.texts[node] is not None

    def all(self, test: tuple[str, str]) -> list[int]:
        """Every node the test takes, in the order of the page. What lies before, below or behind a node is a piece of it."""
        found = self._by_test.get(test)
        if found is None:
            found = self._by_test[test] = [node for node in range(len(self.tags)) if self.passes(test, node)]
        return found

    def siblings(self, node: int, test: tuple[str, str]) -> list[int]:
        """The children of the node's parent the test takes, itself included."""
        parent = self.parents[node]
        if parent < 0:
            return []
        found = self._siblings.get((parent, test))
        if found is None:
            found = self._siblings[parent, test] = [other for other in self.children[parent] if self.passes(test, other)]
        return found

    def _append(self, parent: int, element: Any, text: str | None, tag: str) -> int:
        index = len(self.tags)
        self.elements.append(element)
        self.texts.append(text)
        self.tags.append(tag)
        self.parents.append(parent)
        self.children.append([])
        self.children[parent].append(index)
        return index

    def _add(self, root: Any) -> None:
        waiting: list[tuple[Any, int]] = [(root, 0)]
        while waiting:
            item, parent = waiting.pop()
            if isinstance(item, str):
                self._append(parent, None, item, "")
                continue
            if not isinstance(item.tag, str):
                continue  # a comment
            index = self._append(parent, item, None, item.tag.lower())
            inner: list[tuple[Any, int]] = []
            readable = self.tags[index] not in ("script", "style")  # their source is no text
            if item.text and readable:
                inner.append((item.text, index))
            for child in item:
                inner.append((child, index))
                if child.tail and readable:
                    inner.append((child.tail, index))
            waiting.extend(reversed(inner))


_pages = threading.local()  # the fields of one item, and the lists of one page, are read one after the other


def _page(html: str) -> _Page:
    kept = getattr(_pages, "kept", None)
    if kept is None:
        kept = _pages.kept = {}
    page = kept.pop(html, None) or _Page(html)
    if len(html) <= 1_500_000:
        kept[html] = page
        if len(kept) > 2:
            del kept[next(iter(kept))]
    return page


# --- evaluation -----------------------------------------------------------------------------------------
# A node is a number (of `_Page`), `("@", owner, name, value)` or `("=", owner, value)`, the text a `html()` gave. A value is a list of
# nodes, a str, a float or a bool.
def _place(node: Any) -> float:
    return node if isinstance(node, int) else node[1] + (0.25 if node[0] == "@" else 0.5)


def _once(nodes: list[Any]) -> list[Any]:
    seen: set[Any] = set()
    found = []
    for node in nodes:
        key = node if isinstance(node, int) else node[1:3] if node[0] == "@" else None
        if key is None or key not in seen:
            seen.add(key)
            found.append(node)
    return found


def _as_number(text: str) -> float:
    return float(text) if re.fullmatch(r"\s*[-+]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?\s*", text) else math.nan


def _number_text(value: float) -> str:
    if value != value:
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    return str(int(value)) if value == int(value) and abs(value) < 1e15 else str(value)


def _rounded(value: float) -> float:  # Double.rounded(): halves go away from zero
    return value if value != value or math.isinf(value) else math.copysign(math.floor(abs(value) + 0.5), value)


class _Evaluation:
    def __init__(self, page: _Page, engine: Engine) -> None:
        self.page = page
        self.engine = engine
        self.absolute_root = page.absolute_root
        self.work = 0
        self.known: dict[tuple[int, int], bool] = {}  # (predicate, node) -> answer, for predicates that do not ask for the place

    def tick(self) -> None:
        self.work += 1
        if not self.work & 255:
            self.engine.check()

    # -- values
    def node_text(self, node: Any) -> str:
        if not isinstance(node, int):
            return node[-1]
        text = self.page.texts[node]
        if text is not None:
            return re.sub(r"[ \t\n\f\r]+", " ", text).strip()
        return self.engine.text(self.element(node))

    def element(self, node: int) -> Any:
        return self.page.elements[node or 1]

    def string(self, value: Any) -> str:
        if isinstance(value, list):
            return self.node_text(value[0]) if value else ""
        if isinstance(value, bool):
            return "true" if value else "false"
        return _number_text(value) if isinstance(value, float) else value

    def number(self, value: Any) -> float:
        if isinstance(value, (bool, float)):
            return float(value)
        return _as_number(value if isinstance(value, str) else self.node_text(value[0]) if value else "")

    @staticmethod
    def boolean(value: Any) -> bool:
        return bool(value) and value == value

    # -- expressions; the context is (node, position, size)
    def output(self, expression: Any, context: tuple[Any, int, int]) -> Any:
        if expression[0] != "union":
            return self.value(expression, context)
        left, right = self.output(expression[1], context), self.output(expression[2], context)  # in the written order
        return left + right if isinstance(left, list) and isinstance(right, list) else []

    def value(self, expression: Any, context: tuple[Any, int, int]) -> Any:
        self.tick()
        kind = expression[0]
        if kind == "path":
            return self.walk(expression[2], [self.absolute_root if expression[1] else context[0]])
        if kind in ("literal", "number"):
            return expression[1]
        if kind == "call":
            return self.call(expression[1], expression[2], context)
        if kind in ("or", "and"):
            return self.truth(expression, context)
        if kind == "compare":
            return self.compare(expression[1], self.value(expression[2], context), self.value(expression[3], context))
        if kind == "arithmetic":
            return self.arithmetic(expression[1], *(self.number(self.value(side, context)) for side in expression[2:]))
        if kind == "negate":
            return -self.number(self.value(expression[1], context))
        if kind == "union":
            sides = [self.value(side, context) for side in expression[1:]]
            return sorted(_once([node for side in sides if isinstance(side, list) for node in side]), key=_place)
        nodes = self.value(expression[1], context)
        if not isinstance(nodes, list):
            return []
        for predicate in expression[2]:
            nodes = list(self.filtered(nodes, predicate))
        return self.walk(expression[3], nodes)

    def truth(self, expression: Any, context: tuple[Any, int, int]) -> bool:
        """`boolean(value(…))`; of a path only the first node is looked for."""
        kind = expression[0]
        if kind == "or":
            return self.truth(expression[2], context) or self.truth(expression[3], context)
        if kind == "and":
            return self.truth(expression[2], context) and self.truth(expression[3], context)
        if kind == "path":
            start = self.absolute_root if expression[1] else context[0]
            return self.reaches(_joined(expression[2]), 0, start, set())
        return self.boolean(self.value(expression, context))

    def reaches(self, steps: tuple[Step, ...], at: int, node: Any, seen: set[Any]) -> bool:
        if at == len(steps):
            return True
        for other in self.candidates(steps[at], node):
            self.tick()
            key = (at, other)  # an attribute is a tuple made on the way: its id() may be given to the next one
            if key not in seen:
                seen.add(key)
                if self.reaches(steps, at + 1, other, seen):
                    return True
        return False

    @staticmethod
    def arithmetic(operator: str, left: float, right: float) -> float:
        if operator in "+-*":
            return left + right if operator == "+" else left - right if operator == "-" else left * right
        try:
            return left / right if operator == "div" else math.fmod(left, right)
        except ZeroDivisionError:
            return math.nan if left != left or not left else math.copysign(math.inf, left) * math.copysign(1.0, right)
        except ValueError:  # the remainder of a division by 0, or of infinity
            return math.nan

    def compare(self, operator: str, left: Any, right: Any) -> bool:
        if operator in _STRING_OPERATORS:
            value, wanted = self.string(left), self.string(right)
            if operator in ("~=", "!~"):
                try:
                    return self.engine.finds(wanted, value) == (operator == "~=")
                except re.error:  # neither of the two is true
                    return False
            return value.startswith(wanted) if operator == "^=" else value.endswith(wanted) if operator == "$=" else wanted in value
        sides: list[list[Any]] = []
        for side, other in ((left, right), (right, left)):
            if not isinstance(side, list):
                sides.append([side])
            else:
                sides.append([bool(side)] if isinstance(other, bool) else [self.node_text(node) for node in side])
        return any(self.compare_values(operator, one, two) for one in sides[0] for two in sides[1])

    def compare_values(self, operator: str, left: Any, right: Any) -> bool:
        if operator in ("=", "!="):
            if isinstance(left, bool) or isinstance(right, bool):
                same = self.boolean(left) == self.boolean(right)
            elif isinstance(left, float) or isinstance(right, float):
                same = self.number(left) == self.number(right)
            else:
                same = left == right
            return same == (operator == "=")
        one, two = self.number(left), self.number(right)
        return one < two if operator == "<" else one <= two if operator == "<=" else one > two if operator == ">" else one >= two

    # -- steps
    def walk(self, steps: tuple[Step, ...], nodes: list[Any]) -> list[Any]:
        for step in _joined(steps):
            if not nodes:
                break
            nodes = self.step(step, nodes)
        return nodes

    def step(self, step: Step, nodes: list[Any]) -> list[Any]:
        if len(nodes) == 1:
            found = list(self.candidates(step, nodes[0]))
            return found[::-1] if step.axis in _REVERSE else found
        found = []
        for node in nodes if step.predicates else self.enough(step.axis, nodes):
            self.tick()
            found.extend(self.candidates(step, node))
        return sorted(_once(found), key=_place)

    def enough(self, axis: str, nodes: list[Any]) -> list[Any]:
        """The nodes (in the order of the page) whose axis holds what the axes of all of them hold."""
        if axis in ("descendant", "descendant-or-self"):
            kept, covered = [], -1
            for node in nodes:
                if not isinstance(node, int):
                    kept.append(node)
                elif node >= covered:  # else below one that is done
                    kept.append(node)
                    covered = self.page.ends[node]
            return kept
        if axis not in ("following", "preceding", "following-sibling", "preceding-sibling"):
            return nodes
        numbers = [node for node in nodes if isinstance(node, int)]  # nothing lies beside an attribute
        if axis == "following":
            return [min(numbers, key=self.page.ends.__getitem__)] if numbers else []
        if axis == "preceding":
            return [max(numbers)] if numbers else []
        outermost: dict[int, int] = {}
        for node in numbers if axis == "preceding-sibling" else reversed(numbers):
            outermost[self.page.parents[node]] = node
        return list(outermost.values())

    def candidates(self, step: Step, node: Any) -> Any:
        """What one step finds from one node, in the direction of its axis. The last predicate is asked only as far as somebody wants to know."""
        if step.axis == "attribute":
            found = self.attribute(step.test, node)
        elif step.test[0] == "function":
            found = self.text_of(step.test[1], node)
        else:
            first = step.predicates[0] if step.predicates else ("", 0.0)
            found = self.on_axis(step.axis, step.test, node, int(first[1]) if first[0] == "number" and first[1] >= 1 else 0)
        for predicate in step.predicates[:-1]:
            found = list(self.filtered(found, predicate))
        return self.filtered(found, step.predicates[-1]) if step.predicates else found

    def filtered(self, nodes: list[Any], predicate: Any) -> Iterator[Any]:
        size = len(nodes)
        if predicate[0] == "number":
            place = predicate[1]
            return iter(nodes[int(place) - 1:int(place)] if place == place // 1 and 1 <= place <= size else [])
        if predicate == ("call", "last", ()):
            return iter(nodes[-1:])
        return (node for position, node in enumerate(nodes, start=1) if self.holds(predicate, node, position, size))

    def holds(self, predicate: Any, node: Any, position: int, size: int) -> bool:
        lasting = isinstance(node, int) and not _asks_for_the_place(predicate)
        if lasting and (id(predicate), node) in self.known:
            self.tick()
            return self.known[id(predicate), node]
        if predicate[0] in ("path", "or", "and"):
            answer = self.truth(predicate, (node, position, size))
        else:
            value = self.value(predicate, (node, position, size))
            if isinstance(value, float):
                return position == value
            answer = self.boolean(value)
        if lasting:
            self.known[id(predicate), node] = answer
        return answer

    def attribute(self, test: tuple[str, str], node: Any) -> list[Any]:
        element = self.page.elements[node] if isinstance(node, int) else None
        value = element.get(test[1]) if element is not None and test[0] == "name" else None
        return [] if value is None else [("@", node, test[1], value)]

    def text_of(self, name: str, node: Any) -> list[Any]:
        if not isinstance(node, int) or self.page.texts[node] is not None:
            return []
        element = self.element(node)
        if name == "alltext":
            return [("=", node, self.engine.text(element))]
        if name != "num":
            return [("=", node, self.engine.markup(element, name == "outerhtml"))]
        number = re.search(r"-?[0-9]+(?:\.[0-9]+)?", self.own_text(node))
        return [("=", node, number.group(0) if number else "")]

    def own_text(self, node: int) -> str:
        return " ".join("".join(self.page.texts[child] or "" for child in self.page.children[node]).split())

    def on_axis(self, axis: str, test: tuple[str, str], node: Any, wanted: int = 0) -> list[Any]:
        """The nodes of an axis the test takes, the nearest first; when only the first `wanted` matter, the others may be missing."""
        page = self.page
        if not isinstance(node, int):
            above = [] if node[0] == "=" else [node[1]] if axis == "parent" else self.above(node[1], True) if axis in ("ancestor", "ancestor-or-self") else []
            found = [other for other in above if page.passes(test, other)]
            return [node, *found] if axis in ("self", "ancestor-or-self") and test[0] == "node" else found
        if axis == "child":
            return [other for other in page.children[node] if page.passes(test, other)]
        if axis in ("descendant", "descendant-or-self"):
            nodes = page.all(test)
            return nodes[bisect_left(nodes, node + (axis == "descendant")):bisect_left(nodes, page.ends[node])]
        if axis == "following":
            nodes = page.all(test)
            return nodes[bisect_left(nodes, page.ends[node]):]
        if axis == "following-sibling":
            nodes = page.siblings(node, test)
            start = bisect_right(nodes, node)
            return nodes[start:start + wanted] if wanted else nodes[start:]
        if axis == "preceding-sibling":
            nodes = page.siblings(node, test)
            end = bisect_left(nodes, node)
            return nodes[max(0, end - wanted) if wanted else 0:end][::-1]
        if axis == "preceding":
            nodes = page.all(test)
            before = nodes[:bisect_left(nodes, node)]
            for other in self.above(node, False):
                if page.passes(test, other):
                    del before[bisect_left(before, other)]
            return before[::-1]
        nodes = [node] if axis == "self" else page.parents[node:node + 1] if axis == "parent" else self.above(node, axis == "ancestor-or-self")
        return [other for other in nodes if other >= 0 and page.passes(test, other)]

    def above(self, node: int, itself: bool) -> list[int]:
        found = [node] if itself else []
        while (node := self.page.parents[node]) >= 0:
            found.append(node)
        return found

    # -- functions
    def call(self, name: str, arguments: tuple[Any, ...], context: tuple[Any, int, int]) -> Any:
        if name in ("last", "position"):
            return float(context[2] if name == "last" else context[1])
        if name in ("not", "boolean") and arguments:
            return self.truth(arguments[0], context) == (name == "boolean")
        values = [self.value(argument, context) for argument in arguments]
        first = values[0] if values else ""
        here = self.string(first) if values else self.node_text(context[0])
        text = [self.string(value) for value in values] + ["", "", ""]
        if name == "string":
            return here
        if name == "concat":
            return "".join(text)
        if name == "contains":
            return text[1] in text[0]
        if name == "starts-with":
            return text[0].startswith(text[1])
        if name == "ends-with":
            return text[0].endswith(text[1])
        if name == "matches":
            try:
                return self.engine.finds(text[1], text[0])
            except re.error:
                return False
        if name == "not":
            return True
        if name in ("true", "false"):
            return name == "true"
        if name == "boolean":
            return False
        if name == "normalize-space":
            return " ".join(here.split())
        if name == "string-length":
            return float(len(here))
        if name == "count":
            return float(len(first)) if isinstance(first, list) else 0.0
        if name == "sum":
            return float(sum(_as_number(self.node_text(node)) for node in first)) if isinstance(first, list) else math.nan
        if name in ("name", "local-name"):
            node = context[0] if not values else first[0] if isinstance(first, list) and first else None
            return self.page.tags[node] if isinstance(node, int) else node[2] if node and node[0] == "@" else ""
        if name == "lower-case":
            return text[0].lower()
        if name == "upper-case":
            return text[0].upper()
        if name == "translate":
            table: dict[int, str] = {}
            for at, char in enumerate(text[1]):
                table.setdefault(ord(char), text[2][at:at + 1])
            return text[0].translate(table)
        if name in ("substring-before", "substring-after"):
            before, found, after = text[0].partition(text[1]) if text[1] else ("", "", text[0])
            return after if name == "substring-after" else before if found else ""
        if name == "substring":
            start = _rounded(self.number(values[1]) if len(values) > 1 else math.nan)
            length = _rounded(self.number(values[2])) if len(values) > 2 else math.inf
            return "".join(char for at, char in enumerate(text[0], start=1) if start <= at < start + length)
        value = self.number(first) if values or name != "number" else self.number(here)
        if name == "number" or value != value or math.isinf(value):
            return value
        return float(math.floor(value) if name == "floor" else math.ceil(value) if name == "ceiling" else math.floor(value + 0.5))

    # -- results
    def results(self, value: Any, attr: str | None) -> list[str]:
        if not isinstance(value, list):
            text = self.string(value)
            return [text] if text else []
        found = []
        for node in value:
            text = self.element_value(node, attr) if isinstance(node, int) and self.page.texts[node] is None else self.node_text(node)
            if text.strip():
                found.append(text)
        return found

    def element_value(self, node: int, attr: str | None) -> str:
        name = (attr or "").lower()
        element = self.element(node)
        if name in ("", "text", "text()"):
            return self.engine.text(element)
        if name in ("outerhtml", "all"):
            return self.engine.item(element)
        if name in ("html", "innerhtml"):
            return self.engine.markup(element, False)
        if name == "owntext":
            return self.own_text(node)
        if name == "textnodes":
            texts = [self.node_text(child) for child in self.page.children[node] if self.page.texts[child] is not None]
            return "\n".join(text for text in texts if text)
        return element.get(name) or ""


def select(html: str, xpath: str, attr: str | None, engine: Engine) -> list[str] | None:
    """What the App's evaluator finds; `None` when the expression or the document is not for it. `//a/` with the attribute `href` is `//a/@href`."""
    text = xpath.strip()
    attr = attr.strip() if attr else None
    if attr and text.endswith("/"):
        text, attr = text + "@" + attr, None
    try:
        expression = parse(text)
    except XPathSyntaxError:
        return None
    if _is_xml(html):
        return None
    if not html.strip():
        return []
    page = _page(html)
    run = _Evaluation(page, engine)
    context = (page.context, 1, 1)
    value = run.output(expression, context)
    if value == [] and text.startswith("/") and not text.startswith("//") and page.fragment and page.context != page.absolute_root:
        run.absolute_root = page.context  # for an item of a list `/a` starts at the item
        value = run.output(expression, context)
    return run.results(value, attr)


# --- the older way --------------------------------------------------------------------------------------
class _OldStep(NamedTuple):
    name: str
    below: bool  # `//` in front
    condition: tuple[str, str | None] | None


def _old_steps(xpath: str) -> list[_OldStep]:
    path = re.sub(r"/(?:text\(\)|@\w+)$", "", xpath)
    parts, start, depth, quote, skip = [], 0, 0, "", False
    for at, char in enumerate(path):
        if skip or char == "\\":
            skip = not skip
        elif quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "[":
            depth += 1
        elif char == "]":
            depth = max(0, depth - 1)
        elif char == "/" and not depth:
            parts.append(path[start:at])
            start = at + 1
    parts.append(path[start:])
    steps, below = [], False
    for at, part in enumerate(parts):
        if not part:
            below = below or at > 0
            continue
        if part != "root":
            step = part.lower()
            condition = None
            opened, closed = step.find("["), step.find("]")
            inner = step[opened + 1:closed].strip() if 0 <= opened < closed else ""
            if inner.startswith("@"):
                name, equals, value = (piece.strip() for piece in inner[1:].partition("="))
                if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
                    value = value[1:-1]
                condition = (name, value if equals else None) if name or not equals else None
            steps.append(_OldStep(step[:opened] if opened >= 0 else step, below, condition))
        below = False
    return steps


def _old_match(steps: list[_OldStep], stack: list[tuple[str, dict[str, str]]]) -> bool:
    def matches(number: int, at: int) -> bool:
        if at < 0:
            return False
        step, (tag, attributes) = steps[number], stack[at]
        if step.name not in ("*", tag):
            return False
        if step.condition and (step.condition[0] not in attributes or step.condition[1] not in (None, attributes[step.condition[0]])):
            return False
        if not number:
            return True
        return any(matches(number - 1, above) for above in range(at - 1, -1, -1)) if step.below else matches(number - 1, at - 1)

    return bool(steps) and matches(len(steps) - 1, len(stack) - 1)


def _old_name(element: Any) -> str:
    name = element.tag.rpartition("}")[2]
    return (element.prefix + ":" + name if element.prefix else name).lower()


def _old_text(element: Any) -> str:
    """The text below the element, with a space where a nested element starts."""
    pieces: list[str] = []
    waiting: list[tuple[Any, bool]] = [(element, False)]
    while waiting:
        item, behind = waiting.pop()
        if behind:
            pieces.append(item.tail or "")
        elif isinstance(item.tag, str):
            pieces += ["" if item is element else " ", item.text or ""]
            for child in reversed(item):
                waiting += [(child, True), (child, False)]
    return " ".join("".join(pieces).split())


def select_the_old_way(html: str, xpath: str, attr: str | None, engine: Engine) -> list[str]:
    from lxml import etree

    wanted = (attr or "").lower()
    as_text = wanted in ("", "text", "text()")
    found: list[str] = []
    steps = _old_steps(xpath)
    try:
        root = etree.fromstring(engine.xhtml(html).encode("utf-8", errors="replace"))
        stack: list[tuple[str, dict[str, str]]] = []
        for event, element in etree.iterwalk(root, events=("start", "end")):
            if event == "start":
                attributes: dict[str, str] = {}
                for name, value in element.items():
                    attributes.setdefault(name.rpartition("}")[2].lower(), value)
                stack.append((_old_name(element), attributes))
                if not as_text and attributes.get(wanted) and _old_match(steps, stack):
                    found.append(attributes[wanted].strip())
            else:
                text = _old_text(element) if as_text and _old_match(steps, stack) else ""
                if text:
                    found.append(text)
                stack.pop()
    except (etree.XMLSyntaxError, ValueError):
        found = []
    if found:
        return found
    css = re.sub(r"^//?", "", xpath)
    css = re.sub(r"\[@id='([^']+)'\]", r"#\1", re.sub(r"\[@class='([^']+)'\]", r".\1", css))
    css = re.sub(r"/@\w+", "", css.replace("/text()", "")).replace("//", " ").replace("/", " > ").strip()
    return engine.css(html, css, attr) if css else []

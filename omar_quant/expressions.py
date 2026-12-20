"""Restricted strategy expression language.

A hand-written tokenizer + recursive-descent parser — **no eval, no
exec, no imports, no attribute access**. Arithmetic is Decimal.
Conditions evaluate to ``bool | Decimal | None``; ``None`` (missing
data / warm-up) propagates and the caller must treat the condition
as UNEVALUABLE (never as False-by-accident or True).

Bounds (enforced, `BoundsError`): ≤ MAX_TOKENS tokens, nesting depth
≤ MAX_DEPTH, ≤ MAX_NODES AST nodes, ≤ MAX_ARGS call arguments.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

from .errors import BoundsError, ExpressionError

MAX_TOKENS = 200
MAX_DEPTH = 16
MAX_NODES = 256
MAX_ARGS = 4

# Whitelisted indicator functions (materialised by the feature
# engine; nothing else can be called from an expression).
# Positional arg types: "field" = market series, "num" = integer.
FUNCTIONS: dict[str, tuple[str, ...]] = {
    "sma": ("field", "num"),
    "ema": ("field", "num"),
    "rsi": ("field", "num"),
    "atr": ("field", "field", "field", "num"),
    "rolling_volatility": ("field", "num"),
    "volatility": ("field", "num"),
    "return": ("field", "num"),
    "range_pos": ("field", "num"),
}

# Field operands resolvable from a feature row (market fields +
# feature outputs). Unknown identifiers fail validation.
FIELDS = frozenset({
    "open", "high", "low", "close", "volume",
    "returns", "vwap",
})

_KEYWORDS = ("and", "or", "not", "true", "false")


# ---------------------------------------------------------------- AST
@dataclass(frozen=True)
class Node:
    op: str                       # num|bool|field|call|neg|not|cmp|and|or|arith
    args: tuple[Any, ...] = ()
    value: Any = None
    depth: int = 1


def _count_nodes(n: Node) -> int:
    total = 1
    for a in n.args:
        if isinstance(a, Node):
            total += _count_nodes(a)
        elif isinstance(a, (list, tuple)):
            total += sum(_count_nodes(x) for x in a
                         if isinstance(x, Node))
    return total


def _depth(n: Node) -> int:
    d = 1
    for a in n.args:
        if isinstance(a, Node):
            d = max(d, 1 + _depth(a))
        elif isinstance(a, (list, tuple)):
            for x in a:
                if isinstance(x, Node):
                    d = max(d, 1 + _depth(x))
    return d


# ------------------------------------------------------------- tokens
@dataclass(frozen=True)
class Token:
    kind: str    # num|ident|op|lparen|rparen|comma|kw|eof
    text: str
    pos: int


def tokenize(src: str) -> list[Token]:
    if not isinstance(src, str) or not src.strip():
        raise ExpressionError("expression is empty")
    out: list[Token] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n
                           and src[i + 1].isdigit()):
            j = i
            while j < n and (src[j].isdigit() or src[j] == "."):
                j += 1
            text = src[i:j]
            try:
                Decimal(text)
            except InvalidOperation:
                raise ExpressionError(
                    f"invalid number {text!r} at {i}") from None
            out.append(Token("num", text, i))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            low = word.lower()
            if low in _KEYWORDS:
                out.append(Token("kw", low, i))
            else:
                out.append(Token("ident", word, i))
            i = j
            continue
        if c in "<>!=":
            if i + 1 < n and src[i + 1] == "=":
                out.append(Token("op", src[i:i + 2], i))
                i += 2
                continue
            if c in "<>":
                out.append(Token("op", c, i))
                i += 1
                continue
            raise ExpressionError(
                f"unexpected {c!r} at {i} (did you mean '==' or '!=')")
        if c in "+-*/":
            out.append(Token("op", c, i))
            i += 1
            continue
        if c == "(":
            out.append(Token("lparen", c, i))
            i += 1
            continue
        if c == ")":
            out.append(Token("rparen", c, i))
            i += 1
            continue
        if c == ",":
            out.append(Token("comma", c, i))
            i += 1
            continue
        raise ExpressionError(f"illegal character {c!r} at {i}")
    out.append(Token("eof", "", n))
    if len(out) - 1 > MAX_TOKENS:
        raise BoundsError(
            f"expression has {len(out) - 1} tokens > {MAX_TOKENS}",
            context={"tokens": len(out) - 1})
    return out


# -------------------------------------------------------------- parse
class _Parser:
    def __init__(self, toks: Sequence[Token]) -> None:
        self._t = list(toks)
        self._i = 0
        self._parens = 0

    @property
    def cur(self) -> Token:
        return self._t[self._i]

    def _eat(self, kind: str, text: str | None = None) -> Token:
        tok = self.cur
        if tok.kind != kind or (text is not None and tok.text != text):
            want = text or kind
            raise ExpressionError(
                f"expected {want!r} at {tok.pos}, got {tok.text!r}")
        self._i += 1
        return tok

    def parse(self) -> Node:
        node = self._or()
        if self.cur.kind != "eof":
            raise ExpressionError(
                f"trailing input at {self.cur.pos}: {self.cur.text!r}")
        if _count_nodes(node) > MAX_NODES:
            raise BoundsError(f"expression exceeds {MAX_NODES} nodes")
        if _depth(node) > MAX_DEPTH:
            raise BoundsError(f"expression exceeds depth {MAX_DEPTH}")
        return node

    def _or(self) -> Node:
        node = self._and()
        while self.cur.kind == "kw" and self.cur.text == "or":
            self._i += 1
            node = Node("or", (node, self._and()))
        return node

    def _and(self) -> Node:
        node = self._not()
        while self.cur.kind == "kw" and self.cur.text == "and":
            self._i += 1
            node = Node("and", (node, self._not()))
        return node

    def _not(self) -> Node:
        if self.cur.kind == "kw" and self.cur.text == "not":
            self._i += 1
            return Node("not", (self._not(),))
        return self._cmp()

    def _cmp(self) -> Node:
        node = self._add()
        if self.cur.kind == "op" and self.cur.text in (
                ">", ">=", "<", "<=", "==", "!="):
            op = self.cur.text
            self._i += 1
            return Node("cmp", (op, node, self._add()))
        return node

    def _add(self) -> Node:
        node = self._mul()
        while self.cur.kind == "op" and self.cur.text in ("+", "-"):
            op = self.cur.text
            self._i += 1
            node = Node("arith", (op, node, self._mul()))
        return node

    def _mul(self) -> Node:
        node = self._unary()
        while self.cur.kind == "op" and self.cur.text in ("*", "/"):
            op = self.cur.text
            self._i += 1
            node = Node("arith", (op, node, self._unary()))
        return node

    def _unary(self) -> Node:
        if self.cur.kind == "op" and self.cur.text == "-":
            self._i += 1
            return Node("neg", (self._unary(),))
        if self.cur.kind == "op" and self.cur.text == "+":
            self._i += 1
            return self._unary()
        return self._primary()

    def _primary(self) -> Node:
        tok = self.cur
        if tok.kind == "num":
            self._i += 1
            return Node("num", value=Decimal(tok.text))
        if tok.kind == "kw" and tok.text in ("true", "false"):
            self._i += 1
            return Node("bool", value=tok.text == "true")
        if tok.kind == "kw":  # and/or/not in operand position
            raise ExpressionError(
                f"keyword {tok.text!r} used as value at {tok.pos}")
        if tok.kind == "ident":
            self._i += 1
            name = tok.text
            if self.cur.kind == "lparen":
                return self._call(name, tok.pos)
            return Node("field", value=name)
        if tok.kind == "lparen":
            self._i += 1
            self._parens += 1
            if self._parens > MAX_DEPTH:
                raise BoundsError(
                    f"parenthesis nesting exceeds {MAX_DEPTH}")
            node = self._or()
            self._eat("rparen")
            self._parens -= 1
            return node
        raise ExpressionError(
            f"unexpected {tok.text!r} at {tok.pos}")

    def _call(self, name: str, pos: int) -> Node:
        if name not in FUNCTIONS:
            raise ExpressionError(
                f"unknown function {name!r} at {pos}; allowed: "
                f"{sorted(FUNCTIONS)}")
        self._eat("lparen")
        args: list[Node] = []
        if self.cur.kind != "rparen":
            while True:
                args.append(self._or())
                if self.cur.kind == "comma":
                    self._i += 1
                    continue
                break
        self._eat("rparen")
        if len(args) != len(FUNCTIONS[name]):
            raise ExpressionError(
                f"{name}() takes {len(FUNCTIONS[name])} argument(s), "
                f"got {len(args)}")
        if len(args) > MAX_ARGS:
            raise BoundsError(f"{name}() exceeds {MAX_ARGS} arguments")
        return Node("call", (name, tuple(args)))


def parse(src: str) -> Node:
    """Parse + validate an expression. Raises ExpressionError /
    BoundsError. Never executes anything."""
    return _Parser(tokenize(src)).parse()


def fields_used(node: Node) -> frozenset[str]:
    """All field identifiers referenced (for validation/coverage)."""
    out: set[str] = set()

    def walk(n: Node) -> None:
        if n.op == "field":
            out.add(str(n.value))
        for a in n.args:
            if isinstance(a, Node):
                walk(a)
            elif isinstance(a, (list, tuple)):
                for x in a:
                    if isinstance(x, Node):
                        walk(x)

    walk(node)
    return frozenset(out)


def calls_used(node: Node) -> tuple[tuple[str, tuple[Node, ...]], ...]:
    out: list[tuple[str, tuple[Node, ...]]] = []

    def walk(n: Node) -> None:
        if n.op == "call":
            name, args = n.args
            out.append((name, args))  # type: ignore[arg-type]
            for a in args:
                walk(a)
        for a in n.args:
            if isinstance(a, Node):
                walk(a)
            elif isinstance(a, (list, tuple)):
                for x in a:
                    if isinstance(x, Node):
                        walk(x)

    walk(node)
    return tuple(out)


# ----------------------------------------------------------- evaluate
def _cmp(op: str, a: Any, b: Any) -> Any:
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if a is None or b is None:
        return None
    if isinstance(a, bool) or isinstance(b, bool):
        raise ExpressionError("cannot order booleans")
    if op == ">":
        return a > b
    if op == ">=":
        return a >= b
    if op == "<":
        return a < b
    if op == "<=":
        return a <= b
    raise ExpressionError(f"unknown comparison {op!r}")


def evaluate(node: Node,
             row: Mapping[str, Any]) -> Any:
    """Evaluate against one feature row.

    ``row`` supplies Decimal (or None) values for fields. Missing
    values propagate as ``None``. Division by zero raises
    ExpressionError (never a silent inf/NaN).
    """
    op = node.op
    if op == "num":
        return node.value
    if op == "bool":
        return node.value
    if op == "field":
        name = str(node.value)
        if name not in row:
            raise ExpressionError(
                f"field {name!r} not present in row "
                f"(available: {sorted(row)})")
        return row[name]
    if op == "neg":
        v = evaluate(node.args[0], row)
        return None if v is None else -v
    if op == "not":
        v = evaluate(node.args[0], row)
        return None if v is None else (not v)
    if op == "cmp":
        cmp_op, left, right = node.args
        return _cmp(cmp_op, evaluate(left, row),
                    evaluate(right, row))
    if op == "arith":
        arith_op, left, right = node.args
        a = evaluate(left, row)
        b = evaluate(right, row)
        if a is None or b is None:
            return None
        if isinstance(a, bool) or isinstance(b, bool):
            raise ExpressionError("arithmetic on booleans")
        try:
            if arith_op == "+":
                return a + b
            if arith_op == "-":
                return a - b
            if arith_op == "*":
                return a * b
            if arith_op == "/":
                if b == 0:
                    raise ExpressionError("division by zero")
                return a / b
        except (InvalidOperation, TypeError) as exc:
            raise ExpressionError(
                f"invalid arithmetic: {exc}") from None
        raise ExpressionError(f"unknown operator {arith_op!r}")
    if op == "and":
        a = evaluate(node.args[0], row)
        b = evaluate(node.args[1], row)
        if a is None or b is None:
            return None
        return bool(a) and bool(b)
    if op == "or":
        a = evaluate(node.args[0], row)
        b = evaluate(node.args[1], row)
        if a is None or b is None:
            # strict three-valued: unknown if either side unknown
            return None
        return bool(a) or bool(b)
    if op == "call":
        # Function calls are never evaluated here: they must be
        # materialised as features by FeatureService first (rows
        # contain their outputs under derived field names).
        raise ExpressionError(
            f"function {node.args[0]!r} must be materialised as a "
            f"feature before evaluation")
    raise ExpressionError(f"unknown node op {op!r}")


def evaluate_condition(node: Node, row: Mapping[str, Any]) -> bool:
    """Evaluate a boolean condition.

    ``None`` (missing/warm-up) → returns False BUT the caller can
    distinguish via :func:`evaluate` when it needs the raw ternary.
    This helper raises if the value is not boolean-convertible.
    """
    v = evaluate(node, row)
    if v is None:
        return False
    return bool(v)


def ternary(node: Node, row: Mapping[str, Any]) -> bool | None:
    """Three-valued condition: True / False / None (= unevaluable)."""
    v = evaluate(node, row)
    if v is None:
        return None
    return bool(v)


# --------------------------------------------------- materialisation
def call_feature_name(name: str, args: Sequence[Node]) -> str:
    """Deterministic feature field name for a call node.

    ``sma(close, 20)`` → ``f_sma_close_20``. The feature engine
    computes exactly this field, so evaluation sees a plain row.
    """
    parts: list[str] = []
    for a in args:
        if a.op == "field":
            parts.append(str(a.value))
        elif a.op == "num":
            d = a.value
            parts.append(str(int(d)) if d == int(d) else str(d))
        else:
            raise ExpressionError(
                "call arguments must be fields or numeric literals "
                f"(got {a.op})")
    return "f_" + name + "_" + "_".join(parts)


def materialise(node: Node) -> Node:
    """Rewrite every call node into its derived feature field.

    After materialisation an expression only contains numbers,
    booleans, fields, operators — fully evaluable against a row the
    feature engine produced. Also validates call argument shapes.
    """
    if node.op == "call":
        name, args = node.args
        spec = FUNCTIONS[name]
        if len(args) != len(spec):
            raise ExpressionError(
                f"{name}() takes {len(spec)} argument(s), "
                f"got {len(args)}")
        for i, (a, want) in enumerate(zip(args, spec)):
            if not isinstance(a, Node):
                raise ExpressionError("malformed call arguments")
            if want == "field":
                if a.op != "field":
                    raise ExpressionError(
                        f"{name}() argument {i} must be a market "
                        f"series field")
                if a.value not in FIELDS:
                    raise ExpressionError(
                        f"unknown series field {a.value!r} in {name}()")
            else:  # num
                if a.op != "num" or a.value != int(a.value) \
                        or int(a.value) < 1:
                    raise ExpressionError(
                        f"{name}() argument {i} must be a positive "
                        f"integer literal, got "
                        f"{a.value if a.op == 'num' else a.op}")
        return Node("field", value=call_feature_name(name, args))
    new_args: list[Any] = []
    for a in node.args:
        if isinstance(a, Node):
            new_args.append(materialise(a))
        elif isinstance(a, (list, tuple)):
            new_args.append(tuple(
                materialise(x) if isinstance(x, Node) else x
                for x in a))
        else:
            new_args.append(a)
    return Node(node.op, tuple(new_args), node.value)


def required_features(node: Node) -> tuple[str, ...]:
    """Derived feature names an expression needs (post-materialise)."""
    return tuple(sorted(
        n for n in fields_used(materialise(node))
        if n.startswith("f_")))

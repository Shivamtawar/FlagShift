"""Parser for the restricted policy expression language.

Grammar (lowest to highest precedence)::

    expr    := or_expr [ 'implies' expr ]          right-associative
    or_expr := and_expr { 'or' and_expr }
    and_expr:= not_expr { 'and' not_expr }
    not_expr:= 'not' not_expr | atom
    atom    := IDENTIFIER | '(' expr ')'

Policy strings are only ever tokenised and parsed here, never executed. Identifiers must be
declared flags, so anything else (calls, attributes, operators, unicode lookalikes) is rejected.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

MAX_EXPRESSION_LENGTH = 1000
MAX_NESTING_DEPTH = 50


class PolicyParseError(ValueError):
    """A policy expression is malformed. ``position`` is a 0-based offset into ``expression``."""

    def __init__(self, message: str, position: int, expression: str) -> None:
        super().__init__(f"{message} (at position {position}) in {expression!r}")
        self.message = message
        self.position = position
        self.expression = expression


class UnknownFlagError(PolicyParseError):
    """A policy expression refers to a flag that is not declared."""

    def __init__(self, flag: str, position: int, expression: str) -> None:
        super().__init__(f"unknown flag {flag!r}", position, expression)
        self.flag = flag


@dataclass(frozen=True)
class Var:
    name: str


@dataclass(frozen=True)
class Not:
    operand: Expr


@dataclass(frozen=True)
class And:
    left: Expr
    right: Expr


@dataclass(frozen=True)
class Or:
    left: Expr
    right: Expr


@dataclass(frozen=True)
class Implies:
    left: Expr
    right: Expr


Expr = Var | Not | And | Or | Implies

_KEYWORDS = {"and": "AND", "or": "OR", "not": "NOT", "implies": "IMPLIES"}
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[()]|[ \t\r\n]+")


@dataclass(frozen=True)
class _Token:
    kind: str  # IDENT, AND, OR, NOT, IMPLIES, LPAREN, RPAREN, END
    text: str
    position: int


def _tokenize(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if match is None:
            raise PolicyParseError(f"unexpected character {text[pos]!r}", pos, text)
        lexeme = match.group()
        if not lexeme.isspace():
            if lexeme == "(":
                kind = "LPAREN"
            elif lexeme == ")":
                kind = "RPAREN"
            else:
                kind = _KEYWORDS.get(lexeme, "IDENT")
            tokens.append(_Token(kind, lexeme, pos))
        pos = match.end()
    tokens.append(_Token("END", "", len(text)))
    return tokens


class _Parser:
    def __init__(self, text: str, known_flags: Collection[str]) -> None:
        self.text = text
        self.known_flags = known_flags
        self.tokens = _tokenize(text)
        self.index = 0
        self.depth = 0

    @property
    def current(self) -> _Token:
        return self.tokens[self.index]

    def advance(self) -> _Token:
        token = self.current
        self.index += 1
        return token

    def fail(self, message: str, token: _Token | None = None) -> PolicyParseError:
        return PolicyParseError(message, (token or self.current).position, self.text)

    def describe(self, token: _Token) -> str:
        return "end of expression" if token.kind == "END" else repr(token.text)

    def enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_NESTING_DEPTH:
            raise self.fail(f"expression is nested deeper than {MAX_NESTING_DEPTH} levels")

    def parse(self) -> Expr:
        if self.current.kind == "END":
            raise self.fail("empty expression")
        expr = self.expr()
        if self.current.kind != "END":
            raise self.fail(f"unexpected {self.describe(self.current)}, expected an operator")
        return expr

    def expr(self) -> Expr:
        self.enter()
        left = self.or_expr()
        if self.current.kind == "IMPLIES":
            self.advance()
            left = Implies(left, self.expr())
        self.depth -= 1
        return left

    def or_expr(self) -> Expr:
        left = self.and_expr()
        while self.current.kind == "OR":
            self.advance()
            left = Or(left, self.and_expr())
        return left

    def and_expr(self) -> Expr:
        left = self.not_expr()
        while self.current.kind == "AND":
            self.advance()
            left = And(left, self.not_expr())
        return left

    def not_expr(self) -> Expr:
        if self.current.kind == "NOT":
            self.enter()
            self.advance()
            operand = self.not_expr()
            self.depth -= 1
            return Not(operand)
        return self.atom()

    def atom(self) -> Expr:
        token = self.current
        if token.kind == "IDENT":
            self.advance()
            if token.text not in self.known_flags:
                raise UnknownFlagError(token.text, token.position, self.text)
            return Var(token.text)
        if token.kind == "LPAREN":
            self.advance()
            inner = self.expr()
            if self.current.kind != "RPAREN":
                raise self.fail(f"expected ')', found {self.describe(self.current)}")
            self.advance()
            return inner
        raise self.fail(f"expected a flag, 'not' or '(', found {self.describe(token)}")


def parse_expression(text: str, known_flags: Collection[str]) -> Expr:
    """Parse ``text`` into an AST, allowing only flags in ``known_flags``.

    Raises PolicyParseError (or UnknownFlagError) for anything outside the grammar.
    """
    if not isinstance(text, str):
        raise PolicyParseError(f"expression must be a string, got {type(text).__name__}", 0, "")
    if len(text) > MAX_EXPRESSION_LENGTH:
        raise PolicyParseError(
            f"expression is longer than {MAX_EXPRESSION_LENGTH} characters", 0, text[:40] + "..."
        )
    return _Parser(text, known_flags).parse()


def free_variables(expr: Expr) -> frozenset[str]:
    """The flag names an expression refers to."""
    match expr:
        case Var(name):
            return frozenset({name})
        case Not(operand):
            return free_variables(operand)
        case And(left, right) | Or(left, right) | Implies(left, right):
            return free_variables(left) | free_variables(right)
    raise TypeError(f"not an expression: {expr!r}")

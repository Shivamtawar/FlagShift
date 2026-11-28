import ast
import inspect

import pytest

from backend.core import constraints, policy_parser
from backend.core.policy_parser import (
    MAX_EXPRESSION_LENGTH,
    MAX_NESTING_DEPTH,
    And,
    Implies,
    Not,
    Or,
    PolicyParseError,
    UnknownFlagError,
    Var,
    free_variables,
    parse_expression,
)

FLAGS = ["a", "b", "c", "d"]
a, b, c, d = (Var(x) for x in FLAGS)


def parse(text):
    return parse_expression(text, FLAGS)


def test_single_variable():
    assert parse("a") == a


def test_not_binds_tighter_than_and():
    assert parse("not a and b") == And(Not(a), b)


def test_and_binds_tighter_than_or():
    assert parse("a or b and c") == Or(a, And(b, c))


def test_or_binds_tighter_than_implies():
    assert parse("a or b implies c") == Implies(Or(a, b), c)


def test_implies_is_right_associative():
    assert parse("a implies b implies c") == Implies(a, Implies(b, c))


def test_and_or_are_left_associative():
    assert parse("a and b and c") == And(And(a, b), c)
    assert parse("a or b or c") == Or(Or(a, b), c)


def test_parentheses_override_precedence():
    assert parse("(a or b) and c") == And(Or(a, b), c)
    assert parse("not (a and b)") == Not(And(a, b))
    assert parse("((a))") == a


def test_double_negation_and_whitespace():
    assert parse("  not\tnot\n a ") == Not(Not(a))


def test_spec_examples():
    flags = ["read_old_db", "write_old_db", "read_new_db", "write_new_db"]
    parse_expression("read_new_db implies write_new_db", flags)
    parse_expression("not (write_old_db and write_new_db)", flags)


def test_free_variables():
    assert free_variables(parse("a and (b or not c) implies a")) == {"a", "b", "c"}


def test_unknown_flag_is_rejected_with_position():
    with pytest.raises(UnknownFlagError) as info:
        parse("a and zzz")
    assert info.value.flag == "zzz"
    assert info.value.position == 6


@pytest.mark.parametrize(
    "text",
    ["", "   ", "a and", "and a", "a or or b", "(a", "a)", "()", "a b", "not", "a implies"],
)
def test_malformed_expressions(text):
    with pytest.raises(PolicyParseError):
        parse(text)


@pytest.mark.parametrize(
    "text",
    [
        "__import__('os').system('id')",
        "a.b",
        "a; b",
        "a && b",
        "a || b",
        "!a",
        "a == b",
        "a -> b",
        "a or b # comment",
        "a\x00",
        "a, b",
        "[a]",
        "a if b else c",
        "lambda: a",
        "a and 1",
        "True",
        "'a'",
    ],
)
def test_non_grammar_input_is_rejected(text):
    with pytest.raises(PolicyParseError):
        parse(text)


def test_keywords_are_case_sensitive_and_never_flags():
    with pytest.raises(PolicyParseError):
        parse("a AND b")
    with pytest.raises(PolicyParseError):
        parse_expression("and", ["and"])


def test_unicode_lookalikes_are_rejected():
    with pytest.raises(PolicyParseError):
        parse("ａ")  # fullwidth 'a'
    with pytest.raises(PolicyParseError):
        parse("a and b")  # non-breaking space


def test_length_limit():
    with pytest.raises(PolicyParseError, match="longer than"):
        parse("a or " * MAX_EXPRESSION_LENGTH + "a")


def test_nesting_limit_gives_parse_error_not_recursion_error():
    depth = MAX_NESTING_DEPTH + 5
    with pytest.raises(PolicyParseError, match="nested"):
        parse("(" * depth + "a" + ")" * depth)
    with pytest.raises(PolicyParseError, match="nested"):
        parse("not " * depth + "a")
    with pytest.raises(PolicyParseError, match="nested"):
        parse("a implies " * depth + "a")


def test_non_string_input():
    with pytest.raises(PolicyParseError):
        parse_expression(None, FLAGS)


@pytest.mark.parametrize("module", [policy_parser, constraints])
def test_policy_code_never_calls_eval_exec_or_compile(module):
    tree = ast.parse(inspect.getsource(module))
    banned = {"eval", "exec", "compile", "__import__"}
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert not called & banned

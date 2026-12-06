"""条件表达式受限语法：合法表达式通过，赋值/函数调用/非法符号被拒绝。"""

from __future__ import annotations

import pytest

from app.domain.expressions import (
    ExpressionError, expression_comparisons, expression_references, validate_expression,
)


@pytest.mark.parametrize("text", [
    "ok",
    "ok == true",
    'status == "done"',
    "result.score >= 0.8",
    "not failed and attempts < 3",
    "(a or b) and c",
    "items + 1 * 2 > 3",
    "value == null",
    "-1 < x",
])
def test_valid_expressions(text: str) -> None:
    validate_expression(text)


@pytest.mark.parametrize("text", [
    "",
    "   ",
    "a = 1",
    "a && b",
    "foo(1)",
    "a b",
    "(a",
    "a ==",
    "not",
    "a; b",
    "a[0]",
    "a.b()",
])
def test_invalid_expressions(text: str) -> None:
    with pytest.raises(ExpressionError):
        validate_expression(text)


def test_expression_references_are_ordered_and_unique() -> None:
    assert expression_references("inputs.ok == result.score and inputs.ok") == [
        "inputs.ok", "result.score",
    ]
    assert expression_references("not failed and attempts < 3") == ["failed", "attempts"]


@pytest.mark.parametrize("text,expected", [
    ("ok == true", [("ok", "true")]),
    ("result.score >= 0.8", [("result.score", "0.8")]),
    ("a + 1 > 3", []),
    ("(a + b) > 3", []),
    ("a > b and c == true", []),
])
def test_expression_comparisons_only_cover_single_operands(
    text: str, expected: list[tuple[str, str]],
) -> None:
    assert expression_comparisons(text) == expected

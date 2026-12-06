"""条件表达式的受限语法检查。

只做静态校验，不执行任何表达式：不支持函数调用、属性访问、索引和赋值，
从根上避免把用户/模型生成的内容交给 `eval`。支持：

- 字面量：数字、单/双引号字符串、true/false/null；
- 标识符：字母/下划线开头，可包含数字、点（`result.score`）；
- 比较：`== != > >= < <=`；
- 布尔：`and` / `or` / `not`；
- 算术：`+ - * / %` 与括号。
"""

from __future__ import annotations

import re
from dataclasses import dataclass


class ExpressionError(ValueError):
    """表达式不合法；消息面向用户，指出位置。"""


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    offset: int


_TOKEN_RE = re.compile(
    r"""
    (?P<space>\s+)
  | (?P<number>\d+(?:\.\d+)?)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<identifier>[A-Za-z_][A-Za-z0-9_.]*)
  | (?P<operator>==|!=|>=|<=|>|<|\+|-|\*|/|%|\(|\))
    """,
    re.VERBOSE,
)

_KEYWORDS = frozenset({"and", "or", "not", "true", "false", "null"})


def _tokenize(text: str) -> list[Token]:
    tokens: list[Token] = []
    position = 0
    while position < len(text):
        match = _TOKEN_RE.match(text, position)
        if match is None:
            raise ExpressionError(f"第 {position + 1} 个字符无法识别：{text[position]!r}")
        kind = match.lastgroup or ""
        if kind != "space":
            tokens.append(Token(kind, match.group(), position))
        position = match.end()
    tokens.append(Token("eof", "", len(text)))
    return tokens


class _Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.index = 0

    @property
    def current(self) -> Token:
        return self.tokens[self.index]

    def take(self, text: str | None = None) -> Token:
        token = self.current
        if text is not None and token.text != text:
            raise ExpressionError(f"第 {token.offset + 1} 个字符应为 {text!r}，实际为 {token.text!r}")
        self.index += 1
        return token

    def accept(self, text: str) -> bool:
        if self.current.text == text:
            self.index += 1
            return True
        return False

    def parse(self) -> None:
        if self.current.kind == "eof":
            raise ExpressionError("表达式为空")
        self.parse_or()
        if self.current.kind != "eof":
            token = self.current
            raise ExpressionError(f"第 {token.offset + 1} 个字符存在多余内容：{token.text!r}")

    def parse_or(self) -> None:
        self.parse_and()
        while self.accept("or"):
            self.parse_and()

    def parse_and(self) -> None:
        self.parse_not()
        while self.accept("and"):
            self.parse_not()

    def parse_not(self) -> None:
        if self.accept("not"):
            self.parse_not()
            return
        self.parse_comparison()

    def parse_comparison(self) -> None:
        self.parse_additive()
        if self.current.text in {"==", "!=", ">", ">=", "<", "<="}:
            self.take()
            self.parse_additive()

    def parse_additive(self) -> None:
        self.parse_multiplicative()
        while self.current.text in {"+", "-"}:
            self.take()
            self.parse_multiplicative()

    def parse_multiplicative(self) -> None:
        self.parse_unary()
        while self.current.text in {"*", "/", "%"}:
            self.take()
            self.parse_unary()

    def parse_unary(self) -> None:
        if self.current.text in {"+", "-"}:
            self.take()
            self.parse_unary()
            return
        self.parse_primary()

    def parse_primary(self) -> None:
        token = self.current
        if token.kind == "number":
            self.take()
            return
        if token.kind == "string":
            self.take()
            return
        if token.kind == "identifier":
            if token.text in {"true", "false", "null"}:
                self.take()
                return
            if token.text in _KEYWORDS:
                raise ExpressionError(f"第 {token.offset + 1} 个字符缺少操作数：{token.text!r}")
            self.take()
            # 标识符后直接跟括号会被当成函数调用，明确拒绝。
            if self.current.text == "(":
                raise ExpressionError(f"第 {token.offset + 1} 个字符不允许函数调用：{token.text!r}")
            return
        if token.text == "(":
            self.take("(")
            self.parse_or()
            self.take(")")
            return
        if token.kind == "eof":
            raise ExpressionError("表达式意外结束")
        raise ExpressionError(f"第 {token.offset + 1} 个字符不应出现：{token.text!r}")


def validate_expression(text: str) -> None:
    """校验表达式语法；不合法时抛出 `ExpressionError`。"""

    if not text or not text.strip():
        raise ExpressionError("表达式为空")
    _Parser(_tokenize(text)).parse()


def expression_references(text: str) -> list[str]:
    """按出现顺序收集表达式里的变量引用（排除关键字），供静态存在性检查。"""

    tokens = _tokenize(text)
    references: list[str] = []
    for token in tokens:
        if token.kind != "identifier" or token.text in _KEYWORDS:
            continue
        if token.text not in references:
            references.append(token.text)
    return references


_COMPARISONS = frozenset({"==", "!=", ">", ">=", "<", "<="})


def _is_operand(token: Token) -> bool:
    return token.kind in {"number", "string", "identifier"} and token.text not in {
        "and", "or", "not",
    }


def _is_boundary(token: Token | None) -> bool:
    """比较符两侧要是独立操作数：前面不能再接运算符，后面同理。"""

    return token is None or token.kind == "eof" or token.text == "("


def expression_comparisons(text: str) -> list[tuple[str, str]]:
    """收集两侧都是单个字面量/变量的比较式，供静态类型相容检查。"""

    tokens = _tokenize(text)
    pairs: list[tuple[str, str]] = []
    for index, token in enumerate(tokens):
        if token.text not in _COMPARISONS or index == 0 or index + 1 >= len(tokens):
            continue
        left, right = tokens[index - 1], tokens[index + 1]
        before = tokens[index - 2] if index >= 2 else None
        after = tokens[index + 2] if index + 2 < len(tokens) else None
        if (not _is_operand(left) or not _is_operand(right)
                or not _is_boundary(before) or not _is_boundary(after)):
            continue
        pairs.append((left.text, right.text))
    return pairs


__all__ = [
    "ExpressionError",
    "expression_comparisons",
    "expression_references",
    "validate_expression",
]

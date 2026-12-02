"""Наборы признаков с одним исходным диапазоном на каждый ключ."""
from __future__ import annotations

import ast
import io
import tokenize
from bisect import bisect_left
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from ..hashing import stable_hash

Method = Literal["token", "ast"]
TokenValue = tuple[int, str]
Trigram = tuple[TokenValue, TokenValue, TokenValue]
FeatureKey = Trigram | str

METHODS: tuple[Method, ...] = ("token", "ast")
METHOD_VERSION = {"token": "token-jaccard-1", "ast": "ast-statements-1"}
REPORT_VERSION = "similarity-report-1"
TEMPLATE_POLICY = "exact-block-no-crossing-v1"
IGNORED = frozenset({
    tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
    tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER,
})


def normalize_newlines(code: str) -> str:
    return code.replace("\r\n", "\n").replace("\r", "\n")


def source_lines(code: str) -> list[str]:
    """Python line positions count physical newlines, not U+2028 inside literals."""
    if not code:
        return []
    lines = code.split("\n")
    if not lines[-1]:
        lines.pop()
    return lines


@dataclass(frozen=True, slots=True, order=True)
class Span:
    start_line: int
    end_line: int


@dataclass(frozen=True, slots=True)
class Template:
    lines: tuple[str, ...]
    config_hash: str

    @classmethod
    def from_text(cls, value: str | None) -> Template:
        lines = tuple(source_lines(normalize_newlines(value))) if value and value.strip() else ()
        return cls(lines, stable_hash({"policy": TEMPLATE_POLICY, "lines": lines}))

    def locate(self, code: str) -> TemplateMask:
        if not self.lines:
            return TemplateMask((), ())
        lines = source_lines(code)
        width = len(self.lines)
        ranges: list[Span] = []
        covered: set[int] = set()
        for i in range(len(lines) - width + 1):
            if lines[i] == self.lines[0] and tuple(lines[i:i + width]) == self.lines:
                ranges.append(Span(i + 1, i + width))
                covered.update(range(i + 1, i + width + 1))
        return TemplateMask(tuple(ranges), tuple(sorted(covered)))


@dataclass(frozen=True, slots=True)
class TemplateMask:
    ranges: tuple[Span, ...]
    covered: tuple[int, ...]

    def intersects(self, start: int, end: int) -> bool:
        index = bisect_left(self.covered, start)
        return index < len(self.covered) and self.covered[index] <= end


@dataclass(slots=True)
class Features:
    occurrences: dict[FeatureKey, Span]
    issue: str | None = None


@dataclass(frozen=True, slots=True)
class FeatureSet:
    token: Features
    ast: Features
    template_ranges: tuple[Span, ...]

    def for_method(self, method: Method) -> Features:
        return self.token if method == "token" else self.ast


class UnsupportedAST(ValueError):
    """Конструкция требует более сложных правил областей видимости."""


def parse_code(code: str) -> ast.Module:
    # AST строится как данные; код не исполняется.
    return ast.parse(code)


def _problem(exc: Exception) -> str:
    if isinstance(exc, SyntaxError):
        return f"SyntaxError, строка {exc.lineno or '?'}: {exc.msg}"
    return f"{type(exc).__name__}: {exc}"


def _token_features(code: str, mask: TemplateMask) -> Features:
    found: dict[FeatureKey, Span] = {}
    a: tokenize.TokenInfo | None = None
    b: tokenize.TokenInfo | None = None
    for current in tokenize.generate_tokens(io.StringIO(code).readline):
        if current.type in IGNORED:
            continue
        if current.type == tokenize.ERRORTOKEN:
            raise ValueError(f"Недопустимый токен в строке {current.start[0]}")
        end = current.end[0]
        if a is not None and b is not None:
            start = a.start[0]
            if not mask.intersects(start, end):
                key: Trigram = ((a.type, a.string), (b.type, b.string), (current.type, current.string))
                found.setdefault(key, Span(start, end))
        a, b = b, current
    return Features(found)


_FORBIDDEN = (
    ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.ListComp, ast.SetComp,
    ast.DictComp, ast.GeneratorExp, ast.Global, ast.Nonlocal, ast.Match,
    ast.ExceptHandler, ast.NamedExpr, ast.TypeAlias,
)


def _normalize_function(function: ast.FunctionDef) -> None:
    args = function.args
    if function.decorator_list or args.defaults or any(args.kw_defaults) or function.type_params:
        raise UnsupportedAST("Декораторы, значения по умолчанию и type parameters вне AST-поднабора")
    references: list[ast.Name] = []
    for statement in function.body:
        for node in ast.walk(statement):
            if isinstance(node, (ast.FunctionDef, ast.Import, ast.ImportFrom)):
                raise UnsupportedAST("Вложенные функции и локальные импорты вне AST-поднабора")
            if isinstance(node, ast.Name):
                references.append(node)
    args_nodes = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    args_nodes += [arg for arg in (args.vararg, args.kwarg) if arg is not None]
    names = {arg.arg for arg in args_nodes}
    names.update(node.id for node in references if isinstance(node.ctx, ast.Store))
    occurrences = [(arg.lineno, arg.col_offset, arg.arg) for arg in args_nodes]
    occurrences.extend((node.lineno, node.col_offset, node.id) for node in references if node.id in names)
    mapping: dict[str, str] = {}
    for _, _, name in sorted(occurrences):
        if name not in mapping:
            mapping[name] = f"\x00local{len(mapping)}"
    for arg in args_nodes:
        arg.arg = mapping[arg.arg]
    for node in references:
        if node.id in mapping:
            # NUL невозможен в исходном имени и не конфликтует с внешним именем.
            node.id = mapping[node.id]


def _ast_features(tree: ast.Module, mask: TemplateMask) -> Features:
    top_functions = {node for node in tree.body if isinstance(node, ast.FunctionDef)}
    statements: list[ast.stmt] = []
    nested = False
    for node in ast.walk(tree):
        if isinstance(node, _FORBIDDEN):
            raise UnsupportedAST("Область видимости или связывание вне поддерживаемого AST-поднабора")
        if isinstance(node, ast.FunctionDef) and node not in top_functions:
            nested = True
        if isinstance(node, ast.stmt):
            statements.append(node)
    if nested:
        raise UnsupportedAST("Поддерживаются только функции верхнего уровня")
    for function in tree.body:
        if isinstance(function, ast.FunctionDef):
            _normalize_function(function)
    found: dict[FeatureKey, Span] = {}
    for node in statements:
        start = node.lineno
        end = node.end_lineno or start
        if not mask.intersects(start, end):
            key = sha256(ast.dump(node, include_attributes=False).encode()).hexdigest()
            span = Span(start, end)
            first = found.get(key)
            if first is None or span < first:
                found[key] = span
    return Features(found)


def extract_features(code: str, template: Template) -> FeatureSet:
    """Строит AST один раз; токены остаются независимыми от нормализации AST."""
    code = normalize_newlines(code)
    mask = template.locate(code)
    try:
        tree = parse_code(code)
    except (SyntaxError, ValueError, RecursionError) as exc:
        problem = _problem(exc)
        return FeatureSet(Features({}, problem), Features({}, problem), mask.ranges)
    try:
        tokens = _token_features(code, mask)
    except (SyntaxError, tokenize.TokenError, ValueError, RecursionError) as exc:
        tokens = Features({}, _problem(exc))
    try:
        structure = _ast_features(tree, mask)
    except (SyntaxError, ValueError, RecursionError) as exc:
        structure = Features({}, _problem(exc))
    return FeatureSet(tokens, structure, mask.ranges)

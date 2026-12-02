"""CLI сравнения: JSONL-отчёты и JSON-сводка."""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from itertools import combinations
from pathlib import Path

from ..errors import ConfigurationError
from ..parsing import decode_json, parse_assignments
from .comparison import compare_pair, eligible
from .features import METHODS, REPORT_VERSION
from .pipeline import load_index, top_k


def add_compare_command(commands: argparse._SubParsersAction) -> None:
    command = commands.add_parser("compare", help="ЛР 2: сходство по токенам или AST")
    command.add_argument("corpus", type=Path)
    command.add_argument("--assignments", required=True, type=Path)
    command.add_argument("--output", required=True, type=Path, help="Сохранить отчёты пар в JSONL")
    command.add_argument("--method", choices=METHODS, default="token")
    command.add_argument("--query", help="ID сдачи для top-k; без него сравниваются все допустимые пары")
    command.add_argument("--top-k", type=int, default=5)
    command.add_argument("--threshold", type=float, help="Порог review_required от 0 до 1")


def run_compare(args: argparse.Namespace) -> int:
    if args.top_k < 1:
        raise ConfigurationError("--top-k должен быть положительным")
    if args.threshold is not None and not 0 <= args.threshold <= 1:
        raise ConfigurationError("--threshold должен быть числом от 0 до 1")
    if args.output.resolve() in (args.corpus.resolve(), args.assignments.resolve()):
        raise ConfigurationError("Путь вывода должен отличаться от файлов входа")
    assignments = parse_assignments(decode_json(args.assignments.read_text(encoding="utf-8")))
    index, errors = load_index(args.corpus, assignments)
    if args.query is not None:
        query = index.get(args.query)
        if query is None:
            raise ConfigurationError(f"Неизвестная сдача: {args.query}")
        reports = iter(top_k(query, index.values(), args.method, k=args.top_k, threshold=args.threshold))
    else:
        reports = (
            compare_pair(left, right, args.method, threshold=args.threshold)
            for left, right in combinations(index.values(), 2) if eligible(left, right)
        )
    counts = {"ok": 0, "insufficient_data": 0, "method_error": 0}
    with args.output.open("w", encoding="utf-8", newline="\n") as stream:
        for report in reports:
            counts[report.status] += 1
            stream.write(json.dumps(asdict(report), ensure_ascii=False, allow_nan=False) + "\n")
    print(json.dumps({
        "report_version": REPORT_VERSION, "indexed": len(index), "output": str(args.output),
        "pairs": sum(counts.values()), "pair_statuses": counts, "errors": [asdict(error) for error in errors],
    }, ensure_ascii=False))
    return int(bool(errors))

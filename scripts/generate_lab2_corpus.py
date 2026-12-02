"""Пересоздаёт фиксированный учебный корпус, provenance и метки пар ЛР 2."""
from __future__ import annotations

import json
import re
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/lab2"
PRELUDE = "from typing import Iterable\n\n# Разрешённый шаблон задания\nMAX_SIZE = 25\n"
ASSIGNMENT = "lab2-squares"

# Происхождение фиксируется здесь, до сравнения. Семейства c/d написаны отдельно.
# eval-c и eval-d намеренно используют один стандартный однострочный идиом.
PROGRAMS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("tune-a", "tune", """def solve(values):
    total = 0
    for value in values:
        if value >= 0:
            total += value * value
    return total
""", ("values", "total", "value")),
    ("tune-b", "tune", """def solve(values):
    items = list(values)
    result = 0
    while items:
        value = items.pop()
        if value < 0:
            continue
        result += pow(value, 2)
    return result
""", ("values", "items", "result", "value")),
    ("tune-c", "tune", """def solve(numbers):
    return sum(map(lambda item: item * item, filter(lambda item: item >= 0, numbers)))
""", ("numbers", "item")),
    ("eval-a", "eval", """def solve(numbers):
    index = 0
    accumulator = 0
    while index < len(numbers):
        number = numbers[index]
        if number >= 0:
            accumulator = accumulator + number ** 2
        index += 1
    return accumulator
""", ("numbers", "index", "accumulator", "number")),
    ("eval-b", "eval", """def solve(data):
    keep = []
    for element in data:
        if element >= 0:
            keep.append(pow(element, 2))
    return sum(keep)
""", ("data", "keep", "element")),
    ("eval-c", "eval", """def solve(values):
    return sum(map(abs, values))
""", ("values",)),
    ("eval-d", "eval", """def solve(values):
    return sum(map(abs, values))
""", ("values",)),
)

# Независимые минимальные фрагменты: общая часть намеренно ограничена прелюдией.
SHORTS = ("pass\n", "None\n", "True\n", "0\n")


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path: Path, values: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for value in values:
            stream.write(json.dumps(value, ensure_ascii=False) + "\n")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    public = [json.loads(row) for row in (ROOT / "data/submissions.jsonl").read_text(encoding="utf-8").splitlines()]
    submissions = list(public)
    manifest = [
        {"submission_id": row["submission_id"], "student_id": row["student_id"], "assignment_id": row["assignment_id"],
         "family_id": "lab1-public-unlabelled", "split": "public_demo",
         "source": f"data/submissions.jsonl:{n}", "parent_id": None,
         "transformation": "public-example; individual derivations not assumed"}
        for n, row in enumerate(public, 1)
    ]
    metadata: dict[str, dict] = {}

    def add(family: str, split: str, variant: str, code: str, parent: str | None,
            *, student: str | None = None, standalone_short: bool = False) -> None:
        ident = f"{family}-{variant}"
        student_id = student or f"student-{ident}"
        submissions.append({
            "schema_version": 1, "submission_id": ident, "student_id": student_id, "assignment_id": ASSIGNMENT,
            "submitted_at": "2026-12-02T12:00:00+03:00", "text": "Синтетический пример ЛР 2.",
            "code": PRELUDE + code, "template_id": "lab2-prelude",
            "ai_declaration": {"used": False, "tool": None, "purpose": None, "verified_by_student": False},
        })
        row = {
            "submission_id": ident, "student_id": student_id, "assignment_id": ASSIGNMENT,
            "family_id": family, "split": split, "source": "scripts/generate_lab2_corpus.py",
            "parent_id": parent, "transformation": variant,
        }
        manifest.append(row)
        metadata[ident] = {**row, "standalone_short": standalone_short}

    for family, split, code, names in PROGRAMS:
        parent = f"{family}-base"
        add(family, split, "base", code, None)
        add(family, split, "exact", code, parent)
        edited = "# Вариант форматирования\n" + code.replace("    ", "        ") + "\n"
        add(family, split, "format", edited, parent)
        rename = {name: f"renamed_{n}" for n, name in enumerate(names)}
        pattern = r"\b(" + "|".join(re.escape(name) for name in names) + r")\b"
        add(family, split, "rename", re.sub(pattern, lambda m: rename[m.group()], code), parent)
    for split in ("tune", "eval"):
        for n, code in enumerate(SHORTS, 1):
            add(f"{split}-short{n}", split, "base", code, None, standalone_short=True)

    # Версию одного студента сохраняем для поиска, но не метим как межстуденческую пару.
    add("eval-a", "eval", "revision", PROGRAMS[3][2] + "# повторная версия\n", "eval-a-base",
        student="student-eval-a-base")
    add("eval-b", "eval", "syntax", PROGRAMS[4][2].replace("def solve(data):", "def solve(data)"), "eval-b-base")

    pairs = []
    for left, right in combinations(metadata.values(), 2):
        if left["split"] != right["split"] or left["student_id"] == right["student_id"]:
            continue
        if left["assignment_id"] != right["assignment_id"]:
            continue
        pairs.append({
            "left_id": left["submission_id"], "right_id": right["submission_id"], "split": left["split"],
            "derivation_relation": left["family_id"] == right["family_id"],
            "template_only": left["standalone_short"] and right["standalone_short"],
        })
    assignments = json.loads((ROOT / "data/assignments.json").read_text(encoding="utf-8"))
    assignments.append({"assignment_id": ASSIGNMENT, "allowed_template": PRELUDE, "requirements": []})
    write_jsonl(OUT / "submissions.jsonl", submissions)
    write_json(OUT / "provenance.json", manifest)
    write_json(OUT / "pairs.json", pairs)
    write_json(OUT / "assignments.json", assignments)
    # Отдельная конфигурация для демонстрации регистрации нового шаблона.
    no_template = [dict(row, allowed_template=None) if row["assignment_id"] == ASSIGNMENT else row
                   for row in assignments]
    write_json(OUT / "assignments_without_lab2_template.json", no_template)
    print(f"Сдач: {len(submissions)}, пар: {len(pairs)}, template_only: {sum(p['template_only'] for p in pairs)}")


if __name__ == "__main__":
    main()

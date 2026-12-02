"""Короткая демонстрация: успешный приём, дубликат, конфликт, внешний анализатор."""
import json
from dataclasses import asdict
from pathlib import Path
from lab_school.app import build_application
from lab_school.contracts import AnalysisContext
from lab_school.errors import SubmissionError
from lab_school.parsing import decode_json, parse_assignments


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    raw = decode_json((root / 'data/submissions.jsonl').read_text(encoding='utf-8').splitlines()[0])
    app = build_application(plugins=True)
    first = app.intake.accept(raw)
    repeated = app.intake.accept(raw)
    changed = dict(raw, code=raw['code'] + '\n# новая версия под старым ID\n')
    conflict = None
    try:
        app.intake.accept(changed)
    except SubmissionError as exc:
        conflict = asdict(exc.issue)
    assignment = parse_assignments(decode_json((root / 'data/assignments.json').read_text(encoding='utf-8')))[0]
    context = AnalysisContext(assignment, app.repository)
    reports = [asdict(app.analysis.run(first.submission.submission_id, name, context)) for name in app.registry.names]
    print(json.dumps({'first': first.status, 'repeat': repeated.status, 'conflict': conflict,
                      'stored_count': len(app.repository.all()), 'analyzers': list(app.registry.names),
                      'reports': reports}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

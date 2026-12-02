"""CLI: один JSON в stdout, фатальные ошибки JSON в stderr; коды 0/1/2."""
import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from .app import build_application
from .contracts import AnalysisContext
from .errors import AnalysisFailure, ConfigurationError, SubmissionError
from .importing import ImportSummary, import_source
from .parsing import decode_json, parse_assignments
from .sources import JSONLSource
from .similarity.cli import add_compare_command, run_compare


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ЛР 1–2 — приём и анализ сдач")
    commands = parser.add_subparsers(dest="command", required=True)
    imp = commands.add_parser("import", help="Импорт JSONL в общий in-memory репозиторий")
    imp.add_argument("paths", nargs="+", type=Path)
    ana = commands.add_parser("analyze", help="Импорт и синхронный анализ")
    ana.add_argument("paths", nargs="+", type=Path)
    ana.add_argument("--assignments", required=True, type=Path)
    ana.add_argument("--analyzer", action="append", help="Можно указать несколько раз")
    ana.add_argument("--plugins", action="store_true", help="Подключить установленные доверенные entry points")
    add_compare_command(commands)
    args = parser.parse_args(argv)
    try:
        if args.command == "compare":
            return run_compare(args)
        app = build_application(plugins=getattr(args, "plugins", False))
        assignments = {}
        names: list[str] = []
        if args.command == "analyze":
            assignments = {a.assignment_id: a for a in parse_assignments(decode_json(args.assignments.read_text(encoding="utf-8")))}
            names = args.analyzer or list(app.registry.names)
            # Ошибки конфигурации обнаруживаются до импорта.
            for name in names:
                app.registry.create(name)
        summary = ImportSummary()
        for path in args.paths:
            with JSONLSource(path) as source:
                summary.merge(import_source(source, app.intake))
        output = asdict(summary)
        analysis_errors: list[dict[str, str]] = []
        if args.command == "analyze":
            reports = []
            for submission in app.repository.all():
                assignment = assignments.get(submission.assignment_id)
                if assignment is None:
                    analysis_errors.append({"submission_id": submission.submission_id, "code": "unknown_assignment",
                                            "message": f"Неизвестное задание: {submission.assignment_id}"})
                    continue
                context = AnalysisContext(assignment, app.repository)
                for name in names:
                    try:
                        reports.append(asdict(app.analysis.run(submission.submission_id, name, context)))
                    except AnalysisFailure as exc:
                        analysis_errors.append({"submission_id": submission.submission_id, "analyzer_id": name,
                                                "code": "analysis_failure", "message": str(exc)})
            output.update(reports=reports, analysis_errors=analysis_errors)
        print(json.dumps(output, ensure_ascii=False, allow_nan=False))
        return int(bool(summary.errors or analysis_errors))
    except (OSError, UnicodeError, ConfigurationError, SubmissionError) as exc:
        print(json.dumps({"code": "application_error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

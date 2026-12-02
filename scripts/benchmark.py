"""Воспроизводимый замер без исполнения кода сдач: python scripts/benchmark.py."""
import json
import platform
from dataclasses import asdict
from pathlib import Path
from statistics import median
from time import perf_counter
from lab_school.app import build_application
from lab_school.contracts import AnalysisContext
from lab_school.importing import import_source
from lab_school.parsing import decode_json, parse_assignments
from lab_school.sources import InMemorySource
from lab_school.timing import Measurement, timed


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    rows = [decode_json(line) for line in (root / 'data/submissions.jsonl').read_text(encoding='utf-8').splitlines()]
    assignment = parse_assignments(decode_json((root / 'data/assignments.json').read_text(encoding='utf-8')))[0]
    measurements: list[Measurement] = []

    @timed(measurements)
    def pipeline() -> int:
        app = build_application()
        summary = import_source(InMemorySource(rows), app.intake)
        assert len(summary.accepted) == 12 and not summary.errors
        context = AnalysisContext(assignment, app.repository)
        count = 0
        for value in app.repository.all():
            for name in app.registry.names:
                app.analysis.run(value.submission_id, name, context)
                count += 1
        return count

    pipeline()  # Прогрев.
    measurements.clear()
    for _ in range(30):
        assert pipeline() == 24

    timing_samples: list[Measurement] = []
    def identity(value: int) -> int:
        return value
    wrapped = timed(timing_samples)(identity)
    loops = 10000
    plain: list[float] = []
    decorated: list[float] = []
    for _ in range(7):
        start = perf_counter()
        for i in range(loops):
            identity(i)
        plain.append((perf_counter() - start) * 1e9 / loops)
        timing_samples.clear()
        start = perf_counter()
        for i in range(loops):
            wrapped(i)
        decorated.append((perf_counter() - start) * 1e9 / loops)
    result = {
        'python': platform.python_version(), 'platform': platform.platform(),
        'submissions_per_run': len(rows), 'reports_per_run': 24, 'runs': len(measurements),
        'pipeline_median_ms': median(m.duration_ms for m in measurements),
        'pipeline_min_ms': min(m.duration_ms for m in measurements),
        'pipeline_max_ms': max(m.duration_ms for m in measurements),
        'identity_plain_median_ns': median(plain),
        'identity_timed_median_ns': median(decorated),
        'timing_overhead_ns': median(decorated) - median(plain),
        'timing_calls_per_round': loops, 'timing_rounds': 7,
        'pipeline_measurements': [asdict(m) for m in measurements],
    }
    output = root / 'reports/benchmark.json'
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({key: val for key, val in result.items() if key != 'pipeline_measurements'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

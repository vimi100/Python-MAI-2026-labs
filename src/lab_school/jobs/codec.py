"""Явное представление моделей в JSON для SQLite и дочернего процесса."""
import json
from dataclasses import asdict

from ..models import AnalysisReport, Evidence, Finding, Submission
from ..parsing import parse_assignments
from .model import AnalysisJob, AnalysisSpec


def dump_model(value: Submission | AnalysisJob | AnalysisReport) -> str:
    return json.dumps(asdict(value), ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def load_job(raw: str) -> AnalysisJob:
    data = json.loads(raw)
    spec = data.pop("spec")
    spec["assignment"] = parse_assignments([spec["assignment"]])[0]
    return AnalysisJob(**data, spec=AnalysisSpec(**spec))


def load_report(raw: str) -> AnalysisReport:
    data = json.loads(raw)
    findings = []
    for finding in data.pop("findings"):
        evidence = tuple(Evidence(**item) for item in finding.pop("evidence"))
        findings.append(Finding(**finding, evidence=evidence))
    return AnalysisReport(**data, findings=tuple(findings))

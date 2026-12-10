"""Ручное решение и явное раскрытие обратной связи."""
from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass
from typing import Literal
from uuid import uuid4

from ..jobs.codec import load_report
from ..jobs.model import JobNotFound, now
from ..jobs.sqlite_store import SQLiteJobRepository

Outcome = Literal["no_issue", "needs_clarification", "policy_violation"]
OUTCOMES: tuple[Outcome, ...] = ("no_issue", "needs_clarification", "policy_violation")


@dataclass(frozen=True, slots=True)
class TeacherDecision:
    decision_id: str
    report_id: str
    teacher_id: str
    outcome: Outcome
    rationale: str
    created_at: str
    feedback: str | None = None


class ReviewRepository(SQLiteJobRepository):
    @staticmethod
    def _report_row(connection: sqlite3.Connection, report_id: str) -> tuple[str, str]:
        row = connection.execute(
            """SELECT r.payload,j.submission_id FROM report_identity i JOIN reports r ON r.job_id=i.job_id
               JOIN jobs j ON j.id=r.job_id WHERE i.report_id=?""", (report_id,),
        ).fetchone()
        if row is None:
            raise JobNotFound("Отчёт не найден")
        return row

    def decide(self, report_id: str, teacher_id: str, outcome: Outcome, rationale: str,
               feedback: str | None = None) -> TeacherDecision:
        if not teacher_id.strip():
            raise ValueError("teacher_id должен быть непустым")
        if outcome not in OUTCOMES:
            raise ValueError("Неизвестный outcome")
        if outcome == "policy_violation" and not rationale.strip():
            raise ValueError("Для policy_violation требуется непустое обоснование")
        value = TeacherDecision(str(uuid4()), report_id, teacher_id.strip(), outcome, rationale.strip(),
                                now(), (feedback.strip() or None) if feedback else None)

        def operation(connection: sqlite3.Connection) -> TeacherDecision:
            self._report_row(connection, report_id)
            connection.execute("""
                INSERT INTO teacher_decisions(decision_id,report_id,teacher_id,outcome,rationale,created_at,feedback)
                VALUES (?,?,?,?,?,?,?)""",
                (value.decision_id, report_id, value.teacher_id, outcome, value.rationale, value.created_at, value.feedback),
            )
            return value
        return self._execute(operation, write=True)

    def history(self, report_id: str) -> tuple[TeacherDecision, ...]:
        def operation(connection: sqlite3.Connection) -> tuple[TeacherDecision, ...]:
            self._report_row(connection, report_id)
            rows = connection.execute(
                """SELECT decision_id,report_id,teacher_id,outcome,rationale,created_at,feedback
                   FROM teacher_decisions WHERE report_id=? ORDER BY rowid""", (report_id,),
            )
            return tuple(TeacherDecision(*row) for row in rows)
        return self._execute(operation)

    def student_report(self, report_id: str, student_id: str) -> dict:
        def operation(connection: sqlite3.Connection) -> dict:
            raw, submission_id = self._report_row(connection, report_id)
            submission = self._get(connection, submission_id)
            if submission is None or submission.student_id != student_id:
                raise JobNotFound("Отчёт не найден")
            rows = connection.execute(
                """SELECT outcome,feedback,created_at FROM teacher_decisions
                   WHERE report_id=? AND feedback IS NOT NULL ORDER BY rowid""", (report_id,),
            )
            return {
                "report": asdict(load_report(raw)),
                "feedback": [{"outcome": outcome, "message": feedback, "created_at": created}
                             for outcome, feedback, created in rows],
            }
        return self._execute(operation)

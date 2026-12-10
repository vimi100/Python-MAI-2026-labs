"""SQLite-журнал ЛР 4. Все миграции выполняются в одной транзакции."""
RELIABILITY_SCHEMA = (
    """CREATE TABLE pipeline_runs (
        id TEXT PRIMARY KEY, run_key TEXT NOT NULL UNIQUE, plan_hash TEXT NOT NULL,
        created_at TEXT NOT NULL, policy TEXT NOT NULL, timeout_s REAL NOT NULL
    )""",
    """CREATE TABLE pipeline_jobs (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES pipeline_runs(id),
        position INTEGER NOT NULL, spec TEXT NOT NULL, analyzer_version TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','running','succeeded','failed','cancelled','timed_out')),
        due REAL NOT NULL DEFAULT 0, canonical_job_id TEXT UNIQUE REFERENCES reports(job_id),
        CHECK ((status = 'succeeded') = (canonical_job_id IS NOT NULL)),
        UNIQUE(run_id, position)
    )""",
    """CREATE TABLE pipeline_attempts (
        job_id TEXT NOT NULL REFERENCES pipeline_jobs(id), attempt_no INTEGER NOT NULL,
        worker_key TEXT NOT NULL UNIQUE, status TEXT, error_code TEXT,
        duration_ms REAL, category TEXT, retry_delay_ms REAL,
        PRIMARY KEY(job_id, attempt_no)
    )""",
)

REVIEW_SCHEMA = (
    """CREATE TABLE report_identity (
        report_id TEXT PRIMARY KEY, job_id TEXT NOT NULL UNIQUE REFERENCES reports(job_id)
    )""",
    """CREATE TABLE teacher_decisions (
        decision_id TEXT PRIMARY KEY,
        report_id TEXT NOT NULL REFERENCES report_identity(report_id),
        teacher_id TEXT NOT NULL CHECK(length(trim(teacher_id)) > 0),
        outcome TEXT NOT NULL CHECK(outcome IN ('no_issue','needs_clarification','policy_violation')),
        rationale TEXT NOT NULL CHECK(outcome != 'policy_violation' OR length(trim(rationale)) > 0),
        feedback TEXT, created_at TEXT NOT NULL
    )""",
    "CREATE INDEX teacher_decisions_by_report ON teacher_decisions(report_id)",
)

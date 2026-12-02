from dataclasses import dataclass
from typing import Any, Literal
from .errors import SubmissionError
from .hashing import submission_hash
from .models import Submission
from .parsing import decode_json, parse_submission
from .repository import SubmissionRepository


@dataclass(frozen=True, slots=True)
class Acceptance:
    status: Literal["accepted", "duplicate"]
    submission: Submission


class IntakeService:
    def __init__(self, repository: SubmissionRepository) -> None:
        self.repository = repository

    def accept(self, data: Any) -> Acceptance:
        value = parse_submission(data)
        old = self.repository.get(value.submission_id)
        if old is not None:
            if submission_hash(old) != submission_hash(value):
                raise SubmissionError("conflict", "submission_id", "Идентификатор занят другой версией")
            return Acceptance("duplicate", old)
        self.repository.add(value)
        return Acceptance("accepted", value)

    def accept_json(self, raw: str) -> Acceptance:
        return self.accept(decode_json(raw))

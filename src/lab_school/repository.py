from typing import Protocol
from .errors import SubmissionError
from .hashing import submission_hash
from .models import Submission


class SubmissionRepository(Protocol):
    def get(self, submission_id: str) -> Submission | None: ...
    def add(self, value: Submission) -> None: ...
    def all(self) -> tuple[Submission, ...]: ...


class InMemoryRepository:
    def __init__(self) -> None:
        self._values: dict[str, Submission] = {}

    def get(self, submission_id: str) -> Submission | None:
        return self._values.get(submission_id)

    def add(self, value: Submission) -> None:
        old = self.get(value.submission_id)
        if old is not None:
            if submission_hash(old) != submission_hash(value):
                raise SubmissionError("conflict", "submission_id", "Идентификатор занят другой версией")
            return
        self._values[value.submission_id] = value

    def all(self) -> tuple[Submission, ...]:
        return tuple(self._values.values())

"""Ошибки домена независимы от CLI, HTTP и способа хранения."""
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Issue:
    code: str
    field: str
    message: str


class SubmissionError(ValueError):
    def __init__(self, code: str, field: str, message: str) -> None:
        self.issue = Issue(code, field, message)
        super().__init__(f"{code}: {field}: {message}")


class AnalysisFailure(RuntimeError):
    """Отказ анализатора либо нарушение контракта результата."""


class ConfigurationError(ValueError):
    """Некорректный реестр, задание или плагин."""

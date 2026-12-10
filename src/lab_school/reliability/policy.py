"""Повтор разрешён только для явно временных отказов безопасных операций."""
from __future__ import annotations

import math
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..errors import AnalysisFailure

Category = Literal["transient", "permanent", "cancelled"]


class TemporaryDependencyError(AnalysisFailure):
    """Временный отказ зависимости; операция не имеет необратимых эффектов."""


class PermanentInputError(AnalysisFailure):
    """Этот вход нельзя исправить повтором."""


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3
    base_seconds: float = 0.1
    max_seconds: float = 2.0
    jitter_ratio: float = 0.25
    seed: int = 20261210
    retry_timeouts: bool = False

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 25:
            raise ValueError("max_attempts: целое число от 1 до 25")
        if type(self.seed) is not int or type(self.retry_timeouts) is not bool:
            raise ValueError("seed должен быть int, retry_timeouts — bool")
        for value in (self.base_seconds, self.max_seconds, self.jitter_ratio):
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("Интервалы и jitter должны быть конечными неотрицательными числами")
        if self.base_seconds > self.max_seconds or self.jitter_ratio > 1:
            raise ValueError("Требуются base_seconds <= max_seconds и jitter_ratio <= 1")

    def delay(self, attempt_no: int, random_value: Callable[[], float]) -> float:
        nominal = min(self.max_seconds, self.base_seconds * 2 ** (attempt_no - 1))
        value = random_value()
        if not 0 <= value <= 1:
            raise ValueError("Источник jitter должен вернуть число от 0 до 1")
        return min(self.max_seconds, nominal * (1 + self.jitter_ratio * value))

    def classify(self, error_code: str | None) -> Category:
        if error_code == "cancelled":
            return "cancelled"
        if error_code in {"dependency_unavailable", "interrupted", "timeout"}:
            return "transient"
        return "permanent"

    def allows_retry(self, error_code: str | None, attempt_no: int) -> bool:
        # Тайм-аут может быть временным, но сам по себе не доказывает отсутствие внешнего эффекта.
        return (self.classify(error_code) == "transient" and attempt_no < self.max_attempts
                and (error_code != "timeout" or self.retry_timeouts))


def load_policy(path: Path | None) -> RetryPolicy:
    if path is None:
        return RetryPolicy()
    with path.open("rb") as stream:
        raw = tomllib.load(stream)
    if set(raw) != {"retries"} or not isinstance(raw["retries"], dict):
        raise ValueError("Конфигурация должна содержать только таблицу [retries]")
    try:
        return RetryPolicy(**raw["retries"])
    except TypeError as exc:
        raise ValueError("Неизвестный параметр в [retries]") from exc

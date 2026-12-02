"""Источники возвращают записи, включая ошибки строк; ресурсом владеет with."""
from collections.abc import Iterator, Iterable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, TextIO, Self
from .errors import Issue, SubmissionError
from .parsing import decode_json


@dataclass(frozen=True, slots=True)
class SourceRecord:
    source: str
    line: int
    data: Any = None
    error: Issue | None = None


class SubmissionSource(Protocol):
    def __iter__(self) -> Iterator[SourceRecord]: ...


class InMemorySource:
    def __init__(self, values: Iterable[Any], name: str = "memory") -> None:
        self._values = tuple(deepcopy(tuple(values)))
        self.name = name

    def __iter__(self) -> Iterator[SourceRecord]:
        for number, data in enumerate(self._values, 1):
            yield SourceRecord(self.name, number, deepcopy(data))


class JSONLSource:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._stream: TextIO | None = None

    @property
    def closed(self) -> bool:
        return self._stream is None or self._stream.closed

    def __enter__(self) -> Self:
        if not self.closed:
            raise RuntimeError("Источник уже открыт")
        self._stream = self.path.open(encoding="utf-8")
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 traceback: TracebackType | None) -> None:
        if self._stream is not None:
            self._stream.close()

    def __iter__(self) -> Iterator[SourceRecord]:
        if self._stream is None or self._stream.closed:
            raise RuntimeError("JSONLSource необходимо использовать внутри with")
        for number, raw in enumerate(self._stream, 1):
            try:
                yield SourceRecord(str(self.path), number, decode_json(raw))
            except SubmissionError as exc:
                yield SourceRecord(str(self.path), number, error=exc.issue)

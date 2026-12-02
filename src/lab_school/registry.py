from collections.abc import Callable
from importlib.metadata import entry_points
from .contracts import Analyzer
from .errors import ConfigurationError


class AnalyzerRegistry:
    """Явный экземпляр реестра на приложение; plugin API v1."""
    def __init__(self) -> None:
        self._factories: dict[str, Callable[[], Analyzer]] = {}

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._factories)

    def register(self, name: str, factory: Callable[[], Analyzer]) -> None:
        if not isinstance(name, str) or not name.strip() or name in self._factories:
            raise ConfigurationError(f"Пустое либо повторное имя анализатора: {name}")
        if not callable(factory):
            raise ConfigurationError(f"Фабрика {name} не вызываема")
        self._factories[name] = factory

    def create(self, name: str) -> Analyzer:
        if name not in self._factories:
            raise ConfigurationError(f"Неизвестный анализатор: {name}")
        try:
            analyzer = self._factories[name]()
            if analyzer.analyzer_id != name or not analyzer.analyzer_version.strip() or not callable(analyzer.analyze):
                raise ValueError("Фабрика не соответствует имени/контракту API v1")
            return analyzer
        except Exception as exc:
            raise ConfigurationError(f"Ошибка фабрики {name}: {exc}") from exc

    def load_plugins(self) -> None:
        """Импортируется только явно установленный доверенный код плагинов."""
        pending: list[tuple[str, Callable[[], Analyzer]]] = []
        names = set(self.names)
        try:
            for entry in entry_points(group="lab_school.analyzers"):
                if entry.name in names:
                    raise ConfigurationError(f"Повтор entry point: {entry.name}")
                names.add(entry.name)
                factory = entry.load()
                # Проверка конструктора и API до начала обработки корпуса.
                probe = AnalyzerRegistry()
                probe.register(entry.name, factory)
                probe.create(entry.name)
                pending.append((entry.name, factory))
        except Exception as exc:
            raise ConfigurationError(f"Не удалось загрузить плагины: {exc}") from exc
        for name, factory in pending:
            self.register(name, factory)

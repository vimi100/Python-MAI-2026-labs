from dataclasses import dataclass
from .analysis import AnalysisService
from .analyzers import LengthAnalyzer, TemplateAnalyzer
from .intake import IntakeService
from .registry import AnalyzerRegistry
from .repository import InMemoryRepository


@dataclass(frozen=True, slots=True)
class Application:
    repository: InMemoryRepository
    intake: IntakeService
    registry: AnalyzerRegistry
    analysis: AnalysisService


def build_application(*, plugins: bool = False) -> Application:
    repo = InMemoryRepository()
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    registry.register("template", TemplateAnalyzer)
    if plugins:
        registry.load_plugins()
    return Application(repo, IntakeService(repo), registry, AnalysisService(repo, registry))

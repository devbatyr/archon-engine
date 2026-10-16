from __future__ import annotations

from typing import Any


class EngineError(Exception):
    """Base class for all expected engine errors."""


class LLMError(EngineError):
    def __init__(self, message: str, metric: Any | None = None):
        super().__init__(message)
        self.message = message
        self.metric = metric


class RendererError(EngineError):
    """Renderer infrastructure failure (not a diagram syntax error)."""


class ExtractionError(EngineError):
    def __init__(self, message: str, metrics: list[Any] | None = None, warnings: list[str] | None = None):
        super().__init__(message)
        self.message = message
        self.metrics = metrics or []
        self.warnings = warnings or []


class BuildFailed(EngineError):
    """A diagram could not be produced as valid, renderable Mermaid."""

    def __init__(self, message: str, attempts: int, last_code: str | None = None):
        super().__init__(message)
        self.message = message
        self.attempts = attempts
        self.last_code = last_code


class ProjectNotFound(EngineError):
    pass


class DiagramBusy(EngineError):
    pass


class NoVersion(EngineError):
    pass


class TooManyJobs(EngineError):
    pass

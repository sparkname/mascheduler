"""Domain-specific exceptions for MAS Scheduler."""


class MASException(Exception):
    """Base exception for application errors."""


class ConfigurationError(MASException):
    """Raised when required API keys or settings are missing/invalid."""


class SandboxUnavailableError(MASException):
    """Raised when Docker sandbox is required but unavailable; local fallback is disabled."""


class JSONRepairError(MASException):
    """Raised when model output cannot be repaired into valid JSON."""


class NoAvailableAgent(MASException):
    """Raised when all candidate agents are busy or offline."""


class ManualAgentUnavailable(NoAvailableAgent):
    """Raised when the manually specified agent is unavailable."""


class CapabilityGapError(MASException):
    """Raised when best candidate capability ratio is below theta_cap."""


class CycleDetectedError(MASException):
    """Raised when Kahn's algorithm finds leftover nodes in a cycle."""

    def __init__(
        self,
        message: str,
        *,
        remaining_nodes: list[str] | None = None,
        cycle_edges: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        self.remaining_nodes = remaining_nodes or []
        self.cycle_edges = cycle_edges or []


class PlannerDecompositionError(MASException):
    """Raised when Planner fails to produce a valid acyclic DagSpec after max_repairs."""


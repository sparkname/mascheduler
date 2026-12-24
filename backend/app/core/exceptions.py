"""Domain-specific exceptions for MAS Scheduler."""


class MASException(Exception):
    """Base exception for application errors."""


class ConfigurationError(MASException):
    """Raised when required API keys or settings are missing/invalid."""


class JSONRepairError(MASException):
    """Raised when model output cannot be repaired into valid JSON."""


class NoAvailableAgent(MASException):
    """Raised when all candidate agents are busy or offline."""


class ManualAgentUnavailable(NoAvailableAgent):
    """Raised when the manually specified agent is unavailable."""


class CapabilityGapError(MASException):
    """Raised when best candidate capability ratio is below theta_cap."""

"""Application exceptions."""


class CompareError(Exception):
    """Base class for expected, user-facing errors."""


class ConfigError(CompareError):
    """Invalid command line or configuration file."""


class AdapterError(CompareError):
    """A database operation failed."""

    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = retryable


class SnapshotError(CompareError):
    """A snapshot file is missing, malformed, or inconsistent."""


class ComparisonError(CompareError):
    """Snapshots cannot be compared safely."""

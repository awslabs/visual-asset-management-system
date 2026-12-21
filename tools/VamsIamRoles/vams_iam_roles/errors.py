"""Exit codes and the exception that carries one."""

from __future__ import annotations

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_INPUT = 2  # unsupported or unreadable input
EXIT_UNRESOLVED = 3  # unresolved reference or CDK token
EXIT_POLICY = 4  # policy validation or wildcard review failed
EXIT_TRUST = 5  # trust guard refused
EXIT_AWS = 6  # AWS error, missing credentials or boto3, or quota shortfall (AWS commands)
EXIT_DRIFT = 7  # drift: audit differences, or removals apply blocked
EXIT_INTERNAL = 70  # a defect in the tool; never a usage error
EXIT_DIFF_ADDITIVE = 10
EXIT_DIFF_REMOVALS = 11

EXIT_CODE_TABLE = (
    (EXIT_OK, "ok"),
    (EXIT_USAGE, "usage error"),
    (EXIT_INPUT, "unsupported or unreadable input"),
    (EXIT_UNRESOLVED, "unresolved reference or CDK token"),
    (EXIT_POLICY, "policy validation or wildcard review failed"),
    (EXIT_TRUST, "trust guard refused"),
    (EXIT_AWS, "AWS error or quota shortfall"),
    (EXIT_DRIFT, "audit drift"),
    (EXIT_DIFF_ADDITIVE, "diff: additive changes only"),
    (EXIT_DIFF_REMOVALS, "diff: removals present"),
)


class ToolError(Exception):
    """A failure with a stable exit code and a message that never carries a secret or a policy body."""

    def __init__(self, exit_code: int, message: str, kind: str = "error"):
        super().__init__(message)
        self.exit_code = exit_code
        self.message = message
        self.kind = kind


class InputError(ToolError):
    def __init__(self, message: str):
        super().__init__(EXIT_INPUT, message, "input")


class UnresolvedError(ToolError):
    def __init__(self, message: str):
        super().__init__(EXIT_UNRESOLVED, message, "unresolved")


class PolicyError(ToolError):
    def __init__(self, message: str):
        super().__init__(EXIT_POLICY, message, "policy")


class TrustGuardError(ToolError):
    def __init__(self, message: str):
        super().__init__(EXIT_TRUST, message, "trust")


class UsageError(ToolError):
    def __init__(self, message: str):
        super().__init__(EXIT_USAGE, message, "usage")

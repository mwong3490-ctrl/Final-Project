"""Errors raised by the services. Messages are written for restaurant staff, not developers."""
from __future__ import annotations

from typing import Iterable

from .models import Issue


class CashTrackError(Exception):
    """Base class for every error this package raises on purpose."""


class AuthenticationError(CashTrackError):
    pass


class PermissionDenied(CashTrackError):
    pass


class NotFound(CashTrackError):
    pass


class InvalidTransition(CashTrackError):
    """An action that is not allowed from the record's current state."""


class ValidationError(CashTrackError):
    """Input failed validation (CP2). Inspect `.issues`; warnings can be acknowledged and retried."""

    def __init__(self, issues: Iterable[Issue]):
        self.issues = list(issues)
        super().__init__(" ".join(i.message for i in self.issues))

    @property
    def needs_acknowledgement_only(self) -> bool:
        return bool(self.issues) and not any(i.is_error for i in self.issues)


def error(code: str, message: str) -> Issue:
    return Issue(code, message, "error")


def warning(code: str, message: str) -> Issue:
    return Issue(code, message, "warning")

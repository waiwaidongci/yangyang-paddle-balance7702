"""Handover states for reference-paddle correction and dispatch."""
from enum import StrEnum


class BatchState(StrEnum):
    OPEN = "open"
    SUSPENDED = "suspended"


class OrderAction(StrEnum):
    RELEASE = "release"
    RECHECK = "recheck"


class OrderState(StrEnum):
    ISSUED = "issued"
    SIGNED = "signed"
    SETTLED = "settled"
    WITHDRAWN = "withdrawn"


class OrderOrigin(StrEnum):
    INITIAL = "initial"
    REFIT = "refit"
    SUPPLEMENT = "supplement"


class PendingAction(StrEnum):
    SUPPLEMENT_RECHECK = "supplement_recheck"
    WITHDRAW_RECHECK = "withdraw_recheck"


class RunKind(StrEnum):
    BASE = "base"
    REFIT = "refit"

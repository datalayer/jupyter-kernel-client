# Copyright (c) 2023-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Kernel lifecycle state."""

from __future__ import annotations

from enum import Enum


class KernelState(str, Enum):  # noqa: UP042 - preserve Enum's string formatting
    """Execution state reported by a Jupyter kernel or server."""

    UNKNOWN = "unknown"
    STARTING = "starting"
    IDLE = "idle"
    BUSY = "busy"
    TERMINATING = "terminating"
    RESTARTING = "restarting"
    AUTORESTARTING = "autorestarting"
    DEAD = "dead"

    @classmethod
    def from_value(cls, value: object) -> KernelState:
        """Return the matching state, or ``UNKNOWN`` for an absent/new value."""
        try:
            return cls(value)
        except (TypeError, ValueError):
            return cls.UNKNOWN

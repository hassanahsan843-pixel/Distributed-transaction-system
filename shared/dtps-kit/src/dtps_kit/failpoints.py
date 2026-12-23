"""Stops the process at a named point, so that tests can prove recovery. Off unless configured."""

import logging
import os

_active: str | None = None


def activate(name: str | None) -> None:
    global _active
    _active = name


def failpoint(name: str) -> None:
    if _active == name:
        logging.getLogger(__name__).critical("failpoint reached", extra={"step": name})
        os._exit(86)  # no cleanup on purpose: this imitates a crash

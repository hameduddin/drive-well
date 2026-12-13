"""Says what a long estimate is doing. Whoever asked for it can listen, and stop it by raising from the listener."""

from __future__ import annotations

import contextlib
import threading
from typing import Callable

_now = threading.local()


@contextlib.contextmanager
def reporting(say: Callable[[str], None]):
    """Inside the block (and this thread), say() hears about every step."""
    before, _now.say = getattr(_now, "say", None), say
    try:
        yield
    finally:
        _now.say = before


def step(text: str) -> None:
    say = getattr(_now, "say", None)
    if say:
        say(text)

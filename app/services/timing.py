"""Opt-in timings with fixed stage names and no request data."""

import inspect
import logging
import os
from contextlib import contextmanager
from functools import wraps
from time import perf_counter

_ENABLED = os.getenv("PROXI_TIMING") == "1"
_LOG = logging.getLogger("proxi-library.timing")


@contextmanager
def _measure(stage):
    started = perf_counter()
    outcome = "interrupted"
    try:
        yield
        outcome = "returned"
    finally:
        _LOG.info("timing stage=%s elapsed_ms=%.3f outcome=%s",
                  stage, (perf_counter() - started) * 1000, outcome)


def timed(stage):
    def decorate(function):
        if not _ENABLED:
            return function

        if inspect.iscoroutinefunction(function):
            @wraps(function)
            async def wrapped(*args, **kwargs):
                with _measure(stage):
                    return await function(*args, **kwargs)
        else:
            @wraps(function)
            def wrapped(*args, **kwargs):
                with _measure(stage):
                    return function(*args, **kwargs)
        # FastAPI resolves postponed annotations using the endpoint globals.
        wrapped.__signature__ = inspect.signature(function, eval_str=True)
        return wrapped
    return decorate

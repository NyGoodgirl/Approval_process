"""Short, safe description of an exception for storing in logs and result dicts.

Driver messages (pyodbc) can quote SQL text and the HR values that failed a
conversion, so only the exception class and the SQLSTATE code are kept.
"""

from __future__ import annotations

import re

_SQLSTATE = re.compile(r"^[0-9A-Z]{5}$")


def safe_error(exc: BaseException) -> str:
    """Return 'ClassName' or 'ClassName (SQLSTATE xxxxx)' for an exception."""
    name = type(exc).__name__
    first = exc.args[0] if getattr(exc, "args", None) else None
    if isinstance(first, str) and _SQLSTATE.fullmatch(first):
        return f"{name} (SQLSTATE {first})"
    return name

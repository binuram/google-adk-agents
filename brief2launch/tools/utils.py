"""Shared utilities for brief2launch tools."""
from __future__ import annotations

import ast
import json
import logging
import re

logger = logging.getLogger(__name__)

# Matches backslash sequences that are NOT valid JSON escapes.
# Valid: \", \\, \/, \b, \f, \n, \r, \t, \uXXXX
_INVALID_ESCAPE_RE = re.compile(r'\\(?!["\\/bfnrtu])')


def safe_loads(s: str, fallback: dict) -> dict:
    """Parse a JSON string robustly, tolerating LLM-generated invalid escapes.

    Steps:
    1. Try ``json.loads`` directly.
    2. On failure, strip invalid backslash escapes and retry ``json.loads``.
    3. Fall back to ``ast.literal_eval`` (handles Python-repr-style strings).
    4. Return *fallback* dict and log a warning if all attempts fail.
    """
    # Fast path
    try:
        return json.loads(s)
    except (json.JSONDecodeError, TypeError):
        pass

    # Strip invalid escape sequences and retry
    cleaned = _INVALID_ESCAPE_RE.sub("", s)
    try:
        return json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        pass

    # Python-repr fallback (LLM sometimes outputs a Python dict literal)
    try:
        result = ast.literal_eval(s)
        if isinstance(result, dict):
            return result
    except Exception:
        pass

    logger.warning("Could not parse JSON argument, using fallback: %.120s", s)
    return fallback

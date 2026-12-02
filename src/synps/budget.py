"""Size limits from SYNPS_* environment variables; tokens are measured as characters / 4."""

import os

CHARS_PER_TOKEN = 4


class InvalidLimit(ValueError):
    """A SYNPS_* limit is not a usable number; the message names the variable."""


def limit(name: str, default: int, minimum: int = 1) -> int:
    """Return the integer in environment variable name, or default; raise InvalidLimit below minimum."""
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < minimum:
        raise InvalidLimit(f"{name} must be a positive integer" if minimum == 1 else f"{name} must be at least {minimum}")
    return value


def chars(name: str, default_tokens: int, minimum_chars: int = 1) -> int:
    """Return the token limit in environment variable name, converted to characters."""
    minimum = -(-minimum_chars // CHARS_PER_TOKEN)  # ceiling: the fewest tokens that hold minimum_chars
    return limit(name, default_tokens, minimum) * CHARS_PER_TOKEN


def truncate(text: str, size: int) -> str:
    """Return text cut to size characters, ending in '...' when cut and there is room for it."""
    if len(text) <= size:
        return text
    if size <= 3:
        return text[:size]
    return text[:size - 3] + "..."

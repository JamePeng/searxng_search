from __future__ import annotations

import json
from urllib.parse import urlsplit

from .exceptions import ParsingException

def _normalize(text: object) -> str:
    """Normalize text by stripping whitespace and replacing multiple spaces."""
    if not isinstance(text, str): # Make sure the text is a string
        return ""
    return ' '.join(text.split()).strip()


def _normalize_url(url: object) -> str:
    """Return a safe absolute HTTP(S) URL, or an empty string."""
    if not isinstance(url, str): # Make sure the url is a string
        return ""
    normalized = url.strip()
    if not normalized or any(
        character.isspace() or ord(character) < 32 or ord(character) == 127 or character == "\\"
        for character in normalized
    ):
        return ""
    try:
        parsed = urlsplit(normalized)
        if (
            parsed.scheme.lower() not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            return ""
        parsed.port
    except ValueError:
        return ""
    return normalized


def json_loads(content: bytes) -> object:
    """Safely loads JSON content from bytes."""
    try:
        decoded_content = content.decode('utf-8')
        return json.loads(decoded_content)
    except UnicodeDecodeError as e:
        raise ParsingException("SearXNG returned content that is not valid UTF-8.") from e
    except json.JSONDecodeError as e:
        raise ParsingException(
            f"SearXNG returned invalid JSON at line {e.lineno}, column {e.colno}."
        ) from e
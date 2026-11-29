from __future__ import annotations

import math
import os
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, ValidationError

from .exceptions import (
    ParsingException,
    RequestException,
    SearXNGSearchException,
    ValidationException,
)
from .searxng_search import SearXNGSearch


SearchCategory = Literal[
    "general",
    "images",
    "videos",
    "news",
    "map",
    "music",
    "it",
    "science",
    "files",
    "social media",
]


class WebSearchResult(BaseModel):
    title: str
    href: str
    body: str
    engine: str = ""
    published_date: str = ""
    thumbnail: str = ""
    score: float | None = None


Query = Annotated[
    str,
    StringConstraints(min_length=1, max_length=500, strip_whitespace=True),
]
Language = Annotated[
    str,
    StringConstraints(
        min_length=2,
        max_length=35,
        pattern=r"^(?:all|[A-Za-z]{2}(?:-[A-Za-z0-9]{2,8})?)$",
    ),
]
MaxResults = Annotated[int, Field(ge=1, le=20, strict=True)]
Page = Annotated[int, Field(ge=1, le=100, strict=True)]
SafeSearch = Annotated[int, Field(ge=0, le=2, strict=True)]
EngineName = Annotated[
    str,
    StringConstraints(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_. -]+$"),
]


def _env_float(
    name: str,
    default: float,
    *,
    allow_zero: bool = False,
    maximum: float = 300,
) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number.") from exc
    if not math.isfinite(value) or value > maximum or value < 0 or (value == 0 and not allow_zero):
        bound = "zero or greater" if allow_zero else "greater than zero"
        raise RuntimeError(f"{name} must be finite, {bound}, and no greater than {maximum}.")
    return value


def _env_int(name: str, default: int, *, maximum: int = 10) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer.") from exc
    if value < 0 or value > maximum:
        raise RuntimeError(f"{name} must be between 0 and {maximum}.")
    return value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in ("1", "true", "yes", "on"):
        return True
    if normalized in ("0", "false", "no", "off"):
        return False
    raise RuntimeError(f"{name} must be true or false.")


def create_server():
    try:
        from mcp.server.fastmcp import FastMCP
        from mcp.server.fastmcp.exceptions import ToolError
    except ImportError as exc:
        raise RuntimeError(
            "MCP server support requires the optional MCP SDK 1.x dependency. "
            "Install it with "
            "`python -m pip install 'searxng_search[mcp]'`."
        ) from exc
    mcp = FastMCP("searxng-search")

    @mcp.tool()
    def web_search(
        query: Query,
        category: SearchCategory = "general",
        language: Language = "en-US",
        max_results: MaxResults = 5,
        safesearch: SafeSearch = 1,
        page: Page = 1,
        engines: list[EngineName] | None = None,
        time_range: Literal["day", "month", "year"] | None = None,
    ) -> list[WebSearchResult]:
        """Search the web through the configured local SearXNG instance."""
        if not query or not query.strip():
            raise ToolError("query must be a non-empty string.")

        base_url = os.environ.get("SEARXNG_BASE_URL", "http://127.0.0.1:8080")

        try:
            timeout = _env_float("SEARXNG_TIMEOUT", 30.0, maximum=300)
            retries = _env_int("SEARXNG_RETRIES", 3)
            backoff_factor = _env_float(
                "SEARXNG_BACKOFF_FACTOR",
                0.5,
                allow_zero=True,
                maximum=30,
            )
            verify = _env_bool("SEARXNG_VERIFY", True)
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc

        try:
            client = SearXNGSearch(
                base_url=base_url,
                timeout=timeout,
                retries=retries,
                backoff_factor=backoff_factor,
                verify=verify,
            )
        except ValidationException as exc:
            raise ToolError(f"Invalid SEARXNG_BASE_URL: {exc}") from exc

        try:
            with client:
                results = client.text(
                    query,
                    category=category,
                    language=language,
                    format="json",
                    max_results=max_results,
                    safesearch=safesearch,
                    pageno=page,
                    engines=engines,
                    time_range=time_range,
                )
            return [WebSearchResult.model_validate(item) for item in results]
        except ValidationException as exc:
            raise ToolError(f"Invalid SearXNG configuration or search parameters: {exc}") from exc
        except RequestException as exc:
            raise ToolError(f"SearXNG request failed: {exc}") from exc
        except ParsingException as exc:
            raise ToolError(f"SearXNG returned an invalid response: {exc}") from exc
        except SearXNGSearchException as exc:
            raise ToolError(f"SearXNG search failed: {exc}") from exc
        except ValidationError as exc:
            raise ToolError("SearXNG returned a result with an invalid structure.") from exc

    return mcp


def main() -> None:
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()

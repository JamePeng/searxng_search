from __future__ import annotations

import logging
import math
import re
import time
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx
from lxml.etree import ParserError
from lxml.html import HTMLParser as LHTMLParser
from lxml.html import document_fromstring

from .exceptions import (
    ParsingException,
    RequestException,
    SearXNGSearchException,
    ValidationException,
)
from .utils import _normalize, _normalize_url, json_loads

logger = logging.getLogger("searxng_search.SearXNGSearch")


def _is_finite_number(value: int | float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _dedupe_key(url: str) -> str:
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        hostname = parts.hostname.lower() if parts.hostname else ""
        port = parts.port
        if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
            port = None
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        if port is not None:
            netloc = f"{hostname}:{port}"
        else:
            netloc = hostname
        path = parts.path or "/"
        return urlunsplit((scheme, netloc, path, parts.query, ""))
    except (TypeError, ValueError):
        return url

class SearXNGSearch:
    """
    SearXNGSearch class to get search results from a local or LAN SearXNG instance.
    """

    def __init__(
        self,
        base_url: str,
        headers: dict[str, str] | None = None,
        timeout: int | float | None = 30,
        verify: bool = True,
        retries: int = 3, # retries: Number of retry attempts for failed requests
        backoff_factor: float = 0.5, # backoff_factor: Factor for exponential backoff delay
    ) -> None:
        """
        Initialize the SearXNGSearch object.

        Args:
            base_url (str): The base URL of your SearXNG instance (e.g., "http://localhost:8080" or "http://192.168.1.100:8080").
            headers (dict, optional): Dictionary of headers for the HTTP client. Defaults to None.
            timeout (int, optional): Timeout value for the HTTP client in seconds. Defaults to 30.
            verify (bool): SSL verification when making the request. Defaults to True.
            retries (int): Number of times to retry a failed HTTP request. Defaults to 3.
            backoff_factor (float): A factor by which to multiply the retry delay. The delay will be
                                    `backoff_factor * (2 ** (retry_count - 1))`. Defaults to 0.5.
        """

        if not isinstance(base_url, str) or not base_url.strip():
            raise ValidationException("base_url must be a non-empty absolute HTTP(S) URL.")
        base_url = base_url.strip()
        if any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in base_url):
            raise ValidationException("base_url must not contain whitespace or control characters.")
        try:
            parsed_base_url = urlsplit(base_url)
            if (
                parsed_base_url.scheme.lower() not in ("http", "https")
                or not parsed_base_url.hostname
                or parsed_base_url.username is not None
                or parsed_base_url.password is not None
                or parsed_base_url.query
                or parsed_base_url.fragment
            ):
                raise ValidationException(
                    "base_url must be an absolute HTTP(S) URL without credentials, query, or fragment."
                )
            parsed_base_url.port
        except ValueError as exc:
            raise ValidationException("base_url contains an invalid host or port.") from exc

        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not _is_finite_number(timeout)
            or timeout <= 0
        ):
            raise ValidationException("timeout must be a finite positive number or None.")
        if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= 10:
            raise ValidationException("retries must be an integer between 0 and 10.")
        if (
            isinstance(backoff_factor, bool)
            or not isinstance(backoff_factor, (int, float))
            or not _is_finite_number(backoff_factor)
            or backoff_factor < 0
        ):
            raise ValidationException("backoff_factor must be a finite non-negative number.")
        if not isinstance(verify, bool):
            raise ValidationException("verify must be a boolean.")
        if headers is not None and not isinstance(headers, dict):
            raise ValidationException("headers must be a dictionary of string keys and values.")

        self.base_url = base_url.rstrip("/") + "/"
        self.headers = dict(headers or {})
        if any(not isinstance(key, str) or not isinstance(value, str) for key, value in self.headers.items()):
            raise ValidationException("headers must contain only string keys and values.")
        if not any(key.lower() == "user-agent" for key in self.headers):
            self.headers["User-Agent"] = "SearXNG-Search-Client/1.0"
        self.timeout = timeout
        self.retries = retries
        self.backoff_factor = backoff_factor
        self.client = httpx.Client(
            headers=self.headers,
            timeout=self.timeout,
            verify=verify,
            follow_redirects=True, # SearXNG might redirect
        )

    def __enter__(self) -> SearXNGSearch:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_val: BaseException | None = None,
        exc_tb: Any | None = None,
    ) -> None:
        self.client.close() # Ensure httpx client is closed

    def _get_url(
        self,
        method: Literal["POST", "GET"],
        path: str,
        params: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Helper to make HTTP requests to the SearXNG instance."""
        url = self.base_url + path.lstrip('/')
        started_at = time.monotonic()
        for attempt in range(self.retries + 1): # +1 to include the initial attempt
            try:
                resp = self.client.request(
                    method,
                    url,
                    params=params,
                    data=data,
                    json=json,
                    headers=headers,
                )
                resp.raise_for_status() # Raise an exception for 4xx/5xx responses
                logger.info(
                    "SearXNG request completed: status=%d duration_ms=%.1f",
                    resp.status_code,
                    (time.monotonic() - started_at) * 1000,
                )
                return resp
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                retryable = status in (408, 425, 429) or status >= 500
                if not retryable or attempt == self.retries:
                    raise RequestException(f"SearXNG returned HTTP {status}.") from exc
                sleep_time = self.backoff_factor * (2 ** attempt)
                retry_after = exc.response.headers.get("Retry-After")
                if status == 429 and retry_after and retry_after.isdigit():
                    sleep_time = max(sleep_time, float(retry_after))
                sleep_time = min(sleep_time, 30)
                logger.warning(
                    "Retrying SearXNG request after HTTP %d: attempt=%d/%d delay_seconds=%.2f",
                    status,
                    attempt + 1,
                    self.retries + 1,
                    sleep_time,
                )
                if sleep_time:
                    time.sleep(sleep_time)
            except httpx.RequestError as exc:
                if attempt == self.retries:
                    raise RequestException("SearXNG request failed after retries.") from exc
                sleep_time = min(self.backoff_factor * (2 ** attempt), 30)
                logger.warning(
                    "Retrying SearXNG request after %s: attempt=%d/%d delay_seconds=%.2f",
                    type(exc).__name__,
                    attempt + 1,
                    self.retries + 1,
                    sleep_time,
                )
                if sleep_time:
                    time.sleep(sleep_time)

    def text(
        self,
        keywords: str,
        category: str = "general", # SearXNG categories
        language: str = "en-US", # SearXNG language parameter
        pageno: int = 1, # SearXNG supports pagination
        format: Literal["json", "html"] = "json", # SearXNG's preferred output format
        max_results: int | None = None, # Not directly controlled by SearXNG's API, but for post-filtering
        safesearch: Literal[0, 1, 2] = 0, # SearXNG supports safe search
        engines: list[str] | str | None = None,
        time_range: Literal["day", "month", "year"] | None = None,
    ) -> list[dict[str, Any]]:
        """
        SearXNG text search.

        Args:
            keywords (str): keywords for query.
            category (str): SearXNG category, e.g., "general", "images", "videos", "news", "science", "it", etc. Defaults to "general".
            language (str): SearXNG language parameter, e.g., "en-US", "zh-CN". Defaults to "en-US".
            pageno (int): Page number for results. Defaults to 1.
            format (Literal["json", "html"]): Desired output format from SearXNG. Defaults to "json".
            max_results (int, optional): Max number of results to return. If None, returns all results from the requested page.
            safesearch (Literal[0, 1, 2]): Filter search results based on safe search level.
                                            0: Off, 1: Moderate, 2: Strict. Defaults to 0.

        Returns:
            List of dictionaries with search results.

        Raises:
            SearXNGSearchException: Base exception for searxng_search errors.
            RequestException: Raised for HTTP request errors.
            ParsingException: Raised when parsing SearXNG's response fails.
        """
        if not isinstance(keywords, str) or not keywords.strip():
            raise ValidationException("query must be a non-empty string.")
        keywords = keywords.strip()
        if len(keywords) > 500:
            raise ValidationException("query must not exceed 500 characters.")
        if isinstance(pageno, bool) or not isinstance(pageno, int) or not 1 <= pageno <= 100:
            raise ValidationException("pageno must be an integer between 1 and 100.")
        if max_results is not None and (
            isinstance(max_results, bool) or not isinstance(max_results, int) or max_results < 1
        ):
            raise ValidationException("max_results must be at least 1.")
        if isinstance(safesearch, bool) or not isinstance(safesearch, int) or safesearch not in (0, 1, 2):
            raise ValidationException("safesearch must be one of 0, 1, or 2.")
        if format not in ("json", "html"):
            raise ValidationException("format must be one of 'json' or 'html'.")
        if not isinstance(category, str) or not 1 <= len(category.strip()) <= 100:
            raise ValidationException("category must be a non-empty string of at most 100 characters.")
        category = category.strip()
        if not isinstance(language, str) or not 1 <= len(language.strip()) <= 35:
            raise ValidationException("language must be a non-empty string of at most 35 characters.")
        language = language.strip()
        if time_range not in (None, "day", "month", "year"):
            raise ValidationException("time_range must be day, month, or year.")
        if engines is not None:
            if isinstance(engines, str):
                engines = [engine.strip() for engine in engines.split(",")]
            if not isinstance(engines, list) or not engines:
                raise ValidationException("engines must contain at least one engine name.")
            if len(engines) > 50:
                raise ValidationException("engines must contain no more than 50 names.")
            normalized_engines: list[str] = []
            seen_engines: set[str] = set()
            for engine in engines:
                if (
                    not isinstance(engine, str)
                    or not 1 <= len(engine.strip()) <= 100
                    or not re.fullmatch(r"[A-Za-z0-9_. -]+", engine.strip())
                ):
                    raise ValidationException(
                        "each engine name must be 1 to 100 letters, numbers, spaces, dots, underscores, or hyphens."
                    )
                normalized = engine.strip()
                if normalized.casefold() not in seen_engines:
                    normalized_engines.append(normalized)
                    seen_engines.add(normalized.casefold())
            engines = normalized_engines

        params = {
            "q": keywords,
            "categories": category,
            "language": language,
            "pageno": str(pageno),
            "format": format,
            "safesearch": str(safesearch),
        }
        if engines:
            params["engines"] = ",".join(engines)
        if time_range:
            params["time_range"] = time_range

        results: list[dict[str, Any]] = []
        seen_urls: set[str] = set()

        resp = self._get_url("POST", "/search", data=params)

        if format == "json":
            data = json_loads(resp.content)
            if not isinstance(data, dict):
                raise ParsingException("SearXNG returned a JSON response without an object at the top level.")
            raw_results = data.get("results")
            if not isinstance(raw_results, list):
                raise ParsingException("SearXNG returned an invalid 'results' field.")
            for item in raw_results:
                if not isinstance(item, dict):
                    continue
                title = _normalize(item.get("title", ""))
                href = _normalize_url(item.get("url", ""))
                body = _normalize(item.get("content", ""))
                if not href:
                    continue
                dedupe_key = _dedupe_key(href)
                if dedupe_key in seen_urls:
                    continue
                seen_urls.add(dedupe_key)

                score = item.get("score")
                if isinstance(score, bool) or not isinstance(score, (int, float)):
                    score = None
                else:
                    if not _is_finite_number(score):
                        score = None

                result: dict[str, Any] = {
                    "title": title,
                    "href": href,
                    "body": body,
                    "engine": _normalize(item.get("engine", "")),
                    "published_date": _normalize(item.get("publishedDate", "")),
                    "thumbnail": _normalize_url(item.get("thumbnail", "")),
                    "score": score,
                }
                results.append(result)
                if max_results is not None and len(results) >= max_results:
                    break
        elif format == "html":
            try:
                tree = document_fromstring(resp.content, LHTMLParser(remove_blank_text=True))
                elements = tree.xpath('//*[@id="urls"]/article')
            except (ParserError, ValueError) as exc:
                raise ParsingException("Failed to parse SearXNG HTML response.") from exc
            for element in elements:
                title_elem = element.xpath('./h3/a/text()')
                href_elem = element.xpath('./h3/a/@href')
                body_elem = element.xpath('./p[@class="content"]//text()')

                title = _normalize(title_elem[0]) if title_elem else ""
                href = _normalize_url(href_elem[0]) if href_elem else ""
                body = _normalize("".join(body_elem)) if body_elem else ""

                if href:
                    dedupe_key = _dedupe_key(href)
                    if dedupe_key in seen_urls:
                        continue
                    seen_urls.add(dedupe_key)
                    results.append({
                        "title": title,
                        "href": href,
                        "body": body,
                        "engine": "",
                        "published_date": "",
                        "thumbnail": "",
                        "score": None,
                    })
                    if max_results is not None and len(results) >= max_results:
                        break

        return results

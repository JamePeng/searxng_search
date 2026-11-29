import unittest
from urllib.parse import parse_qs
from unittest.mock import patch

import httpx

from searxng_search.exceptions import (
    ParsingException,
    RequestException,
    ValidationException,
)
from searxng_search.searxng_search import SearXNGSearch


class SearXNGSearchTextTests(unittest.TestCase):
    def setUp(self):
        self.client = SearXNGSearch("http://127.0.0.1:8080")

    def tearDown(self):
        self.client.client.close()

    def test_text_returns_rich_normalized_json_results(self):
        response = httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "  Example   Result ",
                        "url": " https://example.com/page ",
                        "content": " A useful  summary ",
                        "engine": "Example Engine",
                        "publishedDate": "2026-11-29",
                        "thumbnail": " https://example.com/image.png ",
                        "score": 12.5,
                    }
                ]
            },
        )
        with patch.object(self.client, "_get_url", return_value=response):
            results = self.client.text("python", max_results=5)

        self.assertEqual(
            results,
            [
                {
                    "title": "Example Result",
                    "href": "https://example.com/page",
                    "body": "A useful summary",
                    "engine": "Example Engine",
                    "published_date": "2026-11-29",
                    "thumbnail": "https://example.com/image.png",
                    "score": 12.5,
                }
            ],
        )

    def test_text_rejects_empty_query(self):
        with self.assertRaises(ValidationException):
            self.client.text("   ")

    def test_text_rejects_invalid_safesearch(self):
        with self.assertRaises(ValidationException):
            self.client.text("python", safesearch=3)

    def test_text_rejects_top_level_array(self):
        response = httpx.Response(200, json=["not", "an", "object"])
        with patch.object(self.client, "_get_url", return_value=response):
            with self.assertRaises(ParsingException):
                self.client.text("python")

    def test_text_rejects_missing_or_invalid_results_envelope(self):
        for payload in ({}, {"results": {}}):
            with self.subTest(payload=payload):
                response = httpx.Response(200, json=payload)
                with patch.object(self.client, "_get_url", return_value=response):
                    with self.assertRaises(ParsingException):
                        self.client.text("python")

    def test_text_preserves_request_errors(self):
        with patch.object(
            self.client,
            "_get_url",
            side_effect=RequestException("connection refused"),
        ):
            with self.assertRaises(RequestException):
                self.client.text("python")

    def test_text_deduplicates_equivalent_urls(self):
        response = httpx.Response(
            200,
            json={
                "results": [
                    {"title": "First", "url": "https://example.com/page", "content": "One"},
                    {"title": "Second", "url": "https://EXAMPLE.com/page#section", "content": "Two"},
                ]
            },
        )
        with patch.object(self.client, "_get_url", return_value=response):
            results = self.client.text("python")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["title"], "First")

    def test_text_posts_search_parameters_in_form_body(self):
        response = httpx.Response(200, json={"results": []})
        with patch.object(self.client, "_get_url", return_value=response) as get_url:
            self.client.text(
                "python",
                pageno=3,
                engines=["google", "duckduckgo"],
                time_range="month",
            )

        self.assertEqual(get_url.call_args.args[:2], ("POST", "/search"))
        self.assertNotIn("params", get_url.call_args.kwargs)
        data = get_url.call_args.kwargs["data"]
        self.assertEqual(data["q"], "python")
        self.assertEqual(data["categories"], "general")
        self.assertNotIn("category", data)
        self.assertEqual(data["pageno"], "3")
        self.assertEqual(data["engines"], "google,duckduckgo")
        self.assertEqual(data["time_range"], "month")

    def test_request_keeps_search_terms_out_of_url(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={"results": []})

        self.client.client.close()
        self.client.client = httpx.Client(transport=httpx.MockTransport(respond))
        self.client.text("private search terms")

        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url.query, b"")
        self.assertEqual(
            parse_qs(request.content.decode()),
            {
                "q": ["private search terms"],
                "categories": ["general"],
                "language": ["en-US"],
                "pageno": ["1"],
                "format": ["json"],
                "safesearch": ["0"],
            },
        )

    def test_text_does_not_conflate_case_sensitive_url_paths(self):
        response = httpx.Response(
            200,
            json={
                "results": [
                    {"title": "Lower", "url": "https://example.com/Page"},
                    {"title": "Upper", "url": "https://example.com/page"},
                ]
            },
        )
        with patch.object(self.client, "_get_url", return_value=response):
            results = self.client.text("python")

        self.assertEqual([result["title"] for result in results], ["Lower", "Upper"])

    def test_text_preserves_distinct_paths_and_non_default_ports(self):
        response = httpx.Response(
            200,
            json={
                "results": [
                    {"title": "No slash", "url": "https://example.com/page"},
                    {"title": "Slash", "url": "https://example.com/page/"},
                    {"title": "Default port", "url": "https://example.com/"},
                    {"title": "Port zero", "url": "https://example.com:0/"},
                ]
            },
        )
        with patch.object(self.client, "_get_url", return_value=response):
            results = self.client.text("python")

        self.assertEqual(len(results), 4)

    def test_text_discards_unsafe_result_urls(self):
        response = httpx.Response(
            200,
            json={
                "results": [
                    {"title": "JavaScript", "url": "javascript:alert(1)"},
                    {"title": "Credentials", "url": "https://user:pass@example.com/"},
                    {"title": "Safe", "url": "https://example.com/"},
                ]
            },
        )
        with patch.object(self.client, "_get_url", return_value=response):
            results = self.client.text("python")

        self.assertEqual([result["title"] for result in results], ["Safe"])

    def test_text_rejects_boolean_and_out_of_range_pagination(self):
        for page in (True, 0, 101):
            with self.subTest(page=page):
                with self.assertRaises(ValidationException):
                    self.client.text("python", pageno=page)

    def test_text_discards_non_finite_scores(self):
        response = httpx.Response(
            200,
            content=b'{"results":[{"title":"Result","url":"https://example.com","score":Infinity}]}',
        )
        with patch.object(self.client, "_get_url", return_value=response):
            results = self.client.text("python")

        self.assertIsNone(results[0]["score"])

    def test_constructor_does_not_mutate_supplied_headers(self):
        headers = {"X-Test": "value"}
        client = SearXNGSearch("http://127.0.0.1:8080", headers=headers)
        try:
            self.assertEqual(headers, {"X-Test": "value"})
            self.assertEqual(client.headers["X-Test"], "value")
            self.assertIn("User-Agent", client.headers)
        finally:
            client.client.close()

    def test_constructor_rejects_invalid_numeric_and_header_configuration(self):
        for kwargs in (
            {"timeout": float("nan")},
            {"timeout": 10**1000},
            {"retries": True},
            {"backoff_factor": float("inf")},
            {"headers": [("X-Test", "value")]},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValidationException):
                    SearXNGSearch("http://127.0.0.1:8080", **kwargs)

    def test_http_status_retries_only_transient_responses(self):
        transient = httpx.Response(
            503,
            request=httpx.Request("POST", "http://127.0.0.1:8080/search"),
        )
        success = httpx.Response(
            200,
            request=httpx.Request("POST", "http://127.0.0.1:8080/search"),
        )
        with patch.object(self.client.client, "request", side_effect=[transient, success]) as request:
            with patch("searxng_search.searxng_search.time.sleep"):
                self.client._get_url("POST", "/search")
        self.assertEqual(request.call_count, 2)

        not_found = httpx.Response(
            404,
            request=httpx.Request("POST", "http://127.0.0.1:8080/search"),
        )
        with patch.object(self.client.client, "request", return_value=not_found) as request:
            with self.assertRaises(RequestException):
                self.client._get_url("POST", "/search")
        self.assertEqual(request.call_count, 1)


if __name__ == "__main__":
    unittest.main()

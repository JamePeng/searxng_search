import asyncio
import os
import unittest
from unittest.mock import patch

from searxng_search.mcp_server import create_server


class MCPServerTests(unittest.TestCase):
    def setUp(self):
        self.server = create_server()

    def test_tool_is_registered_with_typed_schema(self):
        tools = asyncio.run(self.server.list_tools())
        web_search = next(tool for tool in tools if tool.name == "web_search")

        properties = web_search.inputSchema["properties"]
        self.assertIn("category", properties)
        self.assertIn("language", properties)
        self.assertIn("max_results", properties)
        self.assertIn("WebSearchResult", str(web_search.outputSchema))

    def test_web_search_returns_rich_structured_results(self):
        sample = [
            {
                "title": "Example",
                "href": "https://example.com",
                "body": "Summary",
                "engine": "Example Engine",
                "published_date": "2026-11-29",
                "thumbnail": "https://example.com/image.png",
                "score": 9.5,
            }
        ]
        mock_client = unittest.mock.Mock()
        mock_client.__enter__ = unittest.mock.Mock(return_value=mock_client)
        mock_client.__exit__ = unittest.mock.Mock(return_value=False)
        mock_client.text.return_value = sample

        with patch.dict(os.environ, {"SEARXNG_BASE_URL": "http://127.0.0.1:8080"}):
            with patch("searxng_search.mcp_server.SearXNGSearch", return_value=mock_client):
                result = asyncio.run(self.server.call_tool(
                    "web_search",
                    {"query": "python", "max_results": 5},
                ))

        if isinstance(result, dict):
            data = result
        else:
            data = result[0].text if hasattr(result[0], "text") else result
        self.assertIn("Example", str(data))

    def test_invalid_base_url_returns_tool_error(self):
        with patch.dict(os.environ, {"SEARXNG_BASE_URL": "localhost:8080"}):
            with self.assertRaises(Exception) as context:
                asyncio.run(self.server.call_tool("web_search", {"query": "python"}))

        self.assertIn("SEARXNG_BASE_URL", str(context.exception))

    def test_web_search_passes_controls_and_environment_configuration(self):
        mock_client = unittest.mock.Mock()
        mock_client.__enter__ = unittest.mock.Mock(return_value=mock_client)
        mock_client.__exit__ = unittest.mock.Mock(return_value=False)
        mock_client.text.return_value = []

        environment = {
            "SEARXNG_BASE_URL": "https://search.example.com",
            "SEARXNG_TIMEOUT": "12",
            "SEARXNG_RETRIES": "2",
            "SEARXNG_BACKOFF_FACTOR": "0.25",
            "SEARXNG_VERIFY": "false",
        }
        with patch.dict(os.environ, environment, clear=False):
            with patch("searxng_search.mcp_server.SearXNGSearch", return_value=mock_client) as constructor:
                asyncio.run(
                    self.server.call_tool(
                        "web_search",
                        {
                            "query": "python",
                            "page": 3,
                            "engines": ["google", "duckduckgo"],
                            "time_range": "month",
                        },
                    )
                )

        constructor.assert_called_once_with(
            base_url="https://search.example.com",
            timeout=12.0,
            retries=2,
            backoff_factor=0.25,
            verify=False,
        )
        mock_client.text.assert_called_once()
        kwargs = mock_client.text.call_args.kwargs
        self.assertEqual(kwargs["pageno"], 3)
        self.assertEqual(kwargs["engines"], ["google", "duckduckgo"])
        self.assertEqual(kwargs["time_range"], "month")

    def test_invalid_non_finite_timeout_is_rejected(self):
        with patch.dict(os.environ, {"SEARXNG_TIMEOUT": "nan"}):
            with self.assertRaises(Exception) as context:
                asyncio.run(self.server.call_tool("web_search", {"query": "python"}))

        self.assertIn("SEARXNG_TIMEOUT", str(context.exception))

    def test_tool_schema_excludes_unsupported_week_time_range(self):
        tools = asyncio.run(self.server.list_tools())
        web_search = next(tool for tool in tools if tool.name == "web_search")

        time_range_schema = web_search.inputSchema["properties"]["time_range"]
        self.assertEqual(time_range_schema["anyOf"][0]["enum"], ["day", "month", "year"])

    def test_boolean_safe_search_is_rejected(self):
        with patch("searxng_search.mcp_server.SearXNGSearch") as constructor:
            with self.assertRaises(Exception):
                asyncio.run(
                    self.server.call_tool(
                        "web_search",
                        {"query": "python", "safesearch": True},
                    )
                )
        constructor.assert_not_called()


if __name__ == "__main__":
    unittest.main()

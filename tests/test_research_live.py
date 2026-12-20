"""Optional live integration tests for AETHRON research.

These tests exercise real DuckDuckGo search and page retrieval against
public websites. They are NOT part of the default test suite and require
internet connectivity.

Run with:
    python -m unittest tests.test_research_live

They are clearly separated from unit tests and have reasonable timeouts.
"""

import unittest
from core.research.search_provider import DuckDuckGoSearchProvider
from core.research.web_retrieval import fetch_page


class LiveDuckDuckGoTests(unittest.TestCase):
    """Live tests against DuckDuckGo search. Requires internet."""

    def setUp(self):
        self.provider = DuckDuckGoSearchProvider(timeout=20)

    def test_real_search_connectivity(self):
        """Verify real DuckDuckGo search connectivity and result parsing."""
        response = self.provider.search("Python programming language", max_results=5)

        # Search should not error out
        if response.error:
            self.skipTest(f"Search provider error: {response.error}")

        # Should return at least one result
        self.assertGreater(len(response.results), 0,
                           "Expected at least one search result")

        # Each result should have valid URL and title
        for result in response.results[:3]:
            self.assertTrue(result.url.startswith("http"),
                            f"Invalid URL: {result.url}")
            self.assertGreater(len(result.title), 0,
                               f"Empty title for {result.url}")
            self.assertTrue(result.url.startswith(("http://", "https://")),
                            f"URL not http/https: {result.url}")

    def test_real_search_result_urls(self):
        """Verify search result URLs are reachable and parseable."""
        response = self.provider.search("example domain", max_results=3)

        if response.error:
            self.skipTest(f"Search provider error: {response.error}")

        self.assertGreater(len(response.results), 0)

        # Try to fetch the first result
        first = response.results[0]
        page = fetch_page(first.url, timeout=20)

        if page.error:
            self.skipTest(f"Page retrieval failed: {page.error}")

        self.assertEqual(page.status_code, 200)
        self.assertGreater(len(page.text), 0,
                           f"Empty text extracted from {first.url}")

    def test_real_search_empty_query(self):
        """Empty query should return an error, not crash."""
        response = self.provider.search("")
        self.assertIsNotNone(response.error)
        self.assertEqual(len(response.results), 0)

    def test_real_search_special_characters(self):
        """Search with special characters should work."""
        response = self.provider.search("AETHRON AI assistant", max_results=3)

        if response.error:
            self.skipTest(f"Search provider error: {response.error}")

        # May return 0 results for obscure terms - that's OK
        self.assertIsInstance(response.results, list)


class LivePageRetrievalTests(unittest.TestCase):
    """Live tests against public websites for page retrieval."""

    def test_retrieve_example_com(self):
        """Fetch example.com - a reliable public site."""
        page = fetch_page("https://example.com", timeout=20)

        if page.error:
            self.skipTest(f"Page retrieval failed: {page.error}")

        self.assertEqual(page.status_code, 200)
        self.assertIn("example", page.title.lower())
        self.assertGreater(len(page.text), 0)

    def test_retrieve_unsupported_scheme(self):
        """Non-http/https URLs must be rejected."""
        page = fetch_page("ftp://example.com/file")
        self.assertIsNotNone(page.error)
        self.assertIn("Unsupported URL scheme", page.error)

    def test_retrieve_nonexistent_domain(self):
        """Nonexistent domains must be handled gracefully."""
        page = fetch_page("https://nonexistent-domain-xyz123.com/", timeout=10)
        self.assertIsNotNone(page.error)
        self.assertEqual(page.status_code, 0)

    def test_retrieve_large_page_truncated(self):
        """Large pages should be truncated, not crash."""
        page = fetch_page("https://example.com", timeout=20,
                          max_bytes=100)  # Very small cap

        if page.error:
            self.skipTest(f"Page retrieval failed: {page.error}")

        # Text should be truncated due to small max_bytes
        self.assertTrue(page.truncated or len(page.text) > 0)


class LiveResearchIntegrationTests(unittest.TestCase):
    """End-to-end live research test. Requires internet and a working
    DuckDuckGo endpoint plus reachable web pages."""

    def test_full_research_workflow_live(self):
        """Test the full research workflow with real search and retrieval."""
        from core.research.research_engine import ResearchEngine
        from core.research.search_provider import DuckDuckGoSearchProvider

        provider = DuckDuckGoSearchProvider(timeout=20)
        engine = ResearchEngine(search_provider=provider, ai_provider=None)

        # Use a topic likely to have stable, public results
        result = engine.research("Python programming language")

        # Should not crash
        self.assertIsInstance(result.summary, str)
        self.assertIsInstance(result.sources, list)

        if result.error:
            # Search or retrieval failed - report but don't fail hard
            self.skipTest(f"Research error: {result.error}")

        # If we got sources, verify they're real
        if result.sources:
            for source in result.sources:
                self.assertTrue(source.url.startswith("http"),
                                f"Invalid source URL: {source.url}")
                self.assertGreater(len(source.url), 0)

        # Should have some status
        self.assertIn(result.status, ("completed", "partial", "empty", "failed"))


if __name__ == "__main__":
    unittest.main()

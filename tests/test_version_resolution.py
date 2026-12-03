import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

source = Path(__file__).resolve().parents[1] / "build" / "resolve_sing_box.py"
spec = importlib.util.spec_from_file_location("resolve_sing_box", source)
if spec is None or spec.loader is None:
    raise ImportError(f"Unable to load the version resolver from {source}")
resolver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resolver)


def release(tag, **flags):
    return dict(tag_name=tag, **flags)


class VersionResolutionTests(unittest.TestCase):
    def test_exact_version_does_not_contact_api(self):
        with patch.object(resolver, "fetch_page") as fetch:
            self.assertEqual(resolver.resolve_version("1.14.7", "invalid API URL"), "1.14.7")
            fetch.assert_not_called()

    def test_series_is_numeric_paginated_and_stable_only(self):
        first = [
            release("v1.14.9"),
            release("v1.15.0"),
            release("v1.14.99", prerelease=True),
            release("v1.14.100", draft=True),
            release("v1.14.101-rc.1"),
            release("v1.140.999"),
        ]
        first += [release("v1.13.0")] * (resolver.PAGE_SIZE - len(first))
        with patch.object(
            resolver, "fetch_page", side_effect=[first, [release("v1.14.10")]]
        ) as fetch:
            self.assertEqual(
                resolver.resolve_version("1.14", "https://api.example.com/releases"), "1.14.10"
            )
            self.assertEqual([call.args[1] for call in fetch.call_args_list], [1, 2])

    def test_missing_series_fails_instead_of_upgrading_to_another_series(self):
        with patch.object(resolver, "fetch_page", return_value=[release("v1.15.0")]):
            with self.assertRaisesRegex(ValueError, "no stable"):
                resolver.resolve_version("1.14", "https://api.example.com/releases")

    def test_invalid_versions_fail_before_api_request(self):
        for value in ("latest", "1", "1.14.x", "1.14.7-beta.1", "1.014", "1.14.7.1"):
            with self.subTest(value=value), patch.object(resolver, "fetch_page") as fetch:
                with self.assertRaises(ValueError):
                    resolver.resolve_version(value, "https://api.example.com/releases")
                fetch.assert_not_called()

    def test_custom_api_query_is_preserved_and_pagination_replaced(self):
        url = resolver.page_url(
            "https://api.example.com/releases?channel=stable&page=7&per_page=1", 2
        )
        self.assertEqual(
            parse_qs(urlsplit(url).query),
            {"channel": ["stable"], "page": ["2"], "per_page": ["100"]},
        )

    def test_malformed_api_response_fails(self):
        for payload in ("not JSON", '{"tag_name":"v1.14.7"}', '["v1.14.7"]'):
            result = SimpleNamespace(returncode=0, stdout=payload, stderr="")
            with (
                self.subTest(payload=payload),
                patch.object(resolver.subprocess, "run", return_value=result),
            ):
                with self.assertRaises(ValueError):
                    resolver.fetch_page("https://api.example.com/releases", 1, 5)

    def test_api_error_fails_clearly(self):
        result = SimpleNamespace(returncode=22, stdout="", stderr="HTTP 403")
        with patch.object(resolver.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
                resolver.fetch_page("https://api.example.com/releases", 1, 5)

    def test_api_lookup_has_a_total_time_budget(self):
        with patch.object(resolver.time, "monotonic", side_effect=[0, 181]):
            with patch.object(resolver, "fetch_page") as fetch:
                with self.assertRaises(TimeoutError):
                    resolver.resolve_version("1.14", "https://api.example.com/releases")
                fetch.assert_not_called()

    def test_incomplete_pagination_does_not_return_an_unconfirmed_latest_version(self):
        with patch.object(resolver, "MAX_PAGES", 2):
            with patch.object(resolver, "fetch_page", return_value=[release("v1.14.7")] * 100):
                with self.assertRaisesRegex(RuntimeError, "pagination limit"):
                    resolver.resolve_version("1.14", "https://api.example.com/releases")


if __name__ == "__main__":
    unittest.main()

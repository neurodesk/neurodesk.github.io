from __future__ import annotations

import importlib.util
import sys
import unittest
import urllib.request
from pathlib import Path


SCRIPT_PATH = (
    Path(__file__).resolve().parents[1]
    / ".github"
    / "workflows"
    / "write-neurodeskapp-metrics.py"
)
SPEC = importlib.util.spec_from_file_location("write_neurodeskapp_metrics", SCRIPT_PATH)
assert SPEC and SPEC.loader
write_neurodeskapp_metrics = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = write_neurodeskapp_metrics
SPEC.loader.exec_module(write_neurodeskapp_metrics)


class ApiUrlValidationTests(unittest.TestCase):
    def test_accepts_https_github_api_urls(self) -> None:
        url = "https://api.github.com/repos/scigetorg/neurodesk-app/releases?page=2"
        self.assertEqual(write_neurodeskapp_metrics.validate_api_url(url), url)
        header = f'<{url}>; rel="next", <https://api.github.com/repos/scigetorg/neurodesk-app/releases?page=5>; rel="last"'
        self.assertEqual(write_neurodeskapp_metrics.next_link_url(header), url)

    def test_rejects_non_github_or_non_https_urls(self) -> None:
        bad_urls = [
            "http://api.github.com/repos/scigetorg/neurodesk-app/releases",
            "https://evil.example.com/releases",
            "https://api.github.com.evil.example/releases",
            "https://api.github.com:8443/releases",
            "file:///etc/passwd",
        ]
        for bad in bad_urls:
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    write_neurodeskapp_metrics.validate_api_url(bad)
                with self.assertRaises(ValueError):
                    write_neurodeskapp_metrics.next_link_url(f'<{bad}>; rel="next"')

    def test_redirect_handler_blocks_cross_origin_redirect(self) -> None:
        handler = write_neurodeskapp_metrics._GitHubApiRedirectHandler()
        request = urllib.request.Request(
            write_neurodeskapp_metrics.API_URL,
            headers={"Authorization": "Bearer secret"},
        )
        with self.assertRaises(ValueError):
            handler.redirect_request(
                request,
                None,
                302,
                "Found",
                {},
                "https://attacker.example/steal",
            )

    def test_redirect_handler_allows_same_origin_relative_redirect(self) -> None:
        handler = write_neurodeskapp_metrics._GitHubApiRedirectHandler()
        request = urllib.request.Request(
            write_neurodeskapp_metrics.API_URL,
            headers={"Authorization": "Bearer secret"},
        )
        redirected = handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "/repositories/12345/releases?per_page=100",
        )
        self.assertIsNotNone(redirected)
        assert redirected is not None
        self.assertEqual(
            redirected.full_url,
            "https://api.github.com/repositories/12345/releases?per_page=100",
        )


if __name__ == "__main__":
    unittest.main()

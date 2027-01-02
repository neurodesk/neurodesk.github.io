from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import unittest
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock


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


class ReleaseMetricsTests(unittest.TestCase):
    def test_classify_asset_maps_platform_installers_and_excludes_metadata(self) -> None:
        self.assertEqual(
            write_neurodeskapp_metrics.classify_asset("NeurodeskApp-1.0.0-Windows-x64.exe"),
            "windows",
        )
        self.assertEqual(
            write_neurodeskapp_metrics.classify_asset("neurodesk-app-debian-amd64.deb"),
            "linux",
        )
        self.assertEqual(
            write_neurodeskapp_metrics.classify_asset("neurodesk-app-Fedora-x86_64.RPM"),
            "linux",
        )
        self.assertEqual(
            write_neurodeskapp_metrics.classify_asset("NeurodeskApp-macOS-arm64.dmg"),
            "macos",
        )
        self.assertEqual(
            write_neurodeskapp_metrics.classify_asset("NeurodeskApp-macos-x64.zip"),
            "macos",
        )
        for non_installer in [
            "latest-mac.yml",
            "NeurodeskApp-1.0.0-Windows-x64.exe.blockmap",
            "NeurodeskApp-1.0.0-Windows-x64.exe.sha256",
            "source-archive.zip",
            "neurodesk-app-linux.AppImage",
        ]:
            with self.subTest(name=non_installer):
                self.assertIsNone(write_neurodeskapp_metrics.classify_asset(non_installer))

    def test_summarize_releases_aggregates_platforms_skips_drafts_and_sorts_chronologically(
        self,
    ) -> None:
        raw_releases = [
            {
                "tag_name": "v2.0.0",
                "draft": False,
                "published_at": "2026-03-10T12:00:00Z",
                "assets": [
                    {"name": "app-windows.exe", "download_count": 30},
                    {"name": "app-debian.deb", "download_count": 12},
                    {"name": "app-fedora.rpm", "download_count": 8},
                    {"name": "app-macos-arm64.dmg", "download_count": 25},
                    {"name": "app-macos-x64.zip", "download_count": 5},
                    {"name": "latest-mac.yml", "download_count": 999},
                ],
            },
            {
                "tag_name": "v2.1.0-draft",
                "draft": True,
                "published_at": "2026-04-01T00:00:00Z",
                "assets": [{"name": "app-windows.exe", "download_count": 500}],
            },
            {
                "tag_name": "v2.2.0-unpublished",
                "draft": False,
                "published_at": None,
                "assets": [{"name": "app-windows.exe", "download_count": 500}],
            },
            {
                "tag_name": "v1.0.0",
                "draft": False,
                "published_at": "2026-01-15T08:30:00Z",
                "assets": [
                    {"name": "app-windows.exe", "download_count": 10},
                ],
            },
        ]

        summary = write_neurodeskapp_metrics.summarize_releases(raw_releases)

        self.assertEqual(
            summary,
            [
                write_neurodeskapp_metrics.ReleaseDownloads(
                    tag="v1.0.0",
                    published_at=datetime(2026, 1, 15, 8, 30, tzinfo=timezone.utc),
                    windows=10,
                    linux=0,
                    macos=0,
                ),
                write_neurodeskapp_metrics.ReleaseDownloads(
                    tag="v2.0.0",
                    published_at=datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc),
                    windows=30,
                    linux=20,
                    macos=30,
                ),
            ],
        )

    def test_fetch_releases_follows_next_links_and_sends_bearer_token(self) -> None:
        page2_url = "https://api.github.com/repos/scigetorg/neurodesk-app/releases?per_page=100&page=2"
        pages = [
            (
                [{"tag_name": "v2.0.0"}],
                {"Link": f'<{page2_url}>; rel="next", <https://api.github.com/repos/scigetorg/neurodesk-app/releases?page=2>; rel="last"'},
            ),
            (
                [{"tag_name": "v1.0.0"}],
                {},
            ),
        ]
        seen_requests: list[urllib.request.Request] = []

        class FakeResponse:
            def __init__(self, payload: list[dict], headers: dict[str, str]) -> None:
                self._stream = io.BytesIO(json.dumps(payload).encode("utf-8"))
                self.headers = headers

            def read(self, *args, **kwargs):
                return self._stream.read(*args, **kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class FakeOpener:
            def open(self, request: urllib.request.Request, timeout: int = 30):
                seen_requests.append(request)
                payload, headers = pages[len(seen_requests) - 1]
                return FakeResponse(payload, headers)

        with (
            mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghs_test_token"}),
            mock.patch.object(
                write_neurodeskapp_metrics, "_build_opener", return_value=FakeOpener()
            ),
        ):
            releases = write_neurodeskapp_metrics.fetch_releases()

        self.assertEqual(releases, [{"tag_name": "v2.0.0"}, {"tag_name": "v1.0.0"}])
        self.assertEqual(
            [req.full_url for req in seen_requests],
            [write_neurodeskapp_metrics.API_URL, page2_url],
        )
        for req in seen_requests:
            self.assertEqual(req.get_header("Authorization"), "Bearer ghs_test_token")


if __name__ == "__main__":
    unittest.main()

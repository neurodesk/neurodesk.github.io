from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


SCRIPT_PATH = (
    Path(__file__).resolve().parents[1]
    / ".github"
    / "workflows"
    / "write-user-metrics.py"
)
SPEC = importlib.util.spec_from_file_location("write_user_metrics", SCRIPT_PATH)
assert SPEC and SPEC.loader
write_user_metrics = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(write_user_metrics)


def batched(report):
    """Fake run_reports by answering each report of the batch with `report`."""
    def run_reports(token: str, property_id: str, reports: list) -> list:
        assert len(reports) <= write_user_metrics.MAX_BATCH_REPORTS
        return [report(body) for body in reports]
    return run_reports


class BuildMetricsTests(unittest.TestCase):
    def test_summarize_tracking_start_uses_first_reported_date(self) -> None:
        rows = [
            {"dimensionValues": [{"value": "20260714"}]},
            {"dimensionValues": [{"value": "20260715"}]},
        ]

        self.assertEqual(
            write_user_metrics.summarize_tracking_start(rows),
            "2026-07-14",
        )

    def test_summarize_accumulates_monthly_users_and_skips_malformed_rows(self) -> None:
        rows = [
            {"dimensionValues": [{"value": "202605"}], "metricValues": [{"value": "10.4"}]},
            {"dimensionValues": [{"value": "(not set)"}], "metricValues": [{"value": "99"}]},
            {"dimensionValues": [{"value": "202606"}], "metricValues": [{"value": "25.6"}]},
            {"dimensionValues": [{"value": "202607"}], "metricValues": [{"value": "14"}]},
        ]

        months, cumulative = write_user_metrics.summarize(rows)

        self.assertEqual(
            months,
            [
                {"month": "2026-05", "newUsers": 10, "cumulativeUsers": 10},
                {"month": "2026-06", "newUsers": 26, "cumulativeUsers": 36},
                {"month": "2026-07", "newUsers": 14, "cumulativeUsers": 50},
            ],
        )
        self.assertEqual(cumulative, 50)

    def test_summarize_countries_filters_invalid_and_zero_user_rows(self) -> None:
        rows = [
            {
                "dimensionValues": [{"value": "au"}, {"value": "Australia"}],
                "metricValues": [{"value": "42.2"}],
            },
            {
                "dimensionValues": [{"value": "(not set)"}, {"value": "(not set)"}],
                "metricValues": [{"value": "100"}],
            },
            {
                "dimensionValues": [{"value": "US"}, {"value": "United States"}],
                "metricValues": [{"value": "0"}],
            },
            {
                "dimensionValues": [{"value": "de"}, {"value": ""}],
                "metricValues": [{"value": "7"}],
            },
            {
                "dimensionValues": [{"value": "12"}, {"value": "Numeric"}],
                "metricValues": [{"value": "5"}],
            },
        ]

        self.assertEqual(
            write_user_metrics.summarize_countries(rows),
            [
                {"code": "AU", "name": "Australia", "users": 42},
                {"code": "DE", "name": "DE", "users": 7},
            ],
        )

    def test_users_to_date_uses_all_time_total_users(self) -> None:
        def fake_report(body: dict) -> list[dict]:
            start_date = body["dateRanges"][0]["startDate"]
            metric_names = [metric["name"] for metric in body.get("metrics", [])]
            dimension_names = [
                dimension["name"] for dimension in body.get("dimensions", [])
            ]

            if metric_names == ["newUsers"] and dimension_names == ["yearMonth"]:
                return [
                    {
                        "dimensionValues": [{"value": "202607"}],
                        "metricValues": [{"value": "35"}],
                    }
                ]

            if metric_names == ["totalUsers"] and dimension_names == [
                "countryId",
                "country",
            ]:
                return []

            if metric_names == ["totalUsers"] and start_date == "30daysAgo":
                return [{"metricValues": [{"value": "60"}]}]

            if (
                metric_names == ["totalUsers"]
                and start_date == write_user_metrics.EARLIEST_START_DATE
            ):
                return [{"metricValues": [{"value": "75"}]}]

            if metric_names == ["totalUsers", "sessions", "screenPageViews"]:
                return [
                    {
                        "metricValues": [
                            {"value": "60"},
                            {"value": "103"},
                            {"value": "250"},
                        ]
                    }
                ]

            self.fail(
                f"Unexpected report: metrics={metric_names}, "
                f"dimensions={dimension_names}, start_date={start_date}"
            )

        with mock.patch.object(
            write_user_metrics, "run_reports", side_effect=batched(fake_report)
        ):
            metrics = write_user_metrics.build_metrics("token", "property", 30)

        self.assertEqual(metrics["totalUsers"], 75)
        self.assertEqual(metrics["periodUsers"], 60)
        self.assertEqual(metrics["months"][0]["newUsers"], 35)
        self.assertEqual(metrics["months"][0]["cumulativeUsers"], 35)

    def test_main_keeps_segment_when_tracking_start_lookup_fails(self) -> None:
        def fake_run_reports(token: str, property_id: str, reports: list) -> list:
            if any("metricFilter" in report for report in reports):
                raise write_user_metrics.requests.RequestException("temporary GA4 failure")
            return [
                [] if report.get("dimensions") else
                [{"metricValues": [{"value": "20"}, {"value": "15"}, {"value": "25"}]}]
                for report in reports
            ]

        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory) / "user-metrics.json"
            args = SimpleNamespace(
                property_id="123456",
                output=str(output),
                period_days=30,
                allow_missing_token=False,
            )
            with (
                mock.patch.dict(
                    os.environ,
                    {write_user_metrics.GA4_SERVICE_ACCOUNT_KEY_ENV: "{}"},
                ),
                mock.patch.object(write_user_metrics, "parse_args", return_value=args),
                mock.patch.object(
                    write_user_metrics,
                    "get_access_token",
                    return_value="token",
                ),
                mock.patch.object(write_user_metrics, "load_webapp_segments", return_value=[]),
                mock.patch.object(
                    write_user_metrics,
                    "GA4_SEGMENTS",
                    [write_user_metrics.GA4_SEGMENTS[0]],
                ),
                mock.patch.object(write_user_metrics, "run_reports", side_effect=fake_run_reports),
            ):
                result = write_user_metrics.main()

            data = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(result, 0)
        self.assertEqual(len(data["segments"]), 1)
        self.assertIsNone(data["segments"][0]["trackingStartDate"])
        self.assertEqual(data["segments"][0]["totalUsers"], 20)
        self.assertEqual(data["segments"][0]["periodSessions"], 15)


class BatchRunReportsTests(unittest.TestCase):
    def post(self, status_code: int = 200, payload: dict | None = None):
        response = mock.Mock(status_code=status_code, text="quota exhausted")
        response.json.return_value = payload or {}
        return mock.patch.object(write_user_metrics.SESSION, "post", return_value=response)

    def test_returns_rows_per_report_in_request_order(self) -> None:
        payload = {"reports": [{"rows": [{"n": 1}]}, {}]}
        with self.post(payload=payload) as post:
            rows = write_user_metrics.run_reports("token", "123", [{"a": 1}, {"b": 2}])
        self.assertEqual(rows, [[{"n": 1}], []])
        self.assertTrue(post.call_args.args[0].endswith("/properties/123:batchRunReports"))
        self.assertEqual(post.call_args.kwargs["json"], {"requests": [{"a": 1}, {"b": 2}]})

    def test_rejects_errors_and_incomplete_responses(self) -> None:
        for status_code, payload in [(429, {}), (200, {"reports": [{}]})]:
            with self.subTest(status_code=status_code), self.post(status_code, payload):
                with self.assertRaises(RuntimeError):
                    write_user_metrics.run_reports("token", "123", [{}, {}])

    def test_rejects_batches_the_api_would_refuse(self) -> None:
        with self.post() as post:
            for reports in [[], [{}] * (write_user_metrics.MAX_BATCH_REPORTS + 1)]:
                with self.assertRaises(ValueError):
                    write_user_metrics.run_reports("token", "123", reports)
        post.assert_not_called()

    def test_session_retries_rate_limits_and_server_errors(self) -> None:
        retry = write_user_metrics.SESSION.get_adapter("https://example.org").max_retries
        for status_code in (429, 500, 502, 503, 504):
            self.assertTrue(retry.is_retry("POST", status_code), status_code)
        self.assertFalse(retry.is_retry("POST", 400))


CATALOG = {"apps": [
    {"id": "spinalcordtoolbox", "path": "sct", "title": "Spinal Cord Toolbox", "users": 999},
    {"id": "deface", "path": "deface", "title": "Deface", "users": 999},
    {"id": "new-tool", "path": "new-tool", "title": "New tool", "users": 0},
]}


def matches(expression: dict, host: str, path: str) -> bool:
    if "orGroup" in expression:
        return any(matches(item, host, path) for item in expression["orGroup"]["expressions"])
    if "andGroup" in expression:
        return all(matches(item, host, path) for item in expression["andGroup"]["expressions"])
    rule = expression["filter"]
    value = {"hostName": host, "pagePath": path}[rule["fieldName"]]
    expected = rule["stringFilter"]["value"]
    if not rule["stringFilter"]["caseSensitive"]:
        value, expected = value.lower(), expected.lower()
    if rule["stringFilter"]["matchType"] == "EXACT":
        return value == expected
    if rule["stringFilter"]["matchType"] == "ENDS_WITH":
        return value.endswith(expected)
    assert rule["stringFilter"]["matchType"] == "BEGINS_WITH"
    return value.startswith(expected)


class WebappMetricsTests(unittest.TestCase):
    def load_catalog(self, catalog=CATALOG):
        with mock.patch.object(write_user_metrics.SESSION, "get") as get:
            get.return_value.json.return_value = catalog
            segments = write_user_metrics.load_webapp_segments()
        get.assert_called_once_with("https://webapps.neurodesk.org/analytics.json", timeout=60)
        return segments

    def test_catalog_includes_new_and_zero_usage_apps_with_canonical_ids(self):
        segments = self.load_catalog()
        self.assertEqual([s["id"] for s in segments], ["webapp-sct", "webapp-deface", "webapp-new-tool"])
        self.assertEqual(segments[0]["url"], "https://webapps.neurodesk.org/sct/")
        self.assertEqual(segments[0]["name"], "Spinal Cord Toolbox")

    def test_filter_matches_current_and_legacy_urls_without_neighbor_apps(self):
        for segment in self.load_catalog():
            slug = segment["id"].removeprefix("webapp-")
            expression = write_user_metrics.dimension_filter_for_segment(segment)
            for path in ["/" + slug, "/" + slug + "/", "/" + slug + "/results/index.html"]:
                self.assertTrue(matches(expression, "webapps.neurodesk.org", path))
                self.assertFalse(matches(expression, "unrelated.org", path))
            for path in ["/", "/" + slug + "-other/", "/other/" + slug]:
                self.assertFalse(matches(expression, "webapps.neurodesk.org", path))
            if slug == "sct":
                self.assertTrue(matches(expression, "sct.neurodesk.org", "/"))
                self.assertTrue(matches(expression, "sct.neurodesk.org", "/results"))
            self.assertEqual(write_user_metrics.public_segment_config(segment)["filters"], expression)

    def test_ga4_segment_filters_scope_edu_by_host_and_path_prefix(self) -> None:
        segments_by_id = {s["id"]: s for s in write_user_metrics.GA4_SEGMENTS}

        edu_filter = write_user_metrics.dimension_filter_for_segment(segments_by_id["neurodeskedu"])
        self.assertTrue(matches(edu_filter, "neurodesk.org", "/edu/"))
        self.assertTrue(matches(edu_filter, "NEURODESK.ORG", "/edu/workshops"))
        self.assertFalse(matches(edu_filter, "neurodesk.org", "/docs/"))
        self.assertFalse(matches(edu_filter, "play-america.neurodesk.org", "/edu/"))

        play_filter = write_user_metrics.dimension_filter_for_segment(segments_by_id["play-america"])
        self.assertTrue(matches(play_filter, "play-america.neurodesk.org", "/"))
        self.assertFalse(matches(play_filter, "play-europe.neurodesk.org", "/"))

    def test_site_totals_count_only_production_hosts(self):
        expression = write_user_metrics.production_hosts_filter()
        for host in ["neurodesk.org", "www.neurodesk.org", "webapps.neurodesk.org", "musclemap.neurodesk.org",
                     "play-europe.neurodesk.org", "play.neurodesk.cloud.edu.au", "neurodesk.github.io"]:
            self.assertTrue(matches(expression, host, "/"), host)
        for host in ["127.0.0.1", "localhost", "203.101.228.83", "someone.github.io",
                     "notneurodesk.org", "neurodesk.org.example.com"]:
            self.assertFalse(matches(expression, host, "/"), host)

    def test_invalid_catalog_fails_instead_of_publishing_partial_list(self):
        for catalog in [{}, {"apps": []}, {"apps": [None]}, {"apps": [{"title": "Tool", "path": "../tool"}]},
                        {"apps": [{"title": "Tool", "path": "/tool"}]},
                        {"apps": [{"title": "", "path": "tool"}]},
                        {"apps": [CATALOG["apps"][0], CATALOG["apps"][0]]}]:
            with self.subTest(catalog=catalog), self.assertRaises(ValueError):
                self.load_catalog(catalog)

    def test_main_queries_all_catalog_apps_and_uses_ga4_totals(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "metrics.json"
            args = SimpleNamespace(property_id="123", output=str(output), period_days=30, allow_missing_token=False)
            def report(body):
                expression = body.get("dimensionFilter")
                empty = expression and matches(expression, "webapps.neurodesk.org", "/new-tool/")
                if body.get("dimensions") or empty:
                    return []
                return [{"metricValues": [{"value": "42"}, {"value": "51"}, {"value": "67"}]}]
            with (mock.patch.dict(os.environ, {write_user_metrics.GA4_SERVICE_ACCOUNT_KEY_ENV: "{}"}),
                  mock.patch.object(write_user_metrics, "parse_args", return_value=args),
                  mock.patch.object(write_user_metrics, "get_access_token", return_value="token"),
                  mock.patch.object(write_user_metrics.SESSION, "get") as get,
                  mock.patch.object(write_user_metrics, "run_reports", side_effect=batched(report)) as run_reports):
                get.return_value.json.return_value = CATALOG
                self.assertEqual(write_user_metrics.main(), 0)
            get.assert_called_once()
            data = json.loads(output.read_text())
        # One batch for the site totals and one for each service.
        self.assertEqual(run_reports.call_count, 1 + len(data["segments"]))
        apps = [s for s in data["segments"] if s["id"].startswith("webapp-")]
        self.assertEqual([s["id"] for s in apps], ["webapp-sct", "webapp-deface", "webapp-new-tool"])
        self.assertEqual([s["totalUsers"] for s in apps], [42, 42, 0])
        self.assertEqual([s["periodUsers"] for s in apps], [42, 42, 0])

    def test_period_countries_use_production_hosts_and_period_window(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "metrics.json"
            args = SimpleNamespace(property_id="123", output=str(output), period_days=30, allow_missing_token=False)
            site_filter = write_user_metrics.production_hosts_filter()
            def report(body):
                start_date = body["dateRanges"][0]["startDate"]
                dimensions = [dimension["name"] for dimension in body.get("dimensions", [])]
                if dimensions != ["countryId", "country"] or body.get("dimensionFilter") != site_filter:
                    return []
                users = "12" if start_date == "30daysAgo" else "900"
                return [{"dimensionValues": [{"value": "AU"}, {"value": "Australia"}], "metricValues": [{"value": users}]}]
            with (mock.patch.dict(os.environ, {write_user_metrics.GA4_SERVICE_ACCOUNT_KEY_ENV: "{}"}),
                  mock.patch.object(write_user_metrics, "parse_args", return_value=args),
                  mock.patch.object(write_user_metrics, "get_access_token", return_value="token"),
                  mock.patch.object(write_user_metrics, "load_webapp_segments", return_value=[]),
                  mock.patch.object(write_user_metrics, "run_reports", side_effect=batched(report))):
                self.assertEqual(write_user_metrics.main(), 0)
            data = json.loads(output.read_text())
        self.assertEqual(data["periodCountries"], [{"code": "AU", "name": "Australia", "users": 12}])
        self.assertEqual(data["countries"], [{"code": "AU", "name": "Australia", "users": 900}])

    def test_placeholder_does_not_fetch_catalog(self):
        args = SimpleNamespace(property_id="", output="unused", period_days=30, allow_missing_token=True)
        with (mock.patch.dict(os.environ, {write_user_metrics.GA4_SERVICE_ACCOUNT_KEY_ENV: ""}),
              mock.patch.object(write_user_metrics, "parse_args", return_value=args),
              mock.patch.object(write_user_metrics, "write_json"),
              mock.patch.object(write_user_metrics.SESSION, "get") as get):
            self.assertEqual(write_user_metrics.main(), 0)
        get.assert_not_called()

    def test_catalog_fetch_failure_does_not_overwrite_metrics(self):
        args = SimpleNamespace(property_id="123", output="unused", period_days=30, allow_missing_token=False)
        with (mock.patch.dict(os.environ, {write_user_metrics.GA4_SERVICE_ACCOUNT_KEY_ENV: "{}"}),
              mock.patch.object(write_user_metrics, "parse_args", return_value=args),
              mock.patch.object(write_user_metrics.SESSION, "get", side_effect=write_user_metrics.requests.RequestException("offline")),
              mock.patch.object(write_user_metrics, "write_json") as write):
            self.assertEqual(write_user_metrics.main(), 1)
        write.assert_not_called()


    def test_validate_property_id_rejects_non_numeric_values(self) -> None:
        self.assertEqual(write_user_metrics.validate_property_id(" 123456 "), "123456")
        for bad in ["", "property", "../123", "123/other", "123?foo=bar"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                write_user_metrics.validate_property_id(bad)

    def test_main_rejects_non_numeric_property_id(self) -> None:
        args = SimpleNamespace(
            property_id="../evil",
            output="unused",
            period_days=30,
            allow_missing_token=False,
        )
        with (
            mock.patch.dict(os.environ, {write_user_metrics.GA4_SERVICE_ACCOUNT_KEY_ENV: "{}"}),
            mock.patch.object(write_user_metrics, "parse_args", return_value=args),
            mock.patch.object(write_user_metrics, "write_json") as write,
        ):
            self.assertEqual(write_user_metrics.main(), 1)
        write.assert_not_called()


if __name__ == "__main__":
    unittest.main()

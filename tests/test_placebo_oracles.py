import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flagspec.client.flagsmith_api import FlagsmithAdminClient
from flagspec.placebo.oracles import parse_flagsmith_results
from flagspec.placebo.runner import PlaceboRunner, _build_sdk_client


class ParseFlagsmithResultsTests(unittest.TestCase):
    def test_parses_nested_experiment_payload(self) -> None:
        results = {
            "results": {
                "payload": {
                    "metrics": [
                        {
                            "variants": {
                                "control": {"n": 57, "sum": 16.0},
                                "variant_b": {"n": 43, "sum": 8.0},
                            },
                            "inference": {"variant_b": None},
                        }
                    ],
                    "exposures_timeseries": {
                        "points": [
                            {
                                "new_identities": {
                                    "control": 57,
                                    "variant_b": 43,
                                }
                            }
                        ]
                    },
                }
            }
        }
        exposures = {
            "exposures": {
                "payload": {
                    "timeseries": {
                        "points": [
                            {
                                "new_identities": {
                                    "control": 57,
                                    "variant_b": 43,
                                }
                            }
                        ]
                    }
                }
            }
        }

        parsed = parse_flagsmith_results(results, exposures)

        self.assertEqual(
            parsed["variant_exposures"], {"control": 57, "variant_b": 43}
        )
        self.assertEqual(
            parsed["variant_conversions"], {"control": 16, "variant_b": 8}
        )

    def test_preserves_legacy_results_payload(self) -> None:
        parsed = parse_flagsmith_results(
            {
                "metrics": [
                    {
                        "variations": [
                            {
                                "variation_key": "variant_b",
                                "exposures": 12,
                                "conversions": 3,
                            }
                        ]
                    }
                ]
            },
            {"variations": [{"variation_key": "control", "exposures": 10}]},
        )

        self.assertEqual(
            parsed["variant_exposures"], {"control": 10, "variant_b": 12}
        )
        self.assertEqual(parsed["variant_conversions"], {"variant_b": 3})


class RefreshExperimentResultsTests(unittest.TestCase):
    def test_waits_until_results_and_exposures_are_refreshed(self) -> None:
        stale = {
            "results": {
                "refresh_requested_at": "2026-11-29T06:00:02Z",
                "as_of": "2026-11-29T06:00:01Z",
            }
        }
        fresh_results = {
            "results": {
                "refresh_requested_at": "2026-11-29T06:00:02Z",
                "as_of": "2026-11-29T06:00:03Z",
                "payload": {"metrics": []},
            }
        }
        stale_exposures = {
            "exposures": {
                "refresh_requested_at": "2026-11-29T06:00:02Z",
                "as_of": "2026-11-29T06:00:01Z",
            }
        }
        fresh_exposures = {
            "exposures": {
                "refresh_requested_at": "2026-11-29T06:00:02Z",
                "as_of": "2026-11-29T06:00:03Z",
                "payload": {"timeseries": {"points": []}},
            }
        }
        pending_results = {
            "results": {
                "refresh_requested_at": "2026-11-29T06:00:02Z",
                "as_of": "2026-11-29T06:00:03Z",
                "payload": None,
            }
        }
        pending_exposures = {
            "exposures": {
                "refresh_requested_at": "2026-11-29T06:00:02Z",
                "as_of": "2026-11-29T06:00:03Z",
                "payload": None,
            }
        }
        responses = {
            "results/": [
                {"detail": "Not found."},
                pending_results,
                stale,
                fresh_results,
            ],
            "exposures/": [
                {"detail": "Not found."},
                pending_exposures,
                stale_exposures,
                fresh_exposures,
            ],
        }
        admin = FlagsmithAdminClient("http://localhost/api/v1")

        def fake_req(method, path, *args, **kwargs):
            if method == "POST":
                return {}
            endpoint = "results/" if path.endswith("results/") else "exposures/"
            return responses[endpoint].pop(0)

        admin._req = fake_req
        with patch("flagspec.client.flagsmith_api.time.sleep") as sleep:
            results, exposures = admin.refresh_and_get_results("test-env", 1)

        self.assertEqual(results, fresh_results)
        self.assertEqual(exposures, fresh_exposures)
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual([call.args for call in sleep.call_args_list], [(1,), (1,), (1,)])
        admin.http.close()


class BuildSDKClientTests(unittest.TestCase):
    def test_configures_local_event_endpoint_and_buffer_by_scenario(self) -> None:
        for hold_buffer, expected_limit in ((False, 40), (True, 1000)):
            client = _build_sdk_client(
                "test-env",
                "http://localhost:8000/api/v1/",
                hold_buffer=hold_buffer,
            )
            try:
                self.assertEqual(
                    client._event_processor._batch_endpoint,
                    "http://localhost:8000/api/v1/events",
                )
                self.assertEqual(client._event_processor._max_buffer, expected_limit)
                self.assertEqual(client.request_timeout_seconds, 30)
            finally:
                client.close()


class PlaceboScenarioTests(unittest.TestCase):
    def _run_scenario(
        self,
        *,
        fault: str,
        value: str,
        planted_lift: float = 0.2,
        random_values: list[float] | None = None,
    ):
        admin = Mock()
        admin.ensure_multivariate_feature.return_value = {
            "id": 1,
            "multivariate_options": [],
        }
        admin.ensure_metric.return_value = {"id": 2}
        admin.create_and_start_experiment.return_value = {"id": 3}
        admin.refresh_and_get_results.return_value = ({}, {})

        client = Mock()
        client.get_experiment_flag.return_value = SimpleNamespace(value=value)
        rng = Mock()
        rng.random.side_effect = random_values or [0.1] * 10
        parsed = {
            "variant_exposures": {value: 2},
            "variant_conversions": {},
            "chance_to_win": {},
            "srm_p_value": None,
        }
        runner = PlaceboRunner(admin, 1, "test-env", "http://localhost/api/v1/")
        with (
            patch("flagspec.placebo.runner._build_sdk_client", return_value=client) as build_client,
            patch("flagspec.placebo.runner._deterministic_convert", return_value=True),
            patch("flagspec.placebo.runner.random.Random", return_value=rng),
            patch("flagspec.placebo.runner.parse_flagsmith_results", return_value=parsed),
            patch("flagspec.placebo.runner.time.sleep"),
        ):
            result = runner._run_synthetic_experiment(
                "test",
                fault=fault,
                users=2,
                base_rate=0.2,
                planted_lift=planted_lift,
            )
        return result, admin, client, build_client

    def test_crash_on_variant_counts_dropped_ground_truth_conversion(self) -> None:
        result, _, client, build_client = self._run_scenario(
            fault="crash_on_b", value="variant_b"
        )

        self.assertEqual(result.conservation.sent_conversions, 2)
        client.track_event.assert_not_called()
        build_client.assert_called_once_with(
            "test-env",
            "http://localhost/api/v1/",
            hold_buffer=False,
        )

    def test_unflushed_fault_uses_hold_buffer(self) -> None:
        _, _, client, build_client = self._run_scenario(
            fault="FS005_no_flush", value="control"
        )

        build_client.assert_called_once_with(
            "test-env",
            "http://localhost/api/v1/",
            hold_buffer=True,
        )
        client.flush_events.assert_not_called()
        client.close.assert_not_called()

    def test_aa_verdict_requires_conversion_conservation(self) -> None:
        result, _, _, _ = self._run_scenario(
            fault="none", value="control", planted_lift=0.0
        )

        self.assertEqual(result.conservation.conversion_conservation_pct, 0.0)
        self.assertFalse(result.verdict_ok)

    def test_identity_churn_uses_requested_churn_and_bot_rates(self) -> None:
        result, _, client, _ = self._run_scenario(
            fault="identity_churn",
            value="variant_b",
            random_values=[0.24, 0.39, 0.9, 0.9],
        )

        self.assertTrue(
            client.track_event.call_args_list[0].kwargs["identifier"].endswith(
                "_relogin"
            )
        )
        self.assertEqual(
            client.get_experiment_flag.call_args_list[1].kwargs["identifier"],
            "bot_0",
        )
        self.assertEqual(client.get_experiment_flag.call_count, 3)
        self.assertEqual(result.conservation.sent_exposures, 3)


if __name__ == "__main__":
    unittest.main()

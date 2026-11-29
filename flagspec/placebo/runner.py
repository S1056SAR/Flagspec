from __future__ import annotations

import hashlib
import inspect
import random
import time
from dataclasses import dataclass
from typing import Any

from flagsmith import Flagsmith

from flagspec.client.flagsmith_api import FlagsmithAdminClient
from .oracles import (
    ConservationResult,
    SRMOracleResult,
    evaluate_conservation,
    evaluate_srm,
    parse_flagsmith_results,
)


@dataclass
class ScenarioResult:
    name: str
    experiment_id: int
    planted_lift_pct: float
    fault_injected: str
    conservation: ConservationResult
    srm: SRMOracleResult
    variant_exposures: dict[str, int]
    variant_conversions: dict[str, int]
    chance_to_win: dict[str, float]
    verdict_ok: bool
    summary: str


def _flush_sdk(client: Flagsmith) -> None:
    """Safely flushes Flagsmith Python SDK buffered events."""
    for attr in ("flush_events", "flush"):
        fn = getattr(client, attr, None)
        if callable(fn):
            fn()
            break
    else:
        ep = getattr(client, "event_processor", None)
        if ep is not None and callable(getattr(ep, "flush", None)):
            ep.flush()

    close = getattr(client, "close", None)
    if callable(close):
        close()


def _deterministic_convert(user_id: str, rate: float) -> bool:
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    bucket = int(digest[:8], 16) / 0xFFFFFFFF
    return bucket < rate


def _build_sdk_client(
    env_key: str, sdk_api_url: str, hold_buffer: bool = False
) -> Flagsmith:
    events_base = sdk_api_url.rstrip("/").removesuffix("/v1")
    kwargs: dict[str, Any] = {
        "environment_key": env_key,
        "api_url": sdk_api_url,
        "enable_events": True,
    }
    signature = inspect.signature(Flagsmith.__init__)
    if "request_timeout_seconds" in signature.parameters:
        kwargs["request_timeout_seconds"] = 30
    if "events_api_url" in signature.parameters:
        kwargs["events_api_url"] = events_base
    if "event_processor_config" in signature.parameters:
        from flagsmith import EventProcessorConfig

        config_signature = inspect.signature(EventProcessorConfig.__init__)
        config_kwargs: dict[str, Any] = {}
        if "events_api_url" in config_signature.parameters:
            config_kwargs["events_api_url"] = events_base
        elif "events_api_url" not in signature.parameters:
            raise RuntimeError(
                "The installed Flagsmith SDK does not support a custom events API URL."
            )
        if "max_buffer_items" in config_signature.parameters:
            config_kwargs["max_buffer_items"] = 1000 if hold_buffer else 40
        for timeout_key in ("timeout", "request_timeout", "request_timeout_seconds"):
            if timeout_key in config_signature.parameters:
                config_kwargs[timeout_key] = 15
        if "flush_interval_seconds" in config_signature.parameters:
            # Defer event posts until the identity request loop is finished.
            config_kwargs["flush_interval_seconds"] = 300
        if config_kwargs:
            kwargs["event_processor_config"] = EventProcessorConfig(**config_kwargs)
    elif "events_api_url" not in signature.parameters:
        raise RuntimeError(
            "The installed Flagsmith SDK does not support a custom events API URL."
        )
    return Flagsmith(**kwargs)


class PlaceboRunner:
    """Jepsen-style fault-injection and statistical proof engine for Flagsmith."""

    def __init__(
        self,
        admin: FlagsmithAdminClient,
        project_id: int,
        env_key: str,
        sdk_api_url: str,
    ) -> None:
        self.admin = admin
        self.project_id = project_id
        self.env_key = env_key
        self.sdk_api_url = sdk_api_url

    def _run_synthetic_experiment(
        self,
        scenario_name: str,
        fault: str,
        users: int = 400,
        base_rate: float = 0.20,
        planted_lift: float = 0.05,
        seed: int = 42,
    ) -> ScenarioResult:
        rng = random.Random(seed)
        ts = int(time.time())
        slug = f"placebo_{scenario_name}_{ts}"
        event_name = f"{slug}_converted"

        feature = self.admin.ensure_multivariate_feature(
            self.project_id,
            name=slug,
            variants=[
                {"key": "variant_b", "value": "variant_b", "weight": 50},
            ],
        )
        metric = self.admin.ensure_metric(
            self.env_key,
            name=f"Metric {slug}",
            event_name=event_name,
        )
        exp = self.admin.create_and_start_experiment(
            env_key=self.env_key,
            feature_id=feature["id"],
            name=f"Placebo: {scenario_name} ({ts})",
            hypothesis=f"Jepsen verification under fault={fault}",
            metric_id=metric["id"],
            mv_options=feature.get("multivariate_options", []),
        )
        exp_id = exp["id"]

        client = _build_sdk_client(
            self.env_key,
            self.sdk_api_url,
            hold_buffer=fault in {"FS005_no_flush", "flush_drop"},
        )

        sent_exposures = 0
        sent_conversions = 0
        expected_b_rate = base_rate * (1.0 + planted_lift)

        for i in range(users):
            uid = f"{slug}_user_{i}"

            # Fault: FS003 reads non-experiment API -> 0 exposures
            if fault == "FS003_non_exp_call":
                flags = client.get_identity_flags(identifier=uid)
                val = str(flags.get_feature_value(slug) or "control")
            else:
                flag = client.get_experiment_flag(slug, identifier=uid)
                val = str(flag.value or "control")
                sent_exposures += 1

            is_b = val == "variant_b"
            rate = expected_b_rate if is_b else base_rate
            converted = _deterministic_convert(uid, rate)

            if not converted:
                continue

            # Apply fault injectors on conversion path
            if fault == "FS002_id_mismatch":
                client.track_event(event_name, identifier=f"session_hash_{i}")
                sent_conversions += 1
            elif fault == "FS004_event_case_mismatch":
                client.track_event(event_name.upper(), identifier=uid)
                sent_conversions += 1
            elif fault == "crash_on_b" and is_b and rng.random() < 0.45:
                # The conversion occurred, but the client crash prevented delivery.
                sent_conversions += 1
                continue
            elif fault == "identity_churn":
                churned_id = f"{uid}_relogin" if rng.random() < 0.25 else uid
                client.track_event(event_name, identifier=churned_id)
                sent_conversions += 1
                if is_b and rng.random() < 0.40:
                    # Bot/duplicate burst skewed to variant B
                    client.get_experiment_flag(slug, identifier=f"bot_{i}")
                    sent_exposures += 1
            else:
                client.track_event(event_name, identifier=uid)
                sent_conversions += 1

        # Fault FS005 / flush_drop: intentionally skip SDK flush!
        if fault not in {"FS005_no_flush", "flush_drop"}:
            _flush_sdk(client)

        # Wait briefly for Flagsmith async task processor / warehouse ingest
        time.sleep(2.0)
        results_json, exposures_json = self.admin.refresh_and_get_results(
            self.env_key, exp_id
        )
        parsed = parse_flagsmith_results(results_json, exposures_json)
        conservation = evaluate_conservation(sent_exposures, sent_conversions, parsed)
        srm = evaluate_srm(
            observed=parsed["variant_exposures"],
            expected_shares={"control": 50.0, "variant_b": 50.0},
            flagsmith_reported_srm=parsed["srm_p_value"],
        )

        # Determine whether Flagsmith preserved ground truth despite fault
        b_win = parsed["chance_to_win"].get("variant_b", 0.0)
        if planted_lift == 0.0:
            # A/A test must NOT claim >=95% winner and must conserve events
            verdict_ok = (
                (b_win < 0.95)
                and not srm.flagged
                and conservation.exposure_conservation_pct >= 95.0
                and conservation.conversion_conservation_pct >= 95.0
            )
        else:
            verdict_ok = (
                conservation.exposure_conservation_pct >= 95.0
                and conservation.conversion_conservation_pct >= 95.0
                and not srm.flagged
            )

        self.admin.complete_experiment(self.env_key, exp_id)
        summary = (
            f"exp={exp_id} | exp_cons={conservation.exposure_conservation_pct}% | "
            f"conv_cons={conservation.conversion_conservation_pct}% | "
            f"SRM_p={srm.p_value:.4g} (flagsmith={srm.flagsmith_reported_srm})"
        )
        return ScenarioResult(
            name=scenario_name,
            experiment_id=exp_id,
            planted_lift_pct=round(planted_lift * 100, 2),
            fault_injected=fault,
            conservation=conservation,
            srm=srm,
            variant_exposures=parsed["variant_exposures"],
            variant_conversions=parsed["variant_conversions"],
            chance_to_win=parsed["chance_to_win"],
            verdict_ok=verdict_ok,
            summary=summary,
        )

    def prove_rule(self, rule_id: str, users: int = 300) -> tuple[ScenarioResult, ScenarioResult]:
        fault_map = {
            "FS002": "FS002_id_mismatch",
            "FS003": "FS003_non_exp_call",
            "FS004": "FS004_event_case_mismatch",
            "FS005": "FS005_no_flush",
        }
        fault = fault_map.get(rule_id.upper(), "FS002_id_mismatch")
        broken = self._run_synthetic_experiment(
            scenario_name=f"prove_{rule_id.lower()}_broken",
            fault=fault,
            users=users,
            base_rate=0.25,
            planted_lift=0.20,  # +20% relative lift so small N is decisive when healthy
        )
        fixed = self._run_synthetic_experiment(
            scenario_name=f"prove_{rule_id.lower()}_fixed",
            fault="none",
            users=users,
            base_rate=0.25,
            planted_lift=0.20,
        )
        return broken, fixed

    def run_chaos_suite(self, users: int = 300) -> list[ScenarioResult]:
        return [
            self._run_synthetic_experiment(
                "aa_baseline", fault="none", users=users, base_rate=0.20, planted_lift=0.0
            ),
            self._run_synthetic_experiment(
                "crash_on_b", fault="crash_on_b", users=users, base_rate=0.20, planted_lift=0.20
            ),
            self._run_synthetic_experiment(
                "identity_churn_bot_skew",
                fault="identity_churn",
                users=users,
                base_rate=0.20,
                planted_lift=0.0,
            ),
            self._run_synthetic_experiment(
                "unflushed_exit",
                fault="flush_drop",
                users=min(users, 150),
                base_rate=0.20,
                planted_lift=0.20,
            ),
        ]

    def run_canary(self, users: int = 200) -> ScenarioResult:
        return self._run_synthetic_experiment(
            scenario_name="canary_aa",
            fault="none",
            users=users,
            base_rate=0.20,
            planted_lift=0.0,
            seed=int(time.time()),
        )
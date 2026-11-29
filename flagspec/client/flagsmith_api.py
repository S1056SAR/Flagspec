from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx


class FlagsmithAPIError(RuntimeError):
    pass


class FlagsmithAdminClient:
    """Thin client around Flagsmith Management + Experimentation REST APIs."""

    @staticmethod
    def _refresh_completed(data: dict[str, Any], envelope: str) -> bool:
        state = data.get(envelope, data)
        if not isinstance(state, dict):
            return True
        requested = state.get("refresh_requested_at")
        as_of = state.get("as_of")
        if "payload" in state and state["payload"] is None:
            return False
        if requested is None or as_of is None:
            if envelope == "results":
                return "detail" not in state and (
                    "payload" in state
                    or "metrics" in state
                    or isinstance(state.get("results"), list)
                )
            return "detail" not in state and any(
                key in state for key in ("payload", "variations", "results", "timeseries")
            )
        if "payload" not in state:
            content_keys = (
                ("metrics", "results", "exposures_timeseries")
                if envelope == "results"
                else ("variations", "results", "timeseries")
            )
            if not any(key in state for key in content_keys):
                return False
        if not isinstance(requested, str) or not isinstance(as_of, str):
            raise FlagsmithAPIError(
                f"Invalid {envelope} refresh timestamps in Flagsmith response."
            )
        try:
            requested_at = datetime.fromisoformat(requested.replace("Z", "+00:00"))
            refreshed_at = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
        except ValueError as exc:
            raise FlagsmithAPIError(
                f"Invalid {envelope} refresh timestamps in Flagsmith response."
            ) from exc
        if requested_at.tzinfo is None:
            requested_at = requested_at.replace(tzinfo=timezone.utc)
        if refreshed_at.tzinfo is None:
            refreshed_at = refreshed_at.replace(tzinfo=timezone.utc)
        return refreshed_at >= requested_at

    def __init__(self, api_url: str, token: str = "", timeout: float = 20.0) -> None:
        self.api_url = api_url.rstrip("/")
        self.base_root = self.api_url.removesuffix("/api/v1")
        self.token = token
        self.http = httpx.Client(timeout=timeout)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            scheme = "Api-Key" if self.token.startswith("fs_") else "Token"
            headers["Authorization"] = f"{scheme} {self.token}"
        return headers

    def _req(
        self,
        method: str,
        path: str,
        json_body: Any | None = None,
        allow_statuses: tuple[int, ...] = (200, 201, 202, 204),
    ) -> Any:
        url = path if path.startswith("http") else f"{self.api_url}/{path.lstrip('/')}"
        resp = self.http.request(method, url, headers=self._headers(), json=json_body)
        if resp.status_code not in allow_statuses:
            raise FlagsmithAPIError(
                f"{method} {url} failed ({resp.status_code}): {resp.text[:500]}"
            )
        if not resp.text.strip():
            return {}
        return resp.json()

    def wait_until_healthy(self, wait_seconds: int = 300) -> dict[str, Any]:
        deadline = time.time() + wait_seconds
        last_err = ""
        while time.time() < deadline:
            try:
                r = self.http.get(f"{self.base_root}/health/liveness/")
                if r.status_code == 200:
                    ver = self.http.get(f"{self.base_root}/version/")
                    return ver.json() if ver.status_code == 200 else {}
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
            time.sleep(3)
        raise FlagsmithAPIError(
            f"Flagsmith did not become healthy within {wait_seconds}s: {last_err}"
        )

    def bootstrap_local(
        self,
        email: str = "admin@flagspec.local",
        password: str = "FlagSpec!2026Secure",
        org_name: str = "FlagSpec Lab",
        project_name: str = "Placebo Checkout",
        env_name: str = "Development",
    ) -> dict[str, Any]:
        version_info = self.wait_until_healthy()
        has_users = (
            version_info.get("self_hosted_data", {}).get("has_users", False)
            if isinstance(version_info, dict)
            else False
        )

        if not has_users:
            auth = self._req(
                "POST",
                "/auth/users/",
                {
                    "email": email,
                    "password": password,
                    "re_password": password,
                    "first_name": "FlagSpec",
                    "last_name": "Admin",
                    "superuser": True,
                },
                allow_statuses=(200, 201, 400),
            )
            if "key" in auth:
                self.token = auth["key"]
        if not self.token:
            login = self._req(
                "POST", "/auth/login/", {"email": email, "password": password}
            )
            self.token = login["key"]

        orgs = self._req("GET", "/organisations/").get("results", [])
        org = next((o for o in orgs if o["name"] == org_name), None)
        if not org:
            org = self._req("POST", "/organisations/", {"name": org_name})
        org_id = org["id"]

        projects = self._req("GET", f"/projects/?organisation={org_id}")
        proj_list = projects.get("results", projects) if isinstance(projects, dict) else projects
        project = next((p for p in proj_list if p["name"] == project_name), None)
        if not project:
            project = self._req(
                "POST", "/projects/", {"name": project_name, "organisation": org_id}
            )
        project_id = project["id"]

        envs = self._req("GET", f"/environments/?project={project_id}")
        env_list = envs.get("results", envs) if isinstance(envs, dict) else envs
        env = next((e for e in env_list if e["name"] == env_name), None)
        if not env:
            env = self._req(
                "POST", "/environments/", {"name": env_name, "project": project_id}
            )
        env_key = env["api_key"]

        # Connect built-in Flagsmith Postgres database as experimentation warehouse
        conns = self._req(
            "GET",
            f"/environments/{env_key}/warehouse-connections/",
            allow_statuses=(200, 404),
        )
        conn_items = conns.get("results", conns) if isinstance(conns, dict) else conns
        if not conn_items:
            self._req(
                "POST",
                f"/environments/{env_key}/warehouse-connections/",
                {
                    "warehouse_type": "postgres",
                    "config": {"source": "flagsmith_database"},
                },
                allow_statuses=(200, 201, 400),
            )

        return {
            "token": self.token,
            "organisation_id": org_id,
            "project_id": project_id,
            "env_key": env_key,
            "experimentation_enabled": version_info.get("experimentation_enabled", True),
        }

    # ------------------------------------------------------------------
    # Features, Multivariate Options, Metrics & Experiments
    # ------------------------------------------------------------------
    def get_features(self, project_id: int) -> list[dict[str, Any]]:
        data = self._req("GET", f"/projects/{project_id}/features/?page_size=200")
        return data.get("results", data) if isinstance(data, dict) else data

    def get_mv_options(self, project_id: int, feature_id: int) -> list[dict[str, Any]]:
        data = self._req(
            "GET", f"/projects/{project_id}/features/{feature_id}/mv-options/"
        )
        return data.get("results", data) if isinstance(data, dict) else data

    def ensure_multivariate_feature(
        self,
        project_id: int,
        name: str,
        variants: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """
        Creates a multivariate feature and attaches keyed variations via /mv-options/.
        """
        existing = next((f for f in self.get_features(project_id) if f["name"] == name), None)
        if existing:
            existing["multivariate_options"] = self.get_mv_options(project_id, existing["id"])
            return existing

        feature = self._req(
            "POST",
            f"/projects/{project_id}/features/",
            {
                "name": name,
                "type": "MULTIVARIATE",
                "default_enabled": True,
                "initial_value": "control",
            },
        )
        fid = feature["id"]

        for v in variants:
            payload = {
                "feature": fid,
                "type": "unicode",
                "string_value": v["value"],
                "key": v["key"],
                "default_percentage_allocation": v.get("weight", 0),
            }
            opt = self._req("POST", f"/projects/{project_id}/features/{fid}/mv-options/", payload)
            if not opt.get("key"):
                opt_id = opt["id"]
                self._req(
                    "PUT",
                    f"/projects/{project_id}/features/{fid}/mv-options/{opt_id}/",
                    payload,
                )

        feature = self._req("GET", f"/projects/{project_id}/features/{fid}/")
        feature["multivariate_options"] = self.get_mv_options(project_id, fid)
        return feature

    def create_and_start_experiment(
        self,
        env_key: str,
        feature_id: int,
        name: str,
        hypothesis: str,
        metric_id: int,
        mv_options: list[dict[str, Any]] | None = None,
        variant_share: int = 50,
        rollout_percentage: int = 100,
    ) -> dict[str, Any]:
        mv_allocations = [
            {
                "multivariate_feature_option": opt["id"],
                "percentage_allocation": variant_share,
            }
            for opt in (mv_options or [])
        ]
        payload: dict[str, Any] = {
            "feature": feature_id,
            "name": name,
            "hypothesis": hypothesis,
            "metrics": [{"metric": metric_id, "expected_direction": "increase"}],
            "experiment_rollout": {
                "enabled": True,
                "rollout_percentage": rollout_percentage,
                "feature_state_value": {"type": "string", "value": "control"},
                "multivariate_feature_state_values": mv_allocations,
            },
        }
        try:
            exp = self._req("POST", f"/environments/{env_key}/experiments/", payload)
        except FlagsmithAPIError:
            # Fallback if rollout config differs on this minor Flagsmith build
            exp = self._req(
                "POST",
                f"/environments/{env_key}/experiments/",
                {
                    "feature": feature_id,
                    "name": name,
                    "hypothesis": hypothesis,
                    "metrics": [{"metric": metric_id, "expected_direction": "increase"}],
                },
            )
        exp_id = exp["id"]
        self._req(
            "POST",
            f"/environments/{env_key}/experiments/{exp_id}/start/",
            allow_statuses=(200, 201, 204),
        )
        return exp

    def list_metrics(self, env_key: str) -> list[dict[str, Any]]:
        data = self._req("GET", f"/environments/{env_key}/experiment-metrics/")
        return data.get("results", data) if isinstance(data, dict) else data

    def ensure_metric(
        self, env_key: str, name: str, event_name: str, direction: str = "up"
    ) -> dict[str, Any]:
        for m in self.list_metrics(env_key):
            defn = m.get("definition") or {}
            if defn.get("event") == event_name or m.get("name") == name:
                return m
        return self._req(
            "POST",
            f"/environments/{env_key}/experiment-metrics/",
            {
                "name": name,
                "aggregation": "occurrence",
                "direction": direction,
                "definition": {"version": 1, "event": event_name},
            },
        )

    def list_experiments(self, env_key: str) -> list[dict[str, Any]]:
        data = self._req("GET", f"/environments/{env_key}/experiments/")
        return data.get("results", data) if isinstance(data, dict) else data


    def refresh_and_get_results(
        self, env_key: str, exp_id: int
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        # Respect Flagsmith's 5-min/experiment rate limit gracefully (429 -> read cached results)
        self._req(
            "POST",
            f"/environments/{env_key}/experiments/{exp_id}/results/refresh/",
            allow_statuses=(200, 201, 202, 204, 429),
        )
        self._req(
            "POST",
            f"/environments/{env_key}/experiments/{exp_id}/exposures/refresh/",
            allow_statuses=(200, 201, 202, 204, 404, 429),
        )
        results_path = f"/environments/{env_key}/experiments/{exp_id}/results/"
        exposures_path = f"/environments/{env_key}/experiments/{exp_id}/exposures/"
        deadline = time.monotonic() + 30
        while True:
            results = self._req("GET", results_path, allow_statuses=(200, 404))
            exposures = self._req("GET", exposures_path, allow_statuses=(200, 404))
            if self._refresh_completed(results, "results") and self._refresh_completed(
                exposures, "exposures"
            ):
                return results, exposures
            if time.monotonic() >= deadline:
                raise FlagsmithAPIError(
                    f"Flagsmith results for experiment {exp_id} did not refresh "
                    "within 30 seconds."
                )
            time.sleep(1)

    def complete_experiment(self, env_key: str, exp_id: int) -> None:
        self._req(
            "POST",
            f"/environments/{env_key}/experiments/{exp_id}/complete/",
            allow_statuses=(200, 201, 204, 400),
        )

    def export_manifest(self, project_id: int, env_key: str, out_path: Path) -> dict[str, Any]:
        features = self.get_features(project_id)
        for f in features:
            if f.get("type") == "MULTIVARIATE":
                f["multivariate_options"] = self.get_mv_options(project_id, f["id"])
        manifest = {
            "project_id": project_id,
            "env_key": env_key,
            "features": features,
            "metrics": self.list_metrics(env_key),
            "experiments": self.list_experiments(env_key),
        }
        out_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return manifest
"""LaunchDarkly REST API client.

Shapes come from the OpenAPI spec at https://launchdarkly.com/docs/api/openapi.json (v2.0,
read 2026-11-19). Guarded rollouts use the Environment releases (beta) endpoints, which need
the ``LD-API-Version: beta`` header. Every call is logged as JSON with its response status.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx

log = logging.getLogger("stage.ld_api")

SEMANTIC_PATCH = "application/json; domain-model=launchdarkly.semanticpatch"

ROLL_BACK = "roll_back_all_phases_and_remove_pending_phases"
ROLL_FORWARD = "roll_forward_all_phases"
TERMINAL_STATUSES = {"completed", "reverted"}


class LDApiError(RuntimeError):
    def __init__(self, status: int, body: Any, method: str, path: str) -> None:
        super().__init__(f"{method} {path} -> {status}: {json.dumps(body)[:500]}")
        self.status = status
        self.body = body


def percent_steps(spec: str) -> list[dict[str, int]]:
    """Parse ``"10:60,25:60,50:120"`` (percent:seconds) into release steps."""
    steps: list[dict[str, int]] = []
    for part in spec.split(","):
        pct, secs = part.strip().split(":")
        allocation = int(round(float(pct) * 1000))
        if allocation > 50000:
            raise ValueError("a guarded release step cannot exceed 50%")
        steps.append({"allocation": allocation, "durationMillis": int(float(secs) * 1000)})
    return steps


def kind_clause(context_kind: str) -> dict[str, Any]:
    """The clause every release rule must carry so it only reaches the randomization unit."""
    return {"contextKind": context_kind, "attribute": "kind", "op": "in", "values": [context_kind]}


class LDApi:
    def __init__(
        self,
        token: str,
        project_key: str,
        env_key: str,
        base_url: str = "https://app.launchdarkly.com",
        timeout: float = 20.0,
    ) -> None:
        self.project = project_key
        self.env = env_key
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": token, "Content-Type": "application/json"},
            timeout=timeout,
        )

    # -- transport -------------------------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Any | None = None,
        params: dict[str, Any] | None = None,
        beta: bool = False,
        semantic_patch: bool = False,
        ok: tuple[int, ...] = (200, 201, 204),
        retries: int = 4,
    ) -> Any:
        headers: dict[str, str] = {}
        if beta:
            headers["LD-API-Version"] = "beta"
        if semantic_patch:
            headers["Content-Type"] = SEMANTIC_PATCH
        for attempt in range(retries + 1):
            resp = self._client.request(method, path, json=body, params=params, headers=headers)
            data: Any = None
            if resp.content:
                try:
                    data = resp.json()
                except ValueError:
                    data = resp.text
            log.info(
                json.dumps(
                    {
                        "ld_api": True,
                        "method": method,
                        "path": path,
                        "status": resp.status_code,
                        "attempt": attempt,
                    }
                )
            )
            if resp.status_code == 429 and attempt < retries:
                reset_ms = resp.headers.get("X-Ratelimit-Reset")
                wait = 1.0
                if reset_ms:
                    wait = max(0.2, int(reset_ms) / 1000.0 - time.time())
                time.sleep(min(wait, 10.0))
                continue
            if resp.status_code in ok:
                return data
            raise LDApiError(resp.status_code, data, method, path)
        raise LDApiError(429, data, method, path)

    # -- project ---------------------------------------------------------------------------

    def get_environment(self) -> dict[str, Any]:
        return self._request("GET", f"/api/v2/projects/{self.project}/environments/{self.env}")

    def list_context_kinds(self) -> list[dict[str, Any]]:
        data = self._request("GET", f"/api/v2/projects/{self.project}/context-kinds")
        return data.get("items", [])

    def put_context_kind(self, key: str, name: str, description: str = "") -> dict[str, Any]:
        return self._request(
            "PUT",
            f"/api/v2/projects/{self.project}/context-kinds/{key}",
            body={"name": name, "description": description},
        )

    # -- metrics ---------------------------------------------------------------------------

    def get_metric(self, key: str) -> dict[str, Any] | None:
        try:
            return self._request("GET", f"/api/v2/metrics/{self.project}/{key}")
        except LDApiError as exc:
            if exc.status == 404:
                return None
            raise

    def create_metric(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", f"/api/v2/metrics/{self.project}", body=body)

    def list_metrics(self, query: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if query:
            params["filter"] = f'query equals "{query}"'
        data = self._request("GET", f"/api/v2/metrics/{self.project}", params=params)
        return data.get("items", [])

    # -- flags -----------------------------------------------------------------------------

    def get_flag(self, flag_key: str) -> dict[str, Any]:
        return self._request(
            "GET", f"/api/v2/flags/{self.project}/{flag_key}", params={"env": self.env}
        )

    def create_flag(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", f"/api/v2/flags/{self.project}", body=body)

    def patch_flag(
        self, flag_key: str, instructions: list[dict[str, Any]], comment: str = ""
    ) -> dict[str, Any]:
        return self._request(
            "PATCH",
            f"/api/v2/flags/{self.project}/{flag_key}",
            body={"environmentKey": self.env, "instructions": instructions, "comment": comment},
            semantic_patch=True,
        )

    @staticmethod
    def variation_ids(flag: dict[str, Any]) -> dict[Any, str]:
        return {v["value"]: v["_id"] for v in flag["variations"]}

    def env_config(self, flag: dict[str, Any]) -> dict[str, Any]:
        return flag["environments"][self.env]

    def find_rule(self, flag: dict[str, Any], description: str) -> dict[str, Any] | None:
        for rule in self.env_config(flag).get("rules", []):
            if rule.get("description") == description:
                return rule
        return None

    # -- environment releases (beta) -------------------------------------------------------

    def _release_path(self, flag_key: str) -> str:
        return f"/api/v2/projects/{self.project}/flags/{flag_key}/environments/{self.env}/releases"

    def list_releases(self, flag_key: str, kind: str | None = None) -> list[dict[str, Any]]:
        params = {"filter": f"kind equals {kind}"} if kind else None
        data = self._request("GET", self._release_path(flag_key), params=params, beta=True)
        return data.get("items", [])

    def active_release(self, flag_key: str) -> dict[str, Any] | None:
        for rel in self.list_releases(flag_key):
            if rel.get("status") not in TERMINAL_STATUSES:
                return rel
        return None

    def start_release(self, flag_key: str, body: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", self._release_path(flag_key), body=body, beta=True, ok=(201,))

    def get_release(self, flag_key: str, release_id: str, expand_metrics: bool = False) -> dict:
        params = {"expand": "metrics"} if expand_metrics else None
        return self._request(
            "GET", f"{self._release_path(flag_key)}/{release_id}", params=params, beta=True
        )

    def stop_release(
        self, flag_key: str, release_id: str, resolution: str = ROLL_BACK, comment: str = ""
    ) -> dict[str, Any]:
        return self._request(
            "PUT",
            f"{self._release_path(flag_key)}/{release_id}/stop",
            body={"resolution": resolution, "comment": comment},
            beta=True,
        )

    def guarded_release_body(
        self,
        *,
        original_variation_id: str,
        target_variation_id: str,
        rule_id: str,
        steps: list[dict[str, int]],
        metric_keys: list[str],
        randomization_unit: str = "user",
        auto_rollback: bool = True,
        bypass_health_checks: list[str] | None = None,
        comment: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "originalVariationId": original_variation_id,
            "targetVariationId": target_variation_id,
            "randomizationUnit": randomization_unit,
            "phases": [{"ruleId": rule_id, "steps": steps}],
            "metrics": [{"metricKey": k, "autoRollback": auto_rollback} for k in metric_keys],
            "comment": comment,
        }
        if bypass_health_checks:
            body["bypassHealthChecks"] = bypass_health_checks
        return body

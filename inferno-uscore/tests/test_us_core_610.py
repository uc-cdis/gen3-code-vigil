"""
Inferno US Core v6.1.0 integration test for gen3-fhir-proxy.

Drives the Inferno server via its JSON REST API. gen3-fhir-proxy does not
support SMART App Launch, so only the "US Core FHIR API" group runs,
authenticated with a Gen3 access token.

Prerequisites: see conftest.py.

Run:
  cd inferno-uscore
  INFERNO_GEN3_NAMESPACE=gen3-ns INFERNO_GEN3_USERNAME=test pytest tests/test_us_core_610.py -v
"""

import json
import os
import time
from pathlib import Path
from typing import Optional

import httpx
import pytest

_REPO_ROOT = Path(__file__).parent.parent
_FHIR_ENDPOINT = os.environ.get(
    "INFERNO_FHIR_ENDPOINT", "http://host.docker.internal:8081/fhir"
)
_BASELINE_PATH = (
    _REPO_ROOT / "execution_scripts/gen3_fhir_proxy/gen3_fhir_proxy_610_expected.json"
)
_SUITE_ID = "us_core_v610"
_PRESET_ID = "us_core_v610_vs_gen3_fhir_proxy"
_FHIR_API_GROUP = "2"


# ── Inferno REST client ──────────────────────────────────────────────────────


class InfernoClient:
    def __init__(self, base_url: str) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=30)

    def create_session(self) -> str:
        resp = self._http.post(
            "/api/test_sessions",
            json={"test_suite_id": _SUITE_ID, "preset_id": _PRESET_ID},
        )
        resp.raise_for_status()
        return resp.json()["id"]

    def start_run(
        self,
        session_id: str,
        group_id: str,
        inputs: Optional[dict] = None,
    ) -> str:
        body: dict = {"test_session_id": session_id, "test_group_id": group_id}
        if inputs:
            body["inputs"] = [{"name": k, "value": v} for k, v in inputs.items()]
        resp = self._http.post("/api/test_runs", json=body)
        resp.raise_for_status()
        return resp.json()["id"]

    def get_last_run(self, session_id: str) -> dict:
        resp = self._http.get(f"/api/test_sessions/{session_id}/last_test_run")
        resp.raise_for_status()
        return resp.json()

    def get_session_results(self, session_id: str) -> list:
        resp = self._http.get(f"/api/test_sessions/{session_id}/results")
        resp.raise_for_status()
        return resp.json()


# ── Run driver ───────────────────────────────────────────────────────────────


def _run_until_done(
    client: InfernoClient,
    session_id: str,
    run_id: str,
    timeout_secs: int = 600,
) -> dict:
    """
    Poll a test run until 'done'.

    Uses run_id to skip stale last_test_run responses that still reflect a
    previous run before Inferno registers the new one.
    """
    deadline = time.monotonic() + timeout_secs
    run: dict = {}

    while time.monotonic() < deadline:
        run = client.get_last_run(session_id)

        # Inferno may briefly return the previous (done) run; wait for the new one
        if run.get("id") != run_id:
            time.sleep(1)
            continue

        status = run.get("status", "unknown")
        if status == "done":
            return run
        if status == "waiting":
            # Only SMART App Launch tests wait for a browser, and they are not run.
            raise RuntimeError(f"Run {run_id} is waiting for user input")

        # queued / running: keep waiting
        time.sleep(2)

    raise TimeoutError(
        f"Run {run_id} (group in session {session_id}) did not complete "
        f"within {timeout_secs}s — last status: {run.get('status')}"
    )


# ── Baseline comparison ──────────────────────────────────────────────────────


def _check_against_baseline(results: list, baseline_path: Path) -> list[str]:
    """Return a list of mismatch descriptions (empty = all pass)."""
    baseline = json.loads(baseline_path.read_text())

    def _key(entry: dict) -> Optional[str]:
        return (
            entry.get("test_id")
            or entry.get("test_group_id")
            or entry.get("test_suite_id")
        )

    baseline_map = {_key(e): e["result"] for e in baseline if _key(e)}
    actual_map = {_key(e): e.get("result", "unknown") for e in results if _key(e)}

    return [
        f"  {k}: expected={expected}, actual={actual_map.get(k, 'MISSING')}"
        for k, expected in baseline_map.items()
        if actual_map.get(k, "MISSING") != expected
    ]


# ── Test ─────────────────────────────────────────────────────────────────────


@pytest.mark.inferno_uscore
def test_us_core_610(inferno_url: str, access_token: str) -> None:
    """
    Run the Inferno US Core v6.1.0 "US Core FHIR API" group via the Inferno
    REST API and assert that every result matches the committed baseline.
    """
    client = InfernoClient(inferno_url)
    session_id = client.create_session()

    run_id = client.start_run(
        session_id,
        _FHIR_API_GROUP,
        inputs={
            "url": _FHIR_ENDPOINT,
            "smart_auth_info": {"access_token": access_token},
        },
    )
    _run_until_done(client, session_id, run_id, timeout_secs=3600)

    if _BASELINE_PATH.exists():
        results = client.get_session_results(session_id)
        mismatches = _check_against_baseline(results, _BASELINE_PATH)
        assert not mismatches, (
            f"Inferno US Core results differ from baseline "
            f"({len(mismatches)} mismatch(es)):\n" + "\n".join(mismatches)
        )

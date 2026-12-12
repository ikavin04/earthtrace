import json
import os
import tempfile
import unittest
from pathlib import Path

import httpx

from satellite.sandcovery_runner import (
    SandcoveryError,
    SandcoveryExecutionService,
    main as sandcovery_runner_main,
)
from satellite.sandcovery_workload import (
    main as sandcovery_workload_main,
    run_synthetic_workload,
)
from shared.contracts.phase5 import SandcoverySpendingPolicy


EXPECTED_OUTPUT = '{"project":"EarthTrace","sandbox_execution":"successful"}'
HARMLESS_PYTHON = (
    'python3 -c "print(bytes.fromhex('
    '\\"7b2270726f6a656374223a2245617274685472616365222c2273616e64626f785f657865637574696f6e223a227375636365737366756c227d\\").decode())"'
)

LIVE_TEST_FLAG = "RUN_SANDCOVERY_LIVE_TESTS"


def _live_sandcovery_skip_reason(environment: dict[str, str]) -> str | None:
    if environment.get(LIVE_TEST_FLAG) != "1":
        return f"Live Sandcovery test disabled; set {LIVE_TEST_FLAG}=1 to opt in."
    if not environment.get("SANDCOVERY_API_KEY", "").strip():
        return "Live Sandcovery test opted in, but SANDCOVERY_API_KEY is missing."
    return None


LIVE_TEST_SKIP_REASON = _live_sandcovery_skip_reason(os.environ)


class SandcoveryExecutionServiceTests(unittest.TestCase):
    def test_failed_command_is_cleaned_up_and_logged(self) -> None:
        requests: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.method == "POST" and request.url.path.endswith("/estimates"):
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "provider": "ec2",
                                "slug": "ec2/2x4",
                                "capacity": ["free"],
                                "hourly_micro_usd": 11727,
                                "ttl_micro_usd": 587,
                                "rate_card_version": "2026-12-03",
                            }
                        ]
                    },
                )
            if request.method == "POST" and request.url.path.endswith("/sandboxes"):
                return httpx.Response(
                    201,
                    json={"id": "sbx_test", "status": "creating", "provider": None, "slug": "ec2/2x4"},
                )
            if request.method == "GET":
                return httpx.Response(
                    200,
                    json={"id": "sbx_test", "status": "running", "provider": "ec2", "slug": "ec2/2x4"},
                )
            if request.method == "POST" and request.url.path.endswith("/exec"):
                return httpx.Response(200, json={"exit_code": 1, "stdout": "", "stderr": "expected failure"})
            if request.method == "DELETE":
                return httpx.Response(
                    200,
                    json={"id": "sbx_test", "status": "destroyed", "provider": "ec2", "slug": "ec2/2x4"},
                )
            self.fail(f"Unexpected request: {request.method} {request.url.path}")

        with tempfile.TemporaryDirectory() as temporary_directory:
            log_path = Path(temporary_directory) / "execution.jsonl"
            transport = httpx.MockTransport(respond)
            with SandcoveryExecutionService(
                api_key="test-key",
                transport=transport,
                execution_log_path=log_path,
                poll_interval_seconds=0,
            ) as service:
                self.assertEqual(service.spending_policy, SandcoverySpendingPolicy.FREE_ONLY)
                result = service.run("python -c 'raise SystemExit(1)'")

            self.assertEqual(result.status, "failed")
            self.assertEqual(result.exit_code, 1)
            self.assertEqual(result.cleanup_status, "succeeded")
            self.assertTrue(requests[0].url.path.endswith("/estimates"))
            self.assertTrue(requests[1].url.path.endswith("/sandboxes"))
            self.assertEqual(requests[-1].method, "DELETE")
            self.assertTrue(requests[1].headers.get("Idempotency-Key"))
            log_entry = json.loads(log_path.read_text(encoding="utf-8"))
            self.assertEqual(log_entry["sandbox_id"], "sbx_test")
            self.assertEqual(log_entry["provider"], "ec2")
            self.assertEqual(log_entry["exit_code"], 1)
            self.assertEqual(log_entry["execution_status"], "failed")
            self.assertEqual(log_entry["cleanup_status"], "succeeded")
            self.assertGreaterEqual(log_entry["duration_seconds"], 0)
            self.assertNotIn("test-key", log_path.read_text(encoding="utf-8"))

    def test_legacy_run_create_and_cli_block_unguarded_and_non_free_provisioning(self) -> None:
        create_bodies: list[dict[str, object]] = []
        estimate_state: dict[str, object] = {
            "status": 200,
            "json": {
                "data": [
                    {
                        "provider": "ec2",
                        "slug": "ec2/2x4",
                        "capacity": ["sandcovery"],
                        "hourly_micro_usd": 129200,
                        "ttl_micro_usd": 4307,
                        "rate_card_version": "2026-12-03",
                    }
                ]
            },
        }

        def guarded_handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST" and request.url.path.endswith("/estimates"):
                return httpx.Response(int(estimate_state["status"]), json=estimate_state["json"])
            if request.method == "POST" and request.url.path.endswith("/sandboxes"):
                body = json.loads(request.content.decode("utf-8"))
                create_bodies.append(body)
                return httpx.Response(
                    201,
                    json={"id": "sbx_pin", "status": "running", "provider": "ec2", "slug": body["slug"]},
                )
            if request.method == "POST" and request.url.path.endswith("/exec"):
                return httpx.Response(200, json={"exit_code": 0, "stdout": EXPECTED_OUTPUT, "stderr": ""})
            if request.method == "DELETE":
                return httpx.Response(200, json={"id": "sbx_pin", "status": "destroyed"})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "legacy-guard.jsonl"
            transport = httpx.MockTransport(guarded_handler)
            with SandcoveryExecutionService(
                api_key="test-key",
                transport=transport,
                execution_log_path=log_path,
                poll_interval_seconds=0,
            ) as service:
                self.assertEqual(service.spending_policy, SandcoverySpendingPolicy.FREE_ONLY)

                # Non-free, own, hybrid, empty, malformed, and failed /estimates all block POST /sandboxes.
                blocked_estimates = [
                    (200, {"data": [{"provider": "ec2", "slug": "ec2/2x4", "capacity": ["sandcovery"], "hourly_micro_usd": 129200, "ttl_micro_usd": 4307, "rate_card_version": "2026-12-03"}]}),
                    (200, {"data": [{"provider": "ec2", "slug": "ec2/2x4", "capacity": ["own"], "hourly_micro_usd": 129200, "ttl_micro_usd": 4307, "rate_card_version": "2026-12-03"}]}),
                    (200, {"data": [{"provider": "ec2", "slug": "ec2/2x4", "capacity": ["free", "sandcovery"], "hourly_micro_usd": 129200, "ttl_micro_usd": 4307, "rate_card_version": "2026-12-03"}]}),
                    (200, {"data": []}),
                    (503, {"error": "unavailable", "message": "Service unavailable"}),
                ]
                for status_code, payload in blocked_estimates:
                    estimate_state["status"] = status_code
                    estimate_state["json"] = payload
                    with self.assertRaises(SandcoveryError):
                        service.run(HARMLESS_PYTHON)
                    with self.assertRaises(SandcoveryError):
                        service.create_sandbox()
                    with self.assertRaises(SandcoveryError):
                        run_synthetic_workload(service)
                    self.assertEqual(create_bodies, [])

                # Direct PAID_EXPLICITLY_AUTHORIZED cannot bypass SandcoveryRemoteWorkloadService.
                with self.assertRaises(SandcoveryError):
                    service.create_sandbox(spending_policy=SandcoverySpendingPolicy.PAID_EXPLICITLY_AUTHORIZED)
                self.assertEqual(create_bodies, [])

                # Even invalid/fake preflight_decision objects cannot bypass validation.
                with self.assertRaises(TypeError):
                    service.create_sandbox(preflight_decision=object())  # type: ignore[arg-type]
                self.assertEqual(create_bodies, [])

                # When router slug resolves to free ec2/2x4, direct create_sandbox pins ec2/2x4.
                estimate_state["status"] = 200
                estimate_state["json"] = {
                    "data": [
                        {
                            "provider": "fly",
                            "slug": "fly/2x4",
                            "capacity": ["own"],
                            "hourly_micro_usd": 90000,
                            "ttl_micro_usd": 3000,
                            "rate_card_version": "2026-12-03",
                        },
                        {
                            "provider": "ec2",
                            "slug": "ec2/2x4",
                            "capacity": ["free"],
                            "hourly_micro_usd": 0,
                            "ttl_micro_usd": 0,
                            "rate_card_version": "2026-12-03",
                        },
                    ]
                }
                sbx = service.create_sandbox(slug="sandcovery/2x4")
                self.assertEqual(sbx.slug, "ec2/2x4")
                self.assertEqual(create_bodies[-1]["slug"], "ec2/2x4")

            with SandcoveryExecutionService(
                api_key="test-key",
                transport=transport,
                execution_log_path=log_path,
                spending_policy=SandcoverySpendingPolicy.PAID_EXPLICITLY_AUTHORIZED,
            ) as paid_runner:
                with self.assertRaises(SandcoveryError):
                    paid_runner.run(HARMLESS_PYTHON)
                with self.assertRaises(SandcoveryError):
                    run_synthetic_workload(paid_runner)

        # Unguarded legacy CLIs refuse execution without --execute (no network calls).
        self.assertEqual(sandcovery_runner_main([]), 2)
        self.assertEqual(sandcovery_workload_main([]), 2)

    @unittest.skipIf(LIVE_TEST_SKIP_REASON is not None, LIVE_TEST_SKIP_REASON or "Live Sandcovery test disabled.")
    def test_live_harmless_python_execution(self) -> None:
        with SandcoveryExecutionService() as service:
            result = service.run(HARMLESS_PYTHON)

        self.assertEqual(
            result.status,
            "succeeded",
            f"exit_code={result.exit_code}; stdout={result.stdout!r}; stderr={result.stderr!r}",
        )
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stdout.strip(), EXPECTED_OUTPUT)
        self.assertEqual(result.provider, "ec2")
        self.assertEqual(result.cleanup_status, "succeeded")


class SandcoveryLiveTestOptInTests(unittest.TestCase):
    def test_live_test_requires_explicit_opt_in(self) -> None:
        reason = _live_sandcovery_skip_reason({"SANDCOVERY_API_KEY": "test-placeholder"})
        self.assertIn(LIVE_TEST_FLAG, reason or "")
        self.assertIn("disabled", reason or "")

    def test_live_test_skips_when_opted_in_without_credentials(self) -> None:
        reason = _live_sandcovery_skip_reason({LIVE_TEST_FLAG: "1"})
        self.assertIn("SANDCOVERY_API_KEY is missing", reason or "")

    def test_live_test_runs_only_with_flag_and_credentials(self) -> None:
        reason = _live_sandcovery_skip_reason(
            {LIVE_TEST_FLAG: "1", "SANDCOVERY_API_KEY": "test-placeholder"}
        )
        self.assertIsNone(reason)


if __name__ == "__main__":
    unittest.main()

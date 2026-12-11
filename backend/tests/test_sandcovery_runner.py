import json
import os
import tempfile
import unittest
from pathlib import Path

import httpx

from satellite.sandcovery_runner import SandcoveryExecutionService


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
                result = service.run("python -c 'raise SystemExit(1)'")

            self.assertEqual(result.status, "failed")
            self.assertEqual(result.exit_code, 1)
            self.assertEqual(result.cleanup_status, "succeeded")
            self.assertEqual(requests[-1].method, "DELETE")
            self.assertTrue(requests[0].headers.get("Idempotency-Key"))
            log_entry = json.loads(log_path.read_text(encoding="utf-8"))
            self.assertEqual(log_entry["sandbox_id"], "sbx_test")
            self.assertEqual(log_entry["provider"], "ec2")
            self.assertEqual(log_entry["exit_code"], 1)
            self.assertEqual(log_entry["execution_status"], "failed")
            self.assertEqual(log_entry["cleanup_status"], "succeeded")
            self.assertGreaterEqual(log_entry["duration_seconds"], 0)
            self.assertNotIn("test-key", log_path.read_text(encoding="utf-8"))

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

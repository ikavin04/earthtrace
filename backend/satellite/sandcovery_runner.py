"""Reusable Sandcovery REST execution client."""

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

load_dotenv()

BASE_URL = "https://www.sandcovery.com/api/v1"
DEFAULT_SLUG = "ec2/2x4"
DEFAULT_TTL_SECONDS = 300
DEFAULT_EXECUTION_TIMEOUT_SECONDS = 120
DEFAULT_STATUS_TIMEOUT_SECONDS = 120
DEFAULT_REQUEST_TIMEOUT_SECONDS = 180
DEFAULT_POLL_INTERVAL_SECONDS = 2
DEFAULT_EXECUTION_LOG = Path(__file__).resolve().parents[1] / "logs" / "sandcovery-executions.jsonl"
_EXECUTION_LOG_LOCK = threading.Lock()


class SandcoveryError(RuntimeError):
    """Raised when a Sandcovery operation cannot complete."""


class SandcoveryAPIError(SandcoveryError):
    def __init__(self, status_code: int, error_code: str | None, message: str) -> None:
        self.status_code = status_code
        self.error_code = error_code
        super().__init__(f"Sandcovery returned HTTP {status_code} ({error_code or 'api_error'}): {message}")


@dataclass(frozen=True)
class Sandbox:
    sandbox_id: str
    status: str
    provider: str | None
    slug: str | None


@dataclass(frozen=True)
class ExecutionResult:
    sandbox_id: str
    provider: str | None
    status: str
    exit_code: int
    stdout: str
    stderr: str
    duration_seconds: float
    cleanup_status: str


class SandcoveryExecutionService:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        slug: str = DEFAULT_SLUG,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        execution_timeout_seconds: int = DEFAULT_EXECUTION_TIMEOUT_SECONDS,
        status_timeout_seconds: float = DEFAULT_STATUS_TIMEOUT_SECONDS,
        request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        execution_log_path: Path | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_key = api_key or os.getenv("SANDCOVERY_API_KEY")
        if not self._api_key:
            raise RuntimeError("Missing SANDCOVERY_API_KEY.")
        if ttl_seconds < 60:
            raise ValueError("ttl_seconds must be at least 60.")
        if execution_timeout_seconds <= 0 or status_timeout_seconds <= 0:
            raise ValueError("Execution and status timeouts must be positive.")
        if request_timeout_seconds <= 0 or poll_interval_seconds < 0:
            raise ValueError("Request timeout must be positive and poll interval cannot be negative.")

        self.slug = slug
        self.ttl_seconds = ttl_seconds
        self.execution_timeout_seconds = execution_timeout_seconds
        self.status_timeout_seconds = status_timeout_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.execution_log_path = execution_log_path or DEFAULT_EXECUTION_LOG
        self._client = httpx.Client(
            base_url=BASE_URL,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            timeout=httpx.Timeout(request_timeout_seconds),
            transport=transport,
        )

    def __enter__(self) -> "SandcoveryExecutionService":
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def create_sandbox(self) -> Sandbox:
        body = {"slug": self.slug, "ttl_seconds": self.ttl_seconds}
        idempotency_key = str(uuid.uuid4())
        response = self._request(
            "POST",
            "/sandboxes",
            json=body,
            headers={"Idempotency-Key": idempotency_key},
            retry_request_errors=True,
        )
        return self._parse_sandbox(response)

    def get_sandbox(self, sandbox_id: str) -> Sandbox:
        response = self._request("GET", f"/sandboxes/{sandbox_id}")
        return self._parse_sandbox(response)

    def wait_until_running(self, sandbox_id: str) -> Sandbox:
        deadline = time.monotonic() + self.status_timeout_seconds
        while True:
            sandbox = self.get_sandbox(sandbox_id)
            if sandbox.status == "running":
                return sandbox
            if sandbox.status != "creating":
                raise SandcoveryError(
                    f"Sandbox {sandbox_id} entered status {sandbox.status!r} before execution."
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Sandbox {sandbox_id} did not become running in time.")
            time.sleep(min(self.poll_interval_seconds, remaining))

    def execute_command(self, sandbox_id: str, command: str) -> dict[str, Any]:
        if not command.strip():
            raise ValueError("command must not be empty.")
        response = self._request(
            "POST",
            f"/sandboxes/{sandbox_id}/exec",
            json={
                "command": command,
                "timeout_seconds": self.execution_timeout_seconds,
            },
        )
        exit_code = response.get("exit_code")
        stdout = response.get("stdout")
        stderr = response.get("stderr")
        if not isinstance(exit_code, int) or not isinstance(stdout, str) or not isinstance(stderr, str):
            raise SandcoveryError("Sandcovery returned an invalid command result.")
        return {"exit_code": exit_code, "stdout": stdout, "stderr": stderr}

    def destroy_sandbox(self, sandbox_id: str) -> Sandbox:
        response = self._request("DELETE", f"/sandboxes/{sandbox_id}", json={})
        return self._parse_sandbox(response)

    def run(self, command: str) -> ExecutionResult:
        started_at = time.monotonic()
        sandbox_id: str | None = None
        provider: str | None = None
        exit_code: int | None = None
        result: ExecutionResult | None = None
        execution_status = "error"
        cleanup_status = "not_needed"
        execution_error: Exception | None = None
        cleanup_error: Exception | None = None
        log_error: Exception | None = None

        try:
            sandbox = self.create_sandbox()
            sandbox_id = sandbox.sandbox_id
            provider = sandbox.provider
            sandbox = self.wait_until_running(sandbox_id)
            provider = sandbox.provider or provider
            command_result = self.execute_command(sandbox_id, command)
            exit_code = command_result["exit_code"]
            execution_status = "succeeded" if exit_code == 0 else "failed"
            result = ExecutionResult(
                sandbox_id=sandbox_id,
                provider=provider,
                status=execution_status,
                exit_code=command_result["exit_code"],
                stdout=command_result["stdout"],
                stderr=command_result["stderr"],
                duration_seconds=0.0,
                cleanup_status="pending",
            )
        except Exception as exc:
            execution_error = exc
        finally:
            if sandbox_id is not None:
                cleanup_status = "failed"
                try:
                    self.destroy_sandbox(sandbox_id)
                    cleanup_status = "succeeded"
                except Exception as exc:
                    cleanup_error = exc

            duration_seconds = time.monotonic() - started_at
            if result is not None:
                result = ExecutionResult(
                    sandbox_id=result.sandbox_id,
                    provider=result.provider,
                    status=result.status,
                    exit_code=result.exit_code,
                    stdout=result.stdout,
                    stderr=result.stderr,
                    duration_seconds=duration_seconds,
                    cleanup_status=cleanup_status,
                )
            try:
                self._write_execution_log(
                    sandbox_id=sandbox_id,
                    provider=provider,
                    exit_code=exit_code,
                    execution_status=execution_status,
                    cleanup_status=cleanup_status,
                    duration_seconds=duration_seconds,
                )
            except OSError as exc:
                log_error = exc

        if execution_error is not None:
            if cleanup_error is not None:
                raise SandcoveryError(
                    f"Execution failed ({execution_error}); sandbox cleanup also failed ({cleanup_error})."
                ) from execution_error
            if log_error is not None:
                raise SandcoveryError(f"Execution failed and its execution log could not be written.") from execution_error
            raise execution_error
        if cleanup_error is not None:
            raise SandcoveryError(f"Sandbox execution finished, but cleanup failed ({cleanup_error}).") from cleanup_error
        if log_error is not None:
            raise SandcoveryError("Sandbox execution finished, but its execution log could not be written.") from log_error
        if result is None:
            raise SandcoveryError("Sandbox execution did not produce a result.")
        return result

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        retry_request_errors: bool = False,
    ) -> dict[str, Any]:
        attempts = 2 if retry_request_errors else 1
        for attempt in range(attempts):
            try:
                response = self._client.request(method, path, json=json, headers=headers)
                break
            except httpx.RequestError as exc:
                if attempt + 1 < attempts:
                    continue
                raise SandcoveryError(
                    f"Sandcovery {method} request failed ({type(exc).__name__})."
                ) from exc

        if response.is_error:
            try:
                error_body = response.json()
            except ValueError:
                error_body = {}
            error_code = error_body.get("error") if isinstance(error_body, dict) else None
            message = error_body.get("message", "The request was rejected.") if isinstance(error_body, dict) else "The request was rejected."
            safe_message = str(message).replace(self._api_key, "[REDACTED]")
            raise SandcoveryAPIError(response.status_code, error_code, safe_message)

        try:
            payload = response.json()
        except ValueError as exc:
            raise SandcoveryError("Sandcovery returned a non-JSON response.") from exc
        if not isinstance(payload, dict):
            raise SandcoveryError("Sandcovery returned an invalid response.")
        return payload

    @staticmethod
    def _parse_sandbox(payload: dict[str, Any]) -> Sandbox:
        sandbox_id = payload.get("id")
        status = payload.get("status")
        provider = payload.get("provider")
        slug = payload.get("slug")
        if not isinstance(sandbox_id, str) or not isinstance(status, str):
            raise SandcoveryError("Sandcovery returned an invalid sandbox response.")
        if provider is not None and not isinstance(provider, str):
            raise SandcoveryError("Sandcovery returned an invalid sandbox provider.")
        if slug is not None and not isinstance(slug, str):
            raise SandcoveryError("Sandcovery returned an invalid sandbox slug.")
        return Sandbox(sandbox_id, status, provider, slug)

    def _write_execution_log(
        self,
        *,
        sandbox_id: str | None,
        provider: str | None,
        exit_code: int | None,
        execution_status: str,
        cleanup_status: str,
        duration_seconds: float,
    ) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "sandbox_id": sandbox_id,
            "provider": provider,
            "exit_code": exit_code,
            "execution_status": execution_status,
            "cleanup_status": cleanup_status,
            "duration_seconds": round(duration_seconds, 3),
        }
        log_path = Path(self.execution_log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with _EXECUTION_LOG_LOCK:
            with log_path.open("a", encoding="utf-8") as log_file:
                log_file.write(json.dumps(entry, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    harmless_python = 'python3 -c "print(bytes.fromhex(\\"7b2270726f6a656374223a2245617274685472616365222c2273616e64626f785f657865637574696f6e223a227375636365737366756c227d\\").decode())"'
    with SandcoveryExecutionService() as service:
        execution = service.run(harmless_python)
    print(json.dumps(execution.__dict__, separators=(",", ":")))

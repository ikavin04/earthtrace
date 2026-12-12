"""Reusable Sandcovery REST execution client."""

import argparse
import json
import os
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
from dotenv import load_dotenv

from shared.contracts.phase5 import (
    SandcoveryCapacityType,
    SandcoveryEstimateCandidate,
    SandcoveryPreflightDecision,
    SandcoverySpendingPolicy,
)

load_dotenv()

BASE_URL = "https://www.sandcovery.com/api/v1"
DEFAULT_SLUG = "ec2/2x4"
DEFAULT_TTL_SECONDS = 300
DEFAULT_EXECUTION_TIMEOUT_SECONDS = 120
DEFAULT_STATUS_TIMEOUT_SECONDS = 120
DEFAULT_REQUEST_TIMEOUT_SECONDS = 180
DEFAULT_POLL_INTERVAL_SECONDS = 2
DEFAULT_EXECUTION_LOG = Path(__file__).resolve().parents[1] / "logs" / "sandcovery-executions.jsonl"
MAX_DIRECT_FILE_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MiB documented Sandcovery PUT cap
_EXECUTION_LOG_LOCK = threading.Lock()


def validate_sandbox_file_path(path: str) -> str:
    """Validate and normalize an explicit remote POSIX path inside /workspace."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Remote sandbox file path must not be empty.")
    if "\x00" in path or "\\" in path:
        raise ValueError("Remote sandbox file path contains forbidden characters.")
    if any(part == ".." for part in path.split("/")):
        raise ValueError("Remote sandbox file path must not contain '..' traversal segments.")
    posix = PurePosixPath(path)
    if not posix.is_absolute():
        raise ValueError("Remote sandbox file path must be absolute POSIX path under /workspace.")
    normalized = posix.as_posix()
    if normalized != "/workspace" and not normalized.startswith("/workspace/"):
        raise ValueError("Remote sandbox file path must reside under /workspace.")
    return normalized


class SandcoveryError(RuntimeError):
    """Raised when a Sandcovery operation cannot complete."""


class SandcoveryAPIError(SandcoveryError):
    def __init__(
        self,
        status_code: int,
        error_code: str | None,
        message: str,
        *,
        retry_after_seconds: float | None = None,
    ) -> None:
        self.status_code = status_code
        self.error_code = error_code
        self.retry_after_seconds = retry_after_seconds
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
        spending_policy: SandcoverySpendingPolicy | str = SandcoverySpendingPolicy.FREE_ONLY,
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
        resolved_policy = (
            spending_policy
            if isinstance(spending_policy, SandcoverySpendingPolicy)
            else SandcoverySpendingPolicy(spending_policy)
        )

        self.slug = slug
        self.ttl_seconds = ttl_seconds
        self.execution_timeout_seconds = execution_timeout_seconds
        self.status_timeout_seconds = status_timeout_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.spending_policy = resolved_policy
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

    @staticmethod
    def _is_concrete_runtime_slug(slug: str) -> bool:
        stripped = slug.strip()
        if not stripped or "/" not in stripped or ":" in stripped:
            return False
        provider_part, size_part = stripped.split("/", 1)
        if not provider_part or provider_part.lower() == "sandcovery" or not size_part:
            return False
        if "x" in size_part:
            vcpu_part, mem_part = size_part.split("x", 1)
            if vcpu_part.lower() == "n" or mem_part.lower() == "n":
                return False
        return True

    @staticmethod
    def _candidate_matches_requested_slug(candidate: SandcoveryEstimateCandidate, requested_slug: str) -> bool:
        base_slug = requested_slug.split(":", 1)[0].strip()
        if "/" not in base_slug or "/" not in candidate.slug:
            return False
        req_provider, req_size = base_slug.split("/", 1)
        cand_provider, cand_size = candidate.slug.split("/", 1)
        if candidate.provider.lower() != cand_provider.lower():
            return False
        if req_provider.lower() != "sandcovery" and candidate.provider.lower() != req_provider.lower():
            return False
        if "x" not in req_size or "x" not in cand_size:
            return cand_size == req_size
        req_vcpu, req_mem = req_size.split("x", 1)
        cand_vcpu, cand_mem = cand_size.split("x", 1)
        if req_vcpu != "n" and cand_vcpu != req_vcpu:
            return False
        if req_mem != "n":
            try:
                if abs(float(cand_mem) - float(req_mem)) > 1e-6:
                    return False
            except ValueError:
                return cand_mem == req_mem
        return True

    def _enforce_direct_spending_policy(
        self,
        requested_slug: str,
        policy: SandcoverySpendingPolicy,
    ) -> str:
        """Enforce FREE_ONLY/PAID_DISABLED preflight via /estimates for direct runner calls."""
        if policy == SandcoverySpendingPolicy.PAID_EXPLICITLY_AUTHORIZED:
            raise SandcoveryError(
                "PAID_EXPLICITLY_AUTHORIZED cannot be invoked directly on SandcoveryExecutionService; "
                "use SandcoveryRemoteWorkloadService with backend-verified human approval."
            )
        try:
            estimate_payload = self.estimate_cost(slug=requested_slug, ttl_seconds=self.ttl_seconds)
        except Exception as exc:
            raise SandcoveryError(
                f"Preflight /estimates check failed under {policy.value}; sandbox creation aborted: {exc}"
            ) from exc

        raw_data = estimate_payload.get("data") if isinstance(estimate_payload, dict) else None
        if not isinstance(raw_data, list) or not raw_data:
            raise SandcoveryError(
                "Sandcovery /estimates returned missing or empty candidate data; sandbox creation aborted."
            )
        candidates: list[SandcoveryEstimateCandidate] = []
        for entry in raw_data:
            if not isinstance(entry, dict):
                raise SandcoveryError("Sandcovery /estimates candidate must be an object.")
            try:
                candidates.append(SandcoveryEstimateCandidate.model_validate(entry))
            except Exception as exc:
                raise SandcoveryError(f"Sandcovery /estimates returned invalid candidate metadata: {exc}") from exc

        compatible = [
            c
            for c in candidates
            if self._candidate_matches_requested_slug(c, requested_slug)
            and self._is_concrete_runtime_slug(c.slug)
        ]
        if not compatible:
            raise SandcoveryError(
                f"No concrete Sandcovery estimate candidate matches requested runtime '{requested_slug}'."
            )

        seen_keys: set[tuple[str, str]] = set()
        for c in compatible:
            key = (c.provider.lower(), c.slug.lower())
            if key in seen_keys:
                raise SandcoveryError(f"Conflicting duplicate estimate entries returned for '{c.slug}'.")
            seen_keys.add(key)

        pure_free = [c for c in compatible if c.capacity == (SandcoveryCapacityType.FREE,)]
        if not pure_free:
            observed = sorted({cap.value for c in compatible for cap in c.capacity})
            raise SandcoveryError(
                f"Spending policy {policy.value} rejected sandbox creation for '{requested_slug}': "
                f"observed capacity {observed}, verified pure ['free'] capacity is required."
            )
        chosen = sorted(
            pure_free,
            key=lambda c: (c.ttl_micro_usd, c.hourly_micro_usd, c.provider.lower(), c.slug),
        )[0]
        return chosen.slug

    def create_sandbox(
        self,
        *,
        slug: str | None = None,
        idempotency_key: str | None = None,
        spending_policy: SandcoverySpendingPolicy | str | None = None,
        preflight_decision: SandcoveryPreflightDecision | None = None,
    ) -> Sandbox:
        requested_slug = (slug or self.slug).strip()
        if not requested_slug:
            raise ValueError("slug must not be empty.")
        active_policy = (
            self.spending_policy
            if spending_policy is None
            else (
                spending_policy
                if isinstance(spending_policy, SandcoverySpendingPolicy)
                else SandcoverySpendingPolicy(spending_policy)
            )
        )
        if preflight_decision is not None:
            if not isinstance(preflight_decision, SandcoveryPreflightDecision):
                raise TypeError("preflight_decision must be a validated SandcoveryPreflightDecision.")
            if preflight_decision.spending_policy != active_policy:
                raise SandcoveryError(
                    f"Preflight policy ({preflight_decision.spending_policy.value}) "
                    f"does not match requested policy ({active_policy.value})."
                )
            if preflight_decision.selected_slug.lower() != requested_slug.lower():
                raise SandcoveryError(
                    f"Provisioning slug '{requested_slug}' does not match preflight-selected "
                    f"runtime '{preflight_decision.selected_slug}'."
                )
            if active_policy in {
                SandcoverySpendingPolicy.FREE_ONLY,
                SandcoverySpendingPolicy.PAID_DISABLED,
            } and preflight_decision.selected_capacity != (SandcoveryCapacityType.FREE,):
                raise SandcoveryError(
                    f"Spending policy {active_policy.value} requires pure ['free'] preflight capacity."
                )
            resolved_slug = preflight_decision.selected_slug
        else:
            resolved_slug = self._enforce_direct_spending_policy(requested_slug, active_policy)

        body = {"slug": resolved_slug, "ttl_seconds": self.ttl_seconds}
        resolved_key = (idempotency_key or str(uuid.uuid4())).strip()
        if not resolved_key or len(resolved_key) > 255:
            raise ValueError("Idempotency-Key must be 1..255 characters.")
        response = self._request(
            "POST",
            "/sandboxes",
            json=body,
            headers={"Idempotency-Key": resolved_key},
            retry_request_errors=idempotency_key is None,
        )
        return self._parse_sandbox(response)

    def estimate_cost(self, *, slug: str | None = None, ttl_seconds: int | None = None) -> dict[str, Any]:
        """Query Sandcovery cost ceilings before creating a sandbox."""
        body: dict[str, Any] = {
            "slug": slug or self.slug,
            "ttl_seconds": ttl_seconds if ttl_seconds is not None else self.ttl_seconds,
        }
        return self._request("POST", "/estimates", json=body)

    def list_usable_keys(self) -> dict[str, Any]:
        """Inspect usable API keys and their spend/TTL/concurrency limits."""
        return self._request("GET", "/usable-keys")

    def list_files(self, sandbox_id: str, path: str = "/workspace") -> list[dict[str, Any]]:
        """List files at a validated path inside a running sandbox."""
        normalized = validate_sandbox_file_path(path)
        payload = self._request("GET", f"/sandboxes/{sandbox_id}/files", params={"path": normalized})
        entries = payload.get("entries")
        if not isinstance(entries, list):
            raise SandcoveryError("Sandcovery returned an invalid file list response.")
        return [item for item in entries if isinstance(item, dict)]

    def upload_file(
        self,
        sandbox_id: str,
        remote_path: str,
        content: bytes,
        *,
        max_bytes: int = MAX_DIRECT_FILE_UPLOAD_BYTES,
    ) -> dict[str, Any]:
        """Upload bounded bytes to PUT /sandboxes/{id}/files/content with Content-Length."""
        normalized = validate_sandbox_file_path(remote_path)
        if not isinstance(content, (bytes, bytearray)):
            raise TypeError("content must be bytes.")
        raw = bytes(content)
        cap = min(max_bytes, MAX_DIRECT_FILE_UPLOAD_BYTES)
        if len(raw) == 0:
            raise ValueError("Uploaded file content must not be empty.")
        if len(raw) > cap:
            raise ValueError(f"Uploaded file ({len(raw)} bytes) exceeds max limit ({cap} bytes).")
        response = self._raw_request(
            "PUT",
            f"/sandboxes/{sandbox_id}/files/content",
            params={"path": normalized},
            content=raw,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Length": str(len(raw)),
            },
        )
        if not response.content:
            return {"path": normalized, "size_bytes": len(raw)}
        try:
            payload = response.json()
        except ValueError:
            return {"path": normalized, "size_bytes": len(raw)}
        return payload if isinstance(payload, dict) else {"path": normalized, "size_bytes": len(raw)}

    def download_file(
        self,
        sandbox_id: str,
        remote_path: str,
        *,
        max_bytes: int = MAX_DIRECT_FILE_UPLOAD_BYTES,
    ) -> bytes:
        """Download bounded file bytes from GET /sandboxes/{id}/files/content."""
        normalized = validate_sandbox_file_path(remote_path)
        if max_bytes <= 0 or max_bytes > MAX_DIRECT_FILE_UPLOAD_BYTES:
            raise ValueError("max_bytes must be between 1 and 100 MiB.")
        response = self._raw_request(
            "GET",
            f"/sandboxes/{sandbox_id}/files/content",
            params={"path": normalized},
        )
        content_length_raw = response.headers.get("content-length")
        if content_length_raw is not None:
            try:
                if int(content_length_raw) > max_bytes:
                    raise SandcoveryError(
                        f"Remote file Content-Length exceeds limit ({max_bytes} bytes)."
                    )
            except ValueError:
                pass
        if len(response.content) > max_bytes:
            raise SandcoveryError(
                f"Downloaded remote file ({len(response.content)} bytes) exceeds limit ({max_bytes} bytes)."
            )
        return response.content

    def delete_file(self, sandbox_id: str, remote_path: str) -> None:
        """Delete a file inside a running sandbox using DELETE /sandboxes/{id}/files/content."""
        normalized = validate_sandbox_file_path(remote_path)
        self._raw_request(
            "DELETE",
            f"/sandboxes/{sandbox_id}/files/content",
            params={"path": normalized},
            json={},
        )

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

    def _raw_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
        retry_request_errors: bool = False,
    ) -> httpx.Response:
        attempts = 2 if retry_request_errors else 1
        for attempt in range(attempts):
            try:
                response = self._client.request(
                    method,
                    path,
                    params=params,
                    json=json,
                    content=content,
                    headers=headers,
                )
                break
            except httpx.TimeoutException as exc:
                if attempt + 1 < attempts:
                    continue
                raise SandcoveryError(
                    f"Sandcovery {method} request timed out ({type(exc).__name__})."
                ) from exc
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
            retry_after_header = response.headers.get("retry-after")
            retry_after: float | None = None
            if retry_after_header:
                try:
                    parsed = float(retry_after_header.strip())
                    if parsed >= 0:
                        retry_after = parsed
                except ValueError:
                    retry_after = None
            elif response.status_code == 429 and error_code == "rate_limited":
                retry_after = 60.0
            raise SandcoveryAPIError(
                response.status_code,
                error_code,
                safe_message,
                retry_after_seconds=retry_after,
            )
        return response

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        retry_request_errors: bool = False,
    ) -> dict[str, Any]:
        response = self._raw_request(
            method,
            path,
            params=params,
            json=json,
            headers=headers,
            retry_request_errors=retry_request_errors,
        )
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Guarded FREE_ONLY Sandcovery runner CLI.")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Explicitly opt in to live FREE_ONLY Sandcovery execution (fails closed unless verified free capacity exists).",
    )
    args = parser.parse_args(argv)
    if not args.execute:
        print(
            "Refusing unguarded Sandcovery CLI execution without explicit --execute opt-in; "
            "no /estimates or /sandboxes requests were made.",
            file=sys.stderr,
        )
        return 2

    harmless_python = 'python3 -c "print(bytes.fromhex(\\"7b2270726f6a656374223a2245617274685472616365222c2273616e64626f785f657865637574696f6e223a227375636365737366756c227d\\").decode())"'
    with SandcoveryExecutionService(spending_policy=SandcoverySpendingPolicy.FREE_ONLY) as service:
        execution = service.run(harmless_python)
    print(json.dumps(execution.__dict__, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

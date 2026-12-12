"""Composition root for the persistent deterministic EarthTrace foundation."""

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from evidence.ledger import EvidenceLedger
from shared.contracts import (
    InvestigationCreateInput,
    InvestigationMetadata,
    InvestigationStatus,
    ValidationReport,
    ValidationRequest,
)

from .approval import ApprovalVerificationService
from .audit import AuditEventService
from .evidence_policy_validator import EvidencePolicyValidator
from .human_review import HumanReviewService, ReviewerAuthenticator
from .investigation_state import InvestigationStateMachine
from .persistence import DEFAULT_DATABASE_PATH, SQLiteDatabase
from .reliability_supervisor import ReliabilitySupervisor
from .security_policy_supervisor import SecurityPolicySupervisor
from .wellknown import WellknownDiscoveryService
from satellite.remote_workload import SandcoveryRemoteWorkloadService


class EarthTraceFoundation:
    """Create connected state, approval, ledger, validator, and audit services."""

    def __init__(
        self,
        database_path: str | Path | None = None,
        *,
        reviewer_authenticator: ReviewerAuthenticator | None = None,
        wellknown_client_factory: object | None = None,
        sandcovery_runner_factory: object | None = None,
        allow_paid_sandcovery: bool = False,
    ) -> None:
        self.database = SQLiteDatabase(database_path or DEFAULT_DATABASE_PATH)
        self.audit = AuditEventService(self.database)
        self.ledger = EvidenceLedger(self.database)
        self.state = InvestigationStateMachine(
            database=self.database,
            completion_evidence_verifier=self.ledger.has_successful_validation_and_human_review,
        )
        self.approvals = ApprovalVerificationService(
            database=self.database,
            reviewer_authenticator=reviewer_authenticator,
        )
        self.human_review = HumanReviewService(
            ledger=self.ledger,
            database=self.database,
            reviewer_authenticator=reviewer_authenticator,
        )
        self.validator = EvidencePolicyValidator(self.ledger, self.approvals)
        self.reliability = ReliabilitySupervisor(database=self.database, audit=self.audit)
        self.security = SecurityPolicySupervisor(
            database=self.database,
            audit=self.audit,
            approval_service=self.approvals,
        )
        wellknown_kwargs = (
            {"client_factory": wellknown_client_factory}
            if wellknown_client_factory is not None
            else {}
        )
        self.wellknown = WellknownDiscoveryService(
            ledger=self.ledger,
            audit=self.audit,
            security=self.security,
            reliability=self.reliability,
            **wellknown_kwargs,
        )
        sandcovery_kwargs: dict[str, object] = (
            {"runner_factory": sandcovery_runner_factory}
            if sandcovery_runner_factory is not None
            else {}
        )
        sandcovery_kwargs["allow_paid_policies"] = allow_paid_sandcovery
        self.sandcovery = SandcoveryRemoteWorkloadService(
            ledger=self.ledger,
            audit=self.audit,
            approvals=self.approvals,
            security=self.security,
            reliability=self.reliability,
            **sandcovery_kwargs,
        )

    def create_investigation(
        self,
        request: InvestigationCreateInput,
        *,
        timestamp: datetime | None = None,
    ) -> InvestigationMetadata:
        now = timestamp or datetime.now(timezone.utc)
        investigation = InvestigationMetadata(
            investigation_id=uuid4(),
            status=InvestigationStatus.CREATED,
            scope=request.scope,
            created_by=request.created_by,
            created_at=now,
            updated_at=now,
        )
        return self.state.register(investigation).investigation

    def validate(self, request: ValidationRequest) -> ValidationReport:
        return self.validator.validate_and_record(request)

    def close(self) -> None:
        self.database.close()

    def __enter__(self) -> "EarthTraceFoundation":
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.close()

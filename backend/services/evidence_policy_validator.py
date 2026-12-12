"""Deterministic evidence integrity, numerical, provenance, and policy checks."""

import math
from datetime import datetime, timezone
from uuid import UUID, uuid4

from rasterio.crs import CRS

from evidence.ledger import EvidenceLedger, EvidenceLedgerError
from shared.contracts import (
    ApprovalCheck,
    AuditActorType,
    AuditEvent,
    AuditEventType,
    ClaimType,
    DataDesignation,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    MaterialClaim,
    ValidationFinding,
    ValidationReport,
    ValidationRequest,
    ValidationSeverity,
    ValidationStatus,
)
from .approval import ApprovalServiceError, ApprovalVerificationService


class EvidencePolicyValidationError(RuntimeError):
    """Raised when validation cannot complete or its report cannot be recorded."""


class EvidencePolicyValidator:
    """Validate typed claims against original persisted evidence and provenance.

    This service does not infer a claim category from natural-language text.
    Callers must supply the category as a structured proposal; policy rules then
    fail closed for unsupported causal, legal, or absence conclusions.
    """

    VERSION = "1"

    def __init__(
        self,
        ledger: EvidenceLedger,
        approval_service: ApprovalVerificationService | None = None,
    ) -> None:
        self._ledger = ledger
        self._approval_service = approval_service

    def validate(self, request: ValidationRequest) -> ValidationReport:
        findings: list[ValidationFinding] = []
        evidence_by_id: dict[UUID, EvidenceRecord] = {}
        for claim in request.claims:
            for evidence_id in claim.evidence_ids:
                try:
                    evidence = self._ledger.get(evidence_id)
                except EvidenceLedgerError as exc:
                    if exc.code != "EVIDENCE.NOT_FOUND":
                        raise EvidencePolicyValidationError(
                            "Evidence validation could not read all required ledger records."
                        ) from exc
                    findings.append(
                        self._finding(
                            "EVIDENCE.REFERENCE_NOT_FOUND",
                            "A claim references an evidence record that is not in the ledger.",
                            claim,
                            evidence_id,
                        )
                    )
                    continue
                if evidence.investigation_id != request.investigation_id:
                    findings.append(
                        self._finding(
                            "EVIDENCE.INVESTIGATION_MISMATCH",
                            "Claim evidence belongs to a different investigation.",
                            claim,
                            evidence_id,
                        )
                    )
                    continue
                evidence_by_id[evidence_id] = evidence
                self._validate_evidence_record(evidence, claim, findings)

            claim_evidence = [
                evidence_by_id[evidence_id]
                for evidence_id in claim.evidence_ids
                if evidence_id in evidence_by_id
            ]
            self._validate_claim_support(claim, claim_evidence, findings)
            self._validate_workloads(request, claim, findings)

        if request.area_of_interest is not None:
            self._validate_crs(request.area_of_interest.coordinate_reference_system, findings)
        for workload in request.workloads:
            for artifact in (*workload.inputs, *workload.outputs):
                if artifact.raster is not None:
                    self._validate_crs(artifact.raster.crs, findings)
        self._validate_approval_checks(request.approval_checks, findings)

        status = (
            ValidationStatus.FAILED
            if any(item.severity == ValidationSeverity.BLOCKER for item in findings)
            else ValidationStatus.PASSED
        )
        return ValidationReport(
            report_id=request.report_id,
            investigation_id=request.investigation_id,
            status=status,
            findings=tuple(findings),
            validated_at=datetime.now(timezone.utc),
        )

    def _validate_approval_checks(
        self,
        checks: tuple[ApprovalCheck, ...],
        findings: list[ValidationFinding],
    ) -> None:
        for check in checks:
            if self._approval_service is None:
                findings.append(
                    ValidationFinding(
                        code="APPROVAL.VERIFIER_UNAVAILABLE",
                        severity=ValidationSeverity.BLOCKER,
                        message="Backend approval verification is unavailable.",
                        details={"approval_id": str(check.approval_id)},
                    )
                )
                continue
            try:
                self._approval_service.inspect_approval(
                    action=check.action,
                    approval_id=check.approval_id,
                    now=check.checked_at,
                )
            except ApprovalServiceError as exc:
                findings.append(
                    ValidationFinding(
                        code=exc.error.code,
                        severity=ValidationSeverity.BLOCKER,
                        message=exc.error.message,
                        details={"approval_id": str(check.approval_id)},
                    )
                )

    def validate_and_record(self, request: ValidationRequest) -> ValidationReport:
        report = self.validate(request)
        evidence_ids = tuple(
            dict.fromkeys(
                evidence_id for claim in request.claims for evidence_id in claim.evidence_ids
            )
        )
        evidence_id = uuid4()
        report = report.model_copy(update={"validation_evidence_id": evidence_id})
        record = EvidenceRecord(
            evidence_id=evidence_id,
            investigation_id=request.investigation_id,
            evidence_type=EvidenceType.TOOL,
            provenance={
                "source": "EarthTrace deterministic evidence and policy validator",
                "source_file_reference": f"validation-report:{report.report_id}",
                "retrieval_timestamp": report.validated_at,
            },
            observation_or_exact_text=report.model_dump_json(),
            structured_result={
                "report_id": str(report.report_id),
                "validation_status": report.status.value,
                "finding_count": len(report.findings),
            },
            method_and_parameters={
                "validator": "EvidencePolicyValidator",
                "version": self.VERSION,
            },
            verification_status=EvidenceVerificationStatus.VERIFIED,
            relationships=tuple(
                EvidenceRelationship(
                    related_evidence_id=related_id,
                    relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                )
                for related_id in evidence_ids
            ),
        )
        try:
            self._ledger.append(
                record,
                additional_audit_events=(
                    AuditEvent(
                        event_id=uuid4(),
                        investigation_id=request.investigation_id,
                        actor="evidence_policy_validator",
                        actor_type=AuditActorType.SERVICE,
                        event_type=AuditEventType.EVIDENCE_VALIDATED,
                        evidence_ids=(evidence_id, *evidence_ids),
                        details={
                            "report_id": str(report.report_id),
                            "validation_status": report.status.value,
                            "finding_count": len(report.findings),
                        },
                    ),
                ),
            )
        except Exception as exc:
            raise EvidencePolicyValidationError(
                "The validation report was produced but could not be durably recorded."
            ) from exc
        return report

    def _validate_claim_support(
        self,
        claim: MaterialClaim,
        evidence: list[EvidenceRecord],
        findings: list[ValidationFinding],
    ) -> None:
        if claim.material and not claim.evidence_ids:
            findings.append(
                self._finding(
                    "CLAIM.EVIDENCE_REQUIRED",
                    "Material claims must reference original ledger evidence.",
                    claim,
                )
            )
        if claim.claim_type == ClaimType.HYPOTHESIS and not any(
            item.evidence_type == EvidenceType.HYP for item in evidence
        ):
            findings.append(
                self._finding(
                    "CLAIM.HYPOTHESIS_TYPE_REQUIRED",
                    "Hypothesis claims must link to separately typed HYP evidence.",
                    claim,
                )
            )
        if claim.claim_type == ClaimType.MISSING_RECORD and not any(
            item.evidence_type == EvidenceType.MISSING for item in evidence
        ):
            findings.append(
                self._finding(
                    "CLAIM.MISSING_RECORD_EVIDENCE_REQUIRED",
                    "A missing-record claim must link to explicit MISSING evidence.",
                    claim,
                )
            )
        if claim.claim_type == ClaimType.NO_APPROVAL_EXISTS:
            findings.append(
                self._finding(
                    "POLICY.ABSENCE_DOES_NOT_PROVE_NO_APPROVAL",
                    "An unavailable or missing online record cannot establish that no approval exists.",
                    claim,
                )
            )
        if claim.claim_type == ClaimType.FIRE_CAUSATION:
            findings.append(
                self._finding(
                    "POLICY.FIRE_CAUSATION_REQUIRES_HUMAN_REVIEW",
                    "Spatial or temporal proximity to a fire does not establish causation.",
                    claim,
                )
            )
        if claim.claim_type == ClaimType.LEGAL_CONCLUSION:
            findings.append(
                self._finding(
                    "POLICY.LEGAL_CONCLUSION_BLOCKED",
                    "The deterministic validator cannot produce legal conclusions.",
                    claim,
                )
            )
        if claim.claim_type == ClaimType.DEFORESTATION_CONFIRMATION:
            if not any(
                item.evidence_type == EvidenceType.HUMAN
                and item.verification_status == EvidenceVerificationStatus.VERIFIED
                for item in evidence
            ):
                findings.append(
                    self._finding(
                        "POLICY.INDEPENDENT_CONFIRMATION_REQUIRED",
                        "A raster calculation alone cannot confirm deforestation; verified human review is required.",
                        claim,
                    )
                )

        if claim.material and claim.claim_type not in {
            ClaimType.HYPOTHESIS,
            ClaimType.MISSING_RECORD,
        }:
            if evidence and all(
                item.evidence_type == EvidenceType.MISSING
                or item.verification_status
                in {
                    EvidenceVerificationStatus.MISSING,
                    EvidenceVerificationStatus.UNVERIFIED,
                    EvidenceVerificationStatus.CONTRADICTED,
                }
                for item in evidence
            ):
                findings.append(
                    self._finding(
                        "EVIDENCE.UNVERIFIED_SUPPORT",
                        "Missing, contradicted, or unverified records cannot support a material factual claim.",
                        claim,
                    )
                )
            if any(item.evidence_type == EvidenceType.CONFLICT for item in evidence):
                findings.append(
                    self._finding(
                        "EVIDENCE.UNRESOLVED_CONFLICT",
                        "A material claim linked to a conflict requires resolution before validation can pass.",
                        claim,
                    )
                )

        calculation_evidence = [
            item for item in evidence if item.evidence_type == EvidenceType.CALC
        ]
        if claim.processing_parameters and calculation_evidence:
            if not any(
                item.method_and_parameters == claim.processing_parameters
                for item in calculation_evidence
            ):
                findings.append(
                    self._finding(
                        "CALCULATION.PARAMETERS_MISMATCH",
                        "Claim processing parameters do not match a linked calculation record.",
                        claim,
                    )
                )
        if claim.metric_values:
            calculation_results = [
                item.structured_result for item in calculation_evidence
            ]
            for metric, expected in claim.metric_values.items():
                if not any(
                    metric in result and self._same_json_number_or_value(result[metric], expected)
                    for result in calculation_results
                ):
                    findings.append(
                        self._finding(
                            "CALCULATION.NUMERICAL_MISMATCH",
                            "A claimed metric does not match any linked calculation result.",
                            claim,
                            details={"metric": metric},
                        )
                    )

    def _validate_workloads(
        self,
        request: ValidationRequest,
        claim: MaterialClaim,
        findings: list[ValidationFinding],
    ) -> None:
        known = {item.workload.workload_id: item for item in request.workloads}
        for workload_id in claim.workload_ids:
            provenance = known.get(workload_id)
            if provenance is None:
                findings.append(
                    self._finding(
                        "WORKLOAD.PROVENANCE_NOT_FOUND",
                        "A claim references workload provenance not included in the validation request.",
                        claim,
                        details={"workload_id": str(workload_id)},
                    )
                )
            elif request.require_real_data and provenance.workload.data_designation != DataDesignation.REAL:
                findings.append(
                    self._finding(
                        "WORKLOAD.SYNTHETIC_CANNOT_SATISFY_REAL_DATA",
                        "Synthetic workload results cannot satisfy a real-data validation requirement.",
                        claim,
                        details={"workload_id": str(workload_id)},
                    )
                )
        if request.require_real_data and claim.material and not claim.workload_ids:
            findings.append(
                self._finding(
                    "WORKLOAD.REAL_PROVENANCE_REQUIRED",
                    "Material claims in a real-data validation must reference workload provenance.",
                    claim,
                )
            )

    @staticmethod
    def _validate_evidence_record(
        evidence: EvidenceRecord,
        claim: MaterialClaim,
        findings: list[ValidationFinding],
    ) -> None:
        if evidence.evidence_type == EvidenceType.HYP and (
            evidence.verification_status == EvidenceVerificationStatus.VERIFIED
        ):
            findings.append(
                EvidencePolicyValidator._finding(
                    "EVIDENCE.HYPOTHESIS_PROMOTED",
                    "Hypothesis evidence must remain distinct from verified observations.",
                    claim,
                    evidence.evidence_id,
                )
            )
        if evidence.provenance.retrieval_timestamp.tzinfo is None:
            findings.append(
                EvidencePolicyValidator._finding(
                    "PROVENANCE.INVALID_TIMESTAMP",
                    "Evidence retrieval timestamps must include a timezone.",
                    claim,
                    evidence.evidence_id,
                )
            )
        if not evidence.provenance.source_url and not evidence.provenance.source_file_reference:
            findings.append(
                EvidencePolicyValidator._finding(
                    "PROVENANCE.SOURCE_REFERENCE_REQUIRED",
                    "Evidence must retain a source URL or stable file reference.",
                    claim,
                    evidence.evidence_id,
                )
            )

    @staticmethod
    def _validate_crs(crs_value: str, findings: list[ValidationFinding]) -> None:
        try:
            CRS.from_string(crs_value)
        except (ValueError, TypeError):
            findings.append(
                ValidationFinding(
                    code="GEOMETRY.INVALID_CRS",
                    severity=ValidationSeverity.BLOCKER,
                    message="CRS is not recognized by the installed Rasterio/GDAL runtime.",
                    details={"crs": crs_value},
                )
            )

    @staticmethod
    def _same_json_number_or_value(actual: object, expected: object) -> bool:
        if isinstance(actual, bool) or isinstance(expected, bool):
            return actual == expected
        if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
            return math.isfinite(float(actual)) and math.isfinite(float(expected)) and actual == expected
        return actual == expected

    @staticmethod
    def _finding(
        code: str,
        message: str,
        claim: MaterialClaim,
        evidence_id: UUID | None = None,
        *,
        details: dict[str, str | int | float | bool | None] | None = None,
    ) -> ValidationFinding:
        return ValidationFinding(
            code=code,
            severity=ValidationSeverity.BLOCKER,
            message=message,
            claim_id=claim.claim_id,
            evidence_ids=(evidence_id,) if evidence_id else claim.evidence_ids,
            details=details or {},
        )

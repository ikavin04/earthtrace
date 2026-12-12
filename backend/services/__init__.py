"""Deterministic EarthTrace backend services with lazy public exports."""

from importlib import import_module


_EXPORTS = {
    "ApprovalServiceError": ".approval",
    "ApprovalVerificationService": ".approval",
    "AuditEventError": ".audit",
    "AuditEventService": ".audit",
    "EarthTraceFoundation": ".foundation",
    "EvidencePolicyValidationError": ".evidence_policy_validator",
    "EvidencePolicyValidator": ".evidence_policy_validator",
    "InvestigationStateError": ".investigation_state",
    "InvestigationStateMachine": ".investigation_state",
    "HumanReviewError": ".human_review",
    "HumanReviewService": ".human_review",
    "PersistenceError": ".persistence",
    "SQLiteDatabase": ".persistence",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module_name, __name__), name)

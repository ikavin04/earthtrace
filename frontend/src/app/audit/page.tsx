"use client";

import { InvestigationScopedPage } from "@/components/InvestigationScopedPage";
import { AuditHistoryView } from "@/components/AuditHistoryView";

export default function AuditPage() {
  return (
    <InvestigationScopedPage
      title="Audit History"
      subtitle="Read-only append-only security, workflow, approval, and evidence audit trail."
    >
      {(id) => <AuditHistoryView investigationId={id} />}
    </InvestigationScopedPage>
  );
}

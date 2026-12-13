"use client";

import { InvestigationScopedPage } from "@/components/InvestigationScopedPage";
import { EvidenceLedgerView } from "@/components/EvidenceLedgerView";

export default function EvidencePage() {
  return (
    <InvestigationScopedPage
      title="Evidence Ledger"
      subtitle="Immutable evidence browser across OBS, CALC, DOC, HYP, MISSING, CONFLICT, HUMAN, and TOOL records."
    >
      {(id) => <EvidenceLedgerView investigationId={id} />}
    </InvestigationScopedPage>
  );
}

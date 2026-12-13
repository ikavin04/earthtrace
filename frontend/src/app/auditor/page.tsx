"use client";

import { InvestigationScopedPage } from "@/components/InvestigationScopedPage";
import { AuditorFindingsView } from "@/components/AuditorFindingsView";

export default function AuditorPage() {
  return (
    <InvestigationScopedPage
      title="Skeptical Evidence Auditor Findings"
      subtitle="Independent challenges, missing-evidence flags, and unresolved evidence conflicts."
    >
      {(id) => <AuditorFindingsView investigationId={id} />}
    </InvestigationScopedPage>
  );
}

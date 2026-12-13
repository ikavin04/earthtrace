"use client";

import { InvestigationScopedPage } from "@/components/InvestigationScopedPage";
import { ReportViewer } from "@/components/ReportViewer";

export default function ReportsPage() {
  return (
    <InvestigationScopedPage
      title="Investigation Reports"
      subtitle="Structured 17-section reports with cautious conclusions and evidence-linked claims."
    >
      {(id) => <ReportViewer investigationId={id} />}
    </InvestigationScopedPage>
  );
}

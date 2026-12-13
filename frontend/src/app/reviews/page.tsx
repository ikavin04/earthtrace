"use client";

import { InvestigationScopedPage } from "@/components/InvestigationScopedPage";
import { HumanReviewConsole } from "@/components/HumanReviewConsole";

export default function ReviewsPage() {
  return (
    <InvestigationScopedPage
      title="Human Review & Approvals"
      subtitle="Backend-authenticated action approvals, parameter-hash binding, and human review completion gates."
    >
      {(id) => <HumanReviewConsole investigationId={id} />}
    </InvestigationScopedPage>
  );
}

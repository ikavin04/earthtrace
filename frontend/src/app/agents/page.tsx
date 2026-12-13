"use client";

import { InvestigationScopedPage } from "@/components/InvestigationScopedPage";
import { AgentActivityView } from "@/components/AgentActivityView";

export default function AgentsPage() {
  return (
    <InvestigationScopedPage
      title="Agent Activity & Integrations"
      subtitle="LangGraph specialist role status, checkpoints, Wellknown discovery, and Sandcovery workload telemetry."
    >
      {(id) => <AgentActivityView investigationId={id} />}
    </InvestigationScopedPage>
  );
}

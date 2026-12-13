"use client";

import { InvestigationScopedPage } from "@/components/InvestigationScopedPage";
import { SatelliteIntelligenceView } from "@/components/SatelliteIntelligenceView";

export default function SatellitePage() {
  return (
    <InvestigationScopedPage
      title="Satellite Intelligence"
      subtitle="Sentinel-2 observations, deterministic NDVI metrics, provenance hashes, and AOI map layers."
    >
      {(id) => <SatelliteIntelligenceView investigationId={id} />}
    </InvestigationScopedPage>
  );
}

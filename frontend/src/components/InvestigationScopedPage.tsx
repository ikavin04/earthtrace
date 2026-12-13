"use client";

import React, { Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { InvestigationSelector } from "./InvestigationSelector";
import { LoadingSkeleton } from "./StateFeedback";

function ScopedInner({
  title,
  subtitle,
  children,
}: {
  title: string;
  subtitle: string;
  children: (investigationId: string) => React.ReactNode;
}) {
  const searchParams = useSearchParams();
  const router = useRouter();
  const queryId = searchParams.get("investigationId") || "";
  const [selectedId, setSelectedId] = useState(queryId);

  useEffect(() => {
    if (queryId && queryId !== selectedId) {
      setSelectedId(queryId);
    }
  }, [queryId, selectedId]);

  const handleSelect = (id: string) => {
    setSelectedId(id);
    if (id) {
      router.replace(`?investigationId=${encodeURIComponent(id)}`);
    }
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h2>{title}</h2>
          <p className="page-subtitle">{subtitle}</p>
        </div>
      </div>
      <InvestigationSelector selectedId={selectedId} onSelect={handleSelect} />
      {children(selectedId)}
    </div>
  );
}

export function InvestigationScopedPage({
  title,
  subtitle,
  children,
}: {
  title: string;
  subtitle: string;
  children: (investigationId: string) => React.ReactNode;
}) {
  return (
    <Suspense fallback={<LoadingSkeleton rows={5} />}>
      <ScopedInner title={title} subtitle={subtitle}>
        {children}
      </ScopedInner>
    </Suspense>
  );
}

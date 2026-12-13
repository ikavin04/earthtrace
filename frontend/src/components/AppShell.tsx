"use client";

import React, { useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  Database,
  FileText,
  FolderSearch,
  Globe2,
  History,
  Home,
  Menu,
  PlusCircle,
  Satellite,
  Settings,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";

export const MAIN_NAV_ITEMS = [
  { label: "Overview", href: "/", icon: Home, group: "Command" },
  { label: "Investigations", href: "/investigations", icon: FolderSearch, group: "Command" },
  { label: "New Investigation", href: "/investigations/new", icon: PlusCircle, group: "Command" },
  { label: "Satellite Intelligence", href: "/satellite", icon: Satellite, group: "Pipeline" },
  { label: "Evidence Ledger", href: "/evidence", icon: Database, group: "Pipeline" },
  { label: "Agent Activity", href: "/agents", icon: Activity, group: "Pipeline" },
  { label: "Auditor Findings", href: "/auditor", icon: ShieldAlert, group: "Oversight" },
  { label: "Human Review", href: "/reviews", icon: ShieldCheck, group: "Oversight" },
  { label: "Reports", href: "/reports", icon: FileText, group: "Oversight" },
  { label: "Audit History", href: "/audit", icon: History, group: "System" },
  { label: "Settings", href: "/settings", icon: Settings, group: "System" },
] as const;

const GROUP_LABELS: Record<string, string> = {
  Command: "Command Center",
  Pipeline: "Intelligence & Agents",
  Oversight: "Review & Reporting",
  System: "Governance & System",
};

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() || "/";
  const [mobileOpen, setMobileOpen] = useState(false);

  const isActive = (href: string) => {
    if (href === "/") return pathname === "/";
    if (href === "/investigations") {
      return pathname === "/investigations" || (pathname.startsWith("/investigations/") && pathname !== "/investigations/new");
    }
    return pathname === href || pathname.startsWith(`${href}/`);
  };

  const activeItem = MAIN_NAV_ITEMS.find((item) => isActive(item.href));
  const groups = ["Command", "Pipeline", "Oversight", "System"] as const;

  return (
    <div className="app-shell">
      <aside className={`sidebar ${mobileOpen ? "open" : ""}`} aria-label="Main navigation">
        <div className="sidebar-brand">
          <div className="brand-mark-wrap">
            <div className="brand-icon-box" aria-hidden="true">
              <Globe2 size={19} />
            </div>
            <div>
              <h1>EarthTrace</h1>
              <p>Environmental AI Workbench</p>
            </div>
          </div>
          {mobileOpen ? (
            <button
              type="button"
              aria-label="Close navigation"
              onClick={() => setMobileOpen(false)}
              style={{ background: "transparent", border: 0, color: "#fff", cursor: "pointer", padding: 4 }}
            >
              <X size={18} />
            </button>
          ) : null}
        </div>

        <nav className="sidebar-nav">
          {groups.map((grp) => (
            <div key={grp}>
              <div className="nav-section-label">{GROUP_LABELS[grp]}</div>
              {MAIN_NAV_ITEMS.filter((i) => i.group === grp).map((item) => {
                const Icon = item.icon;
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    className={`nav-link ${isActive(item.href) ? "active" : ""}`}
                    onClick={() => setMobileOpen(false)}
                  >
                    <Icon size={16} aria-hidden="true" />
                    <span>{item.label}</span>
                  </Link>
                );
              })}
            </div>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6, fontWeight: 600, color: "#f8fafc" }}>
            <span className="live-dot" aria-hidden="true" />
            <span>Human-in-the-Loop Gate</span>
          </div>
          <div style={{ color: "#94a3b8", lineHeight: 1.45 }}>
            Deterministic geospatial evidence &amp; backend-verified human review authority.
          </div>
        </div>
      </aside>

      <div className="main-area">
        <header className="topbar">
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <button
              type="button"
              className="mobile-menu-btn"
              aria-label="Open navigation"
              onClick={() => setMobileOpen((prev) => !prev)}
            >
              <Menu size={16} />
              <span>Menu</span>
            </button>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span style={{ fontSize: 13, fontWeight: 700, color: "var(--text)" }}>
                {activeItem ? activeItem.label : "Investigation Workspace"}
              </span>
              <span style={{ color: "var(--text-soft)", fontSize: 12 }}>·</span>
              <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                Human authority &amp; evidence provenance enforced
              </span>
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <span className="badge badge-info">NDVI Optical</span>
            <span className="badge badge-neutral">FREE_ONLY Sandcovery</span>
            <Link href="/investigations/new" className="btn btn-sm btn-primary">
              <Sparkles size={13} aria-hidden="true" />
              <span>New Case</span>
            </Link>
          </div>
        </header>

        <main className="content-wrap fade-in">{children}</main>
      </div>
    </div>
  );
}

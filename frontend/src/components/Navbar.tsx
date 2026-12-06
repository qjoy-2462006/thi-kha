"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { api, type Health } from "@/lib/api";

const TABS = [
  { href: "/", label: "Translate" },
  { href: "/history", label: "History" },
  { href: "/settings", label: "Settings" },
];

const HEALTH_POLL_MS = 15_000;

/**
 * Header: logo + title + active-provider / network badge fed by the
 * lightweight health probe (PRD §5.1, §7.4).
 */
export default function Navbar() {
  const pathname = usePathname();
  const [health, setHealth] = useState<Health | null>(null);

  useEffect(() => {
    let alive = true;
    const probe = async () => {
      try {
        const h = await api.health();
        if (alive) setHealth(h);
      } catch {
        if (alive) setHealth(null); // backend unreachable → red badge
      }
    };
    void probe();
    const id = setInterval(probe, HEALTH_POLL_MS);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, []);

  const healthy =
    health !== null &&
    health.db === "up" &&
    health.network_ok &&
    health.active_providers > 0;

  return (
    <header className="sticky top-0 z-10 border-b border-slate-200 bg-white">
      <div className="mx-auto flex h-14 max-w-5xl items-center justify-between gap-4 px-4">
        <Link href="/" className="flex items-center gap-2">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/book-icon.svg" alt="" className="h-7 w-7" />
          <span className="text-lg font-semibold tracking-tight">Thi Kha</span>
        </Link>

        <nav className="flex items-center gap-1">
          {TABS.map((tab) => (
            <Link
              key={tab.href}
              href={tab.href}
              className={`rounded-md px-3 py-1.5 text-sm font-medium transition-colors ${
                pathname === tab.href
                  ? "bg-blue-50 text-blue-700"
                  : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
              }`}
            >
              {tab.label}
            </Link>
          ))}
        </nav>

        <div className="flex items-center gap-2 text-xs">
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-medium ${
              healthy
                ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                : "border-amber-200 bg-amber-50 text-amber-700"
            }`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${healthy ? "bg-emerald-500" : "bg-amber-500"}`}
            />
            {healthy ? "Ready" : "Degraded"}
          </span>
          <span className="hidden text-slate-500 sm:inline">
            {health ? `${health.active_providers} provider(s) active` : "offline"}
          </span>
        </div>
      </div>
    </header>
  );
}

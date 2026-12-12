"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { BarChart3, Boxes, Database, LayoutDashboard, Loader2, LogOut, Menu, Play, Scale, X, Zap } from "lucide-react";
import { supabase, isSupabaseConfigured } from "@/lib/supabase";
import { cn, Logo } from "@/components/ui";
import { StudioProvider, useStudio } from "./StudioContext";

const NAV = [
  { group: null, items: [{ label: "Overview", icon: LayoutDashboard, href: "/studio" }] },
  { group: "Build", items: [
    { label: "Data", icon: Database, href: "/studio/clean" },
    { label: "Train", icon: Play, href: "/studio/train" },
    { label: "Results", icon: BarChart3, href: "/studio/visualize" },
  ] },
  { group: "Use", items: [
    { label: "Decisions", icon: Scale, href: "/studio/decisions" },
    { label: "Predict", icon: Zap, href: "/studio/inference" },
    { label: "Models", icon: Boxes, href: "/studio/models" },
  ] },
];

function Nav({ onNavigate }: { onNavigate: () => void }) {
  const pathname = usePathname();
  return (
    <nav aria-label="Studio" className="flex-1 overflow-y-auto px-3 py-4 space-y-5">
      {NAV.map((section, i) => (
        <div key={section.group ?? i} className="space-y-0.5">
          {section.group && <p className="px-2.5 pb-1 text-xs font-semibold text-subtle">{section.group}</p>}
          {section.items.map(item => {
            const active = pathname === item.href;
            return (
              <Link key={item.href} href={item.href} onClick={onNavigate} aria-current={active ? "page" : undefined}
                className={cn("flex items-center gap-2.5 h-9 px-2.5 rounded-md text-sm font-medium",
                  active ? "bg-brand-tint text-brand-strong font-semibold" : "text-muted hover:bg-canvas hover:text-ink")}>
                <item.icon className="w-4 h-4" aria-hidden />
                {item.label}
              </Link>
            );
          })}
        </div>
      ))}
    </nav>
  );
}

function EngineStatus() {
  const { health, latency } = useStudio();
  // Nothing is claimed before the first answer: latency stays null until a request has completed.
  const state = health ? "up" : latency === null ? "checking" : "down";
  return (
    <p className="flex items-center gap-2 px-2.5 text-xs text-muted" role="status">
      <span aria-hidden className={cn("w-2 h-2 rounded-full",
        state === "up" ? "bg-good" : state === "down" ? "bg-bad" : "bg-line-strong")} />
      {state === "up" ? "Engine connected" : state === "down" ? "Engine unreachable" : "Connecting to engine…"}
    </p>
  );
}

export default function StudioLayout({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [menuOpen, setMenuOpen] = useState(false);

  // The engine needs a signed-in user. Without Supabase keys (local dev, engine run with AUTH_MODE=disabled) the gate is off.
  const [email, setEmail] = useState<string | null>(null);
  const [signedIn, setSignedIn] = useState(false);
  useEffect(() => {
    if (!isSupabaseConfigured) return;
    supabase.auth.getSession().then(({ data }) => {
      if (data.session) { setSignedIn(true); setEmail(data.session.user.email ?? null); }
      else router.replace("/login");
    });
    const { data: sub } = supabase.auth.onAuthStateChange((_event, session) => {
      setSignedIn(Boolean(session));
      setEmail(session?.user.email ?? null);
      if (!session) router.replace("/login");
    });
    return () => sub.subscription.unsubscribe();
  }, [router]);
  const allowed = !isSupabaseConfigured || signedIn;

  const signOut = async () => {
    if (isSupabaseConfigured) {
      const { error } = await supabase.auth.signOut();
      if (error) {
        // Offline or the identity provider is down: it could not be told, but this browser must still forget
        // the session, otherwise "Sign out" would silently leave you signed in.
        Object.keys(window.localStorage)
          .filter(k => k.startsWith("sb-") && k.endsWith("-auth-token"))
          .forEach(k => window.localStorage.removeItem(k));
      }
    }
    router.push("/");
  };

  if (!allowed) {
    return (
      <div className="h-screen flex items-center justify-center gap-2 text-sm text-muted">
        <Loader2 className="w-4 h-4 animate-spin" aria-hidden /> Checking your session…
      </div>
    );
  }

  return (
    <StudioProvider>
      <div className="flex h-dvh">
        {menuOpen && <button aria-label="Close menu" className="fixed inset-0 z-30 bg-ink/30 lg:hidden" onClick={() => setMenuOpen(false)} />}
        <aside className={cn("fixed inset-y-0 left-0 z-40 w-60 flex flex-col bg-surface border-r border-line lg:static",
          menuOpen ? "flex" : "max-lg:hidden")}>
          <div className="h-14 px-4 flex items-center justify-between border-b border-line shrink-0">
            <Link href="/studio" aria-label="AutoStack overview"><Logo /></Link>
            <button type="button" aria-label="Close menu" className="lg:hidden p-1 text-muted" onClick={() => setMenuOpen(false)}>
              <X className="w-5 h-5" />
            </button>
          </div>
          <Nav onNavigate={() => setMenuOpen(false)} />
          <div className="border-t border-line p-3 space-y-2">
            <EngineStatus />
            {email && <p className="px-2.5 text-xs text-subtle truncate" title={email}>{email}</p>}
            <button type="button" onClick={signOut}
              className="flex items-center gap-2.5 w-full h-9 px-2.5 rounded-md text-sm font-medium text-muted hover:bg-canvas hover:text-ink cursor-pointer">
              <LogOut className="w-4 h-4" aria-hidden /> Sign out
            </button>
          </div>
        </aside>

        <div className="flex-1 min-w-0 flex flex-col">
          <div className="lg:hidden h-14 px-4 flex items-center gap-3 bg-surface border-b border-line shrink-0">
            <button type="button" aria-label="Open menu" aria-expanded={menuOpen} onClick={() => setMenuOpen(true)} className="p-1 text-muted">
              <Menu className="w-5 h-5" />
            </button>
            <Logo />
          </div>
          <main className="relative flex-1 overflow-y-auto">
            <div className="max-w-6xl mx-auto px-4 py-6 sm:px-8 sm:py-8 space-y-6">{children}</div>
          </main>
        </div>
      </div>
    </StudioProvider>
  );
}

"use client";

import Link from "next/link";
import { useState } from "react";
import { isSupabaseConfigured, supabase } from "@/lib/supabase";
import { Button, Logo, Notice } from "@/components/ui";

export default function LoginPage() {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function signIn() {
    setError(null);
    if (!isSupabaseConfigured) { setError("Sign-in isn't set up on this deployment."); return; }
    setLoading(true);
    const { error } = await supabase.auth.signInWithOAuth({
      provider: "google",
      options: { redirectTo: `${window.location.origin}/studio` },
    });
    if (error) {
      setError(error.message);
      setLoading(false);
    }
  }

  return (
    <div className="min-h-screen flex flex-col items-center justify-center p-6">
      <div className="w-full max-w-sm space-y-6">
        <div className="flex justify-center"><Link href="/" aria-label="AutoStack home"><Logo /></Link></div>
        <div className="bg-surface border border-line rounded-lg p-6 space-y-4">
          <div>
            <h1 className="text-lg font-semibold">Sign in to the studio</h1>
            <p className="text-sm text-muted">Your models and data are visible only to your account.</p>
          </div>
          {error && <Notice tone="error">{error}</Notice>}
          <Button size="lg" className="w-full" loading={loading} onClick={signIn}>Continue with Google</Button>
        </div>
        <p className="text-center text-sm"><Link href="/" className="text-muted hover:text-ink">Back to the home page</Link></p>
      </div>
    </div>
  );
}

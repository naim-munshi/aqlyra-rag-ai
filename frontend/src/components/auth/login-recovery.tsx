"use client";

import { useEffect, useState } from "react";

// A user-initiated top-level navigation lets Render display its startup page.
// No credentials, return URL or account details are sent to the API here.
export function LoginRecovery({ retryAt }: { retryAt: number | null }) {
  const [elapsed, setElapsed] = useState<number | null>(null);
  useEffect(() => {
    if (retryAt === null) return;
    const delay = Math.max(0, retryAt - Date.now());
    if (delay > 2_147_483_647) return;
    const timer = setTimeout(() => setElapsed(retryAt), delay);
    return () => clearTimeout(timer);
  }, [retryAt]);

  if (retryAt === null || elapsed !== retryAt ||
      window.location.origin !== "https://aqlyra-ai.vercel.app") return null;
  return (
    <p className="mt-3 text-sm text-[var(--aq-muted)]" role="status">
      <a className="underline" target="_blank" rel="noopener noreferrer"
        referrerPolicy="no-referrer"
        href="https://aqlyra-api-free-launch.onrender.com/api/v1/readiness">
        Check the Aqlyra server in a new tab
      </a>
      . When it shows “ready”, return here and sign in again.
    </p>
  );
}

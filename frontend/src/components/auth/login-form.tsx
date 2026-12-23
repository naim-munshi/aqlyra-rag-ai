"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { LoginRecovery } from "./login-recovery";
import { useRouter } from "next/navigation";
import {
  Eye,
  EyeOff,
  LoaderCircle,
  LockKeyhole,
  Mail,
} from "lucide-react";
import Link from "next/link";

import { GoogleSignInButton } from "@/components/auth/google-sign-in-button";
import { busyMessage, waitForBackendReady } from "@/lib/status/wait-for-backend-ready";

type LoginError = {
  detail?: string;
};

export function LoginForm() {
  const router = useRouter();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [rememberMe, setRememberMe] = useState(true);

  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [retryAt, setRetryAt] = useState<number | null>(null);
  const [warming, setWarming] = useState(false);

  const active = useRef<AbortController | null>(null);
  useEffect(() => {
    return () => active.current?.abort();
  }, []);

  async function handleSubmit(
    event: FormEvent<HTMLFormElement>,
  ) {
    event.preventDefault();
    if (active.current) return;
    const operation = new AbortController();
    active.current = operation;
    setRetryAt(null);

    setError("");
    setLoading(true);
    setWarming(true);

    try {
      // A readiness GET is safe to retry; credential-bearing login POST is not.
      const ready = await waitForBackendReady(operation.signal, setRetryAt);
      if (operation.signal.aborted) return;
      if (!ready) {
        setError("Aqlyra is still starting. Please try signing in shortly.");
        return;
      }
      setWarming(false);
      const response = await fetch("/api/auth/login", {
        signal: operation.signal,
        redirect: "error",
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          email,
          password,
          remember_me: rememberMe,
        }),
      });

      if (response.status === 429) {
        setError(busyMessage(response, "sign-in"));
        return;
      }
      if (response.status >= 500) {
        setError("Aqlyra sign-in is temporarily unavailable. Please try again shortly.");
        return;
      }
      const data = (await response.json()) as LoginError;

      if (!response.ok) {
        if (
          response.status === 403 &&
          data.detail === "Email verification required"
        ) {
          window.sessionStorage.setItem(
            "aqlyra_pending_email",
            email.trim().toLowerCase(),
          );
          router.replace("/verify-email");
          return;
        }

        setError(
          typeof data.detail === "string"
            ? data.detail
            : "Unable to sign in.",
        );

        return;
      }

      // One navigation avoids an extra duplicate authenticated page load.
      router.replace("/");
    } catch {
      setError("Unable to connect to Aqlyra.");
    } finally {
      active.current = null;
      setWarming(false);
      setLoading(false);
    }
  }

  return (
    <>
      <GoogleSignInButton />

      <form onSubmit={handleSubmit} className="mt-6">
      <div>
        <label
          htmlFor="email"
          className="text-xs font-semibold text-[var(--aq-text)]"
        >
          Email
        </label>

        <div className="mt-2 flex h-12 items-center gap-3 rounded-xl border border-[var(--aq-border)] bg-[var(--aq-card)] px-4 focus-within:border-[var(--aq-blue)]">
          <Mail
            size={17}
            className="shrink-0 text-[var(--aq-muted)]"
          />

          <input
            id="email"
            type="email"
            autoComplete="email"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            placeholder="you@example.com"
            className="min-w-0 flex-1 bg-transparent text-sm text-[var(--aq-text)] outline-none placeholder:text-[var(--aq-muted)]"
          />
        </div>
      </div>

      <div className="mt-5">
        <div className="flex items-center justify-between">
          <label
            htmlFor="password"
            className="text-xs font-semibold text-[var(--aq-text)]"
          >
            Password
          </label>

          <Link
            href="/forgot-password"
            className="text-xs font-semibold text-[var(--aq-blue)]"
          >
            Forgot password?
          </Link>
        </div>

        <div className="mt-2 flex h-12 items-center gap-3 rounded-xl border border-[var(--aq-border)] bg-[var(--aq-card)] px-4 focus-within:border-[var(--aq-blue)]">
          <LockKeyhole
            size={17}
            className="shrink-0 text-[var(--aq-muted)]"
          />

          <input
            id="password"
            type={showPassword ? "text" : "password"}
            autoComplete="current-password"
            required
            minLength={8}
            maxLength={72}
            value={password}
            onChange={(event) =>
              setPassword(event.target.value)
            }
            placeholder="Enter your password"
            className="min-w-0 flex-1 bg-transparent text-sm text-[var(--aq-text)] outline-none placeholder:text-[var(--aq-muted)]"
          />

          <button
            type="button"
            aria-label={
              showPassword
                ? "Hide password"
                : "Show password"
            }
            onClick={() =>
              setShowPassword((value) => !value)
            }
            className="text-[var(--aq-muted)] transition hover:text-[var(--aq-text)]"
          >
            {showPassword ? (
              <EyeOff size={17} />
            ) : (
              <Eye size={17} />
            )}
          </button>
        </div>
      </div>

      <LoginRecovery retryAt={retryAt} />
      {error && (
        <div className="mt-5 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-xs text-red-400">
          {error}
        </div>
      )}

      <label className="mt-5 flex items-start gap-3 text-xs text-[var(--aq-muted)]">
        <input
          type="checkbox"
          checked={rememberMe}
          onChange={(event) => setRememberMe(event.target.checked)}
          className="mt-0.5 accent-[var(--aq-blue)]"
        />
        <span>
          Keep me signed in on this device for up to 14 days.
          You can sign out anytime.
        </span>
      </label>

      <button
        type="submit"
        disabled={loading}
        className="mt-6 flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-[var(--aq-blue)] text-sm font-semibold text-white transition hover:bg-[var(--aq-blue-hover)] disabled:opacity-60"
      >
        {loading && (
          <LoaderCircle
            size={17}
            className="animate-spin"
          />
        )}

        {loading ? (warming ? "Connecting… Startup may take a minute." : "Signing in...") : "Sign in"}
      </button>
      </form>
    </>
  );
}

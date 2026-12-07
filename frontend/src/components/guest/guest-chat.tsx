"use client";

import Link from "next/link";
import { type FormEvent, useRef, useState } from "react";
import { ArrowUp, Mic, Paperclip } from "lucide-react";

import { AqlyraLogo } from "@/components/brand/aqlyra-logo";

type Turn = { role: "user" | "assistant"; content: string };
type GuestResponse = {
  answer?: string;
  hourly_limit?: number;
};

const loginMessage = "For more advanced work, please log in.";
const toolClass = "flex size-10 shrink-0 items-center justify-center rounded-xl text-slate-400 hover:bg-white/10";

export function GuestChat() {
  const loginDialog = useRef<HTMLDialogElement>(null);
  const inFlight = useRef(false);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [message, setMessage] = useState("");
  const [pending, setPending] = useState("");
  const working = pending !== "";
  const [error, setError] = useState("");
  const [usage, setUsage] = useState(5);

  function showLoginPrompt() {
    loginDialog.current?.showModal();
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = message.trim();
    if (!text || inFlight.current) return;
    inFlight.current = true;
    setPending(text);
    setError("");
    setMessage("");
    try {
      const response = await fetch("/api/guest/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, history: turns.slice(-4) }),
      });
      const data = (await response.json()) as GuestResponse;
      if (!response.ok || typeof data.answer !== "string") {
        setMessage(text);
        setError(
          response.status === 429
            ? "Chat limit reached. Log in to continue, or try again later."
            : "Chat is unavailable right now. Please try again.",
        );
        return;
      }
      if (typeof data.hourly_limit === "number") {
        setUsage(data.hourly_limit);
      }
      setTurns((old) => [
        ...old, { role: "user", content: text },
        { role: "assistant", content: data.answer ?? "" },
      ]);
    } catch {
      setMessage(text);
      setError("Unable to connect to Aqlyra. Please try again.");
    } finally {
      inFlight.current = false;
      setPending("");
    }
  }

  return (
    <main className="flex min-h-screen flex-col bg-[#080b12] text-[var(--aq-text)]">
      <header className="flex items-center justify-between gap-3 border-b border-white/10 px-4 py-4 sm:px-8">
        <AqlyraLogo size={36} />
        <nav className="flex items-center gap-3 text-xs font-semibold sm:text-sm">
          <Link href="/about" className="hidden text-slate-300 hover:text-white sm:inline">About</Link>
          <Link href="/login" className="text-slate-300 hover:text-white">Sign in</Link>
          <Link href="/register"
            className="rounded-lg bg-[var(--aq-blue)] px-4 py-2 text-white">
            Create account
          </Link>
        </nav>
      </header>

      <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col px-4 py-6 sm:px-8">
        <div className="flex-1 space-y-4 py-7" aria-live="polite">
          {turns.length === 0 && !working ? (
            <div className="mt-10 text-center">
              <h1 className="text-2xl font-semibold sm:text-3xl">
                What would you like to explore?
              </h1>
              <p className="mt-3 text-sm text-slate-400">
                Ask Aqlyra a question.
              </p>
            </div>
          ) : turns.map((turn, i) => (
            <div key={i}
              className={turn.role === "user"
                ? "ml-auto max-w-[92%] rounded-2xl bg-blue-600 px-4 py-3 text-sm leading-6 text-white"
                : "max-w-[95%] whitespace-pre-wrap rounded-2xl border border-white/10 bg-[#141b2b] px-4 py-3 text-sm leading-6 text-slate-100"}>
              {turn.content}
            </div>
          ))}
          {working && (
            <>
              <div className="ml-auto max-w-[92%] whitespace-pre-wrap rounded-2xl bg-blue-600 px-4 py-3 text-sm leading-6 text-white">{pending}</div>
              <p role="status" className="text-sm text-slate-400">Aqlyra is replying…</p>
            </>
          )}
        </div>

        <div className="sticky bottom-0 border-t border-white/10 bg-[#080b12] py-4">
          {error && <p role="alert" className="mb-3 text-sm text-amber-300">{error}</p>}
          <form onSubmit={submit} className="flex items-end gap-2 rounded-2xl border border-white/15 bg-[#131b2a] p-3">
            <button type="button" aria-label="Upload files" aria-haspopup="dialog"
              onClick={showLoginPrompt} className={toolClass}>
              <Paperclip size={19} aria-hidden="true" />
            </button>
            <label htmlFor="guest-question" className="sr-only">Ask Aqlyra</label>
            <textarea id="guest-question" rows={2} maxLength={800} required
              value={message}
              readOnly={working}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  if (message.trim() && !inFlight.current) event.currentTarget.form?.requestSubmit();
                }
              }}
              onChange={(e) => setMessage(e.target.value)}
              placeholder="Ask Aqlyra anything…"
              className="max-h-32 min-h-10 min-w-0 flex-1 resize-none bg-transparent p-2 text-sm text-white outline-none placeholder:text-slate-500" />
            <button type="button" aria-label="Start voice call" aria-haspopup="dialog"
              onClick={showLoginPrompt} className={toolClass}>
              <Mic size={19} aria-hidden="true" />
            </button>
            <button type="submit" disabled={!message.trim() || working}
              className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-blue-600 text-white disabled:opacity-40"
              aria-label="Send message">
              <ArrowUp size={19} />
            </button>
          </form>
          <div className="mt-3 space-y-2 text-center text-xs text-slate-400">
            <Link href="/login" className="font-semibold text-cyan-300 hover:underline">
              {loginMessage}
            </Link>
            <details>
              <summary className="cursor-pointer">Chat privacy and limits</summary>
              <p className="mx-auto mt-2 max-w-xl leading-5">
                This chat is not saved. Your IP address is used to enforce a limit of
                {" "}{usage} messages per hour per IP. The chat service stores a
                rate-limit counter, not your raw IP address or messages. Your question and
                recent messages are sent to an external AI provider to generate replies,
                subject to that provider&apos;s privacy terms.
              </p>
            </details>
          </div>
        </div>
      </div>

      <dialog ref={loginDialog} aria-labelledby="advanced-login-title"
        className="fixed inset-0 m-auto w-[calc(100%-2rem)] max-w-sm rounded-2xl border border-white/15 bg-[#141b2b] p-6 text-slate-100 backdrop:bg-black/65">
        <h2 id="advanced-login-title" className="text-lg font-semibold">{loginMessage}</h2>
        <p className="mt-2 text-sm leading-6 text-slate-300">
          Log in to upload files or start a voice call.
        </p>
        <form method="dialog" className="mt-5 flex justify-end gap-2">
          <button type="submit" className="rounded-lg px-3 py-2 text-sm hover:bg-white/10">
            Not now
          </button>
          <Link href="/login" className="rounded-lg bg-blue-600 px-3 py-2 text-sm font-semibold text-white">
            Log in
          </Link>
        </form>
      </dialog>
    </main>
  );
}

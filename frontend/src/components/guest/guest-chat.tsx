"use client";

import Link from "next/link";
import { FormEvent, useEffect, useRef, useState } from "react";
import { ArrowUp, Paperclip, X } from "lucide-react";

import { AqlyraLogo } from "@/components/brand/aqlyra-logo";

type Turn = { role: "user" | "assistant"; content: string };
type PublicChatResponse = {
  answer?: string;
  detail?: string;
  hourly_limit?: number;
};

const CHAT_STORAGE_KEY = "aqlyra:public-chat:v1";
const MAX_LOCAL_TURNS = 40;

function isTurn(value: unknown): value is Turn {
  if (!value || typeof value !== "object") return false;
  const turn = value as Record<string, unknown>;
  return (
    (turn.role === "user" || turn.role === "assistant") &&
    typeof turn.content === "string" &&
    turn.content.length > 0 &&
    turn.content.length <= 20_000
  );
}

export function GuestChat() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [message, setMessage] = useState("");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [loginPromptOpen, setLoginPromptOpen] = useState(false);
  const [historyReady, setHistoryReady] = useState(false);
  const chatEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let restoredTurns: Turn[] = [];
    try {
      const stored = window.localStorage.getItem(CHAT_STORAGE_KEY);
      if (stored) {
        const parsed: unknown = JSON.parse(stored);
        if (Array.isArray(parsed)) {
          restoredTurns = parsed.filter(isTurn).slice(-MAX_LOCAL_TURNS);
        }
      }
    } catch {
      // Browser storage can be disabled or full. Chat remains usable in memory.
    }

    // Restore the data and enable persistence in one batch. Otherwise the
    // empty initial state could remove the saved history before it restores.
    window.queueMicrotask(() => {
      setTurns(restoredTurns);
      setHistoryReady(true);
    });
  }, []);

  useEffect(() => {
    if (!historyReady) return;
    try {
      if (turns.length === 0) {
        window.localStorage.removeItem(CHAT_STORAGE_KEY);
      } else {
        window.localStorage.setItem(
          CHAT_STORAGE_KEY,
          JSON.stringify(turns.slice(-MAX_LOCAL_TURNS)),
        );
      }
    } catch {
      // Local persistence is best-effort; never block sending a message.
    }
  }, [turns, historyReady]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns, working]);

  useEffect(() => {
    if (!loginPromptOpen) return;
    function closeOnEscape(event: KeyboardEvent) {
      if (event.key === "Escape") setLoginPromptOpen(false);
    }
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [loginPromptOpen]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = message.trim();
    if (!text || working) return;
    setWorking(true);
    setError("");
    setMessage("");
    try {
      const response = await fetch("/api/guest/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, history: turns.slice(-4) }),
      });
      const data = (await response.json()) as PublicChatResponse;
      if (!response.ok || typeof data.answer !== "string") {
        setMessage(text);
        setError(
          response.status === 429
            ? "You've reached the current free chat limit. Sign in to continue."
            : data.detail ?? "Aqlyra is temporarily unavailable. Please try again.",
        );
        return;
      }
      const newTurns: Turn[] = [
        { role: "user", content: text },
        { role: "assistant", content: data.answer },
      ];
      setTurns((old) => [...old, ...newTurns].slice(-MAX_LOCAL_TURNS));
    } catch {
      setMessage(text);
      setError("Unable to connect to Aqlyra. Please try again.");
    } finally {
      setWorking(false);
    }
  }

  return (
    <main className="flex min-h-screen flex-col bg-[#080b12] text-[var(--aq-text)]">
      <header className="flex items-center justify-between gap-3 border-b border-white/10 px-4 py-4 sm:px-8">
        <Link href="/" aria-label="Aqlyra home">
          <AqlyraLogo size={36} />
        </Link>
        <nav className="flex items-center gap-3 text-xs font-semibold sm:text-sm">
          <Link href="/login" className="text-slate-300 hover:text-white">Sign in</Link>
          <Link
            href="/register"
            className="rounded-lg bg-[var(--aq-blue)] px-4 py-2 text-white"
          >
            Create account
          </Link>
        </nav>
      </header>

      <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col px-4 py-5 sm:px-8">
        <div className="flex-1 space-y-4 py-5" aria-live="polite">
          {turns.length === 0 ? (
            <div className="mt-[14vh] text-center">
              <h1 className="text-2xl font-semibold sm:text-3xl">
                What can I help with?
              </h1>
              <p className="mt-3 text-sm text-slate-400">
                Ask a question and start a conversation with Aqlyra.
              </p>
            </div>
          ) : turns.map((turn, i) => (
            <div
              key={i}
              className={turn.role === "user"
                ? "ml-auto max-w-[92%] whitespace-pre-wrap rounded-2xl bg-blue-600 px-4 py-3 text-sm leading-6 text-white"
                : "max-w-[95%] whitespace-pre-wrap rounded-2xl border border-white/10 bg-[#141b2b] px-4 py-3 text-sm leading-6 text-slate-100"}
            >
              {turn.content}
            </div>
          ))}
          {working && (
            <div className="max-w-[95%] rounded-2xl border border-white/10 bg-[#141b2b] px-4 py-3 text-sm text-slate-400">
              Aqlyra is thinking…
            </div>
          )}
          <div ref={chatEndRef} />
        </div>

        <div className="sticky bottom-0 border-t border-white/10 bg-[#080b12] py-4">
          {error && <p role="alert" className="mb-3 text-sm text-amber-300">{error}</p>}
          <form onSubmit={submit} className="flex items-end gap-2 rounded-2xl border border-white/15 bg-[#131b2a] p-3">
            <button
              type="button"
              title="Sign in to upload files"
              aria-label="Upload a file (sign in required)"
              onClick={() => setLoginPromptOpen(true)}
              className="flex size-10 shrink-0 items-center justify-center rounded-xl text-slate-400 hover:bg-white/10"
            >
              <Paperclip size={19} />
            </button>
            <label htmlFor="public-chat-question" className="sr-only">Ask Aqlyra</label>
            <textarea
              id="public-chat-question"
              rows={2}
              maxLength={800}
              required
              value={message}
              onChange={(e) => setMessage(e.target.value)}
              placeholder="Message Aqlyra…"
              className="max-h-32 min-h-10 min-w-0 flex-1 resize-none bg-transparent p-2 text-sm text-white outline-none placeholder:text-slate-500"
            />
            <button
              type="submit"
              disabled={!message.trim() || working}
              className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-blue-600 text-white disabled:opacity-40"
              aria-label="Send message"
            >
              <ArrowUp size={19} />
            </button>
          </form>
          <p className="mt-3 text-center text-[11px] leading-5 text-slate-500">
            Conversations stay in this browser and are not synced to an account.
            Clear browser site data to remove them. Messages are processed by an
            external AI provider under its privacy terms.
          </p>
        </div>
      </div>

      {loginPromptOpen && (
        <div
          className="fixed inset-0 z-[100] flex items-center justify-center bg-black/70 p-4"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setLoginPromptOpen(false);
          }}
        >
          <section
            role="dialog"
            aria-modal="true"
            aria-labelledby="upload-login-title"
            className="w-full max-w-md rounded-2xl border border-white/10 bg-[#121a29] p-6 shadow-2xl"
          >
            <div className="flex items-start justify-between gap-4">
              <div>
                <h2 id="upload-login-title" className="text-lg font-semibold text-white">
                  Sign in to upload files
                </h2>
                <p className="mt-2 text-sm leading-6 text-slate-300">
                  Create an account or sign in to use private documents,
                  Knowledge search and saved conversations.
                </p>
              </div>
              <button
                type="button"
                aria-label="Close sign-in prompt"
                onClick={() => setLoginPromptOpen(false)}
                className="rounded-lg p-2 text-slate-400 hover:bg-white/10 hover:text-white"
              >
                <X size={18} />
              </button>
            </div>
            <div className="mt-6 grid gap-3 sm:grid-cols-2">
              <Link
                href="/login"
                className="rounded-xl border border-white/15 px-4 py-3 text-center text-sm font-semibold text-white hover:bg-white/5"
              >
                Sign in
              </Link>
              <Link
                href="/register"
                className="rounded-xl bg-[var(--aq-blue)] px-4 py-3 text-center text-sm font-semibold text-white hover:opacity-90"
              >
                Create account
              </Link>
            </div>
          </section>
        </div>
      )}
    </main>
  );
}

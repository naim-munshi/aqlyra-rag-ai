/** Only readiness GETs can be retried. A caller submits its own POST once. */
export const LOGIN_READINESS_MAX_ATTEMPTS = 7;
export const LOGIN_READINESS_INTERVAL_MS = 3500;
export const LOGIN_READINESS_TIMEOUT_MS = 11000;
const maxWaitMs = 100_000;

function delayFor(response: Response): number {
  const raw = response.headers.get("retry-after")?.trim() ?? "";
  const delay = /^\d+$/.test(raw) ? Number(raw) * 1000 : Date.parse(raw) - Date.now();
  if (!Number.isNaN(delay)) return Math.max(LOGIN_READINESS_INTERVAL_MS, delay);
  return response.status === 429 ? 60_000 : LOGIN_READINESS_INTERVAL_MS;
}

function pause(ms: number, signal?: AbortSignal) {
  return new Promise<void>((resolve) => {
    const timer = setTimeout(finish, ms);
    function finish() {
      clearTimeout(timer);
      signal?.removeEventListener("abort", finish);
      resolve();
    }
    signal?.addEventListener("abort", finish, { once: true });
  });
}

export async function waitForBackendReady(signal?: AbortSignal, onUnavailable?: (retryAt: number) => void): Promise<boolean> {
  const deadline = Date.now() + maxWaitMs;
  for (let attempt = 1; attempt <= LOGIN_READINESS_MAX_ATTEMPTS; attempt++) {
    const remaining = deadline - Date.now();
    if (signal?.aborted || remaining <= 0) return false;
    const controller = new AbortController();
    const cancel = () => controller.abort();
    signal?.addEventListener("abort", cancel, { once: true });
    const timer = setTimeout(cancel, Math.min(remaining, LOGIN_READINESS_TIMEOUT_MS));
    let delay = LOGIN_READINESS_INTERVAL_MS;
    try {
      const response = await fetch("/api/health", {
        method: "GET", credentials: "omit", cache: "no-store",
        redirect: "error", signal: controller.signal,
      });
      if (response.status === 200) {
        const body: unknown = await response.json();
        if (typeof body === "object" && body !== null && "status" in body &&
            body.status === "ready" && !controller.signal.aborted && Date.now() < deadline) {
          return true;
        }
      } else if (response.status === 429 || response.status >= 500) {
        delay = delayFor(response);
      } else {
        return false;
      }
    } catch {
      // A cold instance can timeout or return a temporary HTML loading page.
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", cancel);
    }
    if (signal?.aborted) return false;
    if (attempt === LOGIN_READINESS_MAX_ATTEMPTS || Date.now() + delay >= deadline) {
      onUnavailable?.(Date.now() + delay);
      return false;
    }
    await pause(delay, signal);
  }
  return false;
}

export function busyMessage(response: Response, action: "chat" | "sign-in") {
  const seconds = response.headers.get("retry-after")?.trim() ?? "";
  const retry = /^[1-9]\d{0,4}$/.test(seconds)
    ? `Please try again in ${seconds} seconds.`
    : "Please try again later.";
  return action === "chat"
    ? `Chat is busy or a request limit was reached. ${retry}`
    : `Sign-in is temporarily rate limited. ${retry}`;
}

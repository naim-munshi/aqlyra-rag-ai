import type {
  AgentApiError, AgentRunDetail, AgentRunSummary, AgentUsageDashboard,
} from "@/types/agent-harness";

type View = {
  setRuns: (runs: AgentRunSummary[]) => void;
  setUsage: (usage: AgentUsageDashboard | null) => void;
  setSelected: (run: AgentRunDetail | null) => void;
  setLoading: (value: boolean) => void;
  setDetailLoading: (value: boolean) => void;
  setError: (value: string) => void;
};

function messageFrom(data: AgentApiError | null, fallback: string) {
  if (typeof data?.detail === "string") return data.detail;
  if (data?.detail && !Array.isArray(data.detail)) {
    return data.detail.message ?? fallback;
  }
  return fallback;
}

export function createTraceReader(view: View, request: typeof fetch = fetch) {
  let overview: AbortController | undefined;
  let detail: AbortController | undefined;

  function abort() {
    overview?.abort();
    detail?.abort();
  }

  function clear() {
    abort();
    view.setSelected(null);
    view.setUsage(null);
    view.setRuns([]);
    view.setDetailLoading(false);
    view.setLoading(false);
  }

  function denied(response: Response) {
    if (response.status !== 401 && response.status !== 403) return false;
    clear();
    view.setError("Access to your research traces is unavailable. Check your session.");
    return true;
  }

  async function loadUsage(signal: AbortSignal) {
    try {
      const response = await request("/api/agent-harness/usage?days=14", { cache: "no-store", signal });
      if (signal.aborted || denied(response) || !response.ok) return;
      const data = await response.json() as AgentUsageDashboard;
      if (!signal.aborted && Array.isArray(data?.daily_usage)) view.setUsage(data);
    } catch {
      // A missing roll-up does not prevent the run list from loading.
    }
  }

  async function refresh() {
    clear();
    overview = new AbortController();
    const { signal } = overview;
    view.setLoading(true);
    view.setError("");
    try {
      const response = await request("/api/agent-harness/runs?limit=50", { cache: "no-store", signal });
      if (signal.aborted || denied(response)) return;
      const data = await response.json() as AgentRunSummary[] | AgentApiError;
      if (signal.aborted) return;
      if (!response.ok || !Array.isArray(data)) {
        view.setError(messageFrom(data as AgentApiError, "Unable to load traces."));
        return;
      }
      view.setRuns(data);
      void loadUsage(signal);
    } catch {
      if (!signal.aborted) view.setError("Trace service is unavailable.");
    } finally {
      if (!signal.aborted) view.setLoading(false);
    }
  }

  async function openRun(runId: string) {
    detail?.abort();
    detail = new AbortController();
    const { signal } = detail;
    view.setSelected(null);
    view.setDetailLoading(true);
    view.setError("");
    try {
      const response = await request(
        `/api/agent-harness/runs/${encodeURIComponent(runId)}`,
        { cache: "no-store", signal },
      );
      if (signal.aborted || denied(response)) return;
      const data = await response.json() as AgentRunDetail | AgentApiError;
      if (signal.aborted) return;
      if (!response.ok || !data || !("steps" in data) || !Array.isArray(data.steps) || data.id !== runId) {
        view.setError(messageFrom(data as AgentApiError, "Unable to load trace detail."));
        return;
      }
      view.setSelected(data);
    } catch {
      if (!signal.aborted) view.setError("Trace detail is unavailable.");
    } finally {
      if (!signal.aborted) view.setDetailLoading(false);
    }
  }

  return { refresh, openRun, abort };
}

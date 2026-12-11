export const dynamic = "force-dynamic";
export const maxDuration = 20;

const NO_STORE_HEADERS = {
  "Cache-Control": "no-store, max-age=0",
};
const WARMUP_HEADERS = {
  ...NO_STORE_HEADERS,
  "Retry-After": "10",
};

// Publish only platform commit identifiers. Health remains backward compatible:
// an old backend with no revision is ready if its dependency contract is ready,
// but the separate release synchronization gate must reject missing metadata.
function validGitSha(value: unknown): value is string {
 return typeof value === "string" && /^[0-9a-f]{40}$/.test(value);
}

export async function GET() {
  const configuredBaseUrl =
    process.env.BACKEND_API_URL?.trim();

  if (!configuredBaseUrl) {
    return Response.json(
      {
        status: "unavailable",
      },
      {
        status: 503,
        headers: WARMUP_HEADERS,
      },
    );
  }

  const baseUrl =
    configuredBaseUrl.replace(
      /\/+$/,
      "",
    );

  const controller =
    new AbortController();

  const timeout = setTimeout(
    () => controller.abort(),
    10000,
  );

  try {
    const response = await fetch(
      `${baseUrl}/readiness`,
      {
        method: "GET",
        cache: "no-store",
        redirect: "error",
        signal: controller.signal,
      },
    );

    const requestId =
      response.headers.get(
        "x-request-id",
      );

    const headers: Record<
      string,
      string
    > = {
      ...NO_STORE_HEADERS,
    };

    if (requestId) {
      headers["X-Request-ID"] =
        requestId;
    }

    // A platform warm-up page or a JSON error can still return HTTP 200.
    const payload = response.ok ? await response.json().catch(() => null) : null;
    if (response.status !== 200 || payload?.status !== "ready") {
      return Response.json(
        {
          status: "unavailable",
        },
        {
          status: 503,
          headers: { ...headers, "Retry-After": "10" },
        },
      );
    }

    const frontendSha = process.env.VERCEL_GIT_COMMIT_SHA;
    const backendSha = payload.deployment_git_sha;
    return Response.json(
      {
        status: "ready",
        ...(validGitSha(frontendSha) ? { frontend_git_sha: frontendSha } : {}),
        ...(validGitSha(backendSha) ? { backend_git_sha: backendSha } : {}),
      },
      {
        status: 200,
        headers,
      },
    );
  } catch {
    return Response.json(
      {
        status: "unavailable",
      },
      {
        status: 503,
        headers: WARMUP_HEADERS,
      },
    );
  } finally {
    clearTimeout(
      timeout,
    );
  }
}

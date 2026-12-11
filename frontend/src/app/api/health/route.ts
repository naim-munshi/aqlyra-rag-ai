export const dynamic = "force-dynamic";
export const maxDuration = 20;

const NO_STORE_HEADERS = {
  "Cache-Control": "no-store, max-age=0",
};
const WARMUP_HEADERS = {
  ...NO_STORE_HEADERS,
  "Retry-After": "10",
};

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

    // Keep rate limiting distinguishable from a sleeping backend. Do not
    // expose upstream bodies or treat a 429 as a retryable warm-up 503.
    if (response.status === 429) {
      return Response.json(
        { status: "unavailable" },
        { status: 429, headers: { ...headers, "Retry-After": response.headers.get("retry-after") || "60" } },
      );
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

    return Response.json(
      {
        status: "ready",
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

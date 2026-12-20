import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { busyMessage, waitForBackendReady } from "../src/lib/status/wait-for-backend-ready.ts";

const ready = () => Response.json({ status: "ready" });
const limited = (seconds) => new Response("Platform busy", {
  status: 429, headers: { "Retry-After": String(seconds) },
});

test("cold start respects Retry-After and sends only public GETs", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"], now: 0 });
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    calls.push([url, options]);
    return calls.length === 1 ? limited(60) : ready();
  });
  const result = waitForBackendReady();
  await new Promise(resolve => setImmediate(resolve));
  t.mock.timers.tick(59_999);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 1);
  t.mock.timers.tick(1);
  assert.equal(await result, true);
  assert.equal(calls.length, 2);
  for (const [url, options] of calls) {
    assert.equal(url, "/api/health");
    assert.equal(options.method, "GET");
    assert.equal(options.credentials, "omit");
    assert.equal(options.body, undefined);
    assert.equal(options.redirect, "error");
  }
});

test("a long cooldown stops without early polling", async (t) => {
  const get = t.mock.method(globalThis, "fetch", async () => limited(3600));
  assert.equal(await waitForBackendReady(), false);
  assert.equal(get.mock.callCount(), 1);
});

test("leaving the screen cancels a pending warm-up", async (t) => {
  const controller = new AbortController();
  const get = t.mock.method(globalThis, "fetch", async () => limited(60));
  const pending = waitForBackendReady(controller.signal);
  await new Promise(resolve => setImmediate(resolve));
  controller.abort();
  assert.equal(await pending, false);
  assert.equal(get.mock.callCount(), 1);
});

test("an unrelated HTTP 200 cannot authorize a submission", async (t) => {
  const get = t.mock.method(globalThis, "fetch", async () =>
    Response.json({ status: "loading" }, { status: 200 }));
  const controller = new AbortController();
  const pending = waitForBackendReady(controller.signal);
  await new Promise(resolve => setImmediate(resolve));
  controller.abort();
  assert.equal(await pending, false);
  assert.equal(get.mock.callCount(), 1);
});

test("429 does not tell guests that login can bypass a service limit", () => {
  assert.doesNotMatch(busyMessage(limited(60), "chat"), /log in|chat limit reached/i);
  assert.match(busyMessage(limited(60), "chat"), /60 seconds/);
  assert.match(busyMessage(limited(90), "sign-in"), /90 seconds/);
  assert.doesNotMatch(busyMessage(limited("unsafe"), "sign-in"), /unsafe/);
});

for (const [component, route] of [["guest/guest-chat", "guest/chat"], ["auth/google-sign-in-button", "auth/google"]]) {
  test(component + " waits for readiness before its only POST", () => {
    const source = readFileSync(new URL("../src/components/" + component + ".tsx", import.meta.url), "utf8");
    const beforePost = source.split('fetch("/api/' + route + '"');
    assert.equal(beforePost.length, 2);
    assert.match(beforePost[0], /await waitForBackendReady\(operation.signal\)/);
    assert.match(beforePost[0], /if \(operation.signal.aborted\) return/);
    assert.match(beforePost[0], /if \(!ready\) \{[^}]*return;/);
    assert.match(beforePost[1], /busyMessage\(/);
    assert.equal((source.match(/method: "POST"/g) || []).length, 1);
  });
}

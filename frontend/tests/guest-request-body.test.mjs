import assert from "node:assert/strict";
import test from "node:test";
import { guestRequestBody } from "../src/lib/guest/request-body.ts";

const pair = (content) => [{ role: "user", content: "why?" }, { role: "assistant", content }];

test("keeps at most two recent pairs without changing visible history", () => {
  const turns = [...pair("old"), ...pair("second"), ...pair("latest")];
  assert.deepEqual(JSON.parse(guestRequestBody("more", turns)).history, turns.slice(-4));
  assert.equal(turns.length, 6);
});

test("long multilingual answers drop only oldest complete pairs", () => {
  const latest = pair("語".repeat(4000));
  const turns = [...pair("ক".repeat(4000)), ...latest];
  const message = "কেন";
  const body = guestRequestBody(message, turns);
  assert.ok(Buffer.byteLength(body) <= 20_000);
  assert.deepEqual(JSON.parse(body), { message, history: latest });
  assert.equal(turns.length, 4);
});

test("counts JSON escapes and preserves the entire current request", () => {
  const message = "🙂".repeat(400);
  const body = guestRequestBody(message, pair("\u0001".repeat(4000)));
  assert.deepEqual(JSON.parse(body), { message, history: [] });
  assert.throws(() => guestRequestBody("x".repeat(20_000), []), RangeError);
});

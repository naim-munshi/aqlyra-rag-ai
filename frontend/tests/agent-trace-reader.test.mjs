import assert from "node:assert/strict";
import test from "node:test";
import { createTraceReader } from "../src/lib/agent/trace-reader.ts";

function setup() {
  const state = {};
  const pending = [];
  const view = Object.fromEntries(["Runs", "Usage", "Selected", "Loading", "DetailLoading", "Error"]
    .map(key => ["set" + key, value => { state[key] = value; }]));
  // Ignore abort in this transport to simulate late body delivery.
  const reader = createTraceReader(view, () => new Promise(resolve => pending.push(resolve)));
  return { reader, state, pending };
}

test("late responses cannot overwrite a newer trace or accept the wrong ID", async () => {
  const { reader, state, pending } = setup();
  const first = reader.openRun("first");
  const second = reader.openRun("second");
  pending[1](Response.json({ id: "second", steps: [] }));
  await second;
  pending[0](Response.json({ id: "first", steps: [] }));
  await first;
  assert.equal(state.Selected.id, "second");
  const third = reader.openRun("third");
  pending[2](Response.json({ id: "other", steps: [] }));
  await third;
  assert.equal(state.Selected, null);
  assert.ok(state.Error);
});

for (const status of [401, 403]) {
  test("a denied detail clears private state and invalidates delayed usage " + status, async () => {
    const { reader, state, pending } = setup();
    const list = reader.refresh();
    pending[0](Response.json([{ id: "first" }]));
    await list;
    const detail = reader.openRun("first");
    pending[2](new Response(null, { status }));
    await detail;
    pending[1](Response.json({ daily_usage: [{}] }));
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(state.Runs, []);
    assert.equal(state.Selected, null);
    assert.equal(state.Usage, null);
    assert.equal(state.DetailLoading, false);
    assert.ok(state.Error);
  });
}

test("failed refresh clears previously rendered runs, usage and selection", async () => {
  const { reader, state, pending } = setup();
  const list = reader.refresh();
  pending[0](Response.json([{ id: "first" }]));
  await list;
  pending[1](Response.json({ daily_usage: [{}] }));
  await new Promise(resolve => setImmediate(resolve));
  const detail = reader.openRun("first");
  pending[2](Response.json({ id: "first", steps: [] }));
  await detail;
  assert.equal(state.Selected.id, "first");
  assert.equal(state.Usage.daily_usage.length, 1);
  const refresh = reader.refresh();
  pending[3](new Response(null, { status: 401 }));
  await refresh;
  assert.deepEqual(state.Runs, []);
  assert.equal(state.Selected, null);
  assert.equal(state.Usage, null);
  assert.equal(state.Loading, false);
});

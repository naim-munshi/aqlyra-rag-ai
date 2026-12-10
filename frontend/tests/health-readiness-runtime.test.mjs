import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { stripTypeScriptTypes } from 'node:module';
import test from 'node:test';
import vm from 'node:vm';
const source = readFileSync(new URL('../src/app/api/health/route.ts', import.meta.url), 'utf8');
const code = stripTypeScriptTypes(source).replaceAll('export ', '') + '\nGET;';
function route(fetch, env = { BACKEND_API_URL: 'https://backend.invalid/api/v1/' }) {
  return vm.runInNewContext(code, { process: { env }, fetch, Response, AbortController, setTimeout, clearTimeout });
}
test('reports ready only when the upstream sends its readiness contract', async () => {
  const get = route(async (url, options) => {
    assert.equal(url, 'https://backend.invalid/api/v1/readiness');
    assert.equal(options.redirect, 'error');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.method, 'GET');
    return Response.json({ status: 'ready', checks: { database: 'ready' } }, { headers: { 'X-Request-ID': 'test-request' } });
  });
  const response = await get();
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { status: 'ready' });
  assert.equal(response.headers.get('x-request-id'), 'test-request');
});
for (const [name, fetch] of [
  ['200 HTML warm-up', async () => new Response('<html>Starting</html>', { headers: { 'Content-Type': 'text/html' } })],
  ['200 not ready', async () => Response.json({ status: 'starting' })],
  ['201 ready-shaped payload', async () => Response.json({ status: 'ready' }, { status: 201 })],
  ['503 upstream failure', async () => Response.json({ status: 'ready' }, { status: 503 })],
  ['redirect or network failure', async () => { throw new TypeError('fetch failed'); }],
]) {
  test(name + ' is reported as unavailable', async () => {
    const response = await route(fetch)();
    assert.equal(response.status, 503);
    assert.equal(response.headers.get('retry-after'), '10');
    assert.match(response.headers.get('cache-control'), /no-store/);
    assert.deepEqual(await response.json(), { status: 'unavailable' });
  });
}
test('missing backend configuration does not send requests', async () => {
  const response = await route(() => assert.fail('fetch should not run'), {})();
  assert.equal(response.status, 503);
});

test('forwards only validated platform and upstream commit identifiers', async () => {
  const front = 'a'.repeat(40);
  const back = 'b'.repeat(40);
  const get = route(async () => Response.json({
    status: 'ready', deployment_git_sha: back,
    checks: { database: 'ready' }, internal: 'must-not-propagate',
  }), { BACKEND_API_URL: 'https://backend.invalid/api/v1/', VERCEL_GIT_COMMIT_SHA: front });
  const response = await get();
  assert.equal(response.status, 200);
  assert.match(response.headers.get('cache-control'), /no-store/);
  assert.deepEqual(await response.json(), {
    status: 'ready', frontend_git_sha: front, backend_git_sha: back,
  });
});
test('malformed revisions never leak into health response', async () => {
  const get = route(async () => Response.json({
    status: 'ready', deployment_git_sha: 'private-upstream-diagnostic',
  }), { BACKEND_API_URL: 'https://backend.invalid/api/v1/', VERCEL_GIT_COMMIT_SHA: 'private-env-value' });
  assert.deepEqual(await (await get()).json(), { status: 'ready' });
});

test('legacy upstream missing revision stays ready, but exposes no invented backend SHA', async () => {
  const front = 'a'.repeat(40);
  const get = route(async () => Response.json({ status: 'ready' }),
    { BACKEND_API_URL: 'https://backend.invalid/api/v1/', VERCEL_GIT_COMMIT_SHA: front });
  const response = await get();
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { status: 'ready', frontend_git_sha: front });
});

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const source = readFileSync(
  new URL("../src/app/api/voice/session/route.ts", import.meta.url), "utf8",
);

test("voice token minting is same-origin and requires authenticated session", () => {
  assert.match(source, /hasTrustedRequestOrigin\(request\)/);
  assert.match(source, /Untrusted request origin/);
  assert.match(source, /status: 403/);
  assert.match(source, /getAccessToken\(\)/);
  assert.match(source, /status: 401/);
  assert.match(source, /readBoundedJson\(request, 16384\)/);
  assert.match(source, /privateJsonResponse/);
  assert.doesNotMatch(source, /NextResponse\.json/);
});

test("voice request only forwards the scoped authenticated session token", () => {
  assert.match(source, /Authorization:/);
  assert.match(source, /backendUrl\(/);
  assert.doesNotMatch(source, /LIVEKIT_API_SECRET|LIVEKIT_API_KEY|NEXT_PUBLIC_LIVEKIT/);
});


test("every voice proxy JSON response uses the current private response helper", () => {
  const tree = ts.createSourceFile("voice-session.ts", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
  let count = 0;
  function visit(node) {
    if (ts.isReturnStatement(node) && node.expression) {
      assert.ok(ts.isCallExpression(node.expression), "unexpected response construction");
      assert.equal(node.expression.expression.getText(tree), "privateJsonResponse");
      count += 1;
    }
    ts.forEachChild(node, visit);
  }
  // Inspect the POST body, excluding callback returns used for request parsing.
  const post = tree.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === "POST");
  assert.ok(post?.body);
  visit(post.body);
  assert.equal(count, 7);
});

test("private helper overrides cacheable upstream headers on voice responses", () => {
  const helper = readFileSync(new URL("../src/lib/security/private-json.ts", import.meta.url), "utf8");
  const compiled = ts.transpileModule(helper, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const exports = {};
  new Function("exports", compiled)(exports);
  for (const status of [200, 400, 401, 403, 413, 422, 429, 502, 503]) {
    const response = exports.privateJsonResponse({ detail: "synthetic" }, {
      status, headers: { "Cache-Control": "public, max-age=3600", Vary: "Origin" },
    });
    assert.equal(response.status, status);
    assert.match(response.headers.get("cache-control"), /private, no-store/);
    assert.equal(response.headers.get("pragma"), "no-cache");
    assert.equal(response.headers.get("expires"), "0");
    assert.match(response.headers.get("vary"), /Cookie/);
  }
});

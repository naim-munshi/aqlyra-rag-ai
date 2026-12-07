import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const login = read("../src/app/login/page.tsx");
const guestPage = read("../src/app/guest/page.tsx");
const guest = read("../src/components/guest/guest-chat.tsx");
const proxy = read("../src/app/api/guest/chat/route.ts");
const visitProxy = read("../src/app/api/guest/visit/route.ts");
const admin = read("../src/app/api/admin/guest-traffic/route.ts");

test("real login offers a guest chat path instead of scripted demo", () => {
  assert.match(login, /href="\/guest"/);
  assert.match(login, /Continue without login/);
});

test("signed-out chat has no guest badge and shares the login prompt for both advanced actions", () => {
  assert.doesNotMatch(guest, /Guest Chat · limited access/);
  assert.doesNotMatch(guestPage, /title: "Guest Chat/);
  assert.doesNotMatch(login, /Guest messages|Limited AI chat/);
  assert.match(guest, /For more advanced work, please log in\./);
  for (const label of ["Upload files", "Start voice call"]) {
    assert.match(guest, new RegExp(String.raw`<button type="button" aria-label="${label}" aria-haspopup="dialog"\s+onClick=\{showLoginPrompt\}`));
  }
  assert.match(guest, /loginDialog\.current\?\.showModal\(\)/);
  assert.match(guest, /<dialog ref=\{loginDialog\} aria-labelledby="advanced-login-title"/);
  assert.match(guest, /<Link href="\/login"/);
  assert.doesNotMatch(guest, /<input[^>]+type="file"|getUserMedia\(/);
});

test("signed-out chat retains its privacy and hourly limits disclosure", () => {
  assert.match(guest, /<summary[^>]*>Chat privacy and limits<\/summary>/);
  assert.match(guest, /IP address/);
  assert.match(guest, /rate-limit counter/);
  assert.match(guest, /not saved/);
  assert.match(guest, /external AI provider/);
  assert.match(guest, /privacy terms/);
  assert.match(guest, /\/api\/guest\/chat/);
  assert.doesNotMatch(guest, /localStorage/);
});

test("guest proxy signs body and Vercel-controlled IP, not browser headers", () => {
  assert.match(proxy, /process\.env\.VERCEL === "1"/);
  assert.match(proxy, /x-vercel-forwarded-for/);
  assert.match(proxy, /createHmac\("sha256", secret\)/);
  assert.match(proxy, /createHash\("sha256"\)/);
  assert.match(proxy, /X-Aqlyra-Guest-Signature/);
  assert.match(proxy, /\.update\("chat:"/);
  assert.match(visitProxy, /\.update\("visit:"/);
  assert.match(proxy, /backendUrl\("\/guest\/chat"\)/);
  assert.match(proxy, /"Cache-Control": "private, no-store"/);
  assert.doesNotMatch(proxy, /getAccessToken/);
});

test("guest IP admin proxy requires an authenticated JWT cookie", () => {
  assert.match(admin, /getAccessToken/);
  assert.match(admin, /if \(!token\)/);
  assert.match(admin, /backendUrl\("\/admin\/guest-traffic"\)/);
});


test("real guest chat only appears after public release flag is enabled", () => {
  assert.match(login, /NEXT_PUBLIC_AQLYRA_GUEST_ENABLED === "true"/);
  assert.match(guestPage, /NEXT_PUBLIC_AQLYRA_GUEST_ENABLED !== "true"/);
  assert.match(guestPage, /redirect\("\/login"\)/);
});


test("guest API routes refuse all traffic until accepted public rollout", () => {
  for (const source of [proxy, visitProxy]) {
    assert.match(source, /NEXT_PUBLIC_AQLYRA_GUEST_ENABLED !== "true"/);
    assert.match(source, /x-vercel-forwarded-for/);
    assert.doesNotMatch(source, /request\.headers\.get\("x-forwarded-for"\)/);
    assert.match(source, /createHmac\("sha256", secret\)/);
  }
});

test("guest proxy enforces a byte cap while streaming, before JSON parsing", () => {
  assert.doesNotMatch(proxy, /await request\.text\(\)/);
  assert.match(proxy, /request\.body\?\.getReader\(\)/);
  assert.match(proxy, /Number\.isSafeInteger\(length\)/);
  assert.match(proxy, /totalBytes \+= value\.byteLength/);
  assert.match(proxy, /totalBytes > maxBodyBytes/);
  assert.match(proxy, /reader\.cancel\(\)/);
  assert.match(proxy, /TextDecoder\("utf-8", \{ fatal: true \}\)/);
  assert.match(proxy, /status: 413/);
});

test("root opens text chat only for signed-out visitors when rollout is enabled", () => {
  const home = read("../src/app/page.tsx");
  assert.match(home, /if \(!user\)\s*\{\s*if \(process\.env\.NEXT_PUBLIC_AQLYRA_GUEST_ENABLED === "true"\)\s*\{\s*return <GuestChat \/>;/);
  assert.match(home, /return <PublicHomePage \/>/);
  assert.match(home, /return <ResponsiveWorkspaceShell user=\{user\} \/>/);
  assert.match(home, /return <SessionServiceUnavailable \/>/);
});

test("guest composer sends Enter without swallowing multiline or IME input", () => {
  assert.match(guest, /event\.key === "Enter" && !event\.shiftKey && !event\.nativeEvent\.isComposing/);
  assert.match(guest, /event\.currentTarget\.form\?\.requestSubmit\(\)/);
  assert.match(guest, /inFlight\.current = true/);
  assert.match(guest, /role="status"[^>]*>Aqlyra is replying/);
});

test("signed-out workspace shows real feature labels but sends all private actions to a login dialog", () => {
  const nav = read("../src/components/guest/guest-workspace-navigation.tsx");
  assert.match(nav, /aria-label="Aqlyra workspace"/);
  assert.match(nav, /aria-current="page"[\s\S]+Converse/);
  for (const name of ["Knowledge", "Documents", "AI Files", "Study Abroad"]) {
    assert.ok(nav.includes(`name: "${name}"`), name);
  }
  assert.match(nav, /aria-haspopup="dialog"\s+onClick=\{\(\) => onPrivateFeature\(name\)\}/);
  assert.match(guest, /onPrivateFeature=\{showFeatureLogin\}/);
  assert.match(guest, /setPrivateFeature\(feature\);\s+loginDialog\.current\?\.showModal\(\)/);
  assert.doesNotMatch(nav, /fetch\(|useRouter|ConversationHistory|ResponsiveWorkspaceShell/);
});

test("guest New chat clears local conversation and draft without opening private APIs", () => {
  assert.match(guest, /function startNewChat\(\)\s*\{\s*if \(inFlight\.current\) return;\s*setTurns\(\[\]\);\s*setMessage\(""\);\s*setError\(""\)/);
  assert.match(guest, /Log in to use Knowledge and ask questions about your private documents\./);
});

test("desktop workspace keeps a direct sign-in link at the bottom while the header offers mobile sign-in", () => {
  const nav = read("../src/components/guest/guest-workspace-navigation.tsx");
  assert.match(nav, /<\/nav>\s*<div className="hidden md:sticky md:bottom-0 md:mt-auto md:block[^"]*">\s*<Link href="\/login" prefetch=\{false\}[^>]*>[\s\S]*?Sign in\s*<\/Link>/);
  assert.match(guest, /<header[\s\S]+?<Link href="\/login"[^>]*>Sign in<\/Link>[\s\S]+?<\/header>/);
});

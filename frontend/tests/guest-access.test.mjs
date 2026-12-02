import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const home = read("../src/app/page.tsx");
const login = read("../src/app/login/page.tsx");
const guestPage = read("../src/app/guest/page.tsx");
const chat = read("../src/components/guest/guest-chat.tsx");
const proxy = read("../src/app/api/guest/chat/route.ts");
const upload = read("../src/app/api/documents/upload/route.ts");

test("signed-out homepage opens public chat after the explicit rollout flag is enabled", () => {
  assert.match(home, /NEXT_PUBLIC_AQLYRA_GUEST_ENABLED === "true"/);
  assert.match(home, /<GuestChat\s*\/>/);
  assert.match(home, /if \(!user\)/);
});

test("public chat has no guest-mode label and persists only browser-local history", () => {
  assert.doesNotMatch(chat, /Guest Chat|Guest mode|limited access/i);
  assert.match(chat, /aqlyra:public-chat:v1/);
  assert.match(chat, /window\.localStorage\.getItem/);
  assert.match(chat, /window\.localStorage\.setItem/);
  assert.match(chat, /window\.localStorage\.removeItem/);
  assert.match(chat, /if \(!historyReady\) return;/);
  assert.match(chat, /window\.queueMicrotask\(\(\) => \{\s*setTurns\(restoredTurns\);\s*setHistoryReady\(true\);\s*\}\);/);
  assert.match(chat, /Conversations stay in this browser/);
  assert.match(chat, /Clear browser site data to remove them/);
  assert.match(chat, /external AI provider/);
  assert.match(chat, /\/api\/guest\/chat/);
  assert.doesNotMatch(chat, /\/api\/guest\/visit/);
});

test("attempting to upload opens an account-required dialog", () => {
  assert.match(chat, /Upload a file \(sign in required\)/);
  assert.match(chat, /setLoginPromptOpen\(true\)/);
  assert.match(chat, /role="dialog"/);
  assert.match(chat, /aria-modal="true"/);
  assert.match(chat, /href="\/login"/);
  assert.match(chat, /href="\/register"/);
});

test("private document upload remains protected by the authenticated BFF", () => {
  assert.match(upload, /getAccessToken/);
  assert.match(upload, /if \(!accessToken\)/);
  assert.match(upload, /status: 401/);
});

test("login page no longer duplicates the anonymous entry route", () => {
  assert.doesNotMatch(login, /Continue without login/);
  assert.doesNotMatch(login, /href="\/guest"/);
});

test("the legacy /guest path redirects to the new homepage", () => {
  assert.match(guestPage, /redirect\("\/"\)/);
});

test("public chat proxy signs the body and Vercel-controlled IP, not browser headers", () => {
  assert.match(proxy, /process\.env\.VERCEL === "1"/);
  assert.match(proxy, /x-vercel-forwarded-for/);
  assert.match(proxy, /createHmac\("sha256", secret\)/);
  assert.match(proxy, /createHash\("sha256"\)/);
  assert.match(proxy, /X-Aqlyra-Guest-Signature/);
  assert.match(proxy, /backendUrl\("\/guest\/chat"\)/);
  assert.match(proxy, /"Cache-Control": "private, no-store"/);
  assert.doesNotMatch(proxy, /getAccessToken/);
});

test("public chat proxy enforces a streaming byte cap before JSON parsing", () => {
  assert.doesNotMatch(proxy, /await request\.text\(\)/);
  assert.match(proxy, /request\.body\?\.getReader\(\)/);
  assert.match(proxy, /Number\.isSafeInteger\(length\)/);
  assert.match(proxy, /totalBytes \+= value\.byteLength/);
  assert.match(proxy, /totalBytes > maxBodyBytes/);
  assert.match(proxy, /reader\.cancel\(\)/);
  assert.match(proxy, /TextDecoder\("utf-8", \{ fatal: true \}\)/);
  assert.match(proxy, /status: 413/);
});

test("guest traffic administrator route still requires an authenticated JWT cookie", () => {
  const admin = read("../src/app/api/admin/guest-traffic/route.ts");
  assert.match(admin, /getAccessToken/);
  assert.match(admin, /if \(!token\)/);
  assert.match(admin, /backendUrl\("\/admin\/guest-traffic"\)/);
});

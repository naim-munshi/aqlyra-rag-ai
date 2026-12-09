import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const home = source("../src/components/marketing/public-home.tsx");
const fixture = source("../../demo/fixtures/synthetic_support_policy.txt");

test("Aqlyra home names the audience and retains the live entry points", () => {
  assert.match(home, /students and researchers/);
  assert.match(home, /Ask your documents\./);
  assert.match(home, /href="\/login"[\s\S]*Open Aqlyra AI/);
  assert.match(home, /href="\/register"[\s\S]*Create an account/);
  assert.match(home, /href=\{repositoryUrl\}[\s\S]*View source on GitHub/);
});

test("the synthetic example quotes the repository fixture without posing as model output", () => {
  const quote = fixture.split("\n").find((line) => line.startsWith("Support hours:"));
  assert.ok(quote);
  assert.ok(home.includes(quote));
  assert.match(home, /Synthetic example · Not live output/);
  assert.match(home, /\/blob\/[a-f0-9]{40}\/demo\/fixtures\/synthetic_support_policy\.txt/);
  assert.match(fixture, /No refund deadline is defined in this document/);
  assert.match(home, /does not define a refund deadline/);
  assert.doesNotMatch(home, /fetch\(|href="\/demo"/);
});

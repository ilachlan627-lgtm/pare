import assert from "node:assert/strict";
import { afterEach, beforeEach, describe, test } from "node:test";

import worker, { __resetForTests, expiryFor, issueKey, planFor, pyJson, readKey } from "../src/index.js";

// The same seed and fixtures as tests/test_pro.py: both sides must produce identical keys.
const SEED = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f";
const PUBLIC = "03a107bff3ce10be1d70dd18e74bc09967e4d6309ba50d5f1ddc8664125531b8";
const FIXTURE_TEAM =
  "PARE1.eyJjdXN0b21lciI6IkFjbWUgUHR5IEx0ZCIsImV4cCI6IjIwMjctMDEtMTIiLCJpZCI6ImxpY18wMTIzNDU2Nzg5YWJjZGVmIiwicGxh" +
  "biI6InRlYW0iLCJyZXBvcyI6MjUsInN1YiI6InN1Yl8wMXRlc3RzdWJzY3JpcHRpb24wMDAwMDAifQ.N4DL_vlxnBGF54GllgqWINsdCrXaZUyy" +
  "6_b25Y0fkWpH0R92ZBSl3-v4URTAHFi5FJ1CLlHaN2t98ZDwF4MeDQ";
const FIXTURE_BUSINESS =
  "PARE1.eyJjdXN0b21lciI6IlpvXHUwMGViIE1cdTAwZmNsbGVyIFx1MjAxNCBcdWQ4M2RcdWRlMDAiLCJleHAiOiIyMDI3LTAyLTAxIiwiaWQi" +
  "OiJsaWNfZmVkY2JhOTg3NjU0MzIxMCIsInBsYW4iOiJidXNpbmVzcyIsInN1YiI6InN1Yl8wMWFub3RoZXJzdWJzY3JpcHRpb24wMDAwIn0.xSgf" +
  "1-wfNXHmEEMYoc9wBTPP7gQ4VQWwMHM0_PQn9leVjrclwB8PO9k0GS52p1fStRlN9FZrpOWCLt445aTzCg";
const FIXTURE_FORGED =
  "PARE1.eyJjdXN0b21lciI6Ik1hbGxvcnkiLCJleHAiOiIyMDk5LTAxLTAxIiwiaWQiOiJsaWNfZm9yZ2VkIiwicGxhbiI6ImJ1c2luZXNzIiwi" +
  "c3ViIjoic3ViXzAxdGVzdHN1YnNjcmlwdGlvbjAwMDAwMCJ9.h0spcMI-BnMDNFZjL16NPOPs_EfAZHY33fwANNSMyplNa02OLez6tVkFZ9QEqmHK" +
  "ESQ4Ji-3-3aR_cxSlVGbAg";
const FIXTURE_NO_SUB =
  "PARE1.eyJjdXN0b21lciI6Ik9sZCBDbyIsImV4cCI6IjIwMjctMDEtMTIiLCJpZCI6ImxpY19tYW51YWwiLCJwbGFuIjoidGVhbSIsInJlcG9zIjoy" +
  "NX0.X4t_bbi8s6xV6sTVgCD_gXWFZrUjryjxfQtm_N32wu9Vz0_uFUysxnEb23yDDHZ3TvndJnFpOoYbm8yxzgBgDw";

const ORIGIN = "https://ilachlan627-lgtm.github.io";
const STARTER = "pri_01starter00000000000000000";
const TEAM = "pri_01team0000000000000000000";
const BUSINESS = "pri_01business000000000000000";
const SUB = "sub_01testsubscription000000";
const TXN = "txn_01testtransaction0000000";
const CTM = "ctm_01testcustomer00000000000";

const ENV = {
  PARE_SIGNING_KEY: SEED,
  PARE_PUBLIC_KEY: PUBLIC,
  PADDLE_API_KEY: "pdl_test_key",
  PRICE_STARTER: STARTER,
  PRICE_TEAM: TEAM,
  PRICE_BUSINESS: BUSINESS,
  ALLOWED_ORIGINS: ORIGIN,
  PADDLE_API_BASE: "https://paddle.test",
  RETRY_DELAY_MS: 0,
};

// --- a fake Paddle API ------------------------------------------------------

let paddle;      // { "/transactions/txn_..": object | status number | function }
let calls;
const realFetch = globalThis.fetch;

function txn(over = {}) {
  return {
    id: TXN, status: "completed", customer_id: CTM, subscription_id: SUB, origin: "web",
    billed_at: new Date(Date.now() - 60_000).toISOString(), created_at: new Date(Date.now() - 90_000).toISOString(),
    items: [{ price: { id: TEAM }, quantity: 1 }], ...over,
  };
}

function subscription(over = {}) {
  return {
    id: SUB, status: "active", customer_id: CTM, scheduled_change: null,
    items: [{ status: "active", quantity: 1, price: { id: TEAM } }],
    current_billing_period: { starts_at: "2026-12-05T08:31:10.294633Z", ends_at: "2027-01-05T08:31:10.294633Z" },
    ...over,
  };
}

beforeEach(() => {
  __resetForTests();
  calls = [];
  paddle = {
    [`/transactions/${TXN}`]: txn(),
    [`/customers/${CTM}`]: { id: CTM, email: "Buyer@Example.com", name: null },
    [`/subscriptions/${SUB}`]: subscription(),
  };
  globalThis.fetch = async (url, init) => {
    const u = new URL(url);
    assert.equal(u.origin, "https://paddle.test");
    assert.equal(init.headers.Authorization, "Bearer pdl_test_key");
    calls.push(u.pathname + u.search);
    let reply = paddle[u.pathname + u.search] ?? paddle[u.pathname];
    if (typeof reply === "function") reply = reply();
    if (reply instanceof Error) throw reply;
    if (reply === undefined) return new Response('{"error":{"code":"not_found"}}', { status: 404 });
    if (typeof reply === "number") return new Response("{}", { status: reply });
    if (typeof reply === "string") return new Response(reply, { status: 200 });
    return new Response(JSON.stringify({ data: reply }), { status: 200 });
  };
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

// --- helpers ----------------------------------------------------------------

async function call(path, { method = "POST", body, origin = ORIGIN, env = ENV } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (origin) headers.Origin = origin;
  const init = { method, headers };
  if (body !== undefined) init.body = typeof body === "string" ? body : JSON.stringify(body);
  const res = await worker.fetch(new Request(`https://licence.test${path}`, init), env);
  const text = await res.text();
  return { status: res.status, headers: res.headers, body: text ? JSON.parse(text) : null };
}

const claimBody = (over = {}) => ({ transaction_id: TXN, email: "buyer@example.com", ...over });

function payloadOf(key) {
  const b64 = key.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
  return JSON.parse(Buffer.from(b64, "base64").toString("utf8"));
}

// --- tests ------------------------------------------------------------------

describe("key format", () => {
  test("matches pare/pro/license.py byte for byte", async () => {
    assert.equal(await issueKey(ENV, {
      id: "lic_0123456789abcdef", customer: "Acme Pty Ltd", plan: "team", exp: "2027-01-12", repos: 25, sub: SUB,
    }), FIXTURE_TEAM);
    assert.equal(await issueKey(ENV, {
      id: "lic_fedcba9876543210", customer: "Zoë Müller — \u{1F600}", plan: "business",
      exp: "2027-02-01", repos: null, sub: "sub_01anothersubscription0000",
    }), FIXTURE_BUSINESS);
  });

  test("escapes like Python's json.dumps", () => {
    assert.equal(pyJson({ b: 1, a: "é\u007f\n\"" }), '{"a":"\\u00e9\\u007f\\n\\"","b":1}');
  });

  test("reads keys Python signed and rejects forgeries", async () => {
    assert.equal((await readKey(ENV, FIXTURE_TEAM)).sub, SUB);
    for (const bad of [FIXTURE_FORGED, "PARE1.a.b", "nonsense", FIXTURE_TEAM.slice(0, -2), FIXTURE_TEAM + "x", 42]) {
      await assert.rejects(readKey(ENV, bad), (err) => err.code === "bad_key");
    }
  });

  test("expiry is a week after the billing period, plans come from prices", () => {
    assert.equal(expiryFor(subscription()), "2027-01-12");
    assert.equal(expiryFor(subscription({ current_billing_period: { ends_at: "2027-12-28T00:00:00Z" } })), "2028-01-04");
    assert.equal(expiryFor(subscription({ current_billing_period: null })), null);
    assert.deepEqual(planFor(ENV, subscription()), { plan: "team", repos: 25 });
    assert.deepEqual(planFor(ENV, subscription({ items: [{ status: "active", quantity: 2, price: { id: TEAM } }] })),
      { plan: "team", repos: 50 });
    assert.deepEqual(planFor(ENV, subscription({ items: [{ quantity: 1, price: { id: BUSINESS } }] })),
      { plan: "business", repos: null });
    assert.equal(planFor(ENV, subscription({ items: [{ status: "inactive", price: { id: TEAM } }] })), null);
    assert.equal(planFor(ENV, subscription({ items: [{ price: { id: "pri_someoneelse" } }] })), null);
  });

  test("Starter covers five repositories a seat, and a subscription with several plans gets the highest", () => {
    const items = (...list) => subscription({ items: list.map(([id, quantity]) => ({ status: "active", quantity, price: { id } })) });
    assert.deepEqual(planFor(ENV, items([STARTER, 1])), { plan: "starter", repos: 5 });
    assert.deepEqual(planFor(ENV, items([STARTER, 2])), { plan: "starter", repos: 10 });
    assert.deepEqual(planFor(ENV, items([STARTER, 1], [TEAM, 1])), { plan: "team", repos: 30 });
    assert.deepEqual(planFor(ENV, items([TEAM, 1], [BUSINESS, 1])), { plan: "business", repos: null });
    assert.deepEqual(planFor(ENV, items([BUSINESS, 1], [STARTER, 1])), { plan: "business", repos: null });
    // A price that isn't configured matches nothing, even when an item has no price at all.
    const { PRICE_STARTER, ...noStarter } = ENV;
    assert.equal(planFor(noStarter, items([STARTER, 1])), null);
    assert.equal(planFor(noStarter, subscription({ items: [{ status: "active", quantity: 1 }] })), null);
  });
});

describe("claim", () => {
  test("issues a key that renews, right after checkout", async () => {
    const res = await call("/v1/claim", { body: claimBody() });
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("Access-Control-Allow-Origin"), ORIGIN);
    assert.equal(res.headers.get("Cache-Control"), "no-store");
    const { key, plan, expires, customer, renews } = res.body;
    assert.deepEqual({ plan, expires, customer, renews }, {
      plan: "team", expires: "2027-01-12", customer: "Buyer@Example.com", renews: true,
    });
    const p = await readKey(ENV, key);
    assert.equal(p.sub, SUB);
    assert.equal(p.repos, 25);
    assert.match(p.id, /^lic_[0-9a-f]{16}$/);
    assert.deepEqual(calls, [`/transactions/${TXN}`, `/customers/${CTM}`, `/subscriptions/${SUB}`]);
  });

  test("uses the customer's name when Paddle has one", async () => {
    paddle[`/customers/${CTM}`] = { id: CTM, email: "buyer@example.com", name: "  Acme Pty Ltd " };
    const res = await call("/v1/claim", { body: claimBody() });
    assert.equal(payloadOf(res.body.key).customer, "Acme Pty Ltd");
  });

  test("business plan has no repository cap", async () => {
    paddle[`/subscriptions/${SUB}`] = subscription({ items: [{ status: "active", quantity: 1, price: { id: BUSINESS } }] });
    const res = await call("/v1/claim", { body: claimBody() });
    assert.equal(res.body.plan, "business");
    assert.equal(payloadOf(res.body.key).repos, undefined);
  });

  test("asks the page to wait while Paddle finishes", async () => {
    for (const t of [txn({ status: "billed" }), txn({ status: "ready" }), txn({ status: "paid", subscription_id: null })]) {
      paddle[`/transactions/${TXN}`] = t;
      const res = await call("/v1/claim", { body: claimBody() });
      assert.equal(res.status, 409, JSON.stringify(t));
      assert.equal(res.body.code, "pending");
    }
    paddle[`/transactions/${TXN}`] = txn();
    delete paddle[`/subscriptions/${SUB}`];
    assert.equal((await call("/v1/claim", { body: claimBody() })).body.code, "pending");
  });

  test("the email must match the purchase", async () => {
    const res = await call("/v1/claim", { body: claimBody({ email: "someone@else.com" }) });
    assert.equal(res.status, 403);
    assert.equal(res.body.code, "email_mismatch");
    assert.ok(!calls.includes(`/subscriptions/${SUB}`));
  });

  test("refuses unknown, old, one-off and cancelled purchases", async () => {
    let res = await call("/v1/claim", { body: claimBody({ transaction_id: "txn_01doesnotexist00000000" }) });
    assert.equal(res.status, 404);
    paddle[`/transactions/${TXN}`] = txn({ billed_at: new Date(Date.now() - 8 * 86400000).toISOString() });
    res = await call("/v1/claim", { body: claimBody() });
    assert.equal(res.status, 410);
    paddle[`/transactions/${TXN}`] = txn({ subscription_id: null });
    res = await call("/v1/claim", { body: claimBody() });
    assert.equal(res.status, 422);
    paddle[`/transactions/${TXN}`] = txn();
    paddle[`/subscriptions/${SUB}`] = subscription({ status: "canceled", current_billing_period: null });
    res = await call("/v1/claim", { body: claimBody() });
    assert.equal(res.status, 403);
    assert.equal(res.body.code, "inactive");
    assert.equal(res.body.status, "canceled");
  });

  test("rejects malformed requests without calling Paddle", async () => {
    for (const body of [claimBody({ transaction_id: "txn_../../customers" }), claimBody({ email: "" }), "[1]", "not json", "x".repeat(9000)]) {
      const res = await call("/v1/claim", { body });
      assert.ok([400, 413].includes(res.status), `${res.status} for ${String(body).slice(0, 40)}`);
    }
    assert.deepEqual(calls, []);
  });
});

describe("renew", () => {
  test("turns an old key into a fresh one from the live subscription", async () => {
    paddle[`/subscriptions/${SUB}`] = subscription({
      current_billing_period: { starts_at: "2027-01-05T08:31:10Z", ends_at: "2027-02-05T08:31:10Z" },
      items: [{ status: "active", quantity: 1, price: { id: BUSINESS } }],   // upgraded since
    });
    const res = await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null });
    assert.equal(res.status, 200);
    assert.equal(res.body.expires, "2027-02-12");
    assert.equal(res.body.plan, "business");
    const p = await readKey(ENV, res.body.key);
    assert.deepEqual([p.sub, p.customer, p.plan, p.exp], [SUB, "Acme Pty Ltd", "business", "2027-02-12"]);
    assert.deepEqual(calls, [`/subscriptions/${SUB}`]);
  });

  test("repeat requests within ten minutes don't go back to Paddle", async () => {
    const first = await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null });
    const second = await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null });
    assert.equal(second.body.key, first.body.key);
    assert.equal(calls.length, 1);
  });

  test("ended subscriptions don't renew, and say why", async () => {
    for (const [status, words] of [["canceled", "canceled"], ["past_due", "payment"], ["paused", "paused"]]) {
      __resetForTests();
      paddle[`/subscriptions/${SUB}`] = subscription({ status });
      const res = await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null });
      assert.equal(res.status, 403);
      assert.equal(res.body.code, "inactive");
      assert.equal(res.body.status, status);
      assert.match(res.body.error, new RegExp(words));
    }
    delete paddle[`/subscriptions/${SUB}`];
    __resetForTests();
    assert.equal((await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null })).status, 403);
  });

  test("forged and non-subscription keys are refused before Paddle is asked", async () => {
    let res = await call("/v1/renew", { body: { key: FIXTURE_FORGED }, origin: null });
    assert.equal(res.status, 400);
    assert.equal(res.body.code, "bad_key");
    res = await call("/v1/renew", { body: { key: FIXTURE_NO_SUB }, origin: null });
    assert.equal(res.status, 400);
    assert.equal(res.body.code, "not_renewable");
    assert.deepEqual(calls, []);
  });

  test("Paddle trouble is a 503, retried first", async () => {
    let n = 0;
    paddle[`/subscriptions/${SUB}`] = () => (++n < 3 ? 429 : subscription());
    let res = await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null });
    assert.equal(res.status, 200);
    assert.equal(n, 3);
    __resetForTests();
    paddle[`/subscriptions/${SUB}`] = 502;
    res = await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null });
    assert.equal(res.status, 503);
    assert.equal(res.body.code, "upstream");
    paddle[`/subscriptions/${SUB}`] = () => new TypeError("fetch failed");
    assert.equal((await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null })).status, 503);
    n = 0;
    paddle[`/subscriptions/${SUB}`] = () => (++n < 2 ? "<html>gateway hiccup</html>" : subscription());
    assert.equal((await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null })).status, 200);
    assert.equal(n, 2);
    __resetForTests();
    paddle[`/subscriptions/${SUB}`] = "<html>still not JSON</html>";
    assert.equal((await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null })).status, 503);
    paddle[`/subscriptions/${SUB}`] = 401;   // wrong API key: no point retrying
    calls = [];
    assert.equal((await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null })).status, 503);
    assert.equal(calls.length, 1);
  });
});

describe("plumbing", () => {
  test("CORS only for the website", async () => {
    let res = await worker.fetch(new Request("https://licence.test/v1/claim", {
      method: "OPTIONS", headers: { Origin: ORIGIN, "Access-Control-Request-Method": "POST" } }), ENV);
    assert.equal(res.status, 204);
    assert.equal(res.headers.get("Access-Control-Allow-Origin"), ORIGIN);
    assert.match(res.headers.get("Access-Control-Allow-Headers"), /Content-Type/);
    res = await worker.fetch(new Request("https://licence.test/v1/claim", {
      method: "OPTIONS", headers: { Origin: "https://evil.example" } }), ENV);
    assert.equal(res.headers.get("Access-Control-Allow-Origin"), null);
  });

  test("unknown paths and wrong methods", async () => {
    assert.equal((await call("/nope", { method: "GET" })).status, 404);
    assert.equal((await call("/v1/claim", { method: "GET" })).status, 405);
    assert.equal((await call("/v1/health", { method: "POST", body: {} })).status, 405);
  });

  test("health reports configuration without secrets", async () => {
    let res = await call("/v1/health", { method: "GET" });
    assert.deepEqual(res.body, { ok: true, signing_key: "ok", paddle_api_key: "set", prices: "set" });
    res = await call("/v1/health", { method: "GET", env: { ...ENV, PARE_PUBLIC_KEY: "11".repeat(32) } });
    assert.equal(res.body.ok, false);
    assert.match(res.body.signing_key, /does not match/);
    res = await call("/v1/health", { method: "GET", env: { ...ENV, PADDLE_API_KEY: "" } });
    assert.equal(res.body.paddle_api_key, "missing");
    res = await call("/v1/health", { method: "GET", env: { ...ENV, PRICE_STARTER: "" } });
    assert.deepEqual([res.body.ok, res.body.prices], [false, "missing"]);
    paddle["/transactions"] = [];
    paddle["/customers"] = [];
    paddle["/subscriptions"] = 403;
    res = await call("/v1/health?paddle=1", { method: "GET" });
    assert.equal(res.body.ok, false);
    assert.equal(res.body.paddle_access.transactions, "ok");
    assert.notEqual(res.body.paddle_access.subscriptions, "ok");
    assert.ok(!JSON.stringify(res.body).includes(SEED));
  });

  test("a missing secret is a clear 503, not a crash", async () => {
    const res = await call("/v1/claim", { body: claimBody(), env: { ...ENV, PADDLE_API_KEY: undefined } });
    assert.equal(res.status, 503);
    assert.equal(res.body.code, "not_configured");
  });
});

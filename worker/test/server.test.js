import assert from "node:assert/strict";
import { afterEach, beforeEach, describe, test } from "node:test";

import worker, { __resetForTests, capExpiry, expiryFor, issueKey, planFor, pyJson, readKey } from "../src/index.js";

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

const ORIGIN = "https://pare.ilachlan627.workers.dev";
const STARTER = "pri_01starter00000000000000000";
const TEAM = "pri_01team0000000000000000000";
const BUSINESS = "pri_01business000000000000000";
const STARTER_YEARLY = "pri_01starteryearly00000000000";
const TEAM_YEARLY = "pri_01teamyearly00000000000000";
const BUSINESS_YEARLY = "pri_01businessyearly0000000000";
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
  PRICE_STARTER_YEARLY: STARTER_YEARLY,
  PRICE_TEAM_YEARLY: TEAM_YEARLY,
  PRICE_BUSINESS_YEARLY: BUSINESS_YEARLY,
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

const DAY = 86400000;
const iso = (days) => new Date(Date.now() + days * DAY).toISOString();   // days from now
const date = (days) => iso(days).slice(0, 10);

/** A payment Paddle collected for the month that ended `ended` days ago, as /transactions lists it. */
function payment(ended, over = {}) {
  return {
    id: TXN, status: "completed", origin: "subscription_recurring", customer_id: CTM, subscription_id: SUB,
    billing_period: { starts_at: iso(-ended - 30), ends_at: iso(-ended) },
    details: { totals: { total: "9900" }, adjusted_totals: { total: "9900" } }, ...over,
  };
}
const refunded = { details: { totals: { total: "9900" }, adjusted_totals: { total: "0" } } };
/** Paddle clears the billing period of a canceled subscription. */
const canceled = () => subscription({ status: "canceled", current_billing_period: null });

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

  test("yearly prices buy the same plans as monthly ones", () => {
    const items = (...list) => subscription({ items: list.map(([id, quantity]) => ({ status: "active", quantity, price: { id } })) });
    assert.deepEqual(planFor(ENV, items([STARTER_YEARLY, 1])), { plan: "starter", repos: 5 });
    assert.deepEqual(planFor(ENV, items([TEAM_YEARLY, 2])), { plan: "team", repos: 50 });
    assert.deepEqual(planFor(ENV, items([BUSINESS_YEARLY, 1])), { plan: "business", repos: null });
    assert.deepEqual(planFor(ENV, items([STARTER, 1], [TEAM_YEARLY, 1])), { plan: "team", repos: 30 });
    const year = subscription({ items: [{ status: "active", quantity: 1, price: { id: TEAM_YEARLY } }],
      current_billing_period: { starts_at: "2026-12-15T00:00:00Z", ends_at: "2027-12-15T00:00:00Z" } });
    assert.equal(expiryFor(year), "2027-12-22");
    const { PRICE_TEAM_YEARLY, ...noTeamYearly } = ENV;
    assert.equal(planFor(noTeamYearly, items([TEAM_YEARLY, 1])), null);
  });

  test("a key runs at most a month and a week, so a refunded year doesn't keep working", () => {
    const now = Date.parse("2026-12-15T10:00:00Z");
    assert.equal(capExpiry("2027-12-22", now), "2027-01-22");
    assert.equal(capExpiry("2027-01-22", now), "2027-01-22");
    assert.equal(capExpiry("2027-01-12", now), "2027-01-12");   // a monthly key is never cut
    assert.equal(capExpiry(null, now), null);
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
      current_billing_period: { starts_at: iso(-1), ends_at: iso(29) },   // the month just renewed
      items: [{ status: "active", quantity: 1, price: { id: BUSINESS } }],   // upgraded since
    });
    const res = await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null });
    assert.equal(res.status, 200);
    assert.equal(res.body.expires, date(36));
    assert.equal(res.body.plan, "business");
    const p = await readKey(ENV, res.body.key);
    assert.deepEqual([p.sub, p.customer, p.plan, p.exp], [SUB, "Acme Pty Ltd", "business", date(36)]);
  });

  test("a yearly subscription's key still comes back about once a month", async () => {
    paddle[`/subscriptions/${SUB}`] = subscription({
      current_billing_period: { starts_at: iso(-1), ends_at: iso(364) },
      items: [{ status: "active", quantity: 1, price: { id: TEAM_YEARLY } }],
    });
    const res = await call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null });
    assert.equal(res.status, 200);
    assert.deepEqual([res.body.plan, res.body.expires], ["team", date(38)]);
    assert.equal((await readKey(ENV, res.body.key)).exp, date(38));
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

  const renewal = () => call("/v1/renew", { body: { key: FIXTURE_TEAM }, origin: null });

  test("a canceled subscription's key works until a week after the last paid month", async () => {
    paddle[`/subscriptions/${SUB}`] = canceled();
    paddle["/transactions"] = [payment(2), payment(32)];
    let res = await renewal();
    assert.equal(res.status, 200, JSON.stringify(res.body));
    assert.deepEqual([res.body.expires, res.body.plan, res.body.repos], [date(5), "team", 25]);
    assert.equal((await readKey(ENV, res.body.key)).exp, date(5));
    assert.equal(calls.length, 2);
    const asked = new URL(calls[1], "https://paddle.test");
    assert.equal(asked.pathname, "/transactions");
    assert.equal(asked.searchParams.get("subscription_id"), SUB);
    assert.equal(asked.searchParams.get("status"), "completed,paid");   // never an unpaid bill

    for (const [ended, status] of [[7, 200], [8, 403]]) {   // the last day still works, the next one doesn't
      __resetForTests();
      paddle["/transactions"] = [payment(ended)];
      res = await renewal();
      assert.equal(res.status, status, `ended ${ended} days ago`);
    }
    assert.equal(res.body.code, "inactive");
    assert.match(res.body.error, /canceled/);
  });

  test("a failed payment gets the same week, not the unpaid month", async () => {
    // Paddle has already moved the subscription on to the month it couldn't collect for.
    paddle[`/subscriptions/${SUB}`] = subscription({
      status: "past_due", current_billing_period: { starts_at: iso(-2), ends_at: iso(28) } });
    paddle["/transactions"] = [payment(2)];
    let res = await renewal();
    assert.equal(res.status, 200, JSON.stringify(res.body));
    assert.equal(res.body.expires, date(5));
    __resetForTests();
    paddle["/transactions"] = [payment(8)];
    res = await renewal();
    assert.deepEqual([res.status, res.body.status], [403, "past_due"]);
    assert.match(res.body.error, /payment/);
  });

  test("a paused subscription keeps its week too, though Paddle marks its items inactive", async () => {
    paddle[`/subscriptions/${SUB}`] = subscription({
      status: "paused", current_billing_period: null, items: [{ status: "inactive", quantity: 1, price: { id: TEAM } }] });
    paddle["/transactions"] = [payment(1)];
    assert.deepEqual([(await renewal()).body.plan, calls.length], ["team", 2]);
  });

  test("only payments that were kept, for a month of Pare, count", async () => {
    paddle[`/subscriptions/${SUB}`] = canceled();
    for (const [why, list] of Object.entries({
      "refunded": [payment(-20, refunded)],
      "refunded, and the month before has run out": [payment(-20, refunded), payment(10)],
      "a one-time charge": [payment(-20, { origin: "subscription_charge" })],
      "a card change": [payment(-20, { origin: "subscription_payment_method_change", details: { totals: { total: "0" }, adjusted_totals: { total: "0" } } })],
      "no period": [payment(2, { billing_period: null })],
      "nothing paid": [],
    })) {
      __resetForTests();
      paddle["/transactions"] = list;
      const res = await renewal();
      assert.deepEqual([res.status, res.body.code], [403, "inactive"], why);
    }
    for (const details of [
      { totals: { total: "9900" }, adjusted_totals: { total: "4900" } },   // a partial refund is still a paid month
      { totals: { total: "0" }, adjusted_totals: { total: "0" } },         // so is one a discount made free
    ]) {
      __resetForTests();
      paddle["/transactions"] = [payment(2, { details })];
      assert.equal((await renewal()).status, 200, JSON.stringify(details));
    }
  });

  test("if Paddle can't list the payments, that is a 503 and not a refusal", async () => {
    paddle[`/subscriptions/${SUB}`] = canceled();
    paddle["/transactions"] = 502;
    assert.equal((await renewal()).status, 503);
    paddle["/transactions"] = [payment(2)];
    assert.equal((await renewal()).status, 200);   // and the failure isn't remembered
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
    res = await call("/v1/health", { method: "GET", env: { ...ENV, PRICE_BUSINESS_YEARLY: "" } });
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

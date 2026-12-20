/**
 * Pare licence server, a Cloudflare Worker.
 *
 *   POST /v1/claim   {transaction_id, email}  first key, right after checkout (called by the website)
 *   POST /v1/renew   {key}                    fresh key for a subscription key (called by the pare CLI)
 *   GET  /v1/health  [?paddle=1]              configuration check; never reveals a secret
 *
 * It stores nothing. Paddle is the source of truth: every key is issued from the live state of a
 * subscription and expires GRACE_DAYS after its current billing period ends or, once it is canceled,
 * past due or paused, GRACE_DAYS after the last period that was paid for. Keys use exactly the
 * format of pare/pro/license.py (Ed25519 over "PARE1.<base64url JSON>"), signed with WebCrypto.
 *
 * Secrets: PARE_SIGNING_KEY (64 hex characters), PADDLE_API_KEY.
 * Vars:    PARE_PUBLIC_KEY, PRICE_STARTER, PRICE_TEAM, PRICE_BUSINESS (monthly), PRICE_STARTER_YEARLY,
 *          PRICE_TEAM_YEARLY, PRICE_BUSINESS_YEARLY, ALLOWED_ORIGINS, PADDLE_API_BASE.
 */

export const PREFIX = "PARE1";
export const GRACE_DAYS = 7;          // a key keeps working this long after the paid period ends
export const KEY_DAYS = 31;           // the longest a key runs before the grace week, so a refunded year stops
                                      // within about a month instead of running to the end of the year
export const CLAIM_WINDOW_DAYS = 7;   // how long after paying the website can still collect the key
export const STARTER_REPOS = 5;       // per Starter seat
export const TEAM_REPOS = 25;         // per Team seat
const PLAN_ORDER = ["starter", "team", "business"];   // a subscription holding several gets the highest
// Each plan's Paddle prices: monthly and yearly buy the same plan, so a key never says which.
const PRICE_VARS = {
  starter: ["PRICE_STARTER", "PRICE_STARTER_YEARLY"],
  team: ["PRICE_TEAM", "PRICE_TEAM_YEARLY"],
  business: ["PRICE_BUSINESS", "PRICE_BUSINESS_YEARLY"],
};
const REPOS_PER_SEAT = { starter: STARTER_REPOS, team: TEAM_REPOS };   // Business has no cap
const ACTIVE = new Set(["active", "trialing"]);
// Payments on a subscription that don't buy a month of it.
const NOT_A_PERIOD = new Set(["subscription_charge", "subscription_payment_method_change"]);
const MAX_BODY = 8192;
const TXN_RE = /^txn_[a-z0-9]{10,64}$/;
const SUB_RE = /^sub_[a-z0-9]{10,64}$/;
const RENEW_CACHE_MS = 10 * 60 * 1000;
const BUY_URL = "https://ilachlan627-lgtm.github.io/pare/#pricing";
const PKCS8_ED25519 = "302e020100300506032b657004220420";   // DER prefix for a raw 32-byte Ed25519 seed

class HttpError extends Error {
  constructor(status, code, message, extra = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.extra = extra;
  }
}

export default {
  async fetch(request, env) {
    const cors = corsHeaders(request, env);
    try {
      return await route(request, env, cors);
    } catch (err) {
      if (err instanceof HttpError) {
        return json({ error: err.message, code: err.code, ...err.extra }, err.status, cors);
      }
      console.error("unhandled error:", (err && err.stack) || err);
      return json({ error: "Something went wrong on our side. Try again in a minute.", code: "internal" }, 500, cors);
    }
  },
};

const ROUTES = { "/v1/claim": ["POST", claim], "/v1/renew": ["POST", renew], "/v1/health": ["GET", health] };

async function route(request, env, cors) {
  const url = new URL(request.url);
  if (request.method === "OPTIONS") {
    return new Response(null, { status: 204, headers: { ...cors, "Access-Control-Max-Age": "86400" } });
  }
  const hit = ROUTES[url.pathname];
  if (!hit) throw new HttpError(404, "not_found", "No such endpoint.");
  if (request.method !== hit[0]) throw new HttpError(405, "method_not_allowed", `Use ${hit[0]}.`);
  return json(await hit[1](request, env, url), 200, cors);
}

function corsHeaders(request, env) {
  const origin = request.headers.get("Origin");
  const allowed = String(env.ALLOWED_ORIGINS || "").split(",").map((s) => s.trim()).filter(Boolean);
  const headers = { Vary: "Origin" };
  if (origin && allowed.includes(origin)) {
    headers["Access-Control-Allow-Origin"] = origin;
    headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS";
    headers["Access-Control-Allow-Headers"] = "Content-Type";
  }
  return headers;
}

function json(body, status, headers) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      ...headers,
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

async function readJson(request) {
  if (Number(request.headers.get("Content-Length") || 0) > MAX_BODY) {
    throw new HttpError(413, "too_large", "Request body is too large.");
  }
  const text = await request.text();
  if (text.length > MAX_BODY) throw new HttpError(413, "too_large", "Request body is too large.");
  try {
    const value = JSON.parse(text);
    if (value && typeof value === "object" && !Array.isArray(value)) return value;
  } catch {
    // fall through
  }
  throw new HttpError(400, "bad_request", "Send a JSON object.");
}

// ---------------------------------------------------------------------------
// endpoints
// ---------------------------------------------------------------------------

async function claim(request, env) {
  const body = await readJson(request);
  const txnId = typeof body.transaction_id === "string" ? body.transaction_id.trim() : "";
  const email = typeof body.email === "string" ? body.email.trim().toLowerCase() : "";
  if (!TXN_RE.test(txnId)) throw new HttpError(400, "bad_request", "That doesn't look like a Paddle transaction ID.");
  if (!email || email.length > 320 || !email.includes("@")) {
    throw new HttpError(400, "bad_request", "Send the email address used at checkout.");
  }

  const txn = await paddle(env, `/transactions/${txnId}`);
  if (!txn) throw new HttpError(404, "not_found", "We couldn't find that purchase.");
  if (txn.status !== "completed" && txn.status !== "paid") {
    throw new HttpError(409, "pending", "Your payment is still being processed.", { status: txn.status });
  }
  const paidAt = Date.parse(txn.billed_at || txn.created_at || "");
  if (!Number.isFinite(paidAt) || Date.now() - paidAt > CLAIM_WINDOW_DAYS * 86400000) {
    throw new HttpError(410, "claim_expired", "This purchase is too old to collect its key here. Email us and we'll send it.");
  }
  if (!txn.subscription_id) {
    if (txn.status === "paid") throw new HttpError(409, "pending", "Your subscription is still being set up.");
    throw new HttpError(422, "not_subscription", "This purchase isn't a Pare subscription.");
  }

  const customer = txn.customer_id ? await paddle(env, `/customers/${txn.customer_id}`) : null;
  if (!customer || String(customer.email || "").trim().toLowerCase() !== email) {
    throw new HttpError(403, "email_mismatch", "That email address doesn't match this purchase.");
  }
  const sub = await paddle(env, `/subscriptions/${txn.subscription_id}`);
  if (!sub) throw new HttpError(409, "pending", "Your subscription is still being set up.");
  if (sub.customer_id && sub.customer_id !== txn.customer_id) {
    throw new HttpError(403, "email_mismatch", "That email address doesn't match this purchase.");
  }
  return issueFor(env, sub, displayName(customer));
}

const renewCache = new Map();   // subscription ID -> {at, result} or {at, error}; per isolate, best effort

async function renew(request, env) {
  const body = await readJson(request);
  const payload = await readKey(env, body.key);
  const subId = typeof payload.sub === "string" ? payload.sub : "";
  if (!SUB_RE.test(subId)) {
    throw new HttpError(400, "not_renewable", "This key doesn't renew automatically. Email us for a new one.");
  }
  const hit = renewCache.get(subId);
  if (hit && Date.now() - hit.at < RENEW_CACHE_MS) {
    if (hit.error) throw hit.error;
    return hit.result;
  }
  const customer = typeof payload.customer === "string" && payload.customer ? payload.customer : "Pare customer";
  try {
    const sub = await paddle(env, `/subscriptions/${subId}`);
    if (!sub || sub.id !== subId) {
      throw new HttpError(403, "inactive", "We couldn't find this subscription.", { status: "missing" });
    }
    const result = await issueFor(env, sub, customer);
    remember(subId, { at: Date.now(), result });
    return result;
  } catch (err) {
    if (err instanceof HttpError && err.code === "inactive") remember(subId, { at: Date.now(), error: err });
    throw err;
  }
}

function remember(subId, entry) {
  renewCache.delete(subId);
  renewCache.set(subId, entry);
  if (renewCache.size > 1000) renewCache.delete(renewCache.keys().next().value);
}

async function health(request, env, url) {
  let signing = "missing or does not match PARE_PUBLIC_KEY";
  try {
    const msg = utf8("pare-health");
    const sig = await crypto.subtle.sign({ name: "Ed25519" }, await signingKey(env), msg);
    if (await crypto.subtle.verify({ name: "Ed25519" }, await publicKey(env), sig, msg)) signing = "ok";
  } catch {
    // reported below
  }
  const prices = Object.values(PRICE_VARS).flat().every((name) => Boolean(env[name]));
  const out = {
    ok: signing === "ok" && Boolean(env.PADDLE_API_KEY) && prices,
    signing_key: signing,
    paddle_api_key: env.PADDLE_API_KEY ? "set" : "missing",
    prices: prices ? "set" : "missing",
  };
  if (url.searchParams.get("paddle") === "1" && env.PADDLE_API_KEY) {
    // Can the API key read what claim and renew need? Only statuses come back, never data.
    out.paddle_access = {};
    for (const resource of ["transactions", "customers", "subscriptions"]) {
      out.paddle_access[resource] = await probe(env, `/${resource}?per_page=1`);
    }
    out.ok = out.ok && Object.values(out.paddle_access).every((v) => v === "ok");
  }
  return out;
}

// ---------------------------------------------------------------------------
// subscriptions -> keys
// ---------------------------------------------------------------------------

async function issueFor(env, sub, customer) {
  const active = ACTIVE.has(sub.status);
  const expires = active ? expiryFor(sub) : graceAfter(await paidUntil(env, sub.id));
  if (!active && !(expires >= new Date().toISOString().slice(0, 10))) {   // the CLI accepts a key on its last day
    throw new HttpError(403, "inactive", inactiveMessage(sub.status), { status: sub.status || "unknown" });
  }
  const plan = planFor(env, sub);
  if (!plan) throw new HttpError(422, "no_plan", "This subscription isn't for a Pare plan.");
  if (!expires) throw new HttpError(409, "pending", "This subscription's billing period hasn't started yet.");
  const exp = capExpiry(expires);
  const key = await issueKey(env, { id: newId(), customer, plan: plan.plan, exp, repos: plan.repos, sub: sub.id });
  return { key, plan: plan.plan, customer, expires: exp, repos: plan.repos, renews: true };
}

/**
 * When the last month that was paid for, and not refunded, ends.
 *
 * The subscription itself can't say once it stops being active: Paddle clears the billing period of a
 * canceled one, and moves a past due one on to the month it couldn't collect for.
 */
async function paidUntil(env, subId) {
  const payments = await paddle(env, `/transactions?subscription_id=${subId}&status=completed,paid&per_page=30`);
  let until = "";
  for (const txn of payments || []) {
    const end = txn.billing_period && txn.billing_period.ends_at;
    if (end && end > until && !NOT_A_PERIOD.has(txn.origin) && !refunded(txn)) until = end;
  }
  return until;
}

function refunded(txn) {
  const { totals, adjusted_totals: adjusted } = txn.details || {};
  return Boolean(totals && adjusted && Number(totals.total) > 0 && Number(adjusted.total) <= 0);
}

function inactiveMessage(status) {
  switch (status) {
    case "canceled":
      return `This subscription was canceled, so its key no longer renews. You can subscribe again at ${BUY_URL}`;
    case "past_due":
      return "The latest payment for this subscription didn't go through. Update your card from Paddle's email and the key will renew.";
    case "paused":
      return "This subscription is paused, so its key doesn't renew until it resumes.";
    default:
      return `This subscription is ${status || "not active"}, so its key doesn't renew.`;
  }
}

export function planFor(env, sub) {
  const plans = new Map(Object.entries(PRICE_VARS)
    .flatMap(([name, vars]) => vars.map((v) => [env[v], name]))
    .filter(([price]) => price));
  let plan = null;
  let repos = 0;
  for (const item of sub.items || []) {
    // Pausing a subscription marks every item inactive, which then says nothing about the plan.
    if (ACTIVE.has(sub.status) && item.status && !ACTIVE.has(item.status)) continue;
    const found = plans.get(item.price && item.price.id);
    if (!found) continue;
    if (PLAN_ORDER.indexOf(found) > PLAN_ORDER.indexOf(plan)) plan = found;
    if (REPOS_PER_SEAT[found]) repos += REPOS_PER_SEAT[found] * Math.max(1, Number(item.quantity) || 1);
  }
  if (!plan) return null;
  return { plan, repos: plan === "business" ? null : repos };
}

/**
 * A yearly plan's key still renews about once a month: it runs at most KEY_DAYS (plus the grace week)
 * from now, and the CLI fetches a fresh one near expiry while the subscription is paid for. A monthly
 * period never reaches the cap.
 */
export function capExpiry(expires, now = Date.now()) {
  const longest = graceAfter(new Date(now + KEY_DAYS * 86400000).toISOString());
  return expires && longest && expires > longest ? longest : expires;
}

export function expiryFor(sub) {
  return graceAfter(sub.current_billing_period && sub.current_billing_period.ends_at);
}

function graceAfter(end) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(end || "");
  if (!m) return null;
  const day = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + GRACE_DAYS));
  return day.toISOString().slice(0, 10);
}

function displayName(customer) {
  const name = String(customer.name || "").trim().slice(0, 120);
  return name || String(customer.email);
}

function newId() {
  return "lic_" + toHex(crypto.getRandomValues(new Uint8Array(8)));
}

// ---------------------------------------------------------------------------
// Paddle
// ---------------------------------------------------------------------------

async function paddle(env, path) {
  if (!env.PADDLE_API_KEY) throw new HttpError(503, "not_configured", "The licence server isn't set up yet.");
  const base = String(env.PADDLE_API_BASE || "https://api.paddle.com").replace(/\/+$/, "");
  const delay = env.RETRY_DELAY_MS === undefined ? 400 : Number(env.RETRY_DELAY_MS);
  const what = path.split("/")[1].split("?")[0];
  let last = "";
  for (let attempt = 1; attempt <= 3; attempt++) {
    let res = null;
    try {
      res = await fetch(base + path, {
        headers: {
          Authorization: `Bearer ${env.PADDLE_API_KEY}`,
          "Paddle-Version": "1",
          Accept: "application/json",
          "User-Agent": "pare-licence/1",
        },
      });
    } catch (err) {
      last = String(err);
    }
    if (res) {
      if (res.status === 404) return null;
      if (res.ok) {
        try {
          const body = await res.json();
          return (body && body.data) || null;
        } catch {
          res = null;   // a proxy's error page, say: retry like any other hiccup
          last = "a reply that wasn't JSON";
        }
      } else {
        last = `HTTP ${res.status}`;
      }
      if (res && res.status !== 429 && res.status < 500) {
        console.error(`paddle rejected ${what}: ${last}`);
        throw new HttpError(503, "upstream", "The licence server couldn't check your subscription. Please email us.");
      }
    }
    if (attempt < 3) await new Promise((r) => setTimeout(r, delay * attempt));
  }
  console.error(`paddle unavailable for ${what}: ${last}`);
  throw new HttpError(503, "upstream", "Our payment provider isn't responding. Try again in a minute.");
}

async function probe(env, path) {
  try {
    await paddle({ ...env, RETRY_DELAY_MS: 0 }, path);
    return "ok";
  } catch (err) {
    return err instanceof HttpError ? err.message : "error";
  }
}

// ---------------------------------------------------------------------------
// keys
// ---------------------------------------------------------------------------

const keyCache = {};

async function signingKey(env) {
  const raw = String(env.PARE_SIGNING_KEY || "").trim().toLowerCase();
  if (keyCache.signRaw !== raw) {
    if (!/^[0-9a-f]{64}$/.test(raw)) throw new Error("PARE_SIGNING_KEY must be 64 hex characters");
    keyCache.sign = await crypto.subtle.importKey(
      "pkcs8", fromHex(PKCS8_ED25519 + raw), { name: "Ed25519" }, false, ["sign"]);
    keyCache.signRaw = raw;
  }
  return keyCache.sign;
}

async function publicKey(env) {
  const raw = String(env.PARE_PUBLIC_KEY || "").trim().toLowerCase();
  if (keyCache.verifyRaw !== raw) {
    if (!/^[0-9a-f]{64}$/.test(raw)) throw new Error("PARE_PUBLIC_KEY must be 64 hex characters");
    keyCache.verify = await crypto.subtle.importKey("raw", fromHex(raw), { name: "Ed25519" }, false, ["verify"]);
    keyCache.verifyRaw = raw;
  }
  return keyCache.verify;
}

/** Sign a licence payload exactly as pare/pro/license.py's issue() does. */
export async function issueKey(env, { id, customer, plan, exp, repos, sub }) {
  const payload = { id, customer, plan, exp };
  if (repos) payload.repos = repos;
  if (sub) payload.sub = sub;
  const body = b64url(utf8(pyJson(payload)));
  const sig = await crypto.subtle.sign({ name: "Ed25519" }, await signingKey(env), utf8(`${PREFIX}.${body}`));
  return `${PREFIX}.${body}.${b64url(new Uint8Array(sig))}`;
}

/** Verify a licence key's signature and return its payload. */
export async function readKey(env, key) {
  if (typeof key !== "string" || key.length > 4096) throw new HttpError(400, "bad_key", "Send a Pare licence key.");
  const parts = key.trim().split(".");
  if (parts.length !== 3 || parts[0] !== PREFIX) throw new HttpError(400, "bad_key", "That isn't a Pare licence key.");
  const verifier = await publicKey(env);
  let payload = null;
  let ok = false;
  try {
    const sig = unb64url(parts[2]);
    ok = sig.length === 64 && (await crypto.subtle.verify({ name: "Ed25519" }, verifier, sig, utf8(`${PREFIX}.${parts[1]}`)));
    payload = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(unb64url(parts[1])));
  } catch {
    ok = false;
  }
  if (!ok || !payload || typeof payload !== "object") {
    throw new HttpError(400, "bad_key", "That licence key isn't valid. Copy it again from where you saved it.");
  }
  return payload;
}

/** JSON like Python's json.dumps(obj, separators=(",", ":"), sort_keys=True): ASCII only. */
export function pyJson(obj) {
  const sorted = {};
  for (const k of Object.keys(obj).sort()) sorted[k] = obj[k];
  return JSON.stringify(sorted).replace(/[\u007f-\uffff]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
}

function utf8(text) {
  return new TextEncoder().encode(text);
}

function b64url(bytes) {
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function unb64url(text) {
  if (!/^[A-Za-z0-9_-]*$/.test(text)) throw new Error("not base64url");
  const bin = atob(text.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((text.length + 3) % 4));
  return Uint8Array.from(bin, (c) => c.charCodeAt(0));
}

function fromHex(hex) {
  return Uint8Array.from(hex.match(/../g), (h) => parseInt(h, 16));
}

function toHex(bytes) {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export function __resetForTests() {
  renewCache.clear();
}

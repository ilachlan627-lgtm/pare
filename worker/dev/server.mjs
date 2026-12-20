#!/usr/bin/env node
/**
 * The whole purchase flow on your machine, against a fake Paddle: no Paddle account, no Cloudflare.
 *
 *   node worker/dev/server.mjs        (or `npm run dev` in worker/)
 *
 *   http://localhost:8766/   the website from docs/, whose Buy buttons open a fake checkout
 *   http://127.0.0.1:8787/   the licence server (src/index.js), backed by a fake Paddle API
 *
 * Keys are signed with the test key published in the tests, so only a pare CLI told to trust that
 * key accepts them:
 *
 *   export PARE_LICENSE_PUBLIC_KEY=03a107bff3ce10be1d70dd18e74bc09967e4d6309ba50d5f1ddc8664125531b8
 *   export PARE_LICENSE_SERVER=http://127.0.0.1:8787
 *   pare license --renew
 *
 * Cancel the fake subscription (its ID is in the key) and renewals still work, until a week after
 * the month that was paid for. Move the end of that month back to see one refused:
 *
 *   curl -X POST http://127.0.0.1:8787/paddle/dev/subscriptions/<sub_id> \
 *     -d '{"status":"canceled","ends_at":"2026-01-01T00:00:00Z"}'
 *
 * The licence server remembers its answer for ten minutes, so do this before the first renewal.
 */
import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { extname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import worker from "../src/index.js";

const SITE_PORT = Number(process.env.SITE_PORT || 8766);
const API_PORT = Number(process.env.API_PORT || 8787);
const API = `http://127.0.0.1:${API_PORT}`;
const DOCS = fileURLToPath(new URL("../../docs/", import.meta.url));
const TEST_PUBLIC_KEY = "03a107bff3ce10be1d70dd18e74bc09967e4d6309ba50d5f1ddc8664125531b8";

// The production prices and settings, from wrangler.jsonc (which only has whole-line comments).
const config = JSON.parse(readFileSync(new URL("../wrangler.jsonc", import.meta.url), "utf8").replace(/^\s*\/\/.*$/gm, ""));

const ENV = {
  ...config.vars,
  PARE_SIGNING_KEY: "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f",   // published test key
  PARE_PUBLIC_KEY: TEST_PUBLIC_KEY,
  PADDLE_API_KEY: "dev",
  PADDLE_API_BASE: `${API}/paddle`,
  ALLOWED_ORIGINS: `http://localhost:${SITE_PORT},http://127.0.0.1:${SITE_PORT}`,
};

// ---------------------------------------------------------------------------
// a fake Paddle API, just enough for the licence server
// ---------------------------------------------------------------------------

const db = { transactions: new Map(), customers: new Map(), subscriptions: new Map() };
const newId = (prefix) => `${prefix}_01dev${randomBytes(10).toString("hex")}`;
const iso = (ms) => new Date(ms).toISOString();

function checkout({ price_id: priceId, email }) {
  const prices = Object.entries(ENV).filter(([name]) => name.startsWith("PRICE_")).map(([, price]) => price);
  if (!prices.includes(priceId) || !email) {
    return [400, { error: "unknown price or no email" }];
  }
  let customer = [...db.customers.values()].find((c) => c.email === email);
  if (!customer) {
    customer = { id: newId("ctm"), email, name: null };
    db.customers.set(customer.id, customer);
  }
  const now = Date.now();
  const txn = {
    id: newId("txn"), status: "paid", customer_id: customer.id, subscription_id: null, origin: "web",
    billed_at: iso(now), created_at: iso(now), items: [{ price: { id: priceId }, quantity: 1 }],
    _readsUntilReady: 2,   // as with Paddle, the subscription appears a moment after the payment
  };
  db.transactions.set(txn.id, txn);
  return [201, { transaction_id: txn.id }];
}

function transaction(txn) {
  if (txn.status === "paid" && --txn._readsUntilReady <= 0) {
    const now = Date.now();
    const priceId = txn.items[0].price.id;
    const yearly = Object.entries(ENV).some(([name, price]) => name.endsWith("_YEARLY") && price === priceId);
    const sub = {
      id: newId("sub"), status: "active", customer_id: txn.customer_id, scheduled_change: null,
      items: [{ status: "active", quantity: 1, price: { id: priceId } }],
      current_billing_period: { starts_at: iso(now), ends_at: iso(now + (yearly ? 365 : 30) * 86400000) },
    };
    db.subscriptions.set(sub.id, sub);
    const total = { total: "9900" };
    Object.assign(txn, {
      status: "completed", subscription_id: sub.id, billing_period: sub.current_billing_period,
      details: { totals: total, adjusted_totals: total },
    });
  }
  return txn;
}

function fakePaddle(method, url, headers, body) {
  const [, resource, id] = url.pathname.split("/").filter(Boolean);   // /paddle/<resource>/<id>
  if (resource === "dev") {
    const parts = url.pathname.split("/").filter(Boolean);
    if (method === "POST" && parts[2] === "checkout") return checkout(parseJson(body));
    const sub = db.subscriptions.get(parts[3]);
    if (method === "POST" && parts[2] === "subscriptions" && sub) {
      const { status, ends_at: endsAt } = parseJson(body);
      const payment = [...db.transactions.values()].find((t) => t.subscription_id === sub.id);
      if (endsAt) payment.billing_period = { ...payment.billing_period, ends_at: String(endsAt) };
      if (status) sub.status = String(status);
      // As with Paddle, a canceled subscription has no billing period: only its payments remember it.
      sub.current_billing_period = sub.status === "canceled" ? null : payment.billing_period;
      return [200, { data: sub }];
    }
    return [404, { error: "no such dev endpoint" }];
  }
  if (headers.authorization !== "Bearer dev") return [401, { error: { code: "authentication_malformed" } }];
  const table = db[resource];
  if (!table || method !== "GET") return [404, { error: { code: "not_found" } }];
  if (!id) {
    const subId = url.searchParams.get("subscription_id");
    const rows = [...table.values()].filter((row) => !subId || row.subscription_id === subId);
    return [200, { data: rows.slice(0, 30) }];
  }
  const item = table.get(id);
  if (!item) return [404, { error: { code: "entity_not_found" } }];
  return [200, { data: resource === "transactions" ? transaction(item) : item }];
}

function parseJson(text) {
  try {
    const value = JSON.parse(text || "{}");
    return value && typeof value === "object" ? value : {};
  } catch {
    return {};
  }
}

const hidePrivate = (key, value) => (key.startsWith("_") ? undefined : value);

// ---------------------------------------------------------------------------
// the licence server, plus the fake Paddle under /paddle/
// ---------------------------------------------------------------------------

const PASSED_HEADERS = ["content-type", "content-length", "origin", "user-agent",
  "access-control-request-method", "access-control-request-headers"];

const api = createServer(async (req, res) => {
  const url = new URL(req.url, API);
  const body = await readBody(req);
  if (url.pathname.startsWith("/paddle/")) {
    const cors = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Content-Type" };
    if (req.method === "OPTIONS") return reply(res, 204, cors);
    const [status, data] = fakePaddle(req.method, url, req.headers, body);
    if (url.pathname.startsWith("/paddle/dev/")) log(req.method, url.pathname, status);
    return reply(res, status, { ...cors, "Content-Type": "application/json" }, JSON.stringify(data, hidePrivate));
  }
  const headers = new Headers();
  for (const name of PASSED_HEADERS) if (req.headers[name]) headers.set(name, req.headers[name]);
  const hasBody = !["GET", "HEAD"].includes(req.method);
  const response = await worker.fetch(new Request(url, { method: req.method, headers, body: hasBody ? body : undefined }), ENV);
  if (req.method !== "OPTIONS") log(req.method, url.pathname, response.status);
  reply(res, response.status, Object.fromEntries(response.headers), Buffer.from(await response.arrayBuffer()));
});

// ---------------------------------------------------------------------------
// the website, with the fake checkout swapped in
// ---------------------------------------------------------------------------

const TYPES = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
  ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
  ".txt": "text/plain; charset=utf-8", ".xml": "application/xml",
};

function devPage(html) {
  const swaps = [
    [/var CLAIM_URL = "[^"]*";/, `var CLAIM_URL = "${API}/v1/claim";`],
    ["https://cdn.paddle.com/paddle/v2/paddle.js", "/dev/fake-paddle.js"],
    ["<body>", '<body><div style="background:#b3261e;color:#fff;font:13px/1.4 ui-monospace,monospace;padding:8px 16px;' +
      'text-align:center">Local test site: the checkout is fake, and keys are signed with the published test key.</div>'],
  ];
  for (const [from, to] of swaps) {
    const next = html.replace(from, to);
    if (next === html) throw new Error(`docs/index.html changed shape: couldn't find ${from}`);
    html = next;
  }
  return html;
}

// Runs in the browser, standing in for paddle.js. Written as a function so Node checks its syntax.
function fakePaddleJs(api) {
  var callback = null;
  window.Paddle = {
    Initialize: function (options) { callback = options.eventCallback; },
    Checkout: {
      open: function (options) {
        var priceId = options.items[0].priceId;
        var overlay = document.createElement("div");
        overlay.id = "fake-paddle";
        overlay.setAttribute("style", "position:fixed;inset:0;z-index:2147483647;display:grid;place-items:center;background:rgba(0,0,0,.55)");
        overlay.innerHTML =
          '<form style="background:#fff;color:#111;font:16px/1.5 system-ui,sans-serif;padding:24px;border-radius:10px;width:min(380px,92vw)">' +
          '<h3 style="margin:0 0 4px">Fake checkout</h3>' +
          '<p style="margin:0 0 16px;color:#555;font-size:14px">No money moves. Price ' + priceId + "</p>" +
          '<label>Email<br><input name="email" type="email" required value="buyer@example.com" style="width:100%;padding:6px;font:inherit"></label>' +
          '<p style="margin:16px 0 0;display:flex;gap:8px"><button type="submit">Pay</button><button type="button" data-cancel>Cancel</button></p></form>';
        document.body.appendChild(overlay);
        overlay.querySelector("[data-cancel]").onclick = function () { overlay.remove(); };
        overlay.querySelector("form").onsubmit = function (event) {
          event.preventDefault();
          var email = overlay.querySelector("input").value;
          fetch(api + "/paddle/dev/checkout", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ price_id: priceId, email: email })
          }).then(function (r) { return r.json(); }).then(function (t) {
            callback({ name: "checkout.completed", data: { transaction_id: t.transaction_id, customer: { email: email } } });
          });
        };
      },
      close: function () {
        var overlay = document.getElementById("fake-paddle");
        if (overlay) overlay.remove();
      }
    }
  };
}

const FAKE_PADDLE_JS = `(${fakePaddleJs})(${JSON.stringify(API)});\n`;

const site = createServer(async (req, res) => {
  const url = new URL(req.url, "http://localhost");
  if (url.pathname === "/dev/fake-paddle.js") return reply(res, 200, { "Content-Type": TYPES[".js"] }, FAKE_PADDLE_JS);
  let path;
  try {
    path = decodeURIComponent(url.pathname);
  } catch {
    return reply(res, 400, {}, "bad path");
  }
  const file = resolve(DOCS, "." + (path.endsWith("/") ? path + "index.html" : path));
  if (!file.startsWith(DOCS)) return reply(res, 403, {}, "forbidden");
  let data;
  try {
    data = await readFile(file);
  } catch {
    return reply(res, 404, { "Content-Type": TYPES[".txt"] }, "not found");
  }
  if (file === resolve(DOCS, "index.html")) data = devPage(data.toString("utf8"));
  reply(res, 200, { "Content-Type": TYPES[extname(file)] || "application/octet-stream", "Cache-Control": "no-store" }, data);
});

// ---------------------------------------------------------------------------

async function readBody(req) {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  return Buffer.concat(chunks).toString("utf8");
}

function reply(res, status, headers, body = "") {
  res.writeHead(status, headers);
  res.end(body);
}

function log(method, path, status) {
  console.log(`${new Date().toISOString().slice(11, 19)}  ${method.padEnd(4)} ${path}  ${status}`);
}

devPage(readFileSync(resolve(DOCS, "index.html"), "utf8"));   // fail now, not on the first visit
api.listen(API_PORT, "127.0.0.1", () => {
  site.listen(SITE_PORT, "127.0.0.1", () => {
    console.log(`Website (fake checkout):  http://localhost:${SITE_PORT}/`);
    console.log(`Licence server:           ${API}/v1/health`);
    console.log(`For the pare CLI:  export PARE_LICENSE_PUBLIC_KEY=${TEST_PUBLIC_KEY} PARE_LICENSE_SERVER=${API}`);
  });
});

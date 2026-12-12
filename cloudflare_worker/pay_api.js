/**
 * PayGate.to Saudi Checkout & Callback Backend on Cloudflare Workers + D1.
 *
 * Bindings:
 * - DB (D1Database)
 * - PAYGATE_API_HOST (plain_text)
 * - PAYGATE_CHECKOUT_HOST (plain_text)
 * - PUBLIC_BASE_URL (plain_text)
 * - PAYGATE_PAYOUT_WALLET (plain_text)
 * - PAYGATE_MIN_SETTLEMENT_RATIO (plain_text, default "0.60")
 * - SAR_PER_USD (plain_text, default "3.75")
 * - PAYGATE_CALLBACK_SECRET (secret_text)
 */

const PAYGATE_CALLBACK_PUBLIC_KEY_V1_PEM = `-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAsSTZxO5ze2B2QdkfYUuI
1KgBKcwuKfYq35ktaJFH0m3EfUQhn+6qgTsYHedF/49uFm6UP20tm3/mhwVfcTIa
vdfZhBtcQhyRAa4RDvHlrobZ0y/no99uPqOMLwOCgSRE6LPOpz2hOBM0/p1MX9UV
NiR7XuWDP+JPWEaI0agBK0hEzaEC1foyHv+QgjrM4Mt/1oXl0PDFbP5hVIg6rc7j
q8c4+cyC/iEPWraWnFipBDHA01svSkUoAB8WxlFDwaJ2dh5k1hRlYH2fbZOaGqIh
g1Vxb9qrSEEAZh/PxAtK7NkksvxyPa5eRQpCAyO7LJ2xKOuZ8iFJnI4+iJ76IHRR
TwIDAQAB
-----END PUBLIC KEY-----`;

const PAYGATE_RESERVED_PARAMS = new Set([
  "value_coin",
  "coin",
  "txid_in",
  "txid_out",
  "address_in",
  "value_forwarded_coin",
  "address_out",
  "pending",
]);

const REGION_RESTRICTED_PROVIDERS = {
  stripe: "US/EU only (USD/EUR)",
  paypal: "USA only (USD)",
  robinhood: "USA only (USD)",
  cashapp: "USA only (USD)",
  venmo: "USA only (USD)",
  sardine: "USA only (USD)",
  revolut: "EU/EEA only (EUR)",
  interac: "Canada only (CAD)",
  upi: "India only (INR)",
};

const ZERO_WALLET = "0x0000000000000000000000000000000000000000";
const EVM_WALLET_RE = /^0x[0-9a-fA-F]{40}$/;
const CURRENCY_RE = /^[A-Z]{3}$/;
const ORDER_ID_RE = /^[A-Za-z0-9_-]{3,64}$/;
const STABLECOIN_RE = /_(?:usdc|usdt)$/i;
const PROVIDER_MIN_USD_CENTS = {
  creditcard: 600n,
  rampnetwork: 800n,
  applepay: 1000n,
  googlepay: 1000n,
  topper: 1000n,
  transak: 1000n,
  binance: 2000n,
  blockchaincom: 2000n,
  skrill: 2500n,
  particle: 3000n,
};
const DEFAULT_MULTI_MIN_USD_CENTS = 600n;
const PERCENT_HEX_RE = /%[0-9A-Fa-f]{2}/;
const ALREADY_ENCODED_RE = /^(?:[A-Za-z0-9._~-]|%[0-9A-Fa-f]{2})+$/;
const BARE_NUM_RE = /([:\[,]\s*)(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?=\s*[,}\]])/g;

function keepEncoded(value) {
  if (PERCENT_HEX_RE.test(value) && ALREADY_ENCODED_RE.test(value)) {
    return value;
  }
  return encodeURIComponent(value);
}

function buildQueryString(params, rawKeys = new Set()) {
  const parts = [];
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "") continue;
    const str = String(value);
    const encVal = rawKeys.has(key) ? keepEncoded(str) : encodeURIComponent(str);
    parts.push(`${encodeURIComponent(key)}=${encVal}`);
  }
  return parts.length ? `?${parts.join("&")}` : "";
}

function extractRawQuery(urlString) {
  const hashIdx = urlString.indexOf("#");
  const clean = hashIdx === -1 ? urlString : urlString.slice(0, hashIdx);
  const qIdx = clean.indexOf("?");
  return qIdx === -1 ? "" : clean.slice(qIdx + 1);
}

function decodeQueryComponent(part) {
  return decodeURIComponent(part.replace(/\+/g, " "));
}

function parseRawQuery(rawQuery) {
  const params = {};
  const q = rawQuery.startsWith("?") ? rawQuery.slice(1) : rawQuery;
  if (!q) return params;
  for (const pair of q.split("&")) {
    if (!pair) continue;
    const eq = pair.indexOf("=");
    if (eq === -1) {
      params[decodeQueryComponent(pair)] = "";
    } else {
      params[decodeQueryComponent(pair.slice(0, eq))] = decodeQueryComponent(pair.slice(eq + 1));
    }
  }
  return params;
}

function parseDecimalScaled(raw, scale = 8) {
  const s = String(raw ?? "").trim();
  if (!/^-?\d+(?:\.\d+)?$/.test(s)) {
    throw new Error(`Invalid decimal: ${raw}`);
  }
  const neg = s.startsWith("-");
  const unsigned = neg ? s.slice(1) : s;
  const [intPart, fracPart = ""] = unsigned.split(".");
  const padded = fracPart.padEnd(scale, "0").slice(0, scale);
  const val = BigInt(intPart + padded);
  return neg ? -val : val;
}

function formatScaled(scaled, scale = 8) {
  const neg = scaled < 0n;
  const abs = neg ? -scaled : scaled;
  const base = 10n ** BigInt(scale);
  const intPart = abs / base;
  const fracPart = (abs % base).toString().padStart(scale, "0").replace(/0+$/, "");
  const out = fracPart ? `${intPart}.${fracPart}` : `${intPart}`;
  return neg ? `-${out}` : out;
}

function multiplyDecimalStrings(aStr, bStr) {
  const aScaled = parseDecimalScaled(aStr, 6);
  const bScaled = parseDecimalScaled(bStr, 6);
  const product = aScaled * bScaled; // scale 12
  return formatScaled(product, 12);
}

function formatCents(numStr) {
  const s = String(numStr ?? "").trim();
  if (!/^\d+(?:\.\d+)?$/.test(s)) {
    throw new Error("Amount must be a positive number.");
  }
  const [intPart, fracPart = ""] = s.split(".");
  const cents = BigInt(intPart) * 100n + BigInt(fracPart.padEnd(2, "0").slice(0, 2));
  if (cents <= 0n) {
    throw new Error("Amount must be greater than zero.");
  }
  const whole = cents / 100n;
  const rem = (cents % 100n).toString().padStart(2, "0");
  return `${whole}.${rem}`;
}

function base64ToBytes(b64) {
  const normalized = b64.trim();
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(normalized) || normalized.length % 4 !== 0) {
    return null;
  }
  const bin = atob(normalized);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) {
    bytes[i] = bin.charCodeAt(i);
  }
  return bytes;
}

async function importPayGatePublicKey() {
  const body = PAYGATE_CALLBACK_PUBLIC_KEY_V1_PEM
    .replace("-----BEGIN PUBLIC KEY-----", "")
    .replace("-----END PUBLIC KEY-----", "")
    .replace(/\s+/g, "");
  const der = base64ToBytes(body);
  if (!der) throw new Error("Invalid bundled public key.");
  return crypto.subtle.importKey(
    "spki",
    der.buffer,
    { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
    false,
    ["verify"],
  );
}

async function verifyPayGateRsaSignature(callbackBase, rawQuery, signatureB64, keyId) {
  const sig = (signatureB64 || "").trim();
  if (!sig) return { valid: false, reason: "signature_absent" };
  const resolvedKeyId = (keyId || "").trim() || "v1";
  if (resolvedKeyId !== "v1") return { valid: false, reason: "unknown_key_id" };

  const sigBytes = base64ToBytes(sig);
  if (!sigBytes || sigBytes.length === 0) {
    return { valid: false, reason: "signature_not_base64" };
  }

  const query = rawQuery.startsWith("?") ? rawQuery.slice(1) : rawQuery;
  const payload = query ? `${callbackBase}?${query}` : callbackBase;
  const pubKey = await importPayGatePublicKey();
  const ok = await crypto.subtle.verify(
    "RSASSA-PKCS1-v1_5",
    pubKey,
    sigBytes,
    new TextEncoder().encode(payload),
  );
  return ok ? { valid: true, reason: null } : { valid: false, reason: "signature_mismatch" };
}

async function signOrderHmac(orderId, secret) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    enc.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const mac = await crypto.subtle.sign("HMAC", key, enc.encode(`paygate-order:${orderId}`));
  return Array.from(new Uint8Array(mac))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

async function verifyOrderHmac(orderId, token, secret) {
  if (!orderId || !token || !secret) return false;
  const expected = await signOrderHmac(orderId, secret);
  const enc = new TextEncoder();
  const [aHash, bHash] = await Promise.all([
    crypto.subtle.digest("SHA-256", enc.encode(token)),
    crypto.subtle.digest("SHA-256", enc.encode(expected)),
  ]);
  return crypto.subtle.timingSafeEqual(aHash, bHash);
}

async function fetchPayGateJson(apiHost, path, query = {}, rawKeys = new Set()) {
  const qs = buildQueryString(query, rawKeys);
  const url = `https://${apiHost}/${path.replace(/^\/+/, "")}${qs}`;
  const resp = await fetch(url, {
    method: "GET",
    redirect: "manual",
    headers: {
      Accept: "application/json",
      "User-Agent": "paygate-cloudflare-worker/1.0",
    },
  });
  if (resp.status !== 200) {
    const text = await resp.text();
    throw new Error(`PayGate ${path} HTTP ${resp.status}: ${text.slice(0, 200)}`);
  }
  return resp.json();
}

async function convertToUsd(apiHost, amountFormatted, currency, sarPerUsdStr) {
  if (currency === "USD") {
    return { usd: amountFormatted, rate: "1" };
  }
  if (currency === "SAR") {
    const sarPerUsd = parseDecimalScaled(sarPerUsdStr || "3.75", 6);
    const sarScaled = parseDecimalScaled(amountFormatted, 2);
    // (sarScaled / 100) / (sarPerUsd / 1e6) => usd in cents = (sarScaled * 1_000_000) / sarPerUsd
    const cents = (sarScaled * 1_000_000n + sarPerUsd / 2n) / sarPerUsd;
    const whole = cents / 100n;
    const rem = (cents % 100n).toString().padStart(2, "0");
    const rateScaled = (1_000_000_000_000n + sarPerUsd / 2n) / sarPerUsd;
    return { usd: `${whole}.${rem}`, rate: formatScaled(rateScaled, 6) };
  }
  const data = await fetchPayGateJson(apiHost, "control/convert.php", {
    from: currency,
    value: amountFormatted,
  });
  if (data.value_coin === undefined || data.value_coin === null) {
    throw new Error(`PayGate could not convert ${currency} to USD`);
  }
  return {
    usd: formatCents(String(data.value_coin)),
    rate: String(data.exchange_rate ?? ""),
  };
}

function buildCheckoutUrl(checkoutHost, addressIn, amountUsd, customerEmail, provider) {
  if (provider && provider.trim()) {
    const qs = buildQueryString(
      {
        address: addressIn,
        amount: amountUsd,
        provider: provider.trim(),
        email: customerEmail,
        currency: "USD",
      },
      new Set(["address"]),
    );
    return `https://${checkoutHost}/process-payment.php${qs}`;
  }
  const qs = buildQueryString(
    {
      address: addressIn,
      amount: amountUsd,
      email: customerEmail,
      currency: "USD",
      domain: checkoutHost,
    },
    new Set(["address"]),
  );
  return `https://${checkoutHost}/pay.php${qs}`;
}

function parseAddressOutPayouts(addressOutRaw, valueForwardedRaw) {
  if (!addressOutRaw || !valueForwardedRaw) return {};
  const quoted = addressOutRaw.replace(BARE_NUM_RE, '$1"$2"');
  const parsed = JSON.parse(quoted);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("Invalid address_out object");
  }
  const out = {};
  for (const [addr, share] of Object.entries(parsed)) {
    out[addr] = multiplyDecimalStrings(String(valueForwardedRaw), String(share));
  }
  return out;
}

function renderCheckoutHtml(walletConfigured) {
  const warningHtml = walletConfigured
    ? ""
    : `<div class="warn">تنبيه: لم يتم ضبط عنوان محفظة الاستلام الحقيقي (<code>PAYGATE_PAYOUT_WALLET</code>) بعد في إعدادات الـ Worker على Cloudflare. اضبطه بعنوانك على شبكة Polygon قبل قبول أي دفعات فعلية.</div>`;

  return `<!doctype html>
<html lang="ar" dir="rtl">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>بوابة الدفع - PayGate.to</title>
  <style>
    body { font-family: system-ui, sans-serif; max-width: 480px; margin: 40px auto; padding: 16px; background: #0f172a; color: #f8fafc; }
    .card { background: #1e293b; padding: 24px; border-radius: 12px; border: 1px solid #334155; }
    label { display: block; margin-top: 14px; margin-bottom: 6px; font-size: 14px; color: #cbd5e1; }
    input, select, button { width: 100%; padding: 10px 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: #fff; box-sizing: border-box; font-size: 15px; }
    button { margin-top: 20px; background: #10b981; border: none; font-weight: 700; cursor: pointer; }
    button:hover { background: #059669; }
    .warn { margin-bottom: 16px; padding: 12px; border-radius: 8px; background: #451a03; border: 1px solid #f59e0b; color: #fde68a; font-size: 13px; line-height: 1.6; }
    .note { margin-top: 14px; font-size: 12px; color: #94a3b8; line-height: 1.6; }
    #err { color: #fca5a5; margin-top: 12px; font-size: 13px; }
  </style>
</head>
<body>
  <div class="card">
    <h2 style="margin-top:0">الدفع بالبطاقة / Apple Pay (Cloudflare 24/7)</h2>
    ${warningHtml}
    <form id="payForm">
      <label>المبلغ (الحد الأدنى ~23 ريال / $6 للبطاقات و ~38 ريال / $10 لـ Apple Pay)</label>
      <input id="amount" type="number" step="0.01" min="6" value="50.00" required />
      <label>العملة</label>
      <select id="currency">
        <option value="SAR" selected>SAR - ريال سعودي (يحوّل إلى USD)</option>
        <option value="USD">USD - دولار أمريكي</option>
      </select>
      <label>بريد العميل</label>
      <input id="email" type="email" placeholder="customer@example.com" required />
      <label>طريقة / مزود الدفع</label>
      <select id="provider">
        <option value="">تلقائي (Multi-provider: الأنسب للسعودية)</option>
        <option value="applepay">Apple Pay مباشر (الحد الأدنى $10)</option>
        <option value="topper">Topper - بطاقات (الحد الأدنى $10)</option>
        <option value="transak">Transak - بطاقات (الحد الأدنى $10)</option>
        <option value="rampnetwork">Ramp Network (الحد الأدنى $8)</option>
        <option value="creditcard">Stix - بطاقات (الحد الأدنى $6)</option>
        <option value="googlepay">Google Pay مباشر (الحد الأدنى $10)</option>
      </select>
      <button type="submit">الانتقال للدفع الآن</button>
      <div id="err"></div>
    </form>
    <p class="note">تصل التسوية على محفظتك كـ USDC (Polygon)، ويتم تأكيد الدفع عبر /paygate/callback وحفظه في Cloudflare D1.</p>
  </div>
  <script>
    document.getElementById('payForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const errEl = document.getElementById('err');
      errEl.textContent = '';
      const payload = {
        amount: document.getElementById('amount').value,
        currency: document.getElementById('currency').value,
        customer_email: document.getElementById('email').value,
        provider: document.getElementById('provider').value || null
      };
      const res = await fetch('/api/orders', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (!res.ok) {
        errEl.textContent = data.detail || data.error || 'فشل إنشاء الطلب';
        return;
      }
      window.location.href = data.payment_url;
    });
  </script>
</body>
</html>`;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;

    try {
      if (request.method === "GET" && path === "/") {
        const walletOk =
          EVM_WALLET_RE.test((env.PAYGATE_PAYOUT_WALLET || "").trim()) &&
          (env.PAYGATE_PAYOUT_WALLET || "").trim() !== ZERO_WALLET;
        return new Response(renderCheckoutHtml(walletOk), {
          headers: { "Content-Type": "text/html; charset=utf-8" },
        });
      }

      if (request.method === "GET" && path === "/api/health") {
        const wallet = (env.PAYGATE_PAYOUT_WALLET || "").trim();
        return Response.json({
          ok: true,
          wallet_configured: EVM_WALLET_RE.test(wallet) && wallet !== ZERO_WALLET,
          api_host: env.PAYGATE_API_HOST,
          checkout_host: env.PAYGATE_CHECKOUT_HOST,
          public_base_url: env.PUBLIC_BASE_URL,
        });
      }

      if (request.method === "GET" && path === "/api/providers") {
        const data = await fetchPayGateJson(env.PAYGATE_API_HOST, "control/provider-status/");
        const providers = (data.providers || []).map((p) => ({
          id: p.id,
          provider_name: p.provider_name,
          status: p.status,
          fees: p.fees,
          minimum_currency: p.minimum_currency,
          minimum_amount: p.minimum_amount ?? null,
          region_note: REGION_RESTRICTED_PROVIDERS[p.id] || null,
          saudi_compatible_candidate:
            String(p.status).toLowerCase() === "active" && !(p.id in REGION_RESTRICTED_PROVIDERS),
        }));
        return Response.json({ providers });
      }

      if (request.method === "POST" && path === "/api/orders") {
        const wallet = (env.PAYGATE_PAYOUT_WALLET || "").trim();
        if (!EVM_WALLET_RE.test(wallet) || wallet === ZERO_WALLET) {
          return Response.json(
            {
              detail:
                "PAYGATE_PAYOUT_WALLET is not configured yet. Set your real Polygon 0x... wallet in Worker Variables before creating orders.",
            },
            { status: 400 },
          );
        }

        const body = await request.json();
        const email = String(body.customer_email || "").trim();
        if (!email.includes("@") || email.length < 5) {
          return Response.json({ detail: "Valid customer_email is required." }, { status: 400 });
        }

        const currency = String(body.currency || "SAR").trim().toUpperCase();
        if (!CURRENCY_RE.test(currency)) {
          return Response.json({ detail: "Invalid 3-letter currency code." }, { status: 400 });
        }

        let formattedAmount;
        try {
          formattedAmount = formatCents(body.amount);
        } catch (err) {
          return Response.json({ detail: err.message }, { status: 400 });
        }

        const requestedOrderId = body.order_id ? String(body.order_id).trim() : "";
        if (requestedOrderId && !ORDER_ID_RE.test(requestedOrderId)) {
          return Response.json(
            { detail: "order_id must be 3-64 chars of letters, digits, '-' or '_'." },
            { status: 400 },
          );
        }
        const orderId = requestedOrderId || `ord_${crypto.randomUUID().replace(/-/g, "").slice(0, 12)}`;

        const existing = await env.DB.prepare("SELECT order_id FROM orders WHERE order_id = ?")
          .bind(orderId)
          .first();
        if (existing) {
          return Response.json({ detail: "Order ID already exists." }, { status: 409 });
        }

        const provider = body.provider ? String(body.provider).trim() : null;
        const { usd: expectedUsd, rate } = await convertToUsd(
          env.PAYGATE_API_HOST,
          formattedAmount,
          currency,
          env.SAR_PER_USD,
        );

        const providerKey = provider ? provider.toLowerCase() : "";
        const minUsdCents = PROVIDER_MIN_USD_CENTS[providerKey] ?? DEFAULT_MULTI_MIN_USD_CENTS;
        const usdCents = parseDecimalScaled(expectedUsd, 2);
        if (usdCents < minUsdCents) {
          const minUsdStr = `${minUsdCents / 100n}.${(minUsdCents % 100n).toString().padStart(2, "0")}`;
          return Response.json(
            {
              detail: `Converted amount $${expectedUsd} USD is below the minimum $${minUsdStr} USD required for ${providerKey || "available card providers"} (try >= 25 SAR, or >= 40 SAR for Apple Pay).`,
            },
            { status: 400 },
          );
        }

        const token = await signOrderHmac(orderId, env.PAYGATE_CALLBACK_SECRET);
        const callbackUrl = `${env.PUBLIC_BASE_URL.replace(/\/+$/, "")}/paygate/callback?order=${encodeURIComponent(orderId)}&token=${encodeURIComponent(token)}`;

        const walletData = await fetchPayGateJson(env.PAYGATE_API_HOST, "control/wallet.php", {
          address: wallet,
          callback: callbackUrl,
        });
        if (!walletData.address_in) {
          return Response.json({ detail: "PayGate did not return address_in." }, { status: 502 });
        }

        const paymentUrl = buildCheckoutUrl(
          env.PAYGATE_CHECKOUT_HOST,
          walletData.address_in,
          expectedUsd,
          email,
          provider,
        );
        const now = new Date().toISOString();

        await env.DB.prepare(
          `INSERT INTO orders (
            order_id, status, amount, currency, expected_usd, exchange_rate,
            provider, customer_email, address_in, polygon_address_in,
            ipn_token, payment_url, txids_json, payments_json, created_at, updated_at
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        )
          .bind(
            orderId,
            "pending",
            formattedAmount,
            currency,
            expectedUsd,
            rate,
            provider,
            email,
            walletData.address_in,
            String(walletData.polygon_address_in || ""),
            String(walletData.ipn_token || ""),
            paymentUrl,
            "[]",
            "[]",
            now,
            now,
          )
          .run();

        console.log(
          JSON.stringify({ message: "order created", order_id: orderId, expected_usd: expectedUsd, currency }),
        );

        return Response.json({
          order_id: orderId,
          status: "pending",
          amount: formattedAmount,
          currency,
          expected_usd: expectedUsd,
          exchange_rate: rate,
          polygon_address_in: String(walletData.polygon_address_in || ""),
          payment_url: paymentUrl,
        });
      }

      if (request.method === "GET" && path.startsWith("/api/orders/")) {
        const orderId = decodeURIComponent(path.slice("/api/orders/".length));
        const row = await env.DB.prepare("SELECT * FROM orders WHERE order_id = ?").bind(orderId).first();
        if (!row) {
          return Response.json({ detail: "Order not found." }, { status: 404 });
        }

        let remoteStatus = null;
        if (url.searchParams.get("refresh") === "true" && row.ipn_token) {
          const st = await fetchPayGateJson(
            env.PAYGATE_API_HOST,
            "control/payment-status.php",
            { ipn_token: row.ipn_token },
            new Set(["ipn_token"]),
          );
          remoteStatus = {
            status: String(st.status || ""),
            paid: String(st.status || "").toLowerCase() === "paid",
            value_coin: String(st.value_coin || ""),
            txid_out: String(st.txid_out || ""),
            coin: String(st.coin || ""),
          };
        }

        return Response.json({
          order_id: row.order_id,
          status: row.status,
          amount: row.amount,
          currency: row.currency,
          expected_usd: row.expected_usd,
          exchange_rate: row.exchange_rate,
          provider: row.provider,
          polygon_address_in: row.polygon_address_in,
          payment_url: row.payment_url,
          payments: JSON.parse(row.payments_json),
          remote_status: remoteStatus,
          created_at: row.created_at,
          updated_at: row.updated_at,
        });
      }

      if (request.method === "GET" && path === "/paygate/callback") {
        const rawQuery = extractRawQuery(request.url);
        const callbackBase = `${env.PUBLIC_BASE_URL.replace(/\/+$/, "")}/paygate/callback`;

        // 1. Fail-closed RSA-2048 signature verification
        const sigResult = await verifyPayGateRsaSignature(
          callbackBase,
          rawQuery,
          request.headers.get("X-PayGate-Signature"),
          request.headers.get("X-PayGate-Key-Id"),
        );
        if (!sigResult.valid) {
          console.error(JSON.stringify({ message: "callback signature rejected", reason: sigResult.reason }));
          return new Response("invalid signature", { status: 403 });
        }

        // 2. Per-order HMAC token verification
        const params = parseRawQuery(rawQuery);
        const orderId = params.order || "";
        const hmacOk = await verifyOrderHmac(orderId, params.token || "", env.PAYGATE_CALLBACK_SECRET);
        if (!hmacOk) {
          console.error(JSON.stringify({ message: "callback order token invalid", order_id: orderId }));
          return new Response("invalid order token", { status: 403 });
        }

        const order = await env.DB.prepare("SELECT * FROM orders WHERE order_id = ?").bind(orderId).first();
        if (!order) {
          return new Response("unknown order", { status: 404 });
        }

        // 3. Verify incoming temporary address matches stored polygon_address_in
        if (
          params.address_in &&
          order.polygon_address_in &&
          params.address_in.toLowerCase() !== order.polygon_address_in.toLowerCase()
        ) {
          console.error(JSON.stringify({ message: "callback address mismatch", order_id: orderId }));
          return new Response("address mismatch", { status: 403 });
        }

        const now = new Date().toISOString();
        const pendingVal = (params.pending || "").trim().toLowerCase();
        if (pendingVal !== "" && pendingVal !== "0" && pendingVal !== "false") {
          if (order.status === "pending") {
            await env.DB.prepare("UPDATE orders SET status = ?, updated_at = ? WHERE order_id = ?")
              .bind("confirming", now, orderId)
              .run();
          }
          return new Response("ok", { status: 200 });
        }

        const txids = JSON.parse(order.txids_json);
        const payments = JSON.parse(order.payments_json);
        const txidIn = params.txid_in || "";
        if (txidIn && txids.includes(txidIn)) {
          return new Response("ok", { status: 200 });
        }

        const coin = (params.coin || "").trim().toLowerCase();
        const valueRaw = params.value_coin || "0";
        let payouts = {};
        try {
          payouts = parseAddressOutPayouts(params.address_out || "", params.value_forwarded_coin || "");
        } catch {
          payouts = {};
        }

        payments.push({
          txid_in: txidIn,
          txid_out: params.txid_out || "",
          coin,
          value_coin: valueRaw,
          value_forwarded_coin: params.value_forwarded_coin || "",
          payouts,
        });
        if (txidIn) txids.push(txidIn);

        let nextStatus = order.status;
        if (!STABLECOIN_RE.test(coin)) {
          if (nextStatus !== "paid") nextStatus = "wrong_coin";
        } else {
          try {
            const receivedScaled = parseDecimalScaled(valueRaw, 6);
            const expectedScaled = parseDecimalScaled(order.expected_usd, 6);
            const ratioScaled = parseDecimalScaled(env.PAYGATE_MIN_SETTLEMENT_RATIO || "0.60", 6);
            // Compare received * 1_000_000 >= expected * ratio
            if (receivedScaled * 1_000_000n >= expectedScaled * ratioScaled) {
              nextStatus = "paid";
            } else if (nextStatus !== "paid") {
              nextStatus = "underpaid";
            }
          } catch {
            if (nextStatus !== "paid") nextStatus = "underpaid";
          }
        }

        await env.DB.prepare(
          "UPDATE orders SET status = ?, txids_json = ?, payments_json = ?, updated_at = ? WHERE order_id = ?",
        )
          .bind(nextStatus, JSON.stringify(txids), JSON.stringify(payments), now, orderId)
          .run();

        console.log(
          JSON.stringify({ message: "callback processed", order_id: orderId, status: nextStatus, coin, value_coin: valueRaw }),
        );
        return new Response("ok", { status: 200 });
      }

      return Response.json({ detail: "Not found" }, { status: 404 });
    } catch (error) {
      const message = error instanceof Error ? error.message : "Unknown error";
      console.error(JSON.stringify({ message: "unhandled error", error: message, path }));
      return Response.json({ detail: "Internal server error" }, { status: 500 });
    }
  },
};

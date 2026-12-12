"""FastAPI server for accepting Visa / Apple Pay via PayGate.to (Saudi-ready)."""

from __future__ import annotations

import logging
import re
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field, field_validator

from paygate.client import (
    PayGateApiError,
    PayGateClient,
    PayGateValidationError,
    format_amount,
)
from paygate.config import Settings
from paygate.security import CallbackData, CallbackToken, CallbackVerifier
from paygate.store import OrderRecord, OrderStore

logger = logging.getLogger("paygate_app")

_STABLECOIN_RE = re.compile(r"_(?:usdc|usdt)$", re.IGNORECASE)
_ORDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,64}$")
_PROVIDER_MIN_USD: dict[str, Decimal] = {
    "creditcard": Decimal("6.00"),
    "rampnetwork": Decimal("8.00"),
    "applepay": Decimal("10.00"),
    "googlepay": Decimal("10.00"),
    "topper": Decimal("10.00"),
    "transak": Decimal("10.00"),
    "binance": Decimal("20.00"),
    "blockchaincom": Decimal("20.00"),
    "skrill": Decimal("25.00"),
    "particle": Decimal("30.00"),
}
_DEFAULT_MULTI_MIN_USD = Decimal("6.00")


class CreateOrderRequest(BaseModel):
    """Payload to create a PayGate.to checkout session."""

    amount: str = Field(..., description="Order total in source currency (e.g. '100.00').")
    currency: str = Field(
        default="SAR",
        description="3-letter ISO currency code (e.g. SAR, USD). Non-USD is converted to USD.",
    )
    customer_email: str = Field(..., description="Customer email address.")
    provider: str | None = Field(
        default=None,
        description=(
            "Optional provider id (e.g. 'applepay', 'topper', 'moonpay'). "
            "Omit to use multi-provider hosted page (recommended for Saudi Arabia)."
        ),
    )
    order_id: str | None = Field(
        default=None,
        description="Optional unique order reference. Generated automatically if omitted.",
    )

    @field_validator("customer_email")
    @classmethod
    def _validate_email(cls, v: str) -> str:
        cleaned = v.strip()
        if "@" not in cleaned or len(cleaned) < 5:
            raise ValueError("A valid customer_email is required.")
        return cleaned

    @field_validator("order_id")
    @classmethod
    def _validate_order_id(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not _ORDER_ID_RE.match(cleaned):
            raise ValueError("order_id must be 3-64 chars of letters, digits, '-' or '_'.")
        return cleaned


class CreateOrderResponse(BaseModel):
    order_id: str
    status: str
    amount: str
    currency: str
    expected_usd: str
    exchange_rate: str
    polygon_address_in: str
    payment_url: str


def _record_card_payment(
    order: OrderRecord,
    data: CallbackData,
    min_ratio: Decimal,
) -> OrderRecord:
    """Evaluate PayGate card callback settlement and update order state."""
    txid = data.txid_in or ""
    if txid and txid in order.txids:
        return order

    coin = (data.coin or "").strip().lower()
    value_raw = data.value_coin or "0"
    try:
        payouts = {k: str(v) for k, v in data.payouts().items()}
    except ValueError:
        payouts = {}

    order.payments.append(
        {
            "txid_in": txid,
            "txid_out": data.txid_out or "",
            "coin": coin,
            "value_coin": value_raw,
            "value_forwarded_coin": data.value_forwarded_coin or "",
            "payouts": payouts,
        }
    )
    if txid:
        order.txids.append(txid)

    if not _STABLECOIN_RE.search(coin):
        if order.status != "paid":
            order.status = "wrong_coin"
        return order

    try:
        received = Decimal(value_raw)
        expected = Decimal(order.expected_usd)
    except InvalidOperation:
        if order.status != "paid":
            order.status = "underpaid"
        return order

    if received >= expected * min_ratio:
        order.status = "paid"
    elif order.status != "paid":
        order.status = "underpaid"
    return order


def create_app(
    *,
    settings: Settings | None = None,
    client: PayGateClient | None = None,
    store: OrderStore | None = None,
    verifier: CallbackVerifier | None = None,
) -> FastAPI:
    """Build FastAPI application with configurable dependencies for prod and testing."""

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        cfg = settings or Settings()  # reads .env / environment variables
        pg_client = client or PayGateClient(
            api_host=cfg.paygate_api_host,
            checkout_host=cfg.paygate_checkout_host,
            force_ipv4=cfg.paygate_force_ipv4,
            sar_per_usd=cfg.sar_per_usd,
        )
        pg_store = store or OrderStore(cfg.paygate_db_path)
        pg_verifier = verifier or CallbackVerifier()
        pg_tokens = CallbackToken(cfg.paygate_callback_secret)

        application.state.settings = cfg
        application.state.client = pg_client
        application.state.store = pg_store
        application.state.verifier = pg_verifier
        application.state.tokens = pg_tokens
        try:
            yield
        finally:
            if client is None:
                await pg_client.aclose()
            if store is None:
                pg_store.close()

    application = FastAPI(
        title="PayGate.to Saudi Checkout Backend",
        version="1.0.0",
        lifespan=lifespan,
    )

    @application.get("/", response_class=HTMLResponse)
    async def checkout_home() -> str:
        return """<!doctype html>
<html lang="ar" dir="rtl">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>اختبار الدفع - PayGate.to</title>
  <style>
    body { font-family: system-ui, sans-serif; max-width: 480px; margin: 40px auto; padding: 16px; background: #0f172a; color: #f8fafc; }
    .card { background: #1e293b; padding: 24px; border-radius: 12px; border: 1px solid #334155; }
    label { display: block; margin-top: 14px; margin-bottom: 6px; font-size: 14px; color: #cbd5e1; }
    input, select, button { width: 100%; padding: 10px 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: #fff; box-sizing: border-box; font-size: 15px; }
    button { margin-top: 20px; background: #10b981; border: none; font-weight: 700; cursor: pointer; }
    button:hover { background: #059669; }
    .note { margin-top: 14px; font-size: 12px; color: #94a3b8; line-height: 1.6; }
    #err { color: #fca5a5; margin-top: 12px; font-size: 13px; }
  </style>
</head>
<body>
  <div class="card">
    <h2 style="margin-top:0">بوابة الدفع بالبطاقة / Apple Pay</h2>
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
    <p class="note">ملاحظة: يتم تحويل العملة من SAR إلى USD عند الحاجة، وتصل التسوية للمحفظة كـ USDC على شبكة Polygon. لا يتم فتح الدفع داخل iframe.</p>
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
        errEl.textContent = data.detail || 'فشل إنشاء الطلب';
        return;
      }
      window.location.href = data.payment_url;
    });
  </script>
</body>
</html>"""

    @application.get("/api/providers")
    async def list_providers(request: Request) -> dict[str, Any]:
        pg_client: PayGateClient = request.app.state.client
        try:
            providers = await pg_client.list_providers()
        except PayGateApiError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "providers": [
                {
                    "id": p.id,
                    "provider_name": p.provider_name,
                    "status": p.status,
                    "fees": p.fees,
                    "minimum_currency": p.minimum_currency,
                    "minimum_amount": str(p.minimum_amount) if p.minimum_amount is not None else None,
                    "region_note": p.region_note,
                    "saudi_compatible_candidate": p.saudi_compatible_candidate,
                }
                for p in providers
            ]
        }

    @application.post("/api/orders", response_model=CreateOrderResponse)
    async def create_order(
        body: CreateOrderRequest, request: Request
    ) -> CreateOrderResponse:
        cfg: Settings = request.app.state.settings
        pg_client: PayGateClient = request.app.state.client
        pg_store: OrderStore = request.app.state.store
        pg_tokens: CallbackToken = request.app.state.tokens

        order_id = body.order_id or f"ord_{uuid.uuid4().hex[:12]}"
        if pg_store.get(order_id) is not None:
            raise HTTPException(status_code=409, detail="Order ID already exists.")

        try:
            formatted_amount = format_amount(body.amount)
            usd_amount, rate = await pg_client.convert_to_usd(
                formatted_amount, body.currency
            )
            provider_key = body.provider.strip().lower() if body.provider else ""
            min_usd = _PROVIDER_MIN_USD.get(provider_key, _DEFAULT_MULTI_MIN_USD)
            if usd_amount < min_usd:
                raise PayGateValidationError(
                    f"Converted amount ${usd_amount} USD is below the minimum ${min_usd} USD "
                    f"required for {provider_key or 'available card providers'} (try >= 25 SAR, or >= 40 SAR for Apple Pay)."
                )
            callback_base = f"{cfg.public_base_url}/paygate/callback"
            signed_callback = pg_tokens.callback_url(callback_base, {"order": order_id})
            wallet = await pg_client.create_wallet(
                cfg.paygate_payout_wallet, signed_callback
            )
            payment_url = pg_client.build_payment_url(
                address_in=wallet.address_in,
                amount=usd_amount,
                customer_email=body.customer_email,
                currency="USD",
                provider=body.provider,
            )
        except PayGateValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PayGateApiError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        record = OrderRecord(
            order_id=order_id,
            status="pending",
            amount=formatted_amount,
            currency=body.currency.strip().upper(),
            expected_usd=f"{usd_amount}",
            exchange_rate=rate,
            provider=body.provider.strip() if body.provider else None,
            customer_email=body.customer_email,
            address_in=wallet.address_in,
            polygon_address_in=wallet.polygon_address_in,
            ipn_token=wallet.ipn_token,
            payment_url=payment_url,
        )
        pg_store.save(record)

        return CreateOrderResponse(
            order_id=record.order_id,
            status=record.status,
            amount=record.amount,
            currency=record.currency,
            expected_usd=record.expected_usd,
            exchange_rate=record.exchange_rate,
            polygon_address_in=record.polygon_address_in,
            payment_url=record.payment_url,
        )

    @application.get("/api/orders/{order_id}")
    async def get_order(
        order_id: str, request: Request, refresh: bool = False
    ) -> dict[str, Any]:
        pg_store: OrderStore = request.app.state.store
        pg_client: PayGateClient = request.app.state.client

        order = pg_store.get(order_id)
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found.")

        remote_status: dict[str, Any] | None = None
        if refresh and order.ipn_token:
            try:
                remote_status = await pg_client.payment_status(order.ipn_token)
            except PayGateApiError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc

        return {
            "order_id": order.order_id,
            "status": order.status,
            "amount": order.amount,
            "currency": order.currency,
            "expected_usd": order.expected_usd,
            "exchange_rate": order.exchange_rate,
            "provider": order.provider,
            "polygon_address_in": order.polygon_address_in,
            "payment_url": order.payment_url,
            "payments": order.payments,
            "remote_status": remote_status,
            "created_at": order.created_at,
            "updated_at": order.updated_at,
        }

    @application.get("/paygate/callback", response_class=PlainTextResponse)
    async def paygate_callback(request: Request) -> Response:
        cfg: Settings = request.app.state.settings
        pg_verifier: CallbackVerifier = request.app.state.verifier
        pg_tokens: CallbackToken = request.app.state.tokens
        pg_store: OrderStore = request.app.state.store

        raw_query = request.scope.get("query_string", b"").decode("latin-1")
        callback_base = f"{cfg.public_base_url}/paygate/callback"

        # 1. Fail-closed RSA signature check over registered callback base + exact raw query
        sig_result = pg_verifier.verify(
            registered_callback_url=callback_base,
            raw_query=raw_query,
            signature_b64=request.headers.get("X-PayGate-Signature"),
            key_id=request.headers.get("X-PayGate-Key-Id"),
        )
        if not sig_result.valid:
            logger.warning("PayGate callback rejected: %s", sig_result.reason)
            return PlainTextResponse("invalid signature", status_code=403)

        # 2. Verify per-order deterministic HMAC token
        data = CallbackData.from_raw_query(raw_query)
        order_id = data.get("order") or ""
        if not pg_tokens.verify(order_id, data.get(pg_tokens.param)):
            logger.warning("PayGate callback rejected: invalid order token for %s", order_id)
            return PlainTextResponse("invalid order token", status_code=403)

        order = pg_store.get(order_id)
        if order is None:
            return PlainTextResponse("unknown order", status_code=404)

        # 3. Verify incoming temporary address matches the order's assigned Polygon wallet
        if (
            data.address_in
            and order.polygon_address_in
            and data.address_in.lower() != order.polygon_address_in.lower()
        ):
            logger.warning(
                "PayGate address_in mismatch for %s: got %s expected %s",
                order_id,
                data.address_in,
                order.polygon_address_in,
            )
            return PlainTextResponse("address mismatch", status_code=403)

        # 4. Handle pending unconfirmed crypto callback without crediting
        if data.is_pending:
            if order.status == "pending":
                order.status = "confirming"
                pg_store.save(order)
            return PlainTextResponse("ok", status_code=200)

        # 5. Idempotency + coin & amount validation + persist exact payouts
        updated = _record_card_payment(
            order, data, min_ratio=cfg.paygate_min_settlement_ratio
        )
        pg_store.save(updated)
        return PlainTextResponse("ok", status_code=200)

    return application


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(create_app(), host="0.0.0.0", port=8000)

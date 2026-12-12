"""Comprehensive tests for PayGate.to Python integration."""

from __future__ import annotations

import base64
import json
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from app import create_app
from paygate.client import PayGateClient, build_query_string, keep_encoded
from paygate.config import Settings
from paygate.security import CallbackData, CallbackToken, CallbackVerifier
from paygate.store import OrderStore

TEST_WALLET = "0xF977814e90dA44bFA03b6295A0616a897441aceC"
TEST_API_HOST = "api-testshop-1a2b3c4d5e6f7a8b9c0d1e2f.paygate.to"
TEST_CHECKOUT_HOST = "paygate-test.example-worker.workers.dev"
TEST_SECRET = "a" * 64
ENCODED_ADDRESS_IN = (
    "eE5A43DAkczRwxoW3IL7sGsRh6CiMx4kkTCccr6n%2FYMTGhy9b1eeIJLTr9Lho64fJTIeOfgsnJNNc%2FarqtR1jw%3D%3D"
)
POLYGON_ADDRESS_IN = "0x756C4D5EAad2165b3841a543Cf851Eed6AAF211B"
ENCODED_IPN_TOKEN = (
    "ZEE2cW8zb1N0N2otZEc3eHh3MDNUU1lTMEExYmVvcDBVNlVBcEl5Y01RcmFTMUtpbExHX0V2QTJucXpQRVdGRnQ3dzhmUVhYZUE%3D"
)


def _generate_rsa_keypair() -> tuple[rsa.RSAPrivateKey, str]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return private_key, public_pem


def _sign_callback(private_key: rsa.RSAPrivateKey, base_url: str, raw_query: str) -> str:
    payload = f"{base_url}?{raw_query}".encode()
    sig = private_key.sign(payload, padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(sig).decode("ascii")


def test_settings_reject_shared_or_invalid_hosts() -> None:
    with pytest.raises(ValueError, match="Shared api.paygate.to"):
        Settings(
            paygate_api_host="api.paygate.to",
            paygate_checkout_host=TEST_CHECKOUT_HOST,
            paygate_payout_wallet=TEST_WALLET,
            public_base_url="https://shop.example.com",
            paygate_callback_secret=TEST_SECRET,
        )

    with pytest.raises(ValueError, match="cannot be a paygate.to"):
        Settings(
            paygate_api_host=TEST_API_HOST,
            paygate_checkout_host="checkout.paygate.to",
            paygate_payout_wallet=TEST_WALLET,
            public_base_url="https://shop.example.com",
            paygate_callback_secret=TEST_SECRET,
        )

    with pytest.raises(ValueError, match="PAYGATE_PAYOUT_WALLET"):
        Settings(
            paygate_api_host=TEST_API_HOST,
            paygate_checkout_host=TEST_CHECKOUT_HOST,
            paygate_payout_wallet="not-a-wallet",
            public_base_url="https://shop.example.com",
            paygate_callback_secret=TEST_SECRET,
        )


def test_keep_encoded_does_not_double_encode_paygate_tokens() -> None:
    assert keep_encoded(ENCODED_ADDRESS_IN) == ENCODED_ADDRESS_IN
    assert keep_encoded("raw&inject=1") == "raw%26inject%3D1"

    qs = build_query_string(
        {"address": ENCODED_ADDRESS_IN, "email": "user@example.com"},
        raw_keys=frozenset({"address"}),
    )
    assert f"address={ENCODED_ADDRESS_IN}" in qs
    assert "%252F" not in qs


def test_callback_token_and_rsa_verifier() -> None:
    private_key, public_pem = _generate_rsa_keypair()
    verifier = CallbackVerifier(keys={"v1": public_pem})
    tokens = CallbackToken(TEST_SECRET)

    callback_base = "https://shop.example.com/paygate/callback"
    registered_url = tokens.callback_url(callback_base, {"order": "ord_123"})
    parsed = urlparse(registered_url)
    token_val = parse_qs(parsed.query)["token"][0]
    assert tokens.verify("ord_123", token_val)
    assert not tokens.verify("ord_999", token_val)

    raw_query = (
        f"{parsed.query}&value_coin=26.67&coin=polygon_usdc"
        f"&txid_in=0x111&txid_out=0x222&address_in={POLYGON_ADDRESS_IN}"
        f"&value_forwarded_coin=26.40"
        f"&address_out={quote(json.dumps({TEST_WALLET: '1.0000'}), safe='')}"
    )
    signature = _sign_callback(private_key, callback_base, raw_query)

    ok = verifier.verify(callback_base, raw_query, signature, "v1")
    assert ok.valid is True

    tampered = raw_query.replace("26.67", "999.00")
    bad = verifier.verify(callback_base, tampered, signature, "v1")
    assert bad.valid is False
    assert bad.reason == "signature_mismatch"

    missing = verifier.verify(callback_base, raw_query, None, "v1")
    assert missing.valid is False
    assert missing.reason == "signature_absent"


def test_callback_data_decimal_payouts() -> None:
    addr_out = quote('{"0x34653D12778FccF10eE978EfFb16450258d2aFc9":0.0500,"0x042beb6Ab05814c3A54C4124e368a30c4f7c93FB":0.9250}', safe="")
    raw_query = (
        f"order=ord_1&value_coin=105.6&coin=polygon_usdc&txid_in=0xabc"
        f"&txid_out=0xdef&address_in={POLYGON_ADDRESS_IN}"
        f"&value_forwarded_coin=104.016&address_out={addr_out}"
    )
    data = CallbackData.from_raw_query(raw_query)
    payouts = data.payouts()
    assert payouts["0x34653D12778FccF10eE978EfFb16450258d2aFc9"] == Decimal("5.2008000")
    assert payouts["0x042beb6Ab05814c3A54C4124e368a30c4f7c93FB"] == Decimal("96.2148000")


def test_end_to_end_fastapi_order_and_callback(tmp_path: Path) -> None:
    private_key, public_pem = _generate_rsa_keypair()
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        if request.url.path == "/control/convert.php":
            assert request.url.params["from"] == "AED"
            assert request.url.params["value"] == "100.00"
            return httpx.Response(
                200,
                json={"status": "success", "value_coin": "27.25", "exchange_rate": "0.272480"},
            )
        if request.url.path == "/control/wallet.php":
            assert request.url.params["address"] == TEST_WALLET
            cb = request.url.params["callback"]
            assert "order=" in cb and "token=" in cb
            return httpx.Response(
                200,
                json={
                    "address_in": ENCODED_ADDRESS_IN,
                    "polygon_address_in": POLYGON_ADDRESS_IN,
                    "callback_url": cb,
                    "ipn_token": ENCODED_IPN_TOKEN,
                },
            )
        if request.url.path == "/control/payment-status.php":
            assert f"ipn_token={ENCODED_IPN_TOKEN}" in str(request.url)
            return httpx.Response(
                200,
                json={
                    "status": "paid",
                    "value_coin": "25.80",
                    "txid_out": "0xtxout999",
                    "coin": "polygon_usdc",
                },
            )
        if request.url.path == "/control/provider-status/":
            return httpx.Response(
                200,
                json={
                    "providers": [
                        {
                            "id": "applepay",
                            "provider_name": "Apple Pay",
                            "status": "active",
                            "fees": "5% + Provider",
                            "minimum_currency": "USD",
                            "minimum_amount": 10,
                        },
                        {
                            "id": "stripe",
                            "provider_name": "Stripe (US/EU)",
                            "status": "active",
                            "fees": "2% + Provider",
                            "minimum_currency": "USD",
                            "minimum_amount": 2,
                        },
                    ]
                },
            )
        return httpx.Response(404)

    settings = Settings(
        paygate_api_host=TEST_API_HOST,
        paygate_checkout_host=TEST_CHECKOUT_HOST,
        paygate_payout_wallet=TEST_WALLET,
        public_base_url="https://shop.example.com",
        paygate_callback_secret=TEST_SECRET,
        paygate_db_path=str(tmp_path / "orders.db"),
    )
    client = PayGateClient(
        api_host=TEST_API_HOST,
        checkout_host=TEST_CHECKOUT_HOST,
        transport=httpx.MockTransport(handler),
    )
    store = OrderStore(str(tmp_path / "orders.db"))
    verifier = CallbackVerifier(keys={"v1": public_pem})
    app = create_app(settings=settings, client=client, store=store, verifier=verifier)

    with TestClient(app) as tc:
        # 1. List providers and confirm Saudi compatibility flag
        prov_res = tc.get("/api/providers")
        assert prov_res.status_code == 200
        providers = {p["id"]: p for p in prov_res.json()["providers"]}
        assert providers["applepay"]["saudi_compatible_candidate"] is True
        assert providers["stripe"]["saudi_compatible_candidate"] is False

        # 2. Create an order priced in SAR (converts to USD, uses pay.php by default)
        order_res = tc.post(
            "/api/orders",
            json={
                "order_id": "ord_sa_1001",
                "amount": "100",
                "currency": "SAR",
                "customer_email": "buyer@saudi.example",
            },
        )
        assert order_res.status_code == 200
        created = order_res.json()
        assert created["expected_usd"] == "26.67"
        assert created["polygon_address_in"] == POLYGON_ADDRESS_IN
        assert created["payment_url"].startswith(f"https://{TEST_CHECKOUT_HOST}/pay.php?")
        assert f"address={ENCODED_ADDRESS_IN}" in created["payment_url"]
        assert f"domain={TEST_CHECKOUT_HOST}" in created["payment_url"]

        # 3. Extract the registered callback query that wallet.php received
        wallet_req = next(
            r for r in captured_requests if r.url.path == "/control/wallet.php"
        )
        registered_cb = wallet_req.url.params["callback"]
        cb_query_base = urlparse(registered_cb).query

        # 3b. Also verify AED uses PayGate /control/convert.php cleanly
        aed_res = tc.post(
            "/api/orders",
            json={
                "order_id": "ord_aed_1",
                "amount": "100",
                "currency": "AED",
                "customer_email": "aed@gulf.example",
            },
        )
        assert aed_res.status_code == 200
        assert aed_res.json()["expected_usd"] == "27.25"

        # 4. Reject unsigned or tampered callback
        bad_res = tc.get(f"/paygate/callback?{cb_query_base}&value_coin=25.80&coin=polygon_usdc")
        assert bad_res.status_code == 403

        # 5. Send pending notification first -> status becomes confirming
        pending_query = f"{cb_query_base}&pending=1&address_in={POLYGON_ADDRESS_IN}"
        pending_sig = _sign_callback(private_key, "https://shop.example.com/paygate/callback", pending_query)
        p_res = tc.get(
            f"/paygate/callback?{pending_query}",
            headers={"X-PayGate-Signature": pending_sig, "X-PayGate-Key-Id": "v1"},
        )
        assert p_res.status_code == 200
        assert tc.get("/api/orders/ord_sa_1001").json()["status"] == "confirming"

        # 6. Send valid RSA-signed paid callback
        addr_out = quote(json.dumps({TEST_WALLET: "1.0000"}), safe="")
        paid_query = (
            f"{cb_query_base}&value_coin=25.80&coin=polygon_usdc"
            f"&txid_in=0xtxin111&txid_out=0xtxout999&address_in={POLYGON_ADDRESS_IN}"
            f"&value_forwarded_coin=25.542&address_out={addr_out}"
        )
        paid_sig = _sign_callback(private_key, "https://shop.example.com/paygate/callback", paid_query)
        cb_res = tc.get(
            f"/paygate/callback?{paid_query}",
            headers={"X-PayGate-Signature": paid_sig, "X-PayGate-Key-Id": "v1"},
        )
        assert cb_res.status_code == 200
        assert cb_res.text == "ok"

        # 7. Replay exact same callback -> idempotent (still 1 payment recorded)
        replay_res = tc.get(
            f"/paygate/callback?{paid_query}",
            headers={"X-PayGate-Signature": paid_sig, "X-PayGate-Key-Id": "v1"},
        )
        assert replay_res.status_code == 200

        order_detail = tc.get("/api/orders/ord_sa_1001?refresh=true").json()
        assert order_detail["status"] == "paid"
        assert len(order_detail["payments"]) == 1
        assert order_detail["payments"][0]["payouts"][TEST_WALLET] == "25.5420000"
        assert order_detail["remote_status"]["paid"] is True


def test_direct_applepay_and_edge_callback_statuses(tmp_path: Path) -> None:
    private_key, public_pem = _generate_rsa_keypair()
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        if request.url.path == "/control/convert.php":
            return httpx.Response(
                200,
                json={"status": "success", "value_coin": "50.00", "exchange_rate": "0.2667"},
            )
        if request.url.path == "/control/wallet.php":
            cb = request.url.params["callback"]
            return httpx.Response(
                200,
                json={
                    "address_in": ENCODED_ADDRESS_IN,
                    "polygon_address_in": POLYGON_ADDRESS_IN,
                    "callback_url": cb,
                    "ipn_token": ENCODED_IPN_TOKEN,
                },
            )
        return httpx.Response(404)

    settings = Settings(
        paygate_api_host=TEST_API_HOST,
        paygate_checkout_host=TEST_CHECKOUT_HOST,
        paygate_payout_wallet=TEST_WALLET,
        public_base_url="https://shop.example.com",
        paygate_callback_secret=TEST_SECRET,
        paygate_db_path=str(tmp_path / "orders.db"),
    )
    client = PayGateClient(
        api_host=TEST_API_HOST,
        checkout_host=TEST_CHECKOUT_HOST,
        transport=httpx.MockTransport(handler),
    )
    store = OrderStore(str(tmp_path / "orders.db"))
    verifier = CallbackVerifier(keys={"v1": public_pem})
    app = create_app(settings=settings, client=client, store=store, verifier=verifier)

    with TestClient(app) as tc:
        res_ap = tc.post(
            "/api/orders",
            json={
                "order_id": "ord_apple_1",
                "amount": "187.50",
                "currency": "SAR",
                "customer_email": "apple@saudi.example",
                "provider": "applepay",
            },
        )
        assert res_ap.status_code == 200
        url_ap = res_ap.json()["payment_url"]
        assert url_ap.startswith(f"https://{TEST_CHECKOUT_HOST}/process-payment.php?")
        assert "provider=applepay" in url_ap
        assert f"address={ENCODED_ADDRESS_IN}" in url_ap

        wallet_reqs = [r for r in captured_requests if r.url.path == "/control/wallet.php"]
        cb1 = urlparse(wallet_reqs[0].url.params["callback"]).query

        # Wrong receiving address rejected (403)
        mismatch_q = f"{cb1}&value_coin=50.00&coin=polygon_usdc&txid_in=0x1&address_in=0x000000000000000000000000000000000000dead"
        mismatch_sig = _sign_callback(private_key, "https://shop.example.com/paygate/callback", mismatch_q)
        assert tc.get(
            f"/paygate/callback?{mismatch_q}",
            headers={"X-PayGate-Signature": mismatch_sig, "X-PayGate-Key-Id": "v1"},
        ).status_code == 403

        # Underpaid (< 60% of 50.00 = 30.00) -> status becomes underpaid
        under_q = f"{cb1}&value_coin=10.00&coin=polygon_usdc&txid_in=0x2&address_in={POLYGON_ADDRESS_IN}"
        under_sig = _sign_callback(private_key, "https://shop.example.com/paygate/callback", under_q)
        assert tc.get(
            f"/paygate/callback?{under_q}",
            headers={"X-PayGate-Signature": under_sig, "X-PayGate-Key-Id": "v1"},
        ).status_code == 200
        assert tc.get("/api/orders/ord_apple_1").json()["status"] == "underpaid"

        # Wrong non-stablecoin asset on a separate order
        tc.post(
            "/api/orders",
            json={
                "order_id": "ord_wrong_1",
                "amount": "50.00",
                "currency": "USD",
                "customer_email": "wrong@saudi.example",
            },
        )
        wallet_reqs = [r for r in captured_requests if r.url.path == "/control/wallet.php"]
        cb2 = urlparse(wallet_reqs[1].url.params["callback"]).query
        wrong_q = f"{cb2}&value_coin=50.00&coin=btc&txid_in=0x3&address_in={POLYGON_ADDRESS_IN}"
        wrong_sig = _sign_callback(private_key, "https://shop.example.com/paygate/callback", wrong_q)
        assert tc.get(
            f"/paygate/callback?{wrong_q}",
            headers={"X-PayGate-Signature": wrong_sig, "X-PayGate-Key-Id": "v1"},
        ).status_code == 200
        assert tc.get("/api/orders/ord_wrong_1").json()["status"] == "wrong_coin"

        # Reject orders below minimum provider USD threshold (e.g. 5 SAR = $1.33 USD)
        low_res = tc.post(
            "/api/orders",
            json={
                "order_id": "ord_too_low",
                "amount": "5.00",
                "currency": "SAR",
                "customer_email": "low@saudi.example",
            },
        )
        assert low_res.status_code == 400
        assert "below the minimum" in low_res.json()["detail"]

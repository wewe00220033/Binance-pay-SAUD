"""Async HTTP client for PayGate.to Card Payment Gateway API."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Self
from urllib.parse import quote

import httpx

_PERCENT_HEX_RE = re.compile(r"%[0-9A-Fa-f]{2}")
_ALREADY_ENCODED_RE = re.compile(r"^(?:[A-Za-z0-9._~-]|%[0-9A-Fa-f]{2})+$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

# Providers restricted to specific outside regions (helpful warning for Saudi merchants)
REGION_RESTRICTED_PROVIDERS: dict[str, str] = {
    "stripe": "US/EU only (USD/EUR)",
    "paypal": "USA only (USD)",
    "robinhood": "USA only (USD)",
    "cashapp": "USA only (USD)",
    "venmo": "USA only (USD)",
    "sardine": "USA only (USD)",
    "revolut": "EU/EEA only (EUR)",
    "interac": "Canada only (CAD)",
    "upi": "India only (INR)",
}


class PayGateError(Exception):
    """Base exception for PayGate operations."""


class PayGateValidationError(PayGateError):
    """Raised when input arguments fail client-side validation."""


class PayGateApiError(PayGateError):
    """Raised when PayGate.to returns an unexpected HTTP or JSON response."""


@dataclass(frozen=True)
class CardWallet:
    """Response from /control/wallet.php."""

    address_in: str
    polygon_address_in: str
    callback_url: str
    ipn_token: str


@dataclass(frozen=True)
class ProviderInfo:
    """Entry from /control/provider-status/."""

    id: str
    provider_name: str
    status: str
    fees: str
    minimum_currency: str
    minimum_amount: Decimal | None
    region_note: str | None = None

    @property
    def is_active(self) -> bool:
        return self.status.strip().lower() == "active"

    @property
    def saudi_compatible_candidate(self) -> bool:
        return self.is_active and self.id not in REGION_RESTRICTED_PROVIDERS


def keep_encoded(value: str) -> str:
    """Keep PayGate's already percent-encoded values (address_in, ipn_token) intact."""
    if _PERCENT_HEX_RE.search(value) and _ALREADY_ENCODED_RE.match(value):
        return value
    return quote(value, safe="")


def build_query_string(
    params: Mapping[str, str | None], raw_keys: frozenset[str] = frozenset()
) -> str:
    """Build URL query string, leaving pre-encoded keys un-re-encoded."""
    parts: list[str] = []
    for key, value in params.items():
        if value is None or value == "":
            continue
        encoded_val = keep_encoded(value) if key in raw_keys else quote(value, safe="")
        parts.append(f"{quote(key, safe='')}={encoded_val}")
    return f"?{'&'.join(parts)}" if parts else ""


def format_amount(amount: str | float | Decimal) -> str:
    """Format a positive monetary amount with up to 2 decimal places."""
    try:
        dec = Decimal(str(amount).strip())
    except InvalidOperation as exc:
        raise PayGateValidationError(f"Invalid amount: {amount!r}") from exc
    if dec <= 0:
        raise PayGateValidationError("Amount must be greater than zero.")
    return f"{dec.quantize(Decimal('0.01'))}"


class PayGateClient:
    """Async client for PayGate.to Card Payment Gateway endpoints."""

    def __init__(
        self,
        api_host: str,
        checkout_host: str,
        *,
        timeout: float = 15.0,
        force_ipv4: bool = False,
        sar_per_usd: Decimal = Decimal("3.75"),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_host = api_host
        self.checkout_host = checkout_host
        self.sar_per_usd = sar_per_usd
        resolved_transport = transport
        if resolved_transport is None and force_ipv4:
            resolved_transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0")
        # Redirects stay disabled so API calls never follow untrusted external hosts.
        self._http = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            transport=resolved_transport,
            headers={
                "Accept": "application/json",
                "User-Agent": "paygate-python-integration/1.0",
            },
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def _get_json(
        self,
        path: str,
        query: Mapping[str, str | None] | None = None,
        raw_keys: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        qs = build_query_string(query or {}, raw_keys=raw_keys)
        url = f"https://{self.api_host}/{path.lstrip('/')}{qs}"
        try:
            resp = await self._http.get(url)
        except httpx.HTTPError as exc:
            raise PayGateApiError(f"HTTP transport error calling {path}: {exc}") from exc

        if resp.status_code != 200:
            raise PayGateApiError(
                f"PayGate {path} returned HTTP {resp.status_code}: {resp.text[:300]}"
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise PayGateApiError(f"PayGate {path} returned non-JSON response.") from exc
        if not isinstance(data, dict):
            raise PayGateApiError(f"PayGate {path} returned unexpected JSON type.")
        return data

    async def convert_to_usd(
        self, amount: str | float | Decimal, from_currency: str
    ) -> tuple[Decimal, str]:
        """Convert fiat currency (e.g. SAR, EUR, AED) to USD."""
        code = from_currency.strip().upper()
        if not _CURRENCY_RE.match(code):
            raise PayGateValidationError(f"Invalid currency code: {from_currency!r}")
        formatted = format_amount(amount)
        if code == "USD":
            return Decimal(formatted), "1"
        if code == "SAR":
            # PayGate /control/convert.php rejects SAR; SAR is pegged at 3.75 per USD.
            usd_amount = (Decimal(formatted) / self.sar_per_usd).quantize(Decimal("0.01"))
            rate = (Decimal(1) / self.sar_per_usd).quantize(Decimal("0.000001"))
            return usd_amount, f"{rate}"

        data = await self._get_json(
            "control/convert.php", {"from": code, "value": formatted}
        )
        raw_val = data.get("value_coin")
        if raw_val is None:
            raise PayGateApiError(f"PayGate could not convert {code} to USD: {data}")
        try:
            usd_amount = Decimal(str(raw_val)).quantize(Decimal("0.01"))
        except InvalidOperation as exc:
            raise PayGateApiError(f"Invalid converted amount from PayGate: {raw_val!r}") from exc
        return usd_amount, str(data.get("exchange_rate", ""))

    async def list_providers(self) -> list[ProviderInfo]:
        """Fetch live provider list, fees, and minimum amounts (/control/provider-status/)."""
        # Trailing slash is required to avoid 301/302 redirect on PayGate endpoints.
        data = await self._get_json("control/provider-status/")
        raw_list = data.get("providers") or []
        providers: list[ProviderInfo] = []
        for item in raw_list:
            if not isinstance(item, dict) or "id" not in item:
                continue
            pid = str(item["id"])
            min_raw = item.get("minimum_amount")
            try:
                min_dec = Decimal(str(min_raw)) if min_raw is not None else None
            except InvalidOperation:
                min_dec = None
            providers.append(
                ProviderInfo(
                    id=pid,
                    provider_name=str(item.get("provider_name", pid)),
                    status=str(item.get("status", "unknown")),
                    fees=str(item.get("fees", "")),
                    minimum_currency=str(item.get("minimum_currency", "")),
                    minimum_amount=min_dec,
                    region_note=REGION_RESTRICTED_PROVIDERS.get(pid),
                )
            )
        return providers

    async def create_wallet(self, payout_wallet: str, callback_url: str) -> CardWallet:
        """Create per-order temporary encrypted forwarding wallet (/control/wallet.php)."""
        data = await self._get_json(
            "control/wallet.php",
            {"address": payout_wallet, "callback": callback_url},
        )
        address_in = data.get("address_in")
        if not isinstance(address_in, str) or not address_in:
            raise PayGateApiError(f"PayGate wallet.php missing address_in: {data}")
        return CardWallet(
            address_in=address_in,
            polygon_address_in=str(data.get("polygon_address_in", "")),
            callback_url=str(data.get("callback_url", callback_url)),
            ipn_token=str(data.get("ipn_token", "")),
        )

    def build_payment_url(
        self,
        address_in: str,
        amount: str | float | Decimal,
        customer_email: str,
        currency: str = "USD",
        provider: str | None = None,
        branding: Mapping[str, str] | None = None,
    ) -> str:
        """Build hosted multi-provider URL (pay.php) or direct provider URL (process-payment.php)."""
        if not address_in.strip():
            raise PayGateValidationError("address_in must not be empty.")
        email = customer_email.strip()
        if "@" not in email:
            raise PayGateValidationError("Valid customer_email is required.")
        curr = currency.strip().upper()
        if not _CURRENCY_RE.match(curr):
            raise PayGateValidationError(f"Invalid currency code: {currency!r}")
        formatted_amount = format_amount(amount)

        if provider and provider.strip():
            if branding:
                raise PayGateValidationError(
                    "Branding options apply only to pay.php (when provider is omitted)."
                )
            qs = build_query_string(
                {
                    "address": address_in,
                    "amount": formatted_amount,
                    "provider": provider.strip(),
                    "email": email,
                    "currency": curr,
                },
                raw_keys=frozenset({"address"}),
            )
            return f"https://{self.checkout_host}/process-payment.php{qs}"

        params: dict[str, str | None] = {
            "address": address_in,
            "amount": formatted_amount,
            "email": email,
            "currency": curr,
            "domain": self.checkout_host,
        }
        if branding:
            for key in ("logo", "background", "theme", "button"):
                if branding.get(key):
                    params[key] = branding[key]
        qs = build_query_string(params, raw_keys=frozenset({"address"}))
        return f"https://{self.checkout_host}/pay.php{qs}"

    async def payment_status(self, ipn_token: str) -> dict[str, Any]:
        """Occasional status check (/control/payment-status.php). Do not poll continuously."""
        if not ipn_token.strip():
            raise PayGateValidationError("ipn_token must not be empty.")
        data = await self._get_json(
            "control/payment-status.php",
            {"ipn_token": ipn_token.strip()},
            raw_keys=frozenset({"ipn_token"}),
        )
        status = str(data.get("status", ""))
        return {
            "status": status,
            "paid": status.lower() == "paid",
            "value_coin": str(data.get("value_coin", "")),
            "txid_out": str(data.get("txid_out", "")),
            "coin": str(data.get("coin", "")),
        }

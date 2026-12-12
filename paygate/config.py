"""Configuration and host validation for PayGate.to integration."""

from __future__ import annotations

import re
from decimal import Decimal
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PAYGATE_HOST_RE = re.compile(r"(?:^|\.)paygate\.(?:to|sbs)$", re.IGNORECASE)
_DEDICATED_LANE_RE = re.compile(
    r"^api-(?:[a-z0-9]{1,34}-)?[0-9a-f]{24}\.paygate\.to$", re.IGNORECASE
)
_EVM_WALLET_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


def normalize_host(value: str, field_name: str) -> str:
    """Normalize a hostname or URL to bare lowercase host[:port] without path."""
    raw = value.strip()
    if not raw:
        raise ValueError(f"{field_name} must not be empty.")
    if "://" in raw:
        parsed = urlparse(raw)
        host = (parsed.netloc or "").strip().lower()
    else:
        host = raw.split("/")[0].split("?")[0].split("#")[0].strip().lower()
    host = host.rstrip(".")
    if not host or any(ch.isspace() for ch in host):
        raise ValueError(f"{field_name} is not a valid hostname: {value!r}")
    return host


def validate_api_host(value: str) -> str:
    """Validate that API host is a dedicated PayGate lane or custom API domain."""
    host = normalize_host(value, "PAYGATE_API_HOST")
    if host in {"api.paygate.to", "api.paygate.sbs"}:
        raise ValueError(
            "Shared api.paygate.to / api.paygate.sbs hosts no longer accept requests. "
            "Use your dedicated endpoint (api-...paygate.to) or custom API domain."
        )
    if _PAYGATE_HOST_RE.search(host) and not _DEDICATED_LANE_RE.match(host):
        raise ValueError(
            f"PAYGATE_API_HOST {host!r} is not a valid dedicated api-<hash>.paygate.to endpoint."
        )
    return host


def validate_checkout_host(value: str) -> str:
    """Validate that checkout host is your own domain or workers.dev (never *.paygate.to)."""
    host = normalize_host(value, "PAYGATE_CHECKOUT_HOST")
    if _PAYGATE_HOST_RE.search(host):
        raise ValueError(
            f"PAYGATE_CHECKOUT_HOST {host!r} cannot be a paygate.to / paygate.sbs address. "
            "Use your Cloudflare Worker (*.workers.dev) or custom checkout domain."
        )
    return host


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    paygate_api_host: str = Field(...)
    paygate_checkout_host: str = Field(...)
    paygate_payout_wallet: str = Field(...)
    public_base_url: str = Field(...)
    paygate_callback_secret: str = Field(..., min_length=32)
    paygate_db_path: str = Field(default="orders.db")
    paygate_min_settlement_ratio: Decimal = Field(default=Decimal("0.60"))
    paygate_force_ipv4: bool = Field(default=True)
    sar_per_usd: Decimal = Field(default=Decimal("3.75"))

    @field_validator("paygate_api_host")
    @classmethod
    def _check_api_host(cls, v: str) -> str:
        return validate_api_host(v)

    @field_validator("paygate_checkout_host")
    @classmethod
    def _check_checkout_host(cls, v: str) -> str:
        return validate_checkout_host(v)

    @field_validator("paygate_payout_wallet")
    @classmethod
    def _check_wallet(cls, v: str) -> str:
        wallet = v.strip()
        if not _EVM_WALLET_RE.match(wallet):
            raise ValueError(
                "PAYGATE_PAYOUT_WALLET must be a valid 0x... EVM Polygon address."
            )
        return wallet

    @field_validator("public_base_url")
    @classmethod
    def _check_public_url(cls, v: str) -> str:
        cleaned = v.strip().rstrip("/")
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("PUBLIC_BASE_URL must be a valid http(s) URL.")
        return cleaned

    @field_validator("paygate_min_settlement_ratio")
    @classmethod
    def _check_ratio(cls, v: Decimal) -> Decimal:
        if v <= Decimal(0) or v > Decimal(1):
            raise ValueError("PAYGATE_MIN_SETTLEMENT_RATIO must be in (0, 1].")
        return v

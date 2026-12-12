"""Callback security verification (RSA-SHA256 + per-order HMAC) and data parsing."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, unquote_plus

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

# Official PayGate.to public key ("v1") published at:
# https://paygate.to/docs/paygate_callback_public.pem
PAYGATE_CALLBACK_PUBLIC_KEY_V1_PEM = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAsSTZxO5ze2B2QdkfYUuI
1KgBKcwuKfYq35ktaJFH0m3EfUQhn+6qgTsYHedF/49uFm6UP20tm3/mhwVfcTIa
vdfZhBtcQhyRAa4RDvHlrobZ0y/no99uPqOMLwOCgSRE6LPOpz2hOBM0/p1MX9UV
NiR7XuWDP+JPWEaI0agBK0hEzaEC1foyHv+QgjrM4Mt/1oXl0PDFbP5hVIg6rc7j
q8c4+cyC/iEPWraWnFipBDHA01svSkUoAB8WxlFDwaJ2dh5k1hRlYH2fbZOaGqIh
g1Vxb9qrSEEAZh/PxAtK7NkksvxyPa5eRQpCAyO7LJ2xKOuZ8iFJnI4+iJ76IHRR
TwIDAQAB
-----END PUBLIC KEY-----"""

PAYGATE_RESERVED_PARAMS = frozenset(
    {
        "value_coin",
        "coin",
        "txid_in",
        "txid_out",
        "address_in",
        "value_forwarded_coin",
        "address_out",
        "pending",
    }
)

_KEY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_TOKEN_PARAM_RE = re.compile(r"^[A-Za-z0-9_]{1,32}$")
_BARE_NUM_RE = re.compile(r'([:\[,]\s*)(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?=\s*[,}\]])')


@dataclass(frozen=True)
class VerificationResult:
    """Result of verifying a PayGate.to callback RSA signature."""

    valid: bool
    reason: str | None = None
    key_id: str | None = None


class CallbackVerifier:
    """Verify PayGate.to's RSA-2048 SHA-256 signature on callback GET requests."""

    def __init__(self, keys: Mapping[str, str] | None = None) -> None:
        source = keys if keys is not None else {"v1": PAYGATE_CALLBACK_PUBLIC_KEY_V1_PEM}
        self._keys: dict[str, rsa.RSAPublicKey] = {}
        for key_id, pem in source.items():
            self.add_key(key_id, pem)

    def add_key(self, key_id: str, pem: str) -> None:
        """Load and register a PEM RSA public key under key_id."""
        if not _KEY_ID_RE.match(key_id):
            raise ValueError(f"Invalid key_id: {key_id!r}")
        loaded = serialization.load_pem_public_key(pem.encode("utf-8"))
        if not isinstance(loaded, rsa.RSAPublicKey):
            raise TypeError(f"Public key {key_id!r} is not an RSA public key.")
        self._keys[key_id] = loaded

    @staticmethod
    def callback_base(url: str) -> str | None:
        """Extract scheme://host[:port]/path before '?' or '#'."""
        cleaned = url.strip()
        base = cleaned.split("#", 1)[0].split("?", 1)[0]
        if not re.match(r"^https?://[^/\s]+", base, re.IGNORECASE):
            return None
        return base

    def verify(
        self,
        registered_callback_url: str,
        raw_query: str | None,
        signature_b64: str | None,
        key_id: str | None = None,
    ) -> VerificationResult:
        """Verify RSA signature over '<callback_base>?<raw_query>' (fail-closed)."""
        sig = (signature_b64 or "").strip()
        if not sig:
            return VerificationResult(valid=False, reason="signature_absent")

        resolved_key_id = (key_id or "").strip() or "v1"
        if not _KEY_ID_RE.match(resolved_key_id) or resolved_key_id not in self._keys:
            return VerificationResult(
                valid=False, reason="unknown_key_id", key_id=resolved_key_id
            )

        try:
            raw_sig = base64.b64decode(sig, validate=True)
        except (binascii.Error, ValueError):
            return VerificationResult(
                valid=False, reason="signature_not_base64", key_id=resolved_key_id
            )

        if not raw_sig:
            return VerificationResult(
                valid=False, reason="signature_not_base64", key_id=resolved_key_id
            )

        base = self.callback_base(registered_callback_url)
        if base is None:
            return VerificationResult(
                valid=False, reason="no_registered_callback", key_id=resolved_key_id
            )

        query = (raw_query or "").lstrip("?")
        signed_payload = f"{base}?{query}" if query else base

        try:
            self._keys[resolved_key_id].verify(
                raw_sig,
                signed_payload.encode("utf-8"),
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
            return VerificationResult(valid=True, key_id=resolved_key_id)
        except InvalidSignature:
            return VerificationResult(
                valid=False, reason="signature_mismatch", key_id=resolved_key_id
            )


class CallbackToken:
    """Deterministic HMAC-SHA256 token tying each callback URL to one order ID."""

    def __init__(self, secret: str, param: str = "token") -> None:
        if len(secret) < 32:
            raise ValueError("Callback secret must be at least 32 characters.")
        if not _TOKEN_PARAM_RE.match(param) or param in PAYGATE_RESERVED_PARAMS:
            raise ValueError(f"Invalid or reserved token parameter name: {param!r}")
        self._secret = secret.encode("utf-8")
        self.param = param

    def sign(self, order_ref: str) -> str:
        """Compute deterministic HMAC-SHA256 hex signature for an order reference."""
        if not order_ref:
            raise ValueError("order_ref must not be empty.")
        msg = f"paygate-order:{order_ref}".encode()
        return hmac.new(self._secret, msg, hashlib.sha256).hexdigest()

    def verify(self, order_ref: str | None, token: str | None) -> bool:
        """Constant-time verification of a callback order token."""
        if not order_ref or not token:
            return False
        expected = self.sign(order_ref)
        return hmac.compare_digest(expected, token)

    def callback_url(self, base_url: str, params: Mapping[str, str | int]) -> str:
        """Build callback URL with order params and deterministic HMAC token appended."""
        if not params:
            raise ValueError("At least one order parameter is required.")
        if self.param in params:
            raise ValueError(f"{self.param!r} is reserved for the HMAC token.")
        for key in params:
            if key in PAYGATE_RESERVED_PARAMS:
                raise ValueError(f"{key!r} is a reserved PayGate callback parameter.")

        items = list(params.items())
        order_ref = str(items[0][1])
        signed_items = [(str(k), str(v)) for k, v in items]
        signed_items.append((self.param, self.sign(order_ref)))

        query = "&".join(
            f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in signed_items
        )
        glue = "&" if "?" in base_url else "?"
        return f"{base_url}{glue}{query}"


class CallbackData:
    """Parser for PayGate.to GET callback query parameters using exact Decimal math."""

    def __init__(self, params: dict[str, str]) -> None:
        self.params = params

    @classmethod
    def from_raw_query(cls, raw_query: str) -> CallbackData:
        """Parse raw query string keeping the last value when a parameter repeats."""
        query = raw_query.lstrip("?")
        parsed: dict[str, str] = {}
        if query:
            for pair in query.split("&"):
                if not pair:
                    continue
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    parsed[unquote_plus(k)] = unquote_plus(v)
                else:
                    parsed[unquote_plus(pair)] = ""
        return cls(parsed)

    def get(self, name: str, default: str | None = None) -> str | None:
        return self.params.get(name, default)

    @property
    def value_coin(self) -> str | None:
        return self.params.get("value_coin")

    @property
    def coin(self) -> str | None:
        return self.params.get("coin")

    @property
    def txid_in(self) -> str | None:
        return self.params.get("txid_in")

    @property
    def txid_out(self) -> str | None:
        return self.params.get("txid_out")

    @property
    def address_in(self) -> str | None:
        return self.params.get("address_in")

    @property
    def value_forwarded_coin(self) -> str | None:
        return self.params.get("value_forwarded_coin")

    @property
    def is_pending(self) -> bool:
        pending = (self.params.get("pending") or "").strip().lower()
        return pending not in {"", "0", "false"}

    def address_out_shares(self) -> dict[str, Decimal]:
        """Decode address_out JSON object preserving exact decimal shares."""
        raw_json = self.params.get("address_out")
        if not raw_json:
            return {}
        quoted = _BARE_NUM_RE.sub(r'\1"\2"', raw_json)
        decoded = json.loads(quoted)
        if not isinstance(decoded, dict):
            raise TypeError("address_out must decode to a JSON object.")
        shares: dict[str, Decimal] = {}
        for address, share in decoded.items():
            try:
                shares[str(address)] = Decimal(str(share))
            except InvalidOperation as exc:
                raise ValueError(f"Invalid share for {address}: {share!r}") from exc
        return shares

    def payouts(self) -> dict[str, Decimal]:
        """Compute exact per-address payout amounts: value_forwarded_coin * share."""
        forwarded = self.value_forwarded_coin
        if not forwarded:
            return {}
        try:
            total = Decimal(forwarded)
        except InvalidOperation:
            return {}
        return {addr: total * share for addr, share in self.address_out_shares().items()}

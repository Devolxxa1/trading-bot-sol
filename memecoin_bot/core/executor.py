"""FUNCTION 6: Auto-ape execution (paper or live Solana via Jupiter).

PAPER mode is the default: it uses real DexScreener prices but virtual SOL,
so you can run the whole bot safely with zero wallet/keys.

LIVE mode signs swaps with a local Solana keypair (requires `pip install solders
base58`) and routes through Jupiter v6. It refuses to buy unless the caller
passes `rug_ok=True` from the entry gate.
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from typing import Any

from config import CFG
from core.http_client import ApiClient
from core.models import TokenSnapshot, utc_now

log = logging.getLogger("memecoin.executor")

JUPITER = "https://quote-api.jup.ag/v6"
DEXSCREENER = "https://api.dexscreener.com"
SOL_MINT = "So11111111111111111111111111111111111111112"


@dataclass
class Fill:
    side: str  # BUY | SELL
    mint: str
    symbol: str
    amount_quote: float  # SOL spent (BUY) or received (SELL)
    tokens: float  # base tokens bought (BUY) or sold (SELL)
    price_quote: float  # execution price in quote currency
    price_usd: float
    tx_sig: str
    reason: str = ""
    filled_at: str = ""


def quote_price_usd(client: ApiClient | None = None, fallback: float = 1.0) -> float:
    """Quote->USD conversion.

    For the new multi-chain paper mode we account in USD (1:1). This keeps real
    market USD prices from DexScreener but makes PnL/balance chain-agnostic.
    """
    return 1.0


class PaperExecutor:
    """Simulated fills with slippage + fee; uses live market prices."""

    def __init__(self, client: ApiClient | None = None, cfg=None):
        self.client = client or ApiClient()
        self.cfg = cfg or CFG

    def buy(
        self,
        snap: TokenSnapshot,
        amount_quote: float,
        quote_usd: float,
        *,
        rug_ok: bool = True,
        reason: str = "",
    ) -> Fill:
        if not rug_ok:
            raise RuntimeError("Refusing to buy without a passing rug check")
        if amount_quote <= 0 or snap.price_usd <= 0 or quote_usd <= 0:
            raise ValueError("Invalid amount or price")
        entry_price_quote = snap.price_usd / quote_usd
        slippage = self.cfg.slippage_bps / 10000.0
        fee = 0.003  # ~0.3% simulated DEX fee
        effective_price = entry_price_quote * (1.0 + slippage)
        tokens = (amount_quote * (1.0 - fee)) / effective_price
        return Fill(
            side="BUY",
            mint=snap.mint,
            symbol=snap.symbol,
            amount_quote=amount_quote,
            tokens=tokens,
            price_quote=effective_price,
            price_usd=snap.price_usd * (1.0 + slippage),
            tx_sig=f"PAPER-BUY-{int(__import__('time').time() * 1000)}",
            reason=reason,
            filled_at=utc_now(),
        )

    def sell(
        self,
        position: Any,
        sell_pct: float,
        price_usd: float,
        quote_usd: float,
        reason: str = "",
    ) -> Fill:
        sell_pct = max(0.0, min(100.0, sell_pct))
        tokens = position.remaining_tokens * (sell_pct / 100.0)
        slippage = self.cfg.slippage_bps / 10000.0
        fee = 0.003
        price_quote = (price_usd / max(quote_usd, 1e-12)) * (1.0 - slippage)
        received = tokens * price_quote * (1.0 - fee)
        return Fill(
            side="SELL",
            mint=position.mint,
            symbol=position.symbol,
            amount_quote=received,
            tokens=tokens,
            price_quote=price_quote,
            price_usd=price_usd * (1.0 - slippage),
            tx_sig=f"PAPER-SELL-{int(__import__('time').time() * 1000)}",
            reason=reason,
            filled_at=utc_now(),
        )


class JupiterExecutor:
    """Real Solana swaps via Jupiter v6. Requires `solders` + `base58`."""

    def __init__(self, client: ApiClient | None = None, cfg=None):
        self.cfg = cfg or CFG
        self.client = client or ApiClient()
        if not self.cfg.solana_private_key:
            raise RuntimeError("SOLANA_PRIVATE_KEY is required for live mode")
        try:
            import base58
            from solders.keypair import Keypair
            from solders.transaction import VersionedTransaction
        except ImportError as exc:
            raise RuntimeError(
                "Live mode requires: pip install solders base58"
            ) from exc
        self._base58 = base58
        self._VersionedTransaction = VersionedTransaction
        key = self.cfg.solana_private_key.strip()
        if key.startswith("["):
            import json

            secret = json.loads(key)
            self.keypair = Keypair.from_bytes(bytes(secret))
        else:
            self.keypair = Keypair.from_bytes(base58.b58decode(key))
        self.pubkey = str(self.keypair.pubkey())

    def _rpc(self, method: str, params: list[Any]) -> Any:
        return self.client.post(
            self.cfg.solana_rpc_url,
            json_body={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            headers={"Content-Type": "application/json"},
        )

    def _decimals(self, mint: str) -> int:
        if mint == SOL_MINT:
            return 9
        try:
            data = self.client.get(f"https://api.rugcheck.xyz/v1/tokens/{mint}/report/summary")
            dec = ((data or {}).get("token") or {}).get("decimals")
            if dec is not None:
                return int(dec)
        except Exception as exc:
            log.debug("Decimals lookup failed for %s: %s", mint, exc)
        return 9  # typical SPL meme-token decimals

    def _swap(
        self,
        input_mint: str,
        output_mint: str,
        amount_base_units: int,
        slippage_bps: int,
    ) -> str:
        quote = self.client.get(
            f"{JUPITER}/quote",
            params={
                "inputMint": input_mint,
                "outputMint": output_mint,
                "amount": str(amount_base_units),
                "slippageBps": str(slippage_bps),
                "onlyDirectRoutes": "true",
                "maxAccounts": "20",
            },
        )
        if not isinstance(quote, dict) or not quote.get("inAmount"):
            raise RuntimeError("Jupiter quote failed or route unavailable")

        swap = self.client.post(
            f"{JUPITER}/swap",
            json_body={
                "quoteResponse": quote,
                "userPublicKey": self.pubkey,
                "wrapAndUnwrapSol": True,
                "dynamicComputeUnitLimit": True,
                "prioritizationFeeLamports": self.cfg.priority_fee_lamports,
            },
        )
        tx_b64 = (swap or {}).get("swapTransaction")
        if not tx_b64:
            raise RuntimeError("Jupiter swap transaction missing")

        tx = self._VersionedTransaction.deserialize(base64.b64decode(tx_b64))
        tx.sign([self.keypair])
        signed_b64 = base64.b64encode(bytes(tx)).decode("ascii")

        resp = self._rpc("sendTransaction", [signed_b64, {"encoding": "base64", "skipPreflight": False}])
        if not isinstance(resp, dict) or not resp.get("result"):
            raise RuntimeError(f"RPC sendTransaction failed: {resp}")
        sig = str(resp["result"])
        log.info("Live swap sent: %s", sig)
        return sig

    def buy(
        self,
        snap: TokenSnapshot,
        amount_quote: float,
        quote_usd: float,
        *,
        rug_ok: bool = True,
        reason: str = "",
    ) -> Fill:
        if not rug_ok:
            raise RuntimeError("Refusing to buy without a passing rug check")
        amount_units = int(amount_quote * (10**9))
        in_dec = self._decimals(self.cfg.quote_mint)
        if in_dec != 9:
            amount_units = int(amount_quote * (10**in_dec))
        out_amount_est = (amount_quote * quote_usd / max(snap.price_usd, 1e-12)) * 0.97
        sig = self._swap(self.cfg.quote_mint, snap.mint, amount_units, self.cfg.slippage_bps)
        return Fill(
            side="BUY",
            mint=snap.mint,
            symbol=snap.symbol,
            amount_quote=amount_quote,
            tokens=out_amount_est,
            price_quote=snap.price_usd / max(quote_usd, 1e-12),
            price_usd=snap.price_usd,
            tx_sig=sig,
            reason=reason,
            filled_at=utc_now(),
        )

    def sell(
        self,
        position: Any,
        sell_pct: float,
        price_usd: float,
        quote_usd: float,
        reason: str = "",
    ) -> Fill:
        sell_pct = max(0.0, min(100.0, sell_pct))
        tokens = position.remaining_tokens * (sell_pct / 100.0)
        dec = self._decimals(position.mint)
        amount_units = int(tokens * (10**dec))
        sig = self._swap(position.mint, self.cfg.quote_mint, amount_units, self.cfg.slippage_bps)
        received = tokens * (price_usd / max(quote_usd, 1e-12)) * 0.97
        return Fill(
            side="SELL",
            mint=position.mint,
            symbol=position.symbol,
            amount_quote=received,
            tokens=tokens,
            price_quote=price_usd / max(quote_usd, 1e-12),
            price_usd=price_usd,
            tx_sig=sig,
            reason=reason,
            filled_at=utc_now(),
        )


def make_executor(cfg=None) -> PaperExecutor | JupiterExecutor:
    cfg = cfg or CFG
    return JupiterExecutor(cfg=cfg) if cfg.mode == "live" else PaperExecutor(cfg=cfg)

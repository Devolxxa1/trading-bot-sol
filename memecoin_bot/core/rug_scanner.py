"""FUNCTION 2: Rug-pull scanner ('search/observe for rugs').

Primary source: api.rugcheck.xyz/v1/tokens/<mint>/report (free, no key).
Fallback source: api.gopluslabs.io/api/v1/token_security/101 (Solana, free).
Plus local market heuristics from the DexScreener snapshot.

The scanner is strictly about RISK. It never decides entry sizing or targets;
that belongs to the entry gate and target planner.
"""

from __future__ import annotations

import logging
from typing import Any

from config import CFG
from core.http_client import ApiClient
from core.models import RugReport, TokenSnapshot

log = logging.getLogger("memecoin.rug")

RUGCHECK = "https://api.rugcheck.xyz/v1/tokens"
GOPLUS = "https://api.gopluslabs.io/api/v1/token_security/101"

CRITICAL_KEYWORDS = (
    "mint authority",
    "freeze authority",
    "lp unlocked",
    "unlocked lp",
    "honeypot",
    "rugged",
    "cannot sell",
    "sell disabled",
)


def _normalise_rugcheck_score(raw: dict[str, Any]) -> float | None:
    for key in ("score_normalised", "scoreNormalised", "normalizedScore"):
        if raw.get(key) is not None:
            try:
                score = float(raw[key])
                return max(0.0, min(100.0, score))
            except (TypeError, ValueError):
                pass
    if raw.get("score") is not None:
        try:
            score = float(raw["score"])
            # Older Rugcheck responses used a 0-1000 scale.
            return max(0.0, min(100.0, score / 10.0 if score > 100 else score))
        except (TypeError, ValueError):
            pass
    return None


def _risk_texts(report: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for risk in report.get("risks") or []:
        if isinstance(risk, dict):
            texts.append(str(risk.get("name") or risk.get("description") or ""))
        elif isinstance(risk, str):
            texts.append(risk)
    for detail in report.get(" risks", []) or []:
        if isinstance(detail, dict):
            texts.append(str(detail.get("name") or ""))
    return [t for t in texts if t]


class RugScanner:
    def __init__(self, client: ApiClient | None = None, cfg=None):
        self.client = client or ApiClient()
        self.cfg = cfg or CFG

    def fetch_rugcheck(self, mint: str) -> dict[str, Any] | None:
        for suffix in ("/report/summary", "/report"):
            try:
                data = self.client.get(f"{RUGCHECK}/{mint}{suffix}")
                if isinstance(data, dict) and data:
                    return data
            except Exception as exc:
                log.debug("Rugcheck %s failed: %s", suffix, exc)
        return None

    def fetch_goplus(self, mint: str) -> dict[str, Any]:
        try:
            data = self.client.get(GOPLUS, params={"contract_addresses": mint})
            result = (data or {}).get("result") or {}
            token = result.get(mint.lower()) or result.get(mint)
            return token if isinstance(token, dict) else {}
        except Exception as exc:
            log.debug("GoPlus failed for %s: %s", mint, exc)
            return {}

    def check(self, mint: str, snapshot: TokenSnapshot | None = None) -> RugReport:
        flags: list[str] = []
        sources: dict[str, Any] = {}
        base_score = 0.0
        provider_used = "none"
        chain_id = (snapshot.chain_id.lower() if snapshot and snapshot.chain_id else "solana")

        # Rugcheck is Solana-only. Skip for EVM chains to avoid noisy 400s.
        rugcheck = self.fetch_rugcheck(mint) if chain_id == "solana" else None
        if rugcheck is not None:
            provider_used = "rugcheck"
            sources["rugcheck"] = {
                "score": rugcheck.get("score"),
                "score_normalised": rugcheck.get("score_normalised"),
                "risks": _risk_texts(rugcheck)[:12],
                "rugged": bool(rugcheck.get("rugged")),
            }
            rc_score = _normalise_rugcheck_score(rugcheck)
            if rc_score is not None:
                base_score = max(base_score, rc_score)
            for text in _risk_texts(rugcheck):
                low = text.lower()
                if any(k in low for k in CRITICAL_KEYWORDS):
                    flags.append(f"RUGCHECK CRITICAL: {text[:110]}")
                    base_score = max(base_score, 70.0)
                elif "top holder" in low or "insider" in low or "lp" in low:
                    flags.append(f"rugcheck: {text[:110]}")
                    base_score = max(base_score, min(60.0, base_score + 8))
            if rugcheck.get("rugged"):
                flags.append("RUGCHECK: token marked rugged")
                base_score = 100.0

        # Secondary source if Rugcheck did not give us a usable score.
        # GoPlus security endpoint used here is Solana-specific; skip on EVM.
        goplus = self.fetch_goplus(mint) if (base_score == 0 and chain_id == "solana") else {}
        if goplus:
            sources["goplus"] = {
                k: goplus.get(k)
                for k in (
                    "is_honeypot",
                    "mintable",
                    "freezeable",
                    "top10_holder_percent",
                    "owner_percent",
                    "lp_holders",
                )
            }
            if str(goplus.get("is_honeypot", "0")) in {"1", "true", True}:
                flags.append("GOPLUS CRITICAL: honeypot detected")
                base_score = max(base_score, 95.0)
            if str(goplus.get("mintable", "0")) in {"1", "true", True}:
                flags.append("GOPLUS CRITICAL: mint authority enabled")
                base_score = max(base_score, 75.0)
            if str(goplus.get("freezeable", "0")) in {"1", "true", True}:
                flags.append("GOPLUS CRITICAL: freeze authority enabled")
                base_score = max(base_score, 75.0)
            try:
                top10 = float(goplus.get("top10_holder_percent") or 0)
                if top10 > self.cfg.max_top10_holder_pct:
                    flags.append(f"GOPLUS: top 10 holders own {top10:.0f}%")
                    base_score = max(base_score, 55.0)
            except (TypeError, ValueError):
                pass

        # Local market-level rug signals, independent of external scanners.
        market_flags, market_score = self.check_market_signals(snapshot)
        flags.extend(market_flags)
        score = max(base_score, market_score)
        if base_score and market_score:
            score = min(100.0, max(base_score, market_score) + market_score * 0.15)

        if score >= 65 or any("CRITICAL" in f for f in flags):
            verdict = "RUG"
        elif score >= 40:
            verdict = "DANGER"
        elif score >= 20:
            verdict = "CAUTION"
        elif provider_used != "none" or snapshot is not None:
            verdict = "SAFE"
        else:
            verdict = "UNKNOWN"

        return RugReport(
            mint=mint,
            score=round(score, 1),
            verdict=verdict,
            flags=flags[:15],
            sources=sources,
        )

    def check_market_signals(self, snap: TokenSnapshot | None) -> tuple[list[str], float]:
        """Detect an active rug from price/liquidity/flow alone."""
        if snap is None:
            return [], 0.0
        flags: list[str] = []
        score = 0.0

        if snap.liquidity_usd < self.cfg.min_liquidity_usd * 0.5:
            flags.append(f"MARKET: thin liquidity ${snap.liquidity_usd:,.0f}")
            score = max(score, 45.0)
        if snap.price_change_1h_pct <= -45 or snap.price_change_6h_pct <= -65:
            flags.append(
                f"MARKET: steep drawdown (1h {snap.price_change_1h_pct:.0f}%, 6h {snap.price_change_6h_pct:.0f}%)"
            )
            score = max(score, 60.0)
        if snap.buys_5m + snap.sells_5m >= 20 and snap.buy_sell_ratio_5m < 0.45:
            flags.append(f"MARKET: sell avalanche (buy/sell {snap.buy_sell_ratio_5m:.2f})")
            score = max(score, 50.0)

        return flags, score

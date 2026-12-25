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
GOPLUS_SOLANA = "https://api.gopluslabs.io/api/v1/token_security/101"
GOPLUS_EVM_CHAINS = {
    "ethereum": "1",
    "bsc": "56",
    "polygon": "137",
    "arbitrum": "42161",
    "avalanche": "43114",
    "optimism": "10",
    "base": "8453",
}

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
    for detail in report.get("risks_detail", []) or []:
        if isinstance(detail, dict):
            texts.append(str(detail.get("name") or ""))
    return [t for t in texts if t]


def _extract_rugcheck_holders(report: dict[str, Any]) -> dict[str, Any]:
    """Extract top-1, top-10, dev %, and insider counts from RugCheck report."""
    top1 = 0.0
    top10 = 0.0
    insider_count = 0
    dev_pct = 0.0
    holders = report.get("topHolders") or []
    if isinstance(holders, list) and holders:
        pcts: list[float] = []
        for h in holders[:20]:
            if not isinstance(h, dict):
                continue
            try:
                pct = float(h.get("pct") or h.get("percent") or 0.0)
            except (TypeError, ValueError):
                pct = 0.0
            if pct > 0:
                pcts.append(pct)
            if h.get("insider") or str(h.get("type") or "").lower() == "insider":
                insider_count += 1
        if pcts:
            pcts_sorted = sorted(pcts, reverse=True)
            top1 = pcts_sorted[0]
            top10 = sum(pcts_sorted[:10])
    insiders = report.get("insiderNetworks") or []
    if isinstance(insiders, list):
        insider_count = max(insider_count, len(insiders))
    try:
        creator_bal = float(report.get("creatorBalance") or 0.0)
        supply = float((report.get("token") or {}).get("supply") or 0.0)
        if creator_bal > 0 and supply > 0:
            dev_pct = min(100.0, creator_bal / supply * 100.0)
    except (TypeError, ValueError):
        pass
    return {
        "top1_holder_pct": round(top1, 2),
        "top10_holder_pct": round(top10, 2),
        "insider_count": insider_count,
        "dev_balance_pct": round(dev_pct, 2),
    }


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

    def fetch_goplus(self, mint: str, chain_id: str = "solana") -> dict[str, Any]:
        try:
            if chain_id == "solana":
                url = GOPLUS_SOLANA
            else:
                evm_id = GOPLUS_EVM_CHAINS.get(chain_id)
                if not evm_id:
                    return {}
                url = f"https://api.gopluslabs.io/api/v1/token_security/{evm_id}"
            data = self.client.get(url, params={"contract_addresses": mint})
            result = (data or {}).get("result") or {}
            token = result.get(mint.lower()) or result.get(mint)
            return token if isinstance(token, dict) else {}
        except Exception as exc:
            log.debug("GoPlus failed for %s (%s): %s", mint, chain_id, exc)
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
            rc_holders = _extract_rugcheck_holders(rugcheck)
            sources["rugcheck"] = {
                "score": rugcheck.get("score"),
                "score_normalised": rugcheck.get("score_normalised"),
                "risks": _risk_texts(rugcheck)[:12],
                "rugged": bool(rugcheck.get("rugged")),
                **rc_holders,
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

        # Secondary source: GoPlus for EVM (always) or Solana (when RugCheck missing/zero).
        need_goplus = (chain_id in GOPLUS_EVM_CHAINS) or (base_score == 0 and chain_id == "solana")
        goplus = self.fetch_goplus(mint, chain_id) if need_goplus else {}
        if goplus:
            if provider_used == "none":
                provider_used = "goplus"
            top1_gp = 0.0
            top10_gp = 0.0
            holders_list = goplus.get("holders") or []
            if isinstance(holders_list, list) and holders_list:
                pcts: list[float] = []
                for h in holders_list[:10]:
                    if isinstance(h, dict):
                        try:
                            p = float(h.get("percent") or 0.0)
                            if 0 < p <= 1.0:
                                p *= 100.0
                            pcts.append(p)
                        except (TypeError, ValueError):
                            pass
                if pcts:
                    top1_gp = max(pcts)
                    top10_gp = sum(pcts[:10])
            sources["goplus"] = {
                **{
                    k: goplus.get(k)
                    for k in (
                        "is_honeypot",
                        "mintable",
                        "is_mintable",
                        "freezeable",
                        "cannot_sell_all",
                        "sell_tax",
                        "buy_tax",
                        "top10_holder_percent",
                        "owner_percent",
                        "lp_holders",
                    )
                },
                "top1_holder_percent": round(top1_gp, 2),
                "top10_holder_percent": goplus.get("top10_holder_percent") or round(top10_gp, 2),
            }
            if str(goplus.get("is_honeypot", "0")) in {"1", "true", True} or str(
                goplus.get("cannot_sell_all", "0")
            ) in {"1", "true", True}:
                flags.append("GOPLUS CRITICAL: honeypot detected")
                base_score = max(base_score, 95.0)
            if str(goplus.get("mintable", goplus.get("is_mintable", "0"))) in {"1", "true", True}:
                flags.append("GOPLUS CRITICAL: mint authority enabled")
                base_score = max(base_score, 75.0)
            if str(goplus.get("freezeable", "0")) in {"1", "true", True}:
                flags.append("GOPLUS CRITICAL: freeze authority enabled")
                base_score = max(base_score, 75.0)
            try:
                sell_tax = float(goplus.get("sell_tax") or 0)
                if 0 < sell_tax <= 1.0:
                    sell_tax *= 100.0
                if sell_tax >= 15.0:
                    flags.append(f"GOPLUS CRITICAL: extreme sell tax {sell_tax:.0f}%")
                    base_score = max(base_score, 80.0)
                elif sell_tax >= 5.0:
                    flags.append(f"GOPLUS: high sell tax {sell_tax:.0f}%")
                    base_score = max(base_score, 45.0)
            except (TypeError, ValueError):
                pass
            try:
                top10 = float(sources["goplus"].get("top10_holder_percent") or 0)
                if 0 < top10 <= 1.0:
                    top10 *= 100.0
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

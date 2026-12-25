"""FUNCTION 3: Project research ('know solid projects').

This module answers a different question than the rug scanner:
  rug_scanner -> "will this screw me over?"
  researcher  -> "is there a real project / real traction behind this?"

It grades tokenomics, ownership, liquidity depth, organic trading activity,
social presence and price structure into a 0-100 quality score.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from config import CFG
from core.http_client import ApiClient
from core.models import ResearchReport, RugReport, TokenSnapshot

log = logging.getLogger("memecoin.research")

DEXSCREENER = "https://api.dexscreener.com"


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


class ResearchModule:
    def __init__(self, client: ApiClient | None = None, cfg=None, profile_ttl_seconds: float = 300.0):
        self.client = client or ApiClient()
        self.cfg = cfg or CFG
        self._profiles: dict[str, dict[str, str]] | None = None
        self._profiles_loaded_at: float = 0.0
        self._profile_ttl: float = profile_ttl_seconds

    def load_profiles(self, force: bool = False) -> dict[str, dict[str, str]]:
        now = time.time()
        if self._profiles is not None and not force and (now - self._profiles_loaded_at) < self._profile_ttl:
            return self._profiles
        profiles: dict[str, dict[str, str]] = {}
        try:
            data = self.client.get(f"{DEXSCREENER}/token-profiles/latest/v1")
            if isinstance(data, list):
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    chain = str(item.get("chainId", "")).lower().strip()
                    mint = str(item.get("tokenAddress") or "").strip()
                    if not mint:
                        continue
                    socials: dict[str, str] = {}
                    for link in item.get("links") or []:
                        if isinstance(link, dict) and link.get("url"):
                            socials[str(link.get("type") or "link").lower()] = str(link["url"])
                    if item.get("websiteUrl"):
                        socials.setdefault("website", str(item["websiteUrl"]))
                    profiles[f"{chain}:{mint.lower()}"] = socials
                    if chain == "solana":
                        profiles.setdefault(mint, socials)
        except Exception as exc:
            log.debug("Token profiles unavailable: %s", exc)
        self._profiles = profiles
        self._profiles_loaded_at = now
        return profiles

    def _extract_socials(self, snap: TokenSnapshot) -> dict[str, str]:
        profiles = self.load_profiles()
        chain_key = f"{getattr(snap, 'chain_id', 'solana').lower()}:{snap.mint.lower()}"
        socials = dict(profiles.get(chain_key) or profiles.get(snap.mint, {}))
        info = snap.info or {}
        for site in info.get("websites") or []:
            if isinstance(site, dict) and site.get("url"):
                socials.setdefault("website", str(site["url"]))
        for social in info.get("socials") or []:
            if isinstance(social, dict) and social.get("url"):
                socials.setdefault(str(social.get("type") or "social").lower(), str(social["url"]))
        return socials

    def research(
        self, snap: TokenSnapshot, rug: RugReport | None = None
    ) -> ResearchReport:
        breakdown: dict[str, float] = {}
        notes: list[str] = []
        socials = self._extract_socials(snap)
        rug = rug or RugReport(mint=snap.mint, score=0, verdict="UNKNOWN")

        # 1. Tokenomics / ownership safety (30)
        safety = _clamp((100.0 - rug.score) * 0.30)
        critical = [f for f in rug.flags if "CRITICAL" in f]
        if critical:
            safety = min(safety, 6.0)
        breakdown["ownership_safety_30"] = round(safety, 1)
        if not critical and rug.verdict in {"SAFE", "CAUTION"}:
            notes.append("No critical authority/honeypot flags")
        elif critical:
            notes.append(critical[0][:120])

        # 2. Liquidity depth (20)
        liq_ratio = snap.liquidity_usd / max(self.cfg.min_liquidity_usd, 1.0)
        liquidity = _clamp((liq_ratio - 0.5) / 9.5 * 20.0)
        turnover = snap.volume_24h_usd / max(snap.liquidity_usd, 1.0)
        if 1.0 <= turnover <= 25:
            liquidity += 2.0
        elif turnover > 80:
            liquidity = max(0.0, liquidity - 6.0)
            notes.append("Extreme volume/liquidity turnover may indicate wash trading")
        breakdown["liquidity_depth_20"] = round(_clamp(liquidity), 1)

        # 3. Organic trading activity (25)
        total_1h = snap.buys_1h + snap.sells_1h
        tx_score = max(0.0, min(12.0, total_1h / 1500.0 * 12.0))
        balance = min(snap.buys_1h, snap.sells_1h) / max(max(snap.buys_1h, snap.sells_1h), 1)
        tx_score += balance * 8.0
        if snap.volume_5m_usd >= self.cfg.min_volume_5m_usd * 2:
            tx_score += 4.0
        breakdown["organic_activity_25"] = round(_clamp(tx_score), 1)
        if total_1h < 30:
            notes.append("Low transaction count (thin organic activity)")
        if snap.buys_1h > 0 and balance < 0.4:
            notes.append("One-sided 1h trade flow")

        # 4. Transparency / socials (15)
        social_score = 0.0
        for key in ("website", "twitter", "telegram", "discord"):
            if socials.get(key):
                social_score += 3.5 if key in {"website", "twitter"} else 2.0
        if snap.info.get("description"):
            social_score += 2.0
        if snap.name and snap.name.lower() != "unknown":
            social_score += 1.5
        breakdown["transparency_15"] = round(_clamp(social_score), 1)
        if not socials:
            notes.append("No verified website or social links")

        # 5. Price structure / momentum quality (10)
        change_1h = snap.price_change_1h_pct
        if 5 <= change_1h <= 80:
            structure = 10.0
        elif -10 <= change_1h < 5:
            structure = 6.0
        elif 80 < change_1h <= 150:
            structure = 4.0
            notes.append("Parabolic 1h move; late-entry risk")
        else:
            structure = 0.0
            notes.append("Weak or unstable price structure")
        breakdown["price_structure_10"] = round(structure, 1)

        score = round(_clamp(sum(breakdown.values())), 1)
        if score >= 75:
            verdict = "SOLID"
        elif score >= 60:
            verdict = "PROMISING"
        elif score >= 40:
            verdict = "SPECULATIVE"
        else:
            verdict = "JUNK"

        return ResearchReport(
            mint=snap.mint,
            score=score,
            verdict=verdict,
            breakdown=breakdown,
            notes=notes[:8],
            socials=socials,
        )

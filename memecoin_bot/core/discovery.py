"""FUNCTION 1: Automatic discovery of token pairs across supported chains.

Sources (all free, no API key):
  - api.dexscreener.com/token-boosts/top/v1
  - api.dexscreener.com/token-profiles/latest/v1
  - api.dexscreener.com/tokens/v1/{chainId}/<addresses>
  - api.dexscreener.com/latest/dex/search?q=<query>   (fallback)

Discovery does NOT decide whether a token is safe or worth buying. It only
collects normalized market snapshots and applies basic liquidity/age filters.
"""

from __future__ import annotations

import logging
from typing import Any

from config import CFG
from core.http_client import ApiClient
from core.models import TokenSnapshot

log = logging.getLogger("memecoin.discovery")

DEXSCREENER = "https://api.dexscreener.com"
QUOTE_SYMBOLS = {
    "SOL", "WSOL", "USDC", "USDT", "USD1",
    "WETH", "ETH", "WBTC", "DAI", "USDBC",
    "WBNB", "BNB",
}


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value: Any, default: int = 0) -> int:
    return int(_num(value, default))


def parse_pair(pair: dict[str, Any], allowed_chains: set[str] | None = None) -> TokenSnapshot | None:
    """Convert a raw DexScreener pair dict into a TokenSnapshot, or None."""
    if not isinstance(pair, dict):
        return None
    chain_id = str(pair.get("chainId", "")).lower().strip()
    if not chain_id:
        return None
    if allowed_chains is not None and chain_id not in allowed_chains:
        return None

    base = pair.get("baseToken") or {}
    quote = pair.get("quoteToken") or {}
    mint = str(base.get("address") or "").strip()
    quote_symbol = str(quote.get("symbol") or "").upper()
    if not mint or quote_symbol not in QUOTE_SYMBOLS:
        return None

    volume = pair.get("volume") or {}
    price_change = pair.get("priceChange") or {}
    txns = pair.get("txns") or {}
    liquidity = pair.get("liquidity") or {}

    return TokenSnapshot(
        mint=mint,
        symbol=str(base.get("symbol") or "UNKNOWN")[:40],
        name=str(base.get("name") or "Unknown")[:80],
        pair_address=str(pair.get("pairAddress") or ""),
        dex_id=str(pair.get("dexId") or ""),
        quote_symbol=quote_symbol,
        price_usd=_num(pair.get("priceUsd")),
        liquidity_usd=_num(liquidity.get("usd")),
        volume_5m_usd=_num(volume.get("m5")),
        volume_1h_usd=_num(volume.get("h1")),
        volume_24h_usd=_num(volume.get("h24")),
        price_change_5m_pct=_num(price_change.get("m5")),
        price_change_1h_pct=_num(price_change.get("h1")),
        price_change_6h_pct=_num(price_change.get("h6")),
        price_change_24h_pct=_num(price_change.get("h24")),
        buys_5m=_int((txns.get("m5") or {}).get("buys")),
        sells_5m=_int((txns.get("m5") or {}).get("sells")),
        buys_1h=_int((txns.get("h1") or {}).get("buys")),
        sells_1h=_int((txns.get("h1") or {}).get("sells")),
        pair_created_at_ms=_int(pair.get("pairCreatedAt")),
        url=str(pair.get("url") or ""),
        chain_id=chain_id,
        info=pair.get("info") if isinstance(pair.get("info"), dict) else {},
    )


class DiscoveryModule:
    """Finds candidate tokens; filtering here is purely market-liquidity based.

    MARKET_SOURCE=dexscreener (default) or fomo.
    FOMO mode is wired as a configurable adapter (needs FOMO_API_BASE/KEY in .env
    when the chosen FOMO endpoint requires auth). This keeps the bot modular and
    avoids hardcoding a private/paid endpoint.
    """

    def __init__(self, client: ApiClient | None = None, cfg=None):
        self.client = client or ApiClient()
        self.cfg = cfg or CFG
        self._search_cursor: int = 0

    _MAJOR_MEME_QUERIES: tuple[str, ...] = (
        "BONK", "WIF", "PEPE", "POPCAT", "FARTCOIN", "PENGU",
        "SPX", "BRETT", "MOG", "PNUT", "GOAT", "FLOKI", "DOGE",
        "ACT", "AI16Z", "TRUMP", "SHIB", "JELLYJELLY", "MEW", "BOME",
    )

    @property
    def allowed_chains(self) -> set[str]:
        raw = getattr(self.cfg, "chains", ("solana",))
        chains = {str(c).strip().lower() for c in raw if str(c).strip()}
        return chains or {"solana"}

    @property
    def market_source(self) -> str:
        return str(getattr(self.cfg, "market_source", "dexscreener") or "dexscreener").lower().strip()

    def _fomo_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        key = str(getattr(self.cfg, "fomo_api_key", "") or "").strip()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _fomo_get(self, path: str, params: dict[str, Any] | None = None):
        base = str(getattr(self.cfg, "fomo_api_base", "") or "").rstrip("/")
        if not base:
            return None
        url = base + (path if path.startswith("/") else "/" + path)
        try:
            return self.client.get(url, params=params, headers=self._fomo_headers(), cache=False)
        except Exception as exc:
            log.warning("FOMO request failed %s: %s", path, exc)
            return None

    @property
    def primary_chain(self) -> str:
        for chain in ("solana", "ethereum", "base", "bsc", "arbitrum"):
            if chain in self.allowed_chains:
                return chain
        return sorted(self.allowed_chains)[0]

    def _token_endpoint(self, chain: str) -> str:
        if chain == "solana":
            return f"{DEXSCREENER}/tokens/v1/{chain}"
        return f"{DEXSCREENER}/latest/dex/tokens"

    def collect_addresses(self) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        for path in ("/token-boosts/latest/v1", "/token-boosts/top/v1", "/token-profiles/latest/v1"):
            try:
                data = self.client.get(DEXSCREENER + path)
                if isinstance(data, list):
                    for item in data:
                        if not isinstance(item, dict):
                            continue
                        chain = str(item.get("chainId", "")).lower().strip()
                        mint = str(item.get("tokenAddress") or "").strip()
                        if chain in self.allowed_chains and mint:
                            found.append((chain, mint))
            except Exception as exc:
                log.warning("Discovery source %s unavailable: %s", path, exc)

        # Always mix in active/major meme searches (not only when boosts are empty)
        # so established, liquid movers are scanned alongside brand-new boosts.
        search_pairs: list[TokenSnapshot] = []
        if bool(getattr(self.cfg, "discover_majors", True)):
            queries = list(self._MAJOR_MEME_QUERIES)
            batch_q = [queries[(self._search_cursor + i) % len(queries)] for i in range(4)]
            self._search_cursor = (self._search_cursor + 4) % len(queries)
            for q in batch_q:
                try:
                    data = self.client.get(DEXSCREENER + "/latest/dex/search", params={"q": q})
                    for pair in (data or {}).get("pairs", []) or []:
                        snap = parse_pair(pair, self.allowed_chains)
                        if snap:
                            search_pairs.append(snap)
                except Exception as exc:
                    log.debug("Major search %s unavailable: %s", q, exc)
            # Keep top liquid pair per found major token so we don't starve boosts.
            top_by_mint: dict[str, TokenSnapshot] = {}
            for sp in search_pairs:
                key = f"{sp.chain_id}:{sp.mint.lower()}"
                cur = top_by_mint.get(key)
                if cur is None or sp.liquidity_usd > cur.liquidity_usd:
                    top_by_mint[key] = sp
            top_majors = sorted(top_by_mint.values(), key=lambda s: s.volume_24h_usd, reverse=True)[:40]
            for sp in top_majors:
                found.append((sp.chain_id, sp.mint))

        # Fallback: generic chain search if all discovery sources failed.
        if not found:
            for chain in sorted(self.allowed_chains):
                query = "SOL" if chain == "solana" else "ETH"
                try:
                    data = self.client.get(DEXSCREENER + "/latest/dex/search", params={"q": query})
                    for pair in (data or {}).get("pairs", []) or []:
                        if str((pair or {}).get("chainId", "")).lower() != chain:
                            continue
                        base = (pair or {}).get("baseToken") or {}
                        addr = str(base.get("address") or "").strip()
                        if addr:
                            found.append((chain, addr))
                except Exception as exc:
                    log.warning("Discovery fallback unavailable for %s: %s", chain, exc)

        deduped = list(dict.fromkeys(found))
        return deduped[:150]

    def fetch_pairs(self, addresses: list[Any]) -> list[TokenSnapshot]:
        snapshots: list[TokenSnapshot] = []
        grouped: dict[str, list[str]] = {}
        for item in addresses:
            if isinstance(item, tuple) and len(item) == 2:
                chain, address = item
            else:
                # Backward compat: plain mint/address string defaults to solana.
                chain, address = "solana", str(item)
            grouped.setdefault(str(chain).lower(), []).append(str(address))

        for chain, tokens in grouped.items():
            batch_size = 30 if chain == "solana" else 20
            for i in range(0, len(tokens), batch_size):
                batch = tokens[i : i + batch_size]
                try:
                    if chain == "solana":
                        data = self.client.get(f"{DEXSCREENER}/tokens/v1/solana/{','.join(batch)}")
                        raw_pairs = data if isinstance(data, list) else []
                    else:
                        data = self.client.get(f"{DEXSCREENER}/latest/dex/tokens/{','.join(batch)}")
                        raw_pairs = (data or {}).get("pairs") or []
                    for raw in raw_pairs:
                        snap = parse_pair(raw, self.allowed_chains)
                        if snap:
                            snapshots.append(snap)
                except Exception as exc:
                    log.warning("Pair fetch failed (%s batch %d): %s", chain, i // batch_size + 1, exc)
        return snapshots

    def fetch_pair_by_address(
        self, pair_address: str, chain_id: str | None = None, *, cache: bool = True
    ) -> TokenSnapshot | None:
        chain = (chain_id or self.primary_chain).lower()
        try:
            data = self.client.get(
                f"{DEXSCREENER}/latest/dex/pairs/{chain}/{pair_address}",
                cache=cache,
            )
            pairs = (data or {}).get("pair") or (data or {}).get("pairs") or []
            if isinstance(pairs, dict):
                pairs = [pairs]
            for raw in pairs:
                snap = parse_pair(raw, self.allowed_chains)
                if snap:
                    return snap
        except Exception as exc:
            log.debug("Pair fetch failed for %s/%s: %s", chain, pair_address, exc)
        # Fallback for unknown chain: try any configured chain.
        if chain_id is None:
            for other in sorted(self.allowed_chains):
                if other == chain:
                    continue
                snap = self.fetch_pair_by_address(pair_address, other, cache=cache)
                if snap:
                    return snap
        return None

    def passes_market_filters(self, snap: TokenSnapshot) -> tuple[bool, str]:
        if snap.price_usd <= 0:
            return False, "no price"
        if snap.liquidity_usd < self.cfg.min_liquidity_usd:
            return False, f"liquidity ${snap.liquidity_usd:,.0f} < ${self.cfg.min_liquidity_usd:,.0f}"
        if snap.volume_24h_usd < self.cfg.min_volume_24h_usd:
            return False, f"24h volume ${snap.volume_24h_usd:,.0f} too low"
        if snap.volume_5m_usd < self.cfg.min_volume_5m_usd:
            return False, f"5m volume ${snap.volume_5m_usd:,.0f} too low"
        age = snap.age_minutes
        if age and age < self.cfg.min_pair_age_minutes:
            return False, f"pair too new ({age:.1f} min)"
        if self.cfg.max_pair_age_hours > 0 and age and age > self.cfg.max_pair_age_hours * 60:
            return False, f"pair too old ({age / 60:.1f} h)"
        return True, "market filters ok"

    def scan(self, blacklist: set[str] | None = None, held: set[str] | None = None) -> list[TokenSnapshot]:
        """Return ranked, deduplicated candidates that pass basic market filters."""
        blacklist = blacklist or set()
        held = held or set()
        addresses = self.collect_addresses()
        log.info("Discovered %d raw token addresses across %s", len(addresses), ",".join(sorted(self.allowed_chains)))
        snapshots = self.fetch_pairs(addresses)

        # Keep the highest-liquidity active pair per mint.
        best: dict[str, TokenSnapshot] = {}
        for snap in snapshots:
            key = f"{snap.chain_id}:{snap.mint.lower()}"
            if key in blacklist or snap.mint in blacklist or key in held or snap.mint in held:
                continue
            ok, _ = self.passes_market_filters(snap)
            if not ok:
                continue
            current = best.get(key)
            if current is None or snap.liquidity_usd > current.liquidity_usd:
                best[key] = snap

        ranked = sorted(
            best.values(),
            key=lambda s: (s.volume_5m_usd * 0.5 + s.liquidity_usd * 0.3 + s.volume_1h_usd * 0.2),
            reverse=True,
        )
        log.info("Discovery kept %d candidates after market filters", len(ranked))
        return ranked[: self.cfg.max_candidates_per_scan]

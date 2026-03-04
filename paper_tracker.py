"""Paper tracking module — records detected trades and checks market resolutions via CLOB API."""

import json
import logging
import time
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

CLOB_MARKET_URL = "https://clob.polymarket.com/markets/{}"
PAPER_STATE_FILE = Path(__file__).parent / "paper_trades.json"

# Age-based resolution polling intervals (Phase 5 optimization)
_RESOLUTION_INTERVALS = [
    (3600, 60),       # <1hr old → check every 60s
    (86400, 300),     # 1-24hr old → check every 5min
    (float("inf"), 1800),  # >24hr old → check every 30min
]


STALE_THRESHOLD_SEC = 48 * 3600  # 48 hours


class PaperTracker:
    def __init__(self):
        self.trades: list[dict] = []
        self.wallet_stats: dict[str, dict] = {}
        self._last_checked: dict[str, float] = {}  # condition_id → last check timestamp
        self._load_state()
        self._backfill_consecutive_losses()
        self._purge_stale_trades()

    # ── State persistence ──────────────────────────────────────────────

    def _load_state(self):
        if PAPER_STATE_FILE.exists():
            try:
                state = json.loads(PAPER_STATE_FILE.read_text())
                self.trades = state.get("trades", [])
                self.wallet_stats = state.get("wallet_stats", {})
                unresolved = sum(1 for t in self.trades if not t["resolved"])
                logger.info(
                    "Paper tracker loaded: %d trades (%d unresolved)",
                    len(self.trades),
                    unresolved,
                )
            except Exception as e:
                logger.warning("Failed to load paper state: %s", e)

    def _save_state(self):
        state = {
            "trades": self.trades,
            "wallet_stats": self.wallet_stats,
        }
        try:
            PAPER_STATE_FILE.write_text(json.dumps(state, indent=2))
        except Exception as e:
            logger.error("Failed to save paper state: %s", e)

    # ── Startup maintenance ─────────────────────────────────────────────

    def _backfill_consecutive_losses(self):
        """Rebuild consecutive_losses from resolved trade history on startup.

        Walks resolved trades in chronological order per wallet. This ensures
        auto-demotion works correctly even after a restart/deploy.
        """
        # Group resolved trades by wallet, sorted by timestamp
        from collections import defaultdict
        by_wallet: dict[str, list[dict]] = defaultdict(list)
        for t in self.trades:
            if t["resolved"] and t.get("won") is not None:
                by_wallet[t["wallet"]].append(t)

        for wallet, trades in by_wallet.items():
            trades.sort(key=lambda t: t.get("timestamp", 0))
            consec = 0
            for t in trades:
                if t["won"]:
                    consec = 0
                else:
                    consec += 1

            if wallet in self.wallet_stats:
                old = self.wallet_stats[wallet].get("consecutive_losses", 0)
                if old != consec:
                    self.wallet_stats[wallet]["consecutive_losses"] = consec
                    logger.info(
                        "Backfilled consecutive_losses for %s...%s: %d → %d",
                        wallet[:6], wallet[-4:], old, consec,
                    )

    def _purge_stale_trades(self):
        """Mark unresolved trades older than STALE_THRESHOLD_SEC as expired.

        Prevents bloated paper_trades.json and inflated wallet cap counters.
        Runs on startup.
        """
        now = time.time()
        purged = 0
        for t in self.trades:
            if t["resolved"]:
                continue
            ts = t.get("timestamp", 0)
            if ts > 1e12:
                ts /= 1000
            age = now - ts
            if age > STALE_THRESHOLD_SEC:
                t["resolved"] = True
                t["won"] = None
                t["pnl"] = 0
                t["exit_type"] = "expired"
                purged += 1

        if purged:
            self._save_state()
            logger.info("Purged %d stale trades (>%dh old)", purged, STALE_THRESHOLD_SEC // 3600)

    # ── Trade recording ────────────────────────────────────────────────

    def record_trade(self, trade: dict, wallet: str):
        """Record a detected trade for paper tracking.

        Aggregates order splits: if an unresolved trade exists on the same
        wallet + condition_id + outcome + side, merge into it (volume-weighted
        avg price, summed size) instead of creating a new entry.
        """
        condition_id = trade.get("conditionId", trade.get("condition_id", ""))
        outcome = trade.get("outcome", "")
        side = trade.get("side", "")
        timestamp = trade.get("timestamp", int(time.time()))
        trade_id = f"{condition_id}:{outcome}:{timestamp}"
        new_price = float(trade.get("price", 0))
        new_size = float(trade.get("usdcSize", 0))

        # Skip exact duplicates (same timestamp)
        if any(t["id"] == trade_id for t in self.trades):
            return

        # Aggregate: find existing unresolved trade on same position
        existing = None
        for t in reversed(self.trades):
            if (
                not t["resolved"]
                and t["wallet"] == wallet
                and t["condition_id"] == condition_id
                and t["outcome"] == outcome
                and t["side"] == side
            ):
                existing = t
                break

        wallet_tag = f"{wallet[:6]}..{wallet[-4:]}"

        if existing:
            # Merge: volume-weighted average price, sum size
            old_size = existing["usdc_size"]
            old_price = existing["price"]
            total_size = old_size + new_size
            existing["price"] = (old_price * old_size + new_price * new_size) / total_size if total_size > 0 else new_price
            existing["usdc_size"] = total_size
            existing["timestamp"] = max(existing["timestamp"], timestamp)
            self._save_state()
            logger.info(
                "[PAPER] Merged: %s %s +$%.2f → $%.2f @ %.4f [%s] (%s)",
                side, outcome, new_size, total_size, existing["price"],
                existing["title"][:40], wallet_tag,
            )
            return

        entry = {
            "id": trade_id,
            "wallet": wallet,
            "condition_id": condition_id,
            "token_id": trade.get("asset", ""),
            "title": trade.get("title", "Unknown"),
            "outcome": outcome,
            "side": side,
            "price": new_price,
            "usdc_size": new_size,
            "timestamp": timestamp,
            "resolved": False,
            "won": None,
            "pnl": None,
        }
        self.trades.append(entry)
        self._save_state()

        logger.info(
            "[PAPER] Recorded: %s %s $%.2f @ %.4f [%s — %s] (%s)",
            entry["side"],
            entry["outcome"],
            entry["usdc_size"],
            entry["price"],
            entry["title"],
            entry["outcome"],
            wallet_tag,
        )

    # ── Queries ──────────────────────────────────────────────────────────

    def get_open_count_by_wallet(self, wallet: str) -> int:
        """Count unresolved trades for a specific wallet."""
        return sum(1 for t in self.trades if t["wallet"] == wallet and not t["resolved"])

    def find_matching_open_trade(
        self, wallet: str, condition_id: str, outcome: str, closing_side: str
    ) -> dict | None:
        """Find the most recent unresolved trade that this new trade is closing.

        A SELL closes a prior BUY on the same condition+outcome+wallet (and vice versa).
        Returns the matching trade dict or None.
        """
        opening_side = "BUY" if closing_side == "SELL" else "SELL"
        # Search reverse chronological (most recent first)
        for trade in reversed(self.trades):
            if (
                not trade["resolved"]
                and trade["wallet"] == wallet
                and trade["condition_id"] == condition_id
                and trade["outcome"] == outcome
                and trade["side"] == opening_side
            ):
                return trade
        return None

    def resolve_early_exit(self, trade: dict, exit_price: float) -> float:
        """Resolve a trade via early exit (wallet sold before market resolution).

        Returns P/L.
        """
        entry_price = trade["price"]
        size = trade["usdc_size"]

        if trade["side"] == "BUY":
            # Bought at entry_price, sold at exit_price
            pnl = (exit_price - entry_price) * size
        else:
            # Sold at entry_price, bought back at exit_price
            pnl = (entry_price - exit_price) * size

        trade["resolved"] = True
        trade["won"] = pnl > 0
        trade["pnl"] = pnl
        trade["exit_type"] = "early_exit"
        trade["exit_price"] = exit_price

        self._update_wallet_stats(trade["wallet"], trade["won"], pnl)
        self._save_state()

        wallet_tag = f"{trade['wallet'][:6]}..{trade['wallet'][-4:]}"
        result_str = "WIN" if trade["won"] else "LOSS"
        logger.info(
            "[PAPER EXIT] %s: %s %s @ %.4f → exit @ %.4f = $%.2f (%s)",
            result_str,
            trade["side"],
            trade["outcome"],
            entry_price,
            exit_price,
            pnl,
            wallet_tag,
        )
        return pnl

    # ── Resolution checking ────────────────────────────────────────────

    def check_resolutions(self) -> list[dict]:
        """Check CLOB API for unresolved trades. Returns list of newly resolved trades.

        Uses age-based polling intervals to reduce API calls:
        - <1hr old trades → check every 60s
        - 1-24hr old → check every 5min
        - >24hr old → check every 30min
        """
        unresolved = [t for t in self.trades if not t["resolved"]]
        if not unresolved:
            return []

        now = time.time()

        # Group by condition_id to batch API calls
        by_condition: dict[str, list[dict]] = {}
        for t in unresolved:
            cid = t["condition_id"]
            if not cid:
                continue

            # Age-based throttling — find oldest trade's age for this condition
            if cid not in by_condition:
                # Check if we should poll this condition_id yet
                last_check = self._last_checked.get(cid, 0)
                oldest_ts = t.get("timestamp", now)
                if oldest_ts > 1e12:
                    oldest_ts /= 1000
                age = now - oldest_ts

                interval = _RESOLUTION_INTERVALS[-1][1]  # default: 30min
                for age_threshold, check_interval in _RESOLUTION_INTERVALS:
                    if age < age_threshold:
                        interval = check_interval
                        break

                if now - last_check < interval:
                    continue  # Skip — too soon to re-check

            by_condition.setdefault(cid, []).append(t)

        resolved = []
        for condition_id, trades in by_condition.items():
            self._last_checked[condition_id] = now
            result = self._check_market_resolution(condition_id)
            if result is None:
                continue

            is_closed, winning_outcome = result
            if not is_closed:
                continue

            for trade in trades:
                won = self._score_trade(trade, winning_outcome)
                pnl = self._calculate_pnl(trade, won)

                trade["resolved"] = True
                trade["won"] = won
                trade["pnl"] = pnl

                # Update wallet stats
                self._update_wallet_stats(trade["wallet"], won, pnl)
                resolved.append(trade)

                wallet_tag = f"{trade['wallet'][:6]}..{trade['wallet'][-4:]}"
                result_str = "WIN" if won else "LOSS"
                logger.info(
                    "[PAPER] %s: %s %s @ %.4f → $%.2f (%s)",
                    result_str,
                    trade["side"],
                    trade["outcome"],
                    trade["price"],
                    pnl,
                    wallet_tag,
                )

        if resolved:
            self._save_state()

        return resolved

    def _check_market_resolution(self, condition_id: str) -> tuple[bool, str] | None:
        """Query CLOB API for market resolution. Returns (is_closed, winning_outcome) or None on error."""
        try:
            resp = requests.get(
                CLOB_MARKET_URL.format(condition_id),
                timeout=10,
            )
            if resp.status_code != 200:
                return None

            market = resp.json()

            if not market.get("closed", False):
                return (False, "")

            # Find winning outcome from tokens array
            tokens = market.get("tokens", [])
            for token in tokens:
                if token.get("winner", False):
                    return (True, token["outcome"])

            # Closed but no winner yet (shouldn't happen, but be safe)
            return None

        except Exception as e:
            logger.debug("CLOB API check failed for %s: %s", condition_id[:12], e)
            return None

    def _score_trade(self, trade: dict, winning_outcome: str) -> bool:
        """Determine if a trade won based on market resolution."""
        traded_outcome = trade["outcome"]
        side = trade["side"]

        if side == "BUY":
            # BUY wins if the traded outcome is the winning outcome
            return traded_outcome == winning_outcome
        else:
            # SELL wins if the traded outcome is NOT the winning outcome
            return traded_outcome != winning_outcome

    def _calculate_pnl(self, trade: dict, won: bool) -> float:
        """Calculate P/L for a binary market trade."""
        price = trade["price"]
        size = trade["usdc_size"]
        side = trade["side"]

        if side == "BUY":
            if won:
                return (1.0 - price) * size
            else:
                return -price * size
        else:  # SELL
            if won:
                return price * size
            else:
                return -(1.0 - price) * size

    # ── Stats tracking ─────────────────────────────────────────────────

    def _update_wallet_stats(self, wallet: str, won: bool, pnl: float):
        """Update per-wallet stats after a trade resolves."""
        if wallet not in self.wallet_stats:
            self.wallet_stats[wallet] = {
                "total": 0,
                "wins": 0,
                "losses": 0,
                "win_rate": 0.0,
                "total_pnl": 0.0,
                "avg_win": 0.0,
                "avg_loss": 0.0,
                "consecutive_losses": 0,
                "_win_pnl_sum": 0.0,
                "_loss_pnl_sum": 0.0,
            }

        stats = self.wallet_stats[wallet]
        stats["total"] += 1

        if won:
            stats["wins"] += 1
            stats["_win_pnl_sum"] += pnl
            stats["consecutive_losses"] = 0
        else:
            stats["losses"] += 1
            stats["_loss_pnl_sum"] += pnl
            stats["consecutive_losses"] = stats.get("consecutive_losses", 0) + 1

        stats["total_pnl"] += pnl
        stats["win_rate"] = stats["wins"] / stats["total"] if stats["total"] > 0 else 0.0
        stats["avg_win"] = stats["_win_pnl_sum"] / stats["wins"] if stats["wins"] > 0 else 0.0
        stats["avg_loss"] = stats["_loss_pnl_sum"] / stats["losses"] if stats["losses"] > 0 else 0.0

    def get_wallet_stats(self, wallet: str) -> dict:
        """Return stats for a specific wallet."""
        return self.wallet_stats.get(wallet, {
            "total": 0, "wins": 0, "losses": 0,
            "win_rate": 0.0, "total_pnl": 0.0,
            "avg_win": 0.0, "avg_loss": 0.0,
        })

    def get_today_trades(self) -> list[dict]:
        """Return trades recorded today (UTC)."""
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        result = []
        for t in self.trades:
            ts = t.get("timestamp", 0)
            if ts > 1e12:
                ts /= 1000
            trade_date = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
            if trade_date == today:
                result.append(t)
        return result

    def get_summary(self) -> dict:
        """Return combined summary across all wallets."""
        total = sum(s.get("total", 0) for s in self.wallet_stats.values())
        wins = sum(s.get("wins", 0) for s in self.wallet_stats.values())
        losses = sum(s.get("losses", 0) for s in self.wallet_stats.values())
        total_pnl = sum(s.get("total_pnl", 0) for s in self.wallet_stats.values())
        unresolved = sum(1 for t in self.trades if not t["resolved"])

        return {
            "total_trades": len(self.trades),
            "resolved": total,
            "unresolved": unresolved,
            "wins": wins,
            "losses": losses,
            "win_rate": wins / total if total > 0 else 0.0,
            "total_pnl": total_pnl,
            "wallets": {w: self._clean_stats(s) for w, s in self.wallet_stats.items()},
        }

    def _clean_stats(self, stats: dict) -> dict:
        """Return stats without internal tracking fields."""
        return {k: v for k, v in stats.items() if not k.startswith("_")}

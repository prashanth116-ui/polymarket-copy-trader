"""Paper tracking module — records detected trades and checks market resolutions via CLOB API."""

import json
import logging
import time
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

CLOB_MARKET_URL = "https://clob.polymarket.com/markets/{}"
PAPER_STATE_FILE = Path(__file__).parent / "paper_trades.json"


class PaperTracker:
    def __init__(self):
        self.trades: list[dict] = []
        self.wallet_stats: dict[str, dict] = {}
        self._load_state()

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

    # ── Trade recording ────────────────────────────────────────────────

    def record_trade(self, trade: dict, wallet: str):
        """Record a detected trade for paper tracking."""
        condition_id = trade.get("conditionId", trade.get("condition_id", ""))
        outcome = trade.get("outcome", "")
        timestamp = trade.get("timestamp", int(time.time()))
        trade_id = f"{condition_id}:{outcome}:{timestamp}"

        # Skip duplicates
        if any(t["id"] == trade_id for t in self.trades):
            return

        entry = {
            "id": trade_id,
            "wallet": wallet,
            "condition_id": condition_id,
            "token_id": trade.get("asset", ""),
            "title": trade.get("title", "Unknown"),
            "outcome": outcome,
            "side": trade.get("side", ""),
            "price": float(trade.get("price", 0)),
            "usdc_size": float(trade.get("usdcSize", 0)),
            "timestamp": timestamp,
            "resolved": False,
            "won": None,
            "pnl": None,
        }
        self.trades.append(entry)
        self._save_state()

        wallet_tag = f"{wallet[:6]}..{wallet[-4:]}"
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

    # ── Resolution checking ────────────────────────────────────────────

    def check_resolutions(self) -> list[dict]:
        """Check Gamma API for unresolved trades. Returns list of newly resolved trades."""
        unresolved = [t for t in self.trades if not t["resolved"]]
        if not unresolved:
            return []

        # Group by condition_id to batch API calls
        by_condition: dict[str, list[dict]] = {}
        for t in unresolved:
            cid = t["condition_id"]
            if cid:
                by_condition.setdefault(cid, []).append(t)

        resolved = []
        for condition_id, trades in by_condition.items():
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
                "_win_pnl_sum": 0.0,
                "_loss_pnl_sum": 0.0,
            }

        stats = self.wallet_stats[wallet]
        stats["total"] += 1

        if won:
            stats["wins"] += 1
            stats["_win_pnl_sum"] += pnl
        else:
            stats["losses"] += 1
            stats["_loss_pnl_sum"] += pnl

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

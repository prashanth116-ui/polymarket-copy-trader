"""Polymarket Copy Trader — monitors a target wallet and copies trades in real time."""

import argparse
import json
import logging
import os
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

from executor import Executor
from notifier import Notifier
from paper_tracker import PaperTracker
from risk_manager import RiskManager

logger = logging.getLogger(__name__)

ACTIVITY_URL = "https://data-api.polymarket.com/activity"
STATE_FILE = Path(__file__).parent / "state.json"


class CopyTrader:
    def __init__(self, dry_run: bool = False, paper_track: bool = False):
        self._load_config()
        self.dry_run = dry_run
        self.paper_track = paper_track
        self.running = False

        # Components
        self.notifier = Notifier(self.telegram_token, self.telegram_chat_id)
        self.risk = RiskManager(
            max_daily_loss=self.max_daily_loss,
            max_trade_size=self.max_trade_size,
            max_open_positions=self.max_open_positions,
        )

        # Executor (skip in dry-run if no key)
        self.executor = None
        if not dry_run:
            if not self.private_key:
                logger.error("PRIVATE_KEY required for live mode")
                sys.exit(1)
            self.executor = Executor(self.private_key, funder=self.funder)
        elif self.private_key:
            self.executor = Executor(self.private_key, funder=self.funder)

        # Paper tracker
        self.paper_tracker = PaperTracker() if paper_track else None

        # State — per-wallet last seen timestamps
        self.last_seen: dict[str, int] = {w: 0 for w in self.target_wallets}
        self._load_state()

        # Pending orders to cancel after timeout
        self._pending_orders: list[dict] = []  # {order_id, placed_at}
        self.order_timeout = 30  # seconds

    def _load_config(self):
        # Try config/.env first, then project root .env
        env_path = Path(__file__).parent / "config" / ".env"
        if not env_path.exists():
            env_path = Path(__file__).parent / ".env"
        load_dotenv(env_path)

        raw_wallets = os.getenv("TARGET_WALLETS", os.getenv("TARGET_WALLET", ""))
        self.target_wallets = [w.strip().lower() for w in raw_wallets.split(",") if w.strip()]
        self.private_key = os.getenv("PRIVATE_KEY", "")
        self.funder = os.getenv("FUNDER_ADDRESS")

        self.sizing_mode = os.getenv("SIZING_MODE", "fixed")
        self.fixed_usdc_size = float(os.getenv("FIXED_USDC_SIZE", "10.0"))
        self.position_multiplier = float(os.getenv("POSITION_MULTIPLIER", "1.0"))

        self.max_daily_loss = float(os.getenv("MAX_DAILY_LOSS", "50.0"))
        self.max_trade_size = float(os.getenv("MAX_TRADE_SIZE", "25.0"))
        self.max_open_positions = int(os.getenv("MAX_OPEN_POSITIONS", "20"))

        self.poll_interval = int(os.getenv("POLL_INTERVAL_SEC", "5"))

        self.telegram_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID", "")

        if not self.target_wallets:
            logger.error("TARGET_WALLETS not set")
            sys.exit(1)

    def _load_state(self):
        if STATE_FILE.exists():
            try:
                state = json.loads(STATE_FILE.read_text())
                # Per-wallet timestamps (backward compat with old single-wallet format)
                saved_last = state.get("last_seen", {})
                if not saved_last and "last_seen_timestamp" in state:
                    # Migrate old single-wallet state
                    saved_last = {self.target_wallets[0]: state["last_seen_timestamp"]}
                for wallet in self.target_wallets:
                    self.last_seen[wallet] = saved_last.get(wallet, 0)
                # Restore daily stats if same day
                saved_date = state.get("date")
                today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                if saved_date == today:
                    self.risk.daily_pnl = state.get("daily_pnl", 0.0)
                    self.risk.trades_today = state.get("trades_today", 0)
                    self.risk.skipped_today = state.get("skipped_today", 0)
                logger.info(
                    "State loaded: wallets=%d, trades_today=%d",
                    len(self.target_wallets),
                    self.risk.trades_today,
                )
            except Exception as e:
                logger.warning("Failed to load state: %s", e)

    def _save_state(self):
        state = {
            "last_seen": self.last_seen,
            "daily_pnl": self.risk.daily_pnl,
            "trades_today": self.risk.trades_today,
            "skipped_today": self.risk.skipped_today,
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        }
        try:
            STATE_FILE.write_text(json.dumps(state, indent=2))
        except Exception as e:
            logger.error("Failed to save state: %s", e)

    def _fetch_trades(self, wallet: str) -> list[dict]:
        """Fetch recent trades from a target wallet."""
        try:
            resp = requests.get(
                ACTIVITY_URL,
                params={
                    "user": wallet,
                    "type": "TRADE",
                    "limit": 20,
                    "sortBy": "TIMESTAMP",
                    "sortDirection": "DESC",
                },
                timeout=10,
            )
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.error("Failed to fetch trades for %s...%s: %s", wallet[:8], wallet[-4:], e)
            return []

    def _get_new_trades(self, trades: list[dict], wallet: str) -> list[dict]:
        """Filter to trades newer than last seen for this wallet, return in chronological order."""
        cutoff = self.last_seen.get(wallet, 0)
        new = [t for t in trades if t.get("timestamp", 0) > cutoff]
        return sorted(new, key=lambda t: t.get("timestamp", 0))

    def _calculate_size(self, trade: dict) -> float:
        """Calculate our order size based on sizing mode."""
        if self.sizing_mode == "multiplier":
            target_size = trade.get("usdcSize", 0)
            size = target_size * self.position_multiplier
        else:
            size = self.fixed_usdc_size
        return self.risk.cap_size(size)

    def _process_trade(self, trade: dict, wallet: str):
        """Process a single detected trade — risk check, execute, notify."""
        side = trade.get("side", "")
        price = trade.get("price", 0)
        token_id = trade.get("asset", "")
        title = trade.get("title", "Unknown")
        outcome = trade.get("outcome", "")
        target_size = trade.get("usdcSize", 0)
        wallet_tag = f"{wallet[:6]}..{wallet[-4:]}"

        logger.info(
            "[%s] New trade: %s $%.2f @ %.4f [%s — %s]",
            wallet_tag,
            side,
            target_size,
            price,
            title,
            outcome,
        )

        # Paper track ALL detected trades (before risk check)
        if self.paper_tracker:
            self.paper_tracker.record_trade(trade, wallet)

        # In paper-track-only mode, skip copy execution entirely
        if self.paper_track and self.dry_run:
            return

        our_size = self._calculate_size(trade)

        # Risk check
        allowed, reason = self.risk.check_trade(our_size)
        if not allowed:
            logger.warning("Trade skipped: %s", reason)
            self.risk.record_skip()
            self.notifier.copy_skip(trade, reason)
            return

        if not token_id:
            logger.warning("No asset/token_id in trade — skipping")
            self.risk.record_skip()
            self.notifier.copy_skip(trade, "No token_id in trade data")
            return

        # Execute
        if self.dry_run and not self.executor:
            # Dry run without private key — just log what we'd do
            logger.info(
                "[DRY RUN] Would %s $%.2f @ %.4f [%s — %s]",
                side,
                our_size,
                price,
                title,
                outcome,
            )
            self.risk.record_entry(our_size)
            return

        response = None
        if self.executor:
            response = self.executor.place_order(
                token_id=token_id,
                price=price,
                size=our_size,
                side=side,
                dry_run=self.dry_run,
            )

        if response:
            self.risk.record_entry(our_size)
            self.notifier.copy_entry(trade, our_size, response)

            # Track for cancellation timeout
            order_id = response.get("orderID")
            if order_id and order_id != "dry-run":
                self._pending_orders.append({
                    "order_id": order_id,
                    "placed_at": time.time(),
                })
        else:
            self.risk.record_skip()
            self.notifier.copy_skip(trade, "Order placement failed")

    def _cancel_stale_orders(self):
        """Cancel orders that have been open longer than timeout."""
        if not self.executor or self.dry_run:
            return

        now = time.time()
        remaining = []
        for pending in self._pending_orders:
            age = now - pending["placed_at"]
            if age > self.order_timeout:
                logger.info(
                    "Cancelling stale order %s (age=%.0fs)",
                    pending["order_id"],
                    age,
                )
                self.executor.cancel_order(pending["order_id"])
            else:
                remaining.append(pending)
        self._pending_orders = remaining

    def run(self):
        """Main poll loop."""
        self.running = True

        # Register signal handlers
        signal.signal(signal.SIGINT, self._handle_signal)
        signal.signal(signal.SIGTERM, self._handle_signal)

        mode = "DRY RUN" if self.dry_run else "LIVE"
        if self.paper_track:
            mode += " + PAPER TRACK"
        sizing_desc = (
            f"${self.fixed_usdc_size:.0f} fixed"
            if self.sizing_mode == "fixed"
            else f"{self.position_multiplier}x multiplier"
        )
        wallet_list = "\n".join(
            f"  {w[:10]}...{w[-6:]}" for w in self.target_wallets
        )
        config_summary = (
            f"Mode: {mode}\n"
            f"Targets ({len(self.target_wallets)}):\n{wallet_list}\n"
            f"Sizing: {sizing_desc}\n"
            f"Poll: {self.poll_interval}s\n"
            f"Limits: ${self.max_daily_loss:.0f} daily / ${self.max_trade_size:.0f} trade / {self.max_open_positions} positions"
        )
        logger.info("Starting copy trader\n%s", config_summary)
        self.notifier.startup(config_summary)

        while self.running:
            try:
                any_new = False
                for wallet in self.target_wallets:
                    trades = self._fetch_trades(wallet)
                    new_trades = self._get_new_trades(trades, wallet)

                    if new_trades:
                        any_new = True
                        logger.info(
                            "Detected %d new trade(s) from %s...%s",
                            len(new_trades),
                            wallet[:6],
                            wallet[-4:],
                        )
                        for trade in new_trades:
                            self._process_trade(trade, wallet)
                            ts = trade.get("timestamp", 0)
                            if ts > self.last_seen.get(wallet, 0):
                                self.last_seen[wallet] = ts

                if any_new:
                    self._save_state()

                self._cancel_stale_orders()

                # Check paper trade resolutions
                if self.paper_tracker:
                    resolved = self.paper_tracker.check_resolutions()
                    if resolved:
                        self.notifier.paper_resolutions_batch(resolved)

            except Exception as e:
                logger.error("Poll loop error: %s", e, exc_info=True)
                self.notifier.error(str(e))

            time.sleep(self.poll_interval)

        self._shutdown()

    def _handle_signal(self, signum, frame):
        logger.info("Received signal %d, shutting down...", signum)
        self.running = False

    def _shutdown(self):
        self._save_state()
        stats = self.risk.get_stats()
        self.notifier.daily_summary(stats)
        if self.paper_tracker:
            summary = self.paper_tracker.get_summary()
            self.notifier.paper_summary(summary)
        self.notifier.shutdown("signal")
        logger.info("Copy trader stopped")


def main():
    parser = argparse.ArgumentParser(description="Polymarket Copy Trader")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Detect trades and log without placing orders",
    )
    parser.add_argument(
        "--paper-track",
        action="store_true",
        help="Record all detected trades and track win/loss via market resolution",
    )
    parser.add_argument(
        "--log-level",
        default=os.getenv("LOG_LEVEL", "INFO"),
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)-8s %(name)s — %(message)s",
        datefmt="%H:%M:%S",
    )

    trader = CopyTrader(dry_run=args.dry_run, paper_track=args.paper_track)
    trader.run()


if __name__ == "__main__":
    main()

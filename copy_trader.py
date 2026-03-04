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
            pnl_alert_threshold=self.pnl_alert_threshold,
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

        # Phase 4: Paused wallets (persisted in state.json — init before _load_state)
        self.paused_wallets: set[str] = set()

        # State — per-wallet last seen timestamps
        self.last_seen: dict[str, int] = {w: 0 for w in self.target_wallets}
        self._load_state()

        # Pending orders to cancel after timeout
        self._pending_orders: list[dict] = []  # {order_id, placed_at}
        self.order_timeout = 30  # seconds

        # Phase 1: Filter chain state (in-memory, rebuilds on restart)
        self._recent_trades: dict[str, list[dict]] = {}  # wallet → [{condition_id, side, outcome, ts}]
        self._copy_timestamps: dict[str, list[float]] = {}  # wallet → [timestamps]
        self._seen_markets: set[tuple[str, str, str]] = set()  # (wallet, condition_id, outcome)

        # Phase 3: Conviction sizing cache
        self._wallet_avg_size: dict[str, tuple[float, float]] = {}  # wallet → (avg_size, cached_at)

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

        # Filtering & throttling (Phase 1)
        self.min_copy_size = float(os.getenv("MIN_COPY_SIZE", "50.0"))
        self.max_positions_per_wallet = int(os.getenv("MAX_POSITIONS_PER_WALLET", "10"))
        self.max_copies_per_hour = int(os.getenv("MAX_COPIES_PER_HOUR", "5"))
        self.hedge_window_sec = int(os.getenv("HEDGE_WINDOW_SEC", "300"))

        # Quality filters
        self.min_price_edge = float(os.getenv("MIN_PRICE_EDGE", "0.15"))
        self.max_price_edge = float(os.getenv("MAX_PRICE_EDGE", "0.85"))

        # Risk alerts (Phase 4-5)
        self.pnl_alert_threshold = float(os.getenv("PNL_ALERT_THRESHOLD", "-25.0"))
        self.auto_demote_losses = int(os.getenv("AUTO_DEMOTE_LOSSES", "3"))

        # Wallet name mapping (order matches TARGET_WALLETS)
        raw_names = os.getenv("WALLET_NAMES", "")
        name_list = [n.strip() for n in raw_names.split(",") if n.strip()]
        self.wallet_names: dict[str, str] = {}
        for i, wallet in enumerate(self.target_wallets):
            if i < len(name_list):
                self.wallet_names[wallet] = name_list[i]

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
                # Restore paused wallets
                self.paused_wallets = set(state.get("paused_wallets", []))
                logger.info(
                    "State loaded: wallets=%d, trades_today=%d, paused=%d",
                    len(self.target_wallets),
                    self.risk.trades_today,
                    len(self.paused_wallets),
                )
            except Exception as e:
                logger.warning("Failed to load state: %s", e)

    def _save_state(self):
        state = {
            "last_seen": self.last_seen,
            "daily_pnl": self.risk.daily_pnl,
            "trades_today": self.risk.trades_today,
            "skipped_today": self.risk.skipped_today,
            "paused_wallets": list(self.paused_wallets),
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

    # ── Filter chain (Phase 1) ──────────────────────────────────────────

    def _check_conviction(self, trade: dict) -> bool:
        """Skip dust trades below MIN_COPY_SIZE."""
        target_size = float(trade.get("usdcSize", 0))
        if target_size < self.min_copy_size:
            logger.debug(
                "FILTER dust: $%.2f < $%.2f min", target_size, self.min_copy_size
            )
            return False
        return True

    def _check_hedge(self, trade: dict, wallet: str) -> bool:
        """Detect hedge trades — same condition_id, opposing side/outcome within window."""
        condition_id = trade.get("conditionId", trade.get("condition_id", ""))
        side = trade.get("side", "")
        outcome = trade.get("outcome", "")
        now = time.time()

        recent = self._recent_trades.get(wallet, [])

        for rt in recent:
            if (
                rt["condition_id"] == condition_id
                and rt["outcome"] == outcome
                and rt["side"] != side
                and now - rt["ts"] < self.hedge_window_sec
            ):
                logger.info(
                    "FILTER hedge: %s %s [%s] reverses prior %s within %ds",
                    side, outcome, condition_id[:12], rt["side"], self.hedge_window_sec,
                )
                # Mark prior paper trade as hedged
                if self.paper_tracker:
                    for pt in reversed(self.paper_tracker.trades):
                        if (
                            not pt["resolved"]
                            and pt["wallet"] == wallet
                            and pt["condition_id"] == condition_id
                            and pt["outcome"] == outcome
                            and pt["side"] == rt["side"]
                        ):
                            pt["hedged"] = True
                            break
                return False

        return True

    def _record_recent_trade(self, trade: dict, wallet: str):
        """Track recent trade for hedge detection."""
        condition_id = trade.get("conditionId", trade.get("condition_id", ""))
        entry = {
            "condition_id": condition_id,
            "side": trade.get("side", ""),
            "outcome": trade.get("outcome", ""),
            "ts": time.time(),
        }
        self._recent_trades.setdefault(wallet, []).append(entry)
        # Prune old entries beyond the window
        cutoff = time.time() - self.hedge_window_sec * 2
        self._recent_trades[wallet] = [
            r for r in self._recent_trades[wallet] if r["ts"] > cutoff
        ]

    def _check_frequency(self, wallet: str) -> bool:
        """Enforce MAX_COPIES_PER_HOUR per wallet."""
        now = time.time()
        timestamps = self._copy_timestamps.get(wallet, [])
        # Prune older than 1 hour
        timestamps = [ts for ts in timestamps if now - ts < 3600]
        self._copy_timestamps[wallet] = timestamps

        if len(timestamps) >= self.max_copies_per_hour:
            logger.info(
                "FILTER throttle: %s...%s at %d/%d copies/hr",
                wallet[:6], wallet[-4:], len(timestamps), self.max_copies_per_hour,
            )
            return False
        return True

    def _record_copy_timestamp(self, wallet: str):
        """Record a successful copy timestamp for frequency throttle."""
        self._copy_timestamps.setdefault(wallet, []).append(time.time())

    def _check_wallet_cap(self, wallet: str) -> bool:
        """Enforce MAX_POSITIONS_PER_WALLET."""
        if not self.paper_tracker:
            return True
        open_count = self.paper_tracker.get_open_count_by_wallet(wallet)
        if open_count >= self.max_positions_per_wallet:
            logger.info(
                "FILTER cap: %s...%s has %d/%d open positions",
                wallet[:6], wallet[-4:], open_count, self.max_positions_per_wallet,
            )
            return False
        return True

    def _check_price_edge(self, trade: dict) -> bool:
        """Skip trades at extreme prices where risk/reward is poor."""
        price = float(trade.get("price", 0))
        if price < self.min_price_edge or price > self.max_price_edge:
            logger.info(
                "FILTER price: %.2f outside [%.2f, %.2f]",
                price, self.min_price_edge, self.max_price_edge,
            )
            return False
        return True

    def _check_first_trade_only(self, trade: dict, wallet: str) -> bool:
        """Only copy the first trade per wallet per market+outcome. Skip position-building."""
        condition_id = trade.get("conditionId", trade.get("condition_id", ""))
        outcome = trade.get("outcome", "")
        key = (wallet, condition_id, outcome)
        if key in self._seen_markets:
            logger.info(
                "FILTER repeat: %s already seen for %s...%s",
                condition_id[:12], wallet[:6], wallet[-4:],
            )
            return False
        return True

    def _record_seen_market(self, trade: dict, wallet: str):
        """Mark a market+outcome as seen for this wallet."""
        condition_id = trade.get("conditionId", trade.get("condition_id", ""))
        outcome = trade.get("outcome", "")
        self._seen_markets.add((wallet, condition_id, outcome))

    # ── Conviction sizing (Phase 3) ──────────────────────────────────────

    def _get_wallet_avg_size(self, wallet: str) -> float:
        """Fetch average trade size for a wallet. Cached 1 hour."""
        cached = self._wallet_avg_size.get(wallet)
        if cached:
            avg, cached_at = cached
            if time.time() - cached_at < 3600:
                return avg

        try:
            resp = requests.get(
                ACTIVITY_URL,
                params={
                    "user": wallet,
                    "type": "TRADE",
                    "limit": 100,
                    "sortBy": "TIMESTAMP",
                    "sortDirection": "DESC",
                },
                timeout=10,
            )
            resp.raise_for_status()
            trades = resp.json()
            sizes = [float(t.get("usdcSize", 0)) for t in trades if float(t.get("usdcSize", 0)) > 0]
            avg = sum(sizes) / len(sizes) if sizes else self.fixed_usdc_size
        except Exception as e:
            logger.warning("Failed to fetch avg size for %s...%s: %s", wallet[:6], wallet[-4:], e)
            avg = self.fixed_usdc_size

        self._wallet_avg_size[wallet] = (avg, time.time())
        logger.debug("Wallet %s...%s avg size: $%.2f", wallet[:6], wallet[-4:], avg)
        return avg

    def _calculate_size(self, trade: dict, wallet: str) -> float:
        """Calculate our order size based on sizing mode."""
        if self.sizing_mode == "conviction":
            target_size = float(trade.get("usdcSize", 0))
            avg_size = self._get_wallet_avg_size(wallet)
            conviction_mult = min(target_size / avg_size, 3.0) if avg_size > 0 else 1.0
            size = self.fixed_usdc_size * conviction_mult
        elif self.sizing_mode == "multiplier":
            target_size = trade.get("usdcSize", 0)
            size = target_size * self.position_multiplier
        else:
            size = self.fixed_usdc_size
        return self.risk.cap_size(size)

    # ── Wallet control (Phase 4) ────────────────────────────────────────

    def _resolve_wallet_name(self, name: str) -> str | None:
        """Match a wallet by name or partial address. Returns full wallet address or None."""
        name_lower = name.lower().strip()
        if name_lower == "all":
            return "all"
        # Check by name
        for wallet, wname in self.wallet_names.items():
            if wname.lower() == name_lower:
                return wallet
        # Check by partial address
        for wallet in self.target_wallets:
            if name_lower in wallet:
                return wallet
        return None

    def _check_auto_demote(self):
        """Auto-pause wallets that hit consecutive loss threshold."""
        if not self.paper_tracker:
            return
        for wallet, stats in self.paper_tracker.wallet_stats.items():
            consec = stats.get("consecutive_losses", 0)
            if consec >= self.auto_demote_losses and wallet not in self.paused_wallets:
                self.paused_wallets.add(wallet)
                wallet_name = self.wallet_names.get(wallet, f"{wallet[:6]}..{wallet[-4:]}")
                logger.warning("Auto-paused %s after %d consecutive losses", wallet_name, consec)
                self.notifier.auto_demote(wallet_name, consec)
                self._save_state()

    def _process_trade(self, trade: dict, wallet: str):
        """Process a single detected trade — filter chain, exit detection, execute, notify."""
        side = trade.get("side", "")
        price = float(trade.get("price", 0))
        token_id = trade.get("asset", "")
        title = trade.get("title", "Unknown")
        outcome = trade.get("outcome", "")
        target_size = float(trade.get("usdcSize", 0))
        condition_id = trade.get("conditionId", trade.get("condition_id", ""))
        wallet_tag = f"{wallet[:6]}..{wallet[-4:]}"
        wallet_name = self.wallet_names.get(wallet, wallet_tag)

        logger.info(
            "[%s] New trade: %s $%.2f @ %.4f [%s — %s]",
            wallet_tag,
            side,
            target_size,
            price,
            title,
            outcome,
        )

        # ── Phase 2: Exit detection (before filters — always check) ──
        if self.paper_tracker:
            match = self.paper_tracker.find_matching_open_trade(
                wallet, condition_id, outcome, side
            )
            if match:
                pnl = self.paper_tracker.resolve_early_exit(match, price)
                self.notifier.exit_detected(match, price, pnl, wallet_name)
                self._record_recent_trade(trade, wallet)
                return

        # ── Filter chain (cheapest first, quality over quantity) ──

        # Mark market as seen for first-trade-only (even if this trade is dust)
        self._record_seen_market(trade, wallet)

        # 1. Conviction filter — skip dust trades
        if not self._check_conviction(trade):
            return

        # 2. Price edge filter — skip extreme odds
        if not self._check_price_edge(trade):
            return

        # 3. First-trade-only — skip position-building repeats
        if not self._check_first_trade_only(trade, wallet):
            # Still aggregate into existing paper position
            if self.paper_tracker:
                self.paper_tracker.record_trade(trade, wallet)
            return

        # 4. Hedge detection
        if not self._check_hedge(trade, wallet):
            return

        # 5. Frequency throttle
        if not self._check_frequency(wallet):
            if self.paper_tracker:
                self.paper_tracker.record_trade(trade, wallet)
            return

        # 6. Wallet position cap
        if not self._check_wallet_cap(wallet):
            if self.paper_tracker:
                self.paper_tracker.record_trade(trade, wallet)
            return

        # All filters passed — record trade
        self._record_recent_trade(trade, wallet)

        # Paper track trades that pass all filters
        if self.paper_tracker:
            self.paper_tracker.record_trade(trade, wallet)

        # Record copy timestamp for frequency throttle
        self._record_copy_timestamp(wallet)

        # In paper-track-only mode, skip copy execution entirely
        if self.paper_track and self.dry_run:
            return

        our_size = self._calculate_size(trade, wallet)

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

    def _handle_commands(self):
        """Poll and respond to Telegram commands."""
        commands = self.notifier.poll_commands()
        for cmd, args in commands:
            if cmd == "/stats":
                if self.paper_tracker:
                    summary = self.paper_tracker.get_summary()
                    self.notifier.send_stats(summary, self.wallet_names)
                else:
                    self.notifier.error("Paper tracking not enabled")
            elif cmd == "/wallets":
                mode = "DRY RUN" if self.dry_run else "LIVE"
                if self.paper_track:
                    mode += " + PAPER TRACK"
                self.notifier.send_wallets(
                    self.target_wallets, self.wallet_names, mode, self.paused_wallets
                )
            elif cmd == "/today":
                if self.paper_tracker:
                    today_trades = self.paper_tracker.get_today_trades()
                    self.notifier.send_today(today_trades, self.wallet_names)
                else:
                    self.notifier.error("Paper tracking not enabled")
            elif cmd == "/pause":
                if not args:
                    self.notifier.error("Usage: /pause <wallet_name|all>")
                    continue
                if args.strip().lower() == "all":
                    self.paused_wallets = set(self.target_wallets)
                    self._save_state()
                    self.notifier.wallet_paused("ALL wallets")
                else:
                    wallet = self._resolve_wallet_name(args)
                    if wallet:
                        self.paused_wallets.add(wallet)
                        self._save_state()
                        name = self.wallet_names.get(wallet, f"{wallet[:6]}..{wallet[-4:]}")
                        self.notifier.wallet_paused(name)
                    else:
                        self.notifier.error(f"Unknown wallet: {args}")
            elif cmd == "/resume":
                if not args:
                    self.notifier.error("Usage: /resume <wallet_name|all>")
                    continue
                if args.strip().lower() == "all":
                    self.paused_wallets.clear()
                    # Reset consecutive losses on resume
                    if self.paper_tracker:
                        for stats in self.paper_tracker.wallet_stats.values():
                            stats["consecutive_losses"] = 0
                    self._save_state()
                    self.notifier.wallet_resumed("ALL wallets")
                else:
                    wallet = self._resolve_wallet_name(args)
                    if wallet:
                        self.paused_wallets.discard(wallet)
                        # Reset consecutive losses on resume
                        if self.paper_tracker and wallet in self.paper_tracker.wallet_stats:
                            self.paper_tracker.wallet_stats[wallet]["consecutive_losses"] = 0
                        self._save_state()
                        name = self.wallet_names.get(wallet, f"{wallet[:6]}..{wallet[-4:]}")
                        self.notifier.wallet_resumed(name)
                    else:
                        self.notifier.error(f"Unknown wallet: {args}")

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
        if self.sizing_mode == "conviction":
            sizing_desc = f"${self.fixed_usdc_size:.0f} conviction (1-3x)"
        elif self.sizing_mode == "multiplier":
            sizing_desc = f"{self.position_multiplier}x multiplier"
        else:
            sizing_desc = f"${self.fixed_usdc_size:.0f} fixed"
        wallet_list = "\n".join(
            f"  {w[:10]}...{w[-6:]}" for w in self.target_wallets
        )
        paused_count = len(self.paused_wallets)
        paused_str = f" ({paused_count} paused)" if paused_count else ""
        config_summary = (
            f"Mode: {mode}\n"
            f"Targets ({len(self.target_wallets)}{paused_str}):\n{wallet_list}\n"
            f"Sizing: {sizing_desc}\n"
            f"Poll: {self.poll_interval}s\n"
            f"Limits: ${self.max_daily_loss:.0f} daily / ${self.max_trade_size:.0f} trade / {self.max_open_positions} positions\n"
            f"Filters: min ${self.min_copy_size:.0f} / {self.min_price_edge:.2f}-{self.max_price_edge:.2f} price / first-only / {self.max_positions_per_wallet} pos/wallet / {self.max_copies_per_hour}/hr"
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
                        # Always update last_seen (even if paused — prevents flood on resume)
                        for trade in new_trades:
                            ts = trade.get("timestamp", 0)
                            if ts > self.last_seen.get(wallet, 0):
                                self.last_seen[wallet] = ts

                        # Skip processing if wallet is paused
                        if wallet in self.paused_wallets:
                            logger.debug(
                                "Skipping %d trade(s) from paused wallet %s...%s",
                                len(new_trades), wallet[:6], wallet[-4:],
                            )
                            continue

                        logger.info(
                            "Detected %d new trade(s) from %s...%s",
                            len(new_trades),
                            wallet[:6],
                            wallet[-4:],
                        )
                        for trade in new_trades:
                            self._process_trade(trade, wallet)

                if any_new:
                    self._save_state()

                self._cancel_stale_orders()
                self._handle_commands()

                # Check paper trade resolutions
                if self.paper_tracker:
                    resolved = self.paper_tracker.check_resolutions()
                    if resolved:
                        self.notifier.paper_resolutions_batch(resolved)
                        # Check auto-demotion after resolutions
                        self._check_auto_demote()

                    # Check P/L threshold against paper tracker (not risk_manager)
                    paper_pnl = sum(
                        s.get("total_pnl", 0)
                        for s in self.paper_tracker.wallet_stats.values()
                    )
                    if self.risk.check_pnl_threshold(paper_pnl):
                        self.notifier.pnl_warning(paper_pnl, self.pnl_alert_threshold)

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

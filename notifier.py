"""Telegram notification module for copy trader alerts."""

import logging
import requests
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"
TELEGRAM_UPDATES_API = "https://api.telegram.org/bot{token}/getUpdates"


class Notifier:
    def __init__(self, bot_token: str, chat_id: str):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.enabled = bool(bot_token and chat_id)
        self._last_update_id = 0
        if not self.enabled:
            logger.warning("Telegram not configured — notifications disabled")

    def _send(self, text: str):
        if not self.enabled:
            return
        try:
            resp = requests.post(
                TELEGRAM_API.format(token=self.bot_token),
                json={
                    "chat_id": self.chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=10,
            )
            if resp.status_code != 200:
                logger.error("Telegram send failed: %s", resp.text)
        except Exception as e:
            logger.error("Telegram error: %s", e)

    def copy_entry(self, trade: dict, our_size: float, order_response: dict):
        side_emoji = "\U0001f7e2" if trade["side"] == "BUY" else "\U0001f534"
        text = (
            f"{side_emoji} <b>COPY {trade['side']}</b>\n"
            f"Market: {trade.get('title', 'N/A')}\n"
            f"Outcome: {trade.get('outcome', 'N/A')}\n"
            f"Target: ${trade.get('usdcSize', 0):.2f} @ {trade.get('price', 0):.4f}\n"
            f"Us: ${our_size:.2f}\n"
            f"Order: {order_response.get('orderID', 'N/A')}"
        )
        self._send(text)

    def copy_skip(self, trade: dict, reason: str):
        text = (
            f"\u26a0\ufe0f <b>SKIP</b>: {reason}\n"
            f"Market: {trade.get('title', 'N/A')}\n"
            f"Side: {trade.get('side', 'N/A')} @ {trade.get('price', 0):.4f}\n"
            f"Size: ${trade.get('usdcSize', 0):.2f}"
        )
        self._send(text)

    def error(self, message: str):
        self._send(f"\u274c <b>ERROR</b>: {message}")

    def startup(self, config_summary: str):
        self._send(
            f"\U0001f680 <b>Copy Trader Started</b>\n"
            f"{config_summary}"
        )

    def shutdown(self, reason: str = "manual"):
        self._send(f"\U0001f6d1 <b>Copy Trader Stopped</b> ({reason})")

    def daily_summary(self, stats: dict):
        text = (
            f"\U0001f4ca <b>Daily Summary</b>\n"
            f"Trades copied: {stats.get('trades_today', 0)}\n"
            f"Skipped: {stats.get('skipped_today', 0)}\n"
            f"P/L: ${stats.get('daily_pnl', 0):.2f}\n"
            f"Open positions: {stats.get('open_positions', 0)}"
        )
        self._send(text)

    def paper_resolutions_batch(self, resolved_trades: list[dict]):
        """Send a single batched message for all trades resolved in this cycle."""
        if not resolved_trades:
            return

        wins = [t for t in resolved_trades if t.get("won")]
        losses = [t for t in resolved_trades if not t.get("won")]
        total_pnl = sum(t.get("pnl", 0) for t in resolved_trades)
        pnl_emoji = "\U0001f7e2" if total_pnl >= 0 else "\U0001f534"

        lines = [
            f"{pnl_emoji} <b>PAPER RESOLVED</b> — {len(wins)}W/{len(losses)}L (${total_pnl:+.2f})",
        ]

        # Group by market title for compact display
        by_market: dict[str, list] = {}
        for t in resolved_trades:
            by_market.setdefault(t["title"], []).append(t)

        for market, trades in by_market.items():
            m_pnl = sum(t.get("pnl", 0) for t in trades)
            m_wins = sum(1 for t in trades if t.get("won"))
            m_losses = len(trades) - m_wins
            lines.append(f"\n<b>{market}</b>")
            lines.append(f"  {m_wins}W/{m_losses}L ${m_pnl:+.2f}")

        self._send("\n".join(lines))

    # ── Command polling ─────────────────────────────────────────────────

    def poll_commands(self) -> list[tuple[str, str]]:
        """Poll Telegram for new commands. Returns list of (command, args) tuples."""
        if not self.enabled:
            return []
        try:
            resp = requests.get(
                TELEGRAM_UPDATES_API.format(token=self.bot_token),
                params={"offset": self._last_update_id + 1, "timeout": 0},
                timeout=5,
            )
            if resp.status_code != 200:
                return []
            data = resp.json()
            if not data.get("ok"):
                return []

            commands = []
            for update in data.get("result", []):
                self._last_update_id = update["update_id"]
                msg = update.get("message", {})
                text = msg.get("text", "").strip()
                chat_id = str(msg.get("chat", {}).get("id", ""))
                if chat_id == self.chat_id and text.startswith("/"):
                    parts = text.split(maxsplit=1)
                    cmd = parts[0].lower()
                    args = parts[1] if len(parts) > 1 else ""
                    commands.append((cmd, args))
            return commands
        except Exception as e:
            logger.debug("Telegram poll error: %s", e)
            return []

    # ── Command responses ───────────────────────────────────────────────

    def send_stats(self, summary: dict, wallet_names: dict):
        """Respond to /stats — overall P/L, win rate, per-wallet breakdown."""
        pnl = summary.get("total_pnl", 0)
        pnl_icon = "\U0001f7e2" if pnl >= 0 else "\U0001f534"
        wr = summary.get("win_rate", 0) * 100

        lines = [
            f"\U0001f4ca <b>PAPER STATS</b>",
            f"Trades: {summary.get('total_trades', 0)} ({summary.get('resolved', 0)} resolved, {summary.get('unresolved', 0)} pending)",
            f"Record: {summary.get('wins', 0)}W / {summary.get('losses', 0)}L ({wr:.1f}%)",
            f"{pnl_icon} P/L: ${pnl:+.2f}",
            "",
            "<b>Per Wallet:</b>",
        ]

        wallets = summary.get("wallets", {})
        for wallet, stats in wallets.items():
            name = wallet_names.get(wallet, f"{wallet[:6]}..{wallet[-4:]}")
            w_wr = stats.get("win_rate", 0) * 100
            w_pnl = stats.get("total_pnl", 0)
            w_icon = "\U0001f7e2" if w_pnl >= 0 else "\U0001f534"
            lines.append(
                f"{w_icon} <b>{name}</b>: {stats.get('wins', 0)}W/{stats.get('losses', 0)}L "
                f"({w_wr:.0f}%) ${w_pnl:+.2f}"
            )

        if not wallets:
            lines.append("  No resolved trades yet")

        self._send("\n".join(lines))

    def send_wallets(self, wallets: list[str], wallet_names: dict, mode: str,
                     paused_wallets: set | None = None):
        """Respond to /wallets — show tracked wallets."""
        paused = paused_wallets or set()
        lines = [
            f"\U0001f465 <b>TRACKED WALLETS</b> ({len(wallets)})",
            "",
        ]

        for i, w in enumerate(wallets, 1):
            name = wallet_names.get(w, "unknown")
            tag = f"{w[:6]}...{w[-4:]}"
            status = " [PAUSED]" if w in paused else ""
            lines.append(f"{i}. <b>{name}</b>{status} — <code>{tag}</code>")

        lines.append(f"\nMode: {mode}")
        self._send("\n".join(lines))

    def send_today(self, today_trades: list[dict], wallet_names: dict):
        """Respond to /today — today's trades and P/L."""
        now = datetime.now(timezone.utc)
        date_str = now.strftime("%b %d")

        if not today_trades:
            self._send(f"\U0001f4c5 <b>TODAY ({date_str})</b>\nNo trades detected yet")
            return

        resolved = [t for t in today_trades if t.get("resolved")]
        pending = [t for t in today_trades if not t.get("resolved")]
        total_pnl = sum(t.get("pnl", 0) for t in resolved)
        wins = sum(1 for t in resolved if t.get("won"))
        losses = len(resolved) - wins

        pnl_str = f"${total_pnl:+.2f}" if resolved else "—"
        record_str = f"{wins}W/{losses}L" if resolved else "—"

        lines = [
            f"\U0001f4c5 <b>TODAY ({date_str})</b>",
            f"Trades: {len(today_trades)} | Resolved: {record_str} | P/L: {pnl_str}",
            "",
        ]

        for t in today_trades:
            ts = t.get("timestamp", 0)
            if ts > 1e12:
                ts /= 1000
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
            time_str = dt.strftime("%H:%M")

            wallet = t.get("wallet", "")
            name = wallet_names.get(wallet, f"{wallet[:6]}..{wallet[-4:]}")
            title = (t.get("title", "?"))[:50]
            outcome = t.get("outcome", "")

            if t.get("resolved"):
                result = "WIN" if t.get("won") else "LOSS"
                r_icon = "\U0001f7e2" if t.get("won") else "\U0001f534"
                pnl = t.get("pnl", 0)
                status = f"{r_icon} {result} ${pnl:+.2f}"
            else:
                status = "\u23f3 pending"

            lines.append(
                f"{time_str} {t.get('side', '?')} ${t.get('usdc_size', 0):.0f} @ {t.get('price', 0):.2f}"
            )
            lines.append(f"  {title} [{outcome}]")
            lines.append(f"  {name} — {status}")

        self._send("\n".join(lines))

    def paper_summary(self, summary: dict):
        pnl = summary.get("total_pnl", 0)
        pnl_emoji = "\U0001f7e2" if pnl >= 0 else "\U0001f534"
        wr = summary.get("win_rate", 0) * 100

        lines = [
            f"\U0001f4cb <b>Paper Tracking Summary</b>",
            f"Trades: {summary.get('total_trades', 0)} ({summary.get('resolved', 0)} resolved, {summary.get('unresolved', 0)} pending)",
            f"Record: {summary.get('wins', 0)}W / {summary.get('losses', 0)}L ({wr:.1f}%)",
            f"{pnl_emoji} P/L: ${pnl:+.2f}",
            "",
        ]

        wallets = summary.get("wallets", {})
        for wallet, stats in wallets.items():
            tag = f"{wallet[:6]}..{wallet[-4:]}"
            w_wr = stats.get("win_rate", 0) * 100
            w_pnl = stats.get("total_pnl", 0)
            lines.append(
                f"<b>{tag}</b>: {stats.get('wins', 0)}W/{stats.get('losses', 0)}L "
                f"({w_wr:.0f}%) ${w_pnl:+.2f}"
            )

        self._send("\n".join(lines))

    # ── New alerts (Phase 2-5) ───────────────────────────────────────────

    def exit_detected(self, trade: dict, exit_price: float, pnl: float, wallet_name: str):
        """Alert when a wallet exits a position (sell matches prior buy)."""
        pnl_icon = "\U0001f7e2" if pnl >= 0 else "\U0001f534"
        text = (
            f"\U0001f6aa <b>EXIT DETECTED</b>\n"
            f"Wallet: {wallet_name}\n"
            f"Market: {trade.get('title', 'N/A')}\n"
            f"Outcome: {trade.get('outcome', 'N/A')}\n"
            f"Entry: {trade.get('side', '?')} @ {trade.get('price', 0):.4f}\n"
            f"Exit: @ {exit_price:.4f}\n"
            f"{pnl_icon} P/L: ${pnl:+.2f}"
        )
        self._send(text)

    def auto_demote(self, wallet_name: str, consecutive_losses: int):
        """Alert when a wallet is auto-paused due to consecutive losses."""
        self._send(
            f"\U0001f6a8 <b>AUTO-PAUSED</b>: {wallet_name}\n"
            f"{consecutive_losses} consecutive losses\n"
            f"Use /resume {wallet_name} to re-enable"
        )

    def pnl_warning(self, daily_pnl: float, threshold: float):
        """Alert when daily P/L crosses the warning threshold."""
        self._send(
            f"\u26a0\ufe0f <b>P/L WARNING</b>\n"
            f"Daily P/L: ${daily_pnl:+.2f}\n"
            f"Threshold: ${threshold:.2f}"
        )

    def wallet_paused(self, wallet_name: str):
        """Confirm wallet has been paused."""
        self._send(f"\u23f8\ufe0f <b>PAUSED</b>: {wallet_name}")

    def wallet_resumed(self, wallet_name: str):
        """Confirm wallet has been resumed."""
        self._send(f"\u25b6\ufe0f <b>RESUMED</b>: {wallet_name}")

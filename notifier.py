"""Telegram notification module for copy trader alerts."""

import logging
import requests
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"


class Notifier:
    def __init__(self, bot_token: str, chat_id: str):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.enabled = bool(bot_token and chat_id)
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

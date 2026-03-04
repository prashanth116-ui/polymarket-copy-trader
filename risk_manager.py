"""Risk management for copy trading — position limits, daily loss caps, trade sizing."""

import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)


class RiskManager:
    def __init__(
        self,
        max_daily_loss: float = 50.0,
        max_trade_size: float = 25.0,
        max_open_positions: int = 20,
        pnl_alert_threshold: float = -25.0,
    ):
        self.max_daily_loss = max_daily_loss
        self.max_trade_size = max_trade_size
        self.max_open_positions = max_open_positions
        self.pnl_alert_threshold = pnl_alert_threshold

        # Daily counters (reset at UTC midnight)
        self.daily_pnl = 0.0
        self.trades_today = 0
        self.skipped_today = 0
        self.open_positions = 0
        self._last_reset_date = datetime.now(timezone.utc).date()
        self._pnl_alert_fired = False

    def _check_daily_reset(self):
        today = datetime.now(timezone.utc).date()
        if today != self._last_reset_date:
            logger.info(
                "Daily reset: trades=%d, pnl=$%.2f",
                self.trades_today,
                self.daily_pnl,
            )
            self.daily_pnl = 0.0
            self.trades_today = 0
            self.skipped_today = 0
            self._pnl_alert_fired = False
            self._last_reset_date = today

    def check_trade(self, usdc_size: float) -> tuple[bool, str]:
        """Check if a trade is allowed. Returns (allowed, reason)."""
        self._check_daily_reset()

        if self.daily_pnl <= -self.max_daily_loss:
            return False, f"Daily loss limit hit (${self.daily_pnl:.2f})"

        if usdc_size > self.max_trade_size:
            return False, f"Trade size ${usdc_size:.2f} exceeds max ${self.max_trade_size:.2f}"

        if self.open_positions >= self.max_open_positions:
            return False, f"Max open positions ({self.max_open_positions}) reached"

        return True, ""

    def cap_size(self, usdc_size: float) -> float:
        """Cap trade size to max allowed."""
        return min(usdc_size, self.max_trade_size)

    def record_entry(self, usdc_size: float):
        self._check_daily_reset()
        self.trades_today += 1
        self.open_positions += 1
        logger.info(
            "Entry recorded: trades=%d, open=%d",
            self.trades_today,
            self.open_positions,
        )

    def record_exit(self, pnl: float):
        self._check_daily_reset()
        self.daily_pnl += pnl
        self.open_positions = max(0, self.open_positions - 1)
        logger.info(
            "Exit recorded: pnl=$%.2f, daily=$%.2f, open=%d",
            pnl,
            self.daily_pnl,
            self.open_positions,
        )

    def record_skip(self):
        self._check_daily_reset()
        self.skipped_today += 1

    def check_pnl_threshold(self, pnl: float | None = None) -> bool:
        """Check if P/L has crossed the warning threshold. Returns True once per day.

        Args:
            pnl: External P/L value to check (e.g. from paper tracker).
                 Falls back to self.daily_pnl if not provided.
        """
        self._check_daily_reset()
        check_value = pnl if pnl is not None else self.daily_pnl
        if not self._pnl_alert_fired and check_value <= self.pnl_alert_threshold:
            self._pnl_alert_fired = True
            return True
        return False

    def get_stats(self) -> dict:
        self._check_daily_reset()
        return {
            "daily_pnl": self.daily_pnl,
            "trades_today": self.trades_today,
            "skipped_today": self.skipped_today,
            "open_positions": self.open_positions,
        }

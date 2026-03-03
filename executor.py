"""Order execution via Polymarket CLOB client."""

import logging
import time

from py_clob_client.client import ClobClient
from py_clob_client.clob_types import OrderArgs, OrderType
from py_clob_client.order_builder.constants import BUY, SELL
from py_clob_client.constants import POLYGON

logger = logging.getLogger(__name__)

CLOB_HOST = "https://clob.polymarket.com"
MAX_RETRIES = 2
SLIPPAGE_THRESHOLD = 0.05  # 5%


class Executor:
    def __init__(self, private_key: str, funder: str | None = None):
        self.client = ClobClient(
            host=CLOB_HOST,
            key=private_key,
            chain_id=POLYGON,
            funder=funder,
        )
        # Derive API credentials
        creds = self.client.create_or_derive_api_creds()
        self.client.set_api_creds(creds)
        logger.info("CLOB client initialized, API creds derived")

    def check_connection(self) -> bool:
        try:
            resp = self.client.get_ok()
            return resp == "OK"
        except Exception as e:
            logger.error("CLOB connection check failed: %s", e)
            return False

    def get_midpoint(self, token_id: str) -> float | None:
        try:
            mid = self.client.get_midpoint(token_id)
            return float(mid)
        except Exception as e:
            logger.error("Failed to get midpoint for %s: %s", token_id[:20], e)
            return None

    def place_order(
        self,
        token_id: str,
        price: float,
        size: float,
        side: str,
        dry_run: bool = False,
    ) -> dict | None:
        """Place a GTC limit order. Returns order response or None on failure.

        Args:
            token_id: The CLOB token ID
            price: Limit price (0-1 probability)
            size: Size in USDC
            side: "BUY" or "SELL"
            dry_run: If True, log but don't actually place
        """
        order_side = BUY if side == "BUY" else SELL

        # Check slippage against current midpoint
        midpoint = self.get_midpoint(token_id)
        if midpoint is not None:
            slippage = abs(price - midpoint) / max(midpoint, 0.01)
            if slippage > SLIPPAGE_THRESHOLD:
                logger.warning(
                    "Slippage %.1f%% > %.1f%% (target=%.4f, mid=%.4f) — using midpoint",
                    slippage * 100,
                    SLIPPAGE_THRESHOLD * 100,
                    price,
                    midpoint,
                )
                price = midpoint

        if dry_run:
            logger.info(
                "[DRY RUN] Would place %s %s $%.2f @ %.4f (token=%s...)",
                side,
                "order",
                size,
                price,
                token_id[:20],
            )
            return {"orderID": "dry-run", "status": "dry-run"}

        for attempt in range(MAX_RETRIES + 1):
            try:
                order_args = OrderArgs(
                    token_id=token_id,
                    price=price,
                    size=size,
                    side=order_side,
                )
                signed = self.client.create_order(order_args)
                response = self.client.post_order(signed, OrderType.GTC)
                logger.info(
                    "Order placed: %s $%.2f @ %.4f — %s",
                    side,
                    size,
                    price,
                    response,
                )
                return response
            except Exception as e:
                logger.error(
                    "Order failed (attempt %d/%d): %s",
                    attempt + 1,
                    MAX_RETRIES + 1,
                    e,
                )
                if attempt < MAX_RETRIES:
                    time.sleep(2 ** attempt)

        return None

    def cancel_order(self, order_id: str) -> bool:
        try:
            self.client.cancel(order_id)
            logger.info("Order cancelled: %s", order_id)
            return True
        except Exception as e:
            logger.error("Cancel failed for %s: %s", order_id, e)
            return False

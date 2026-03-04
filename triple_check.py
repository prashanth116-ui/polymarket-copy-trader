"""Triple-check wallet verification before committing to copy trading."""
import requests
import time
import json
from datetime import datetime

WALLETS = [
    ('gatorr', '0x93abbc022ce98d6f45d4444b594791cc4b7a9723'),
    ('jtwyslljy', '0x9cb990f1862568a63d8601efeebe0304225c32f2'),
    ('therighteousdog', '0x3fd9a838ded6eb832baab3ccbcb5e934e3871ef0'),
]


def sf(v):
    try:
        return float(v or 0)
    except (ValueError, TypeError):
        return 0.0


def run():
    for name, addr in WALLETS:
        print("=" * 90)
        print(f"WALLET: {name}")
        print(f"ADDRESS: {addr}")
        print("=" * 90)

        # ── 1. Activity ─────────────────────────────────────────────────
        print("\n[1] ACTIVITY CHECK")
        r = requests.get(
            "https://data-api.polymarket.com/activity",
            params={"user": addr, "type": "TRADE", "limit": 500,
                    "sortBy": "TIMESTAMP", "sortDirection": "DESC"},
            timeout=15,
        )
        trades = r.json() if r.status_code == 200 else []
        print(f"  Total trades (last 500): {len(trades)}")

        buys = sells = 0
        sizes = []
        timestamps = []
        trade_titles = set()

        for t in trades:
            if t.get("side") == "BUY":
                buys += 1
            elif t.get("side") == "SELL":
                sells += 1
            sz = sf(t.get("usdcSize"))
            if sz > 0:
                sizes.append(sz)
            ts = t.get("timestamp")
            if ts:
                timestamps.append(ts)
            title = t.get("title", "")
            if title:
                trade_titles.add(title)

        if timestamps:
            oldest = min(timestamps)
            newest = max(timestamps)
            if oldest > 1e12:
                oldest /= 1000
            if newest > 1e12:
                newest /= 1000
            print(f"  Oldest trade: {datetime.fromtimestamp(oldest).strftime('%Y-%m-%d %H:%M')}")
            print(f"  Newest trade: {datetime.fromtimestamp(newest).strftime('%Y-%m-%d %H:%M')}")
            span = (newest - oldest) / 86400
            print(f"  Span: {span:.1f} days")
            if span > 0:
                print(f"  Trades/day: {len(trades) / span:.1f}")

        print(f"  Buys: {buys} | Sells: {sells}")

        if sizes:
            sizes.sort()
            print(f"  Size - Min: ${min(sizes):,.2f} | Med: ${sizes[len(sizes)//2]:,.2f} | "
                  f"Mean: ${sum(sizes)/len(sizes):,.2f} | Max: ${max(sizes):,.2f}")
            print(f"  Total volume (last 500): ${sum(sizes):,.2f}")
            under10 = sum(1 for s in sizes if s < 10)
            under100 = sum(1 for s in sizes if 10 <= s < 100)
            under1k = sum(1 for s in sizes if 100 <= s < 1000)
            over1k = sum(1 for s in sizes if s >= 1000)
            print(f"  Size buckets: <$10: {under10} | $10-100: {under100} | $100-1k: {under1k} | >$1k: {over1k}")

        print(f"  Unique markets traded: {len(trade_titles)}")

        if trades:
            print("  Last 5 trades:")
            for t in trades[:5]:
                ts = t.get("timestamp", 0)
                if ts > 1e12:
                    ts /= 1000
                dt = datetime.fromtimestamp(ts).strftime("%m/%d %H:%M") if ts else "?"
                title = (t.get("title") or "?")[:55]
                outcome = t.get("outcome", "")
                print(f"    {dt} | {t.get('side','?')} ${sf(t.get('usdcSize')):,.2f} @ "
                      f"{sf(t.get('price')):.4f} | {title} [{outcome}]")

        time.sleep(1)

        # ── 2. Positions ────────────────────────────────────────────────
        print("\n[2] POSITIONS CHECK")
        r = requests.get(
            "https://data-api.polymarket.com/positions",
            params={"user": addr, "limit": 500},
            timeout=15,
        )
        positions = r.json() if r.status_code == 200 else []
        print(f"  Total positions: {len(positions)}")

        total_pnl = 0
        wr = 0
        max_lose_streak = 0
        max_win_streak = 0
        top3_pct = 0
        max_dd = 0
        pf = 0
        rr = 0

        if positions:
            pnls = [sf(p.get("cashPnl")) for p in positions]
            wins = [x for x in pnls if x > 0]
            losses_list = [x for x in pnls if x < 0]
            zeros = [x for x in pnls if x == 0]
            total_pnl = sum(pnls)
            wr = len(wins) / max(len(wins) + len(losses_list), 1) * 100
            gross_w = sum(wins)
            gross_l = abs(sum(losses_list))
            avg_w = gross_w / len(wins) if wins else 0
            avg_l = gross_l / len(losses_list) if losses_list else 0.01
            pf = gross_w / max(gross_l, 0.01)
            rr = avg_w / max(avg_l, 0.01)

            cum = peak = max_dd = 0
            for p in pnls:
                cum += p
                peak = max(peak, cum)
                max_dd = max(max_dd, peak - cum)

            streak = w_streak = max_lose_streak = max_win_streak = 0
            for p in pnls:
                if p < 0:
                    streak += 1
                    max_lose_streak = max(max_lose_streak, streak)
                    w_streak = 0
                elif p > 0:
                    w_streak += 1
                    max_win_streak = max(max_win_streak, w_streak)
                    streak = 0
                else:
                    streak = 0
                    w_streak = 0

            sorted_pnl = sorted(pnls, reverse=True)
            top3 = sum(sorted_pnl[:3])
            top3_pct = top3 / max(total_pnl, 0.01) * 100 if total_pnl > 0 else 999

            resolved = sum(1 for p in positions
                          if p.get("redeemable") or p.get("mergeable")
                          or sf(p.get("currentValue")) == 0)

            print(f"  Resolved: {resolved} | Open: {len(positions) - resolved}")
            print(f"  Wins: {len(wins)} | Losses: {len(losses_list)} | Zero: {len(zeros)}")
            print(f"  Win Rate: {wr:.1f}%")
            print(f"  Total P/L: ${total_pnl:,.2f}")
            print(f"  Gross Wins: ${gross_w:,.2f} | Gross Losses: ${gross_l:,.2f}")
            print(f"  Avg Win: ${avg_w:,.2f} | Avg Loss: ${avg_l:,.2f}")
            print(f"  R:R: {rr:.2f} | Profit Factor: {pf:.2f}")
            print(f"  Max Win: ${max(pnls):,.2f} | Max Loss: ${min(pnls):,.2f}")
            pnl_dd = total_pnl / max(max_dd, 0.01)
            print(f"  Max Drawdown: ${max_dd:,.2f} | P/L:DD: {pnl_dd:.1f}x")
            print(f"  Max Win Streak: {max_win_streak} | Max Lose Streak: {max_lose_streak}")
            print(f"  Top 3 trades = {top3_pct:.1f}% of total P/L")

            pos_with_pnl = [(sf(p.get("cashPnl")), p) for p in positions]
            pos_with_pnl.sort(key=lambda x: -x[0])
            print("  Top 3 winners:")
            for pnl_val, p in pos_with_pnl[:3]:
                title = (p.get("title") or "?")[:65]
                outcome = p.get("outcome", "")
                print(f"    ${pnl_val:+,.2f} | {title} [{outcome}]")
            print("  Worst 3 losers:")
            for pnl_val, p in pos_with_pnl[-3:]:
                title = (p.get("title") or "?")[:65]
                outcome = p.get("outcome", "")
                print(f"    ${pnl_val:+,.2f} | {title} [{outcome}]")

        time.sleep(1)

        # ── 3. Polymarket profile page ──────────────────────────────────
        print("\n[3] PROFILE CHECK")
        r = requests.get(
            f"https://data-api.polymarket.com/profile",
            params={"user": addr},
            timeout=10,
        )
        if r.status_code == 200:
            data = r.json()
            if data:
                print(f"  Profile data: {json.dumps(data, indent=2)[:500]}")
            else:
                print("  Profile: empty response")
        else:
            print(f"  Profile: HTTP {r.status_code}")
        time.sleep(1)

        # ── 4. Red flags ────────────────────────────────────────────────
        print("\n[4] RED FLAGS")
        flags = []

        if len(positions) <= 3:
            flags.append(f"THIN DATA: Only {len(positions)} positions -- too few for reliable stats")
        if len(positions) > 3 and wr < 40:
            flags.append(f"LOW WIN RATE: {wr:.1f}%")
        if total_pnl < 0:
            flags.append(f"NEGATIVE P/L: ${total_pnl:,.2f}")
        if max_lose_streak > 10:
            flags.append(f"LONG LOSING STREAK: {max_lose_streak} consecutive")
        if top3_pct > 90 and total_pnl > 0:
            flags.append(f"CONCENTRATED: Top 3 = {top3_pct:.0f}% of profit")
        if buys > 0 and sells == 0:
            flags.append("BUY ONLY: Never sells -- may not manage exits")
        if sizes:
            avg_sz = sum(sizes) / len(sizes)
            if avg_sz < 5:
                flags.append(f"TINY AVG SIZE: ${avg_sz:.2f}")
        if len(trades) >= 500:
            if timestamps:
                span = (max(timestamps) - min(timestamps))
                if span > 1e12:
                    span /= 1000
                span_days = span / 86400
                if span_days > 0 and len(trades) / span_days > 100:
                    flags.append(f"HIGH FREQUENCY: {len(trades)/span_days:.0f} trades/day -- hard to copy at 5s poll")
        if pf < 1.0 and len(positions) > 5:
            flags.append(f"UNPROFITABLE: Profit factor {pf:.2f} < 1.0")
        if max_dd > 0 and total_pnl > 0 and total_pnl / max_dd < 1.0:
            flags.append(f"BAD RISK-ADJUSTED: P/L:DD ratio {total_pnl/max_dd:.1f}x < 1.0")

        if not flags:
            print("  CLEAN -- No red flags detected")
        else:
            for f in flags:
                print(f"  !! {f}")

        # ── 5. Copyability assessment ───────────────────────────────────
        print("\n[5] COPYABILITY ASSESSMENT")
        score = 0
        reasons = []

        # Win rate
        if wr >= 50:
            score += 2
            reasons.append(f"+ Good WR ({wr:.0f}%)")
        elif wr >= 40:
            score += 1
            reasons.append(f"~ Okay WR ({wr:.0f}%)")
        else:
            reasons.append(f"- Low WR ({wr:.0f}%)")

        # Profit factor
        if pf >= 3:
            score += 2
            reasons.append(f"+ Strong PF ({pf:.1f})")
        elif pf >= 1.5:
            score += 1
            reasons.append(f"~ Decent PF ({pf:.1f})")
        else:
            reasons.append(f"- Weak PF ({pf:.1f})")

        # R:R
        if rr >= 2:
            score += 2
            reasons.append(f"+ Good R:R ({rr:.1f})")
        elif rr >= 1:
            score += 1
            reasons.append(f"~ Okay R:R ({rr:.1f})")
        else:
            reasons.append(f"- Bad R:R ({rr:.1f})")

        # Drawdown
        if total_pnl > 0 and max_dd > 0:
            pdd = total_pnl / max_dd
            if pdd >= 2:
                score += 2
                reasons.append(f"+ Low DD ({pdd:.1f}x P/L:DD)")
            elif pdd >= 1:
                score += 1
                reasons.append(f"~ Moderate DD ({pdd:.1f}x)")
            else:
                reasons.append(f"- High DD ({pdd:.1f}x)")
        elif total_pnl <= 0:
            reasons.append("- Negative P/L")

        # Sample size
        if len(positions) >= 15:
            score += 2
            reasons.append(f"+ Good sample ({len(positions)} positions)")
        elif len(positions) >= 5:
            score += 1
            reasons.append(f"~ Small sample ({len(positions)} positions)")
        else:
            reasons.append(f"- VERY thin data ({len(positions)} positions)")

        for r_str in reasons:
            print(f"  {r_str}")
        max_score = 10
        print(f"  SCORE: {score}/{max_score}")

        verdict = "KEEP" if score >= 6 else ("MONITOR" if score >= 4 else "DROP")
        print(f"  VERDICT: {verdict}")
        print()


if __name__ == "__main__":
    run()

"""Compare all 8 active wallets side-by-side across every metric."""
import requests
import time
from datetime import datetime

WALLETS = [
    # Existing 3
    ('gatorr', '0x93abbc022ce98d6f45d4444b594791cc4b7a9723'),
    ('jtwyslljy', '0x9cb990f1862568a63d8601efeebe0304225c32f2'),
    ('therighteousdog', '0x3fd9a838ded6eb832baab3ccbcb5e934e3871ef0'),
    # New 5
    ('EF203F2I', '0x4133bcbad1d9c41de776646696f41c34d0a65e70'),
    ('joosangyoo', '0x07b8e44b90cc3e91b8d5fe60ea810d2534638e25'),
    ('TheOnlyHuman', '0x6ade597c0e2b43c0bf3542cada8a5e330d73f5b0'),
    ('geniusMC', '0x0b9cae2b0dfe7a71c413e0604eaac1c352f87e44'),
    ('0x2a2C53bD', '0x2a2c53bd278c04da9962fcf96490e17f3dfb9bc1'),
]


def sf(v):
    try:
        return float(v or 0)
    except (ValueError, TypeError):
        return 0.0


def analyze(name, addr):
    print(f"  Fetching {name}...")
    try:
        r = requests.get('https://data-api.polymarket.com/positions',
                         params={'user': addr, 'limit': 500}, timeout=15)
        positions = r.json() if r.status_code == 200 else []
    except Exception:
        positions = []
    time.sleep(0.5)

    try:
        r = requests.get('https://data-api.polymarket.com/activity',
                         params={'user': addr, 'type': 'TRADE', 'limit': 500,
                                 'sortBy': 'TIMESTAMP', 'sortDirection': 'DESC'},
                         timeout=15)
        trades = r.json() if r.status_code == 200 else []
    except Exception:
        trades = []
    time.sleep(0.5)

    if not positions:
        return None

    pnls = [sf(p.get('cashPnl')) for p in positions]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x < 0]
    total_pnl = sum(pnls)
    n_resolved = len(wins) + len(losses)
    wr = len(wins) / max(n_resolved, 1) * 100
    gross_w = sum(wins)
    gross_l = abs(sum(losses))
    avg_w = gross_w / len(wins) if wins else 0
    avg_l = gross_l / len(losses) if losses else 0.01
    pf = gross_w / max(gross_l, 0.01)
    rr = avg_w / max(avg_l, 0.01)

    # Drawdown
    cum = peak = max_dd = 0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
    pnl_dd = total_pnl / max(max_dd, 0.01)

    # Streaks
    l_streak = w_streak = max_l = max_w = 0
    for p in pnls:
        if p < 0:
            l_streak += 1
            max_l = max(max_l, l_streak)
            w_streak = 0
        elif p > 0:
            w_streak += 1
            max_w = max(max_w, w_streak)
            l_streak = 0
        else:
            l_streak = 0
            w_streak = 0

    # Concentration
    sorted_pnl = sorted(pnls, reverse=True)
    top3 = sum(sorted_pnl[:3])
    top3_pct = top3 / max(total_pnl, 0.01) * 100 if total_pnl > 0 else 999

    # Trade frequency
    timestamps = []
    buys = sells = 0
    sizes = []
    for t in trades:
        ts = t.get('timestamp')
        if ts:
            timestamps.append(ts if ts < 1e12 else ts / 1000)
        if t.get('side') == 'BUY':
            buys += 1
        elif t.get('side') == 'SELL':
            sells += 1
        sz = sf(t.get('usdcSize'))
        if sz > 0:
            sizes.append(sz)

    tpd = 0
    span = 0
    if len(timestamps) >= 2:
        span = (max(timestamps) - min(timestamps)) / 86400
        if span > 0:
            tpd = len(trades) / span

    # Market types
    crypto_kw = ['bitcoin', 'btc', 'ethereum', 'eth', 'sol ', 'xrp', 'crypto', 'up or down']
    sports_kw = ['vs.', 'vs ', 'spread:', 'o/u', 'win on', 'nfl', 'nba', 'nhl', 'mlb', 'ncaa', 'ufc']
    titles = set()
    c_ct = s_ct = 0
    for t in trades:
        title = t.get('title', '')
        if title:
            titles.add(title)
            tl = title.lower()
            if any(k in tl for k in crypto_kw):
                c_ct += 1
            if any(k in tl for k in sports_kw):
                s_ct += 1
    total_t = len(trades) or 1

    return {
        'name': name, 'addr': addr,
        'positions': len(positions),
        'resolved': n_resolved,
        'total_pnl': total_pnl,
        'wr': wr,
        'wins': len(wins), 'losses': len(losses),
        'pf': pf, 'rr': rr,
        'avg_win': avg_w, 'avg_loss': avg_l,
        'max_win': max(pnls) if pnls else 0,
        'max_loss': min(pnls) if pnls else 0,
        'gross_w': gross_w, 'gross_l': gross_l,
        'max_dd': max_dd, 'pnl_dd': pnl_dd,
        'max_w_streak': max_w, 'max_l_streak': max_l,
        'top3_pct': top3_pct,
        'tpd': tpd, 'span': span,
        'buys': buys, 'sells': sells,
        'markets': len(titles),
        'crypto_pct': c_ct / total_t * 100,
        'sports_pct': s_ct / total_t * 100,
        'avg_size': sum(sizes) / len(sizes) if sizes else 0,
        'med_size': sorted(sizes)[len(sizes)//2] if sizes else 0,
        'max_size': max(sizes) if sizes else 0,
    }


def score(w):
    s = 0
    notes = []

    # Win rate (0-2)
    if w['wr'] >= 55:
        s += 2; notes.append(f"+WR {w['wr']:.0f}%")
    elif w['wr'] >= 45:
        s += 1; notes.append(f"~WR {w['wr']:.0f}%")
    else:
        notes.append(f"-WR {w['wr']:.0f}%")

    # Profit factor (0-2)
    if w['pf'] >= 3:
        s += 2; notes.append(f"+PF {w['pf']:.1f}")
    elif w['pf'] >= 1.5:
        s += 1; notes.append(f"~PF {w['pf']:.1f}")
    else:
        notes.append(f"-PF {w['pf']:.1f}")

    # R:R (0-1)
    if w['rr'] >= 1.5:
        s += 1; notes.append(f"+RR {w['rr']:.1f}")
    else:
        notes.append(f"-RR {w['rr']:.1f}")

    # Sample size (0-2)
    if w['positions'] >= 20:
        s += 2; notes.append(f"+{w['positions']} pos")
    elif w['positions'] >= 8:
        s += 1; notes.append(f"~{w['positions']} pos")
    else:
        notes.append(f"-{w['positions']} pos")

    # Frequency (0-1)
    if w['tpd'] <= 100:
        s += 1; notes.append(f"+Freq {w['tpd']:.0f}/d")
    else:
        notes.append(f"-Freq {w['tpd']:.0f}/d")

    # P/L positive (0-1)
    if w['total_pnl'] > 0:
        s += 1; notes.append("+P/L>0")
    else:
        notes.append("-P/L<0")

    # Concentration (0-1)
    if w['top3_pct'] <= 60:
        s += 1; notes.append(f"+Div {w['top3_pct']:.0f}%")
    else:
        notes.append(f"-Conc {w['top3_pct']:.0f}%")

    # P/L:DD (0-1) bonus
    if w['pnl_dd'] >= 5 and w['total_pnl'] > 0:
        s += 1; notes.append(f"+DD {w['pnl_dd']:.1f}x")

    w['score'] = s
    w['notes'] = notes
    return s


def main():
    print("=" * 120)
    print("FULL COMPARISON — ALL 8 WALLETS")
    print(f"Date: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print("=" * 120)

    results = []
    for name, addr in WALLETS:
        w = analyze(name, addr)
        if w:
            score(w)
            results.append(w)

    results.sort(key=lambda x: -x['score'])

    # ── Summary table ───────────────────────────────────────────────
    print("\n")
    print("=" * 170)
    print("SCORECARD")
    print("=" * 170)
    print(f"{'#':>2} {'Wallet':<16} {'Score':>5} {'P/L':>12} {'WR%':>5} {'PF':>7} {'R:R':>6} "
          f"{'AvgWin':>10} {'AvgLoss':>10} {'MaxDD':>10} {'P/L:DD':>7} "
          f"{'WStrk':>5} {'LStrk':>5} {'Top3%':>6} {'Pos':>4} {'T/Day':>6} {'Mkts':>5} {'Verdict':>8}")
    print("-" * 170)

    for i, w in enumerate(results, 1):
        v = "KEEP" if w['score'] >= 7 else ("MONITOR" if w['score'] >= 5 else "DROP")
        print(f"{i:>2} {w['name']:<16} {w['score']:>4}/11 "
              f"${w['total_pnl']:>10,.0f} {w['wr']:>5.1f} {min(w['pf'], 9999):>7.2f} {min(w['rr'], 9999):>6.2f} "
              f"${w['avg_win']:>8,.0f} ${w['avg_loss']:>8,.0f} "
              f"${w['max_dd']:>8,.0f} {w['pnl_dd']:>6.1f}x "
              f"{w['max_w_streak']:>5} {w['max_l_streak']:>5} {w['top3_pct']:>5.0f}% "
              f"{w['positions']:>4} {w['tpd']:>6.0f} {w['markets']:>5} {v:>8}")

    # ── Detailed per-wallet ─────────────────────────────────────────
    print("\n")
    print("=" * 120)
    print("DETAILED BREAKDOWN")
    print("=" * 120)

    for w in results:
        v = "KEEP" if w['score'] >= 7 else ("MONITOR" if w['score'] >= 5 else "DROP")
        print(f"\n{'─' * 80}")
        print(f"  {w['name']} — Score {w['score']}/11 — {v}")
        print(f"  {w['addr']}")
        print(f"{'─' * 80}")
        print(f"  PERFORMANCE")
        print(f"    P/L: ${w['total_pnl']:,.2f}")
        print(f"    Record: {w['wins']}W / {w['losses']}L ({w['wr']:.1f}%)")
        print(f"    Gross Wins: ${w['gross_w']:,.2f} | Gross Losses: ${w['gross_l']:,.2f}")
        print(f"    Profit Factor: {w['pf']:.2f}")
        print(f"  RISK/REWARD")
        print(f"    R:R Ratio: {w['rr']:.2f}")
        print(f"    Avg Win: ${w['avg_win']:,.2f} | Avg Loss: ${w['avg_loss']:,.2f}")
        print(f"    Max Win: ${w['max_win']:,.2f} | Max Loss: ${w['max_loss']:,.2f}")
        print(f"  DRAWDOWN")
        print(f"    Max Drawdown: ${w['max_dd']:,.2f}")
        print(f"    P/L to DD Ratio: {w['pnl_dd']:.1f}x")
        print(f"  CONSISTENCY")
        print(f"    Max Win Streak: {w['max_w_streak']} | Max Lose Streak: {w['max_l_streak']}")
        print(f"    Top 3 Concentration: {w['top3_pct']:.1f}%")
        print(f"    Positions: {w['positions']} ({w['resolved']} resolved)")
        print(f"  ACTIVITY")
        print(f"    Trades/Day: {w['tpd']:.0f} | Span: {w['span']:.1f} days")
        print(f"    Buy/Sell: {w['buys']}/{w['sells']}")
        print(f"    Markets: {w['markets']} | Crypto: {w['crypto_pct']:.0f}% | Sports: {w['sports_pct']:.0f}%")
        print(f"    Size: Avg ${w['avg_size']:,.2f} | Med ${w['med_size']:,.2f} | Max ${w['max_size']:,.2f}")
        print(f"  SCORING: {' | '.join(w['notes'])}")

        # Red flags
        flags = []
        if w['positions'] <= 3:
            flags.append("THIN DATA")
        if w['total_pnl'] < 0:
            flags.append("NEGATIVE P/L")
        if w['pf'] < 1.0 and w['positions'] > 5:
            flags.append("UNPROFITABLE")
        if w['max_l_streak'] > 10:
            flags.append(f"LONG LOSE STREAK ({w['max_l_streak']})")
        if w['tpd'] > 500:
            flags.append(f"VERY HIGH FREQ ({w['tpd']:.0f}/day)")
        if w['top3_pct'] > 90 and w['total_pnl'] > 0:
            flags.append(f"CONCENTRATED")
        if w['buys'] > 0 and w['sells'] == 0:
            flags.append("BUY ONLY")
        if flags:
            print(f"  RED FLAGS: {' | '.join(flags)}")
        else:
            print(f"  RED FLAGS: None")

    # ── Final ranking ───────────────────────────────────────────────
    print("\n")
    print("=" * 80)
    print("FINAL RANKING")
    print("=" * 80)
    for i, w in enumerate(results, 1):
        v = "KEEP" if w['score'] >= 7 else ("MONITOR" if w['score'] >= 5 else "DROP")
        emoji = "[***]" if w['score'] >= 7 else ("[** ]" if w['score'] >= 5 else "[*  ]")
        print(f"  {i}. {emoji} {w['name']:<16} {w['score']}/11  ${w['total_pnl']:>10,.0f}  "
              f"{w['wr']:.0f}% WR  PF {min(w['pf'],999):.1f}  R:R {min(w['rr'],999):.1f}  "
              f"DD {w['pnl_dd']:.1f}x  {v}")


if __name__ == '__main__':
    main()

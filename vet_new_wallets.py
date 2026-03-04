"""Vet new wallets from leaderboard — run triple-check on each."""
import requests
import time
import json
from datetime import datetime

# All leaderboard wallets we haven't vetted yet (excluding the 9 already checked)
ALREADY_CHECKED = {
    '0x916f7165c2c836aba22edb6453cdbb5f3ea253ba',  # WoofMaster
    '0xb45a797faa52b0fd8adc56d30382022b7b12192c',  # bcda
    '0x93abbc022ce98d6f45d4444b594791cc4b7a9723',  # gatorr
    '0x019782cab5d844f02bafb71f512758be78579f3c',  # majorexploiter
    '0x9cb990f1862568a63d8601efeebe0304225c32f2',  # jtwyslljy
    '0xb90494d9a5d8f71f1930b2aa4b599f95c344c255',  # MinorKey4
    '0x3fd9a838ded6eb832baab3ccbcb5e934e3871ef0',  # therighteousdog
    '0xc65ca4755436f82d8eb461e65781584b8cadea39',  # UAEVALORANTFAN
    '0x57cd939930fd119067ca9dc42b22b3e15708a0fb',  # Supah9ga
    '0xd0d6053c3c37e727402d84c14069780d360993aa',  # k9Q2mX4L8A7ZP3R (old)
    '0xa9ae84ee529dbec0c6634b08cd97d3f13f7d74f5',  # old
    '0x63ce342161250d705dc0b16df89036c8e5f9ba9a',  # old
    '0xd84c2b6d65dc596f49c7b6aadd6d74ca91e407b9',  # old
}

CANDIDATES = [
    # Weekly leaderboard (sorted by margin = profit/volume)
    ('DrPufferfish', '0xdb27bf2ac5d428a9c63dbc914611036855a6c56e', 989744, 7731068),
    ('ChinesePro', '0x37e053beabee77acc15e641dfe8e395b2b2d024e', 231443, 793879),
    ('TheOnlyHuman', '0x6ade597c0e2b43c0bf3542cada8a5e330d73f5b0', 189744, 793508),
    ('laozishudaosan', '0xa08455c829a493054315e40e7817321e8c77bb99', 149193, 533427),
    ('geniusMC', '0x0b9cae2b0dfe7a71c413e0604eaac1c352f87e44', 191914, 779336),
    ('212121212121212121212', '0x1bc0d88ca86b9049cf05d642e634836d5ddf4429', 218503, 1257589),
    ('pinkblanket', '0x0720803c7cb0d0c5a928787b3b7ea148c6831cdb', 292350, 2731561),
    ('EF203F2IPFC2ICP20W-CP3', '0x4133bcbad1d9c41de776646696f41c34d0a65e70', 193098, 1630965),
    ('gopatriots', '0xe20a1538293903b746ffe6c4ce2d5c3c0300e469', 313935, 4358195),
    ('0x2a2C53bD', '0x2a2c53bd278c04da9962fcf96490e17f3dfb9bc1', 1331546, 9082995),
    # Monthly additions
    ('Wannac', '0xa8e089ade142c95538e06196e09c85681112ad50', 233925, 2649235),
    ('NorthBalticMan9', '0x83d22814af497297b3023897a6e3a25cfcf7d196', 204286, 1112706),
    ('auggl00p', '0x3cc654af2b896648b10a477123dc5aaecbc19df6', 200045, 2955019),
    ('joosangyoo', '0x07b8e44b90cc3e91b8d5fe60ea810d2534638e25', 367432, 3852242),
    ('432614799197', '0xdc876e6873772d38716fda7f2452a78d426d7ab6', 575195, 11676469),
    ('gmanas', '0xe90bec87d9ef430f27f9dcfe72c34b76967d5da2', 734852, 12123037),
    ('swisstony', '0x204f72f35326db932158cba6adff0b9a1da95e14', 316710, 17779157),
    ('JuicySlots', '0xc257ea7e3a81ca8e16df8935d44d513959fa358e', 316528, 6236154),
    ('0p0jogggg', '0x6ac5bb06a9eb05641fd5e82640268b92f3ab4b6e', 296255, 5075623),
]

# Sort by margin descending
CANDIDATES.sort(key=lambda x: x[2] / max(x[3], 1), reverse=True)


def sf(v):
    try:
        return float(v or 0)
    except (ValueError, TypeError):
        return 0.0


def vet_wallet(name, addr, lb_profit, lb_volume):
    margin = lb_profit / max(lb_volume, 1) * 100

    # Positions
    try:
        r = requests.get('https://data-api.polymarket.com/positions',
                         params={'user': addr, 'limit': 500}, timeout=15)
        positions = r.json() if r.status_code == 200 else []
    except:
        positions = []
    time.sleep(0.5)

    # Activity
    try:
        r = requests.get('https://data-api.polymarket.com/activity',
                         params={'user': addr, 'type': 'TRADE', 'limit': 500,
                                 'sortBy': 'TIMESTAMP', 'sortDirection': 'DESC'}, timeout=15)
        trades = r.json() if r.status_code == 200 else []
    except:
        trades = []
    time.sleep(0.5)

    if not positions:
        return None

    # P/L
    pnls = [sf(p.get('cashPnl')) for p in positions]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x < 0]
    total_pnl = sum(pnls)
    wr = len(wins) / max(len(wins) + len(losses), 1) * 100
    gross_w = sum(wins)
    gross_l = abs(sum(losses))
    avg_w = gross_w / len(wins) if wins else 0
    avg_l = gross_l / len(losses) if losses else 0.01
    pf_val = gross_w / max(gross_l, 0.01)
    rr_val = avg_w / max(avg_l, 0.01)

    # Drawdown
    cum = peak = max_dd = 0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)

    # Streaks
    streak = max_lose = 0
    w_streak = max_win = 0
    for p in pnls:
        if p < 0:
            streak += 1
            max_lose = max(max_lose, streak)
            w_streak = 0
        elif p > 0:
            w_streak += 1
            max_win = max(max_win, w_streak)
            streak = 0
        else:
            streak = 0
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
    span_days = 0
    if len(timestamps) >= 2:
        span_days = (max(timestamps) - min(timestamps)) / 86400
        if span_days > 0:
            tpd = len(trades) / span_days

    # Market types
    titles = set()
    crypto_ct = sports_ct = 0
    crypto_kw = ['bitcoin', 'btc', 'ethereum', 'eth', 'sol ', 'xrp', 'crypto', 'up or down', 'price of']
    sports_kw = ['vs.', 'vs ', 'spread:', 'o/u', 'win on', 'nfl', 'nba', 'nhl', 'mlb', 'ncaa',
                 'ufc', 'tennis', 'soccer', 'premier', 'laliga']
    for t in trades:
        title = t.get('title', '')
        if title:
            titles.add(title)
            tl = title.lower()
            if any(k in tl for k in crypto_kw):
                crypto_ct += 1
            if any(k in tl for k in sports_kw):
                sports_ct += 1

    total_trades = len(trades) or 1

    return {
        'name': name,
        'addr': addr,
        'lb_profit': lb_profit,
        'lb_volume': lb_volume,
        'lb_margin': margin,
        'positions': len(positions),
        'total_pnl': total_pnl,
        'wr': wr,
        'pf': pf_val,
        'rr': rr_val,
        'max_dd': max_dd,
        'pnl_dd': total_pnl / max(max_dd, 0.01),
        'max_lose': max_lose,
        'max_win': max_win,
        'top3_pct': top3_pct,
        'tpd': tpd,
        'span_days': span_days,
        'buys': buys,
        'sells': sells,
        'buy_only': sells == 0 and buys > 0,
        'markets': len(titles),
        'crypto_pct': crypto_ct / total_trades * 100,
        'sports_pct': sports_ct / total_trades * 100,
        'avg_size': sum(sizes) / len(sizes) if sizes else 0,
        'med_size': sorted(sizes)[len(sizes)//2] if sizes else 0,
        'max_size': max(sizes) if sizes else 0,
        'wins': len(wins),
        'losses': len(losses),
        'avg_win': avg_w,
        'avg_loss': avg_l,
        'max_win_pnl': max(pnls) if pnls else 0,
        'max_loss_pnl': min(pnls) if pnls else 0,
    }


def score_wallet(w):
    """Score 0-10 for copyability."""
    s = 0
    reasons = []

    # Win rate (max 2)
    if w['wr'] >= 55:
        s += 2; reasons.append(f"+WR {w['wr']:.0f}%")
    elif w['wr'] >= 45:
        s += 1; reasons.append(f"~WR {w['wr']:.0f}%")
    else:
        reasons.append(f"-WR {w['wr']:.0f}%")

    # Profit factor (max 2)
    if w['pf'] >= 2:
        s += 2; reasons.append(f"+PF {w['pf']:.1f}")
    elif w['pf'] >= 1.2:
        s += 1; reasons.append(f"~PF {w['pf']:.1f}")
    else:
        reasons.append(f"-PF {w['pf']:.1f}")

    # R:R (max 1)
    if w['rr'] >= 1.5:
        s += 1; reasons.append(f"+RR {w['rr']:.1f}")
    else:
        reasons.append(f"-RR {w['rr']:.1f}")

    # Sample size (max 2)
    if w['positions'] >= 20:
        s += 2; reasons.append(f"+{w['positions']} pos")
    elif w['positions'] >= 8:
        s += 1; reasons.append(f"~{w['positions']} pos")
    else:
        reasons.append(f"-{w['positions']} pos (thin)")

    # Frequency — lower is better for copying (max 1)
    if w['tpd'] <= 50:
        s += 1; reasons.append(f"+Low freq ({w['tpd']:.0f}/day)")
    else:
        reasons.append(f"-High freq ({w['tpd']:.0f}/day)")

    # P/L positive (max 1)
    if w['total_pnl'] > 0:
        s += 1; reasons.append(f"+P/L ${w['total_pnl']:,.0f}")
    else:
        reasons.append(f"-P/L ${w['total_pnl']:,.0f}")

    # Concentration — lower is better (max 1)
    if w['top3_pct'] <= 50:
        s += 1; reasons.append(f"+Diversified (top3={w['top3_pct']:.0f}%)")
    elif w['top3_pct'] <= 80:
        reasons.append(f"~Moderate conc (top3={w['top3_pct']:.0f}%)")
    else:
        reasons.append(f"-Concentrated (top3={w['top3_pct']:.0f}%)")

    w['score'] = s
    w['reasons'] = reasons
    return s


def main():
    print("=" * 110)
    print("VETTING NEW LEADERBOARD WALLETS")
    print(f"Date: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"Candidates: {len(CANDIDATES)}")
    print("=" * 110)

    results = []
    for name, addr, profit, volume in CANDIDATES:
        if addr.lower() in {a.lower() for a in ALREADY_CHECKED}:
            continue
        print(f"\n  Vetting {name} (margin: {profit/max(volume,1)*100:.1f}%)...")
        w = vet_wallet(name, addr, profit, volume)
        if w:
            score_wallet(w)
            results.append(w)
        else:
            print(f"    No data for {name}")
        time.sleep(0.5)

    # Sort by score
    results.sort(key=lambda x: (-x['score'], -x['total_pnl']))

    # Print summary
    print("\n")
    print("=" * 160)
    print("RESULTS (sorted by copyability score)")
    print("=" * 160)
    hdr = (f"{'Name':<22} {'Score':>5} {'LB$':>10} {'LBMrg':>5} {'PosP/L':>12} "
           f"{'WR%':>5} {'PF':>6} {'R:R':>5} {'MaxDD':>10} {'P/L:DD':>6} "
           f"{'LStrk':>5} {'T/Day':>6} {'Pos':>4} {'Top3%':>5} {'Cryp%':>5} {'Sprt%':>5} {'Verdict':>8}")
    print(hdr)
    print("-" * 160)

    for w in results:
        verdict = "KEEP" if w['score'] >= 7 else ("MAYBE" if w['score'] >= 5 else "DROP")
        name_disp = w['name'][:22]
        print(f"{name_disp:<22} {w['score']:>5}/10 "
              f"${w['lb_profit']:>9,.0f} {w['lb_margin']:>4.1f}% "
              f"${w['total_pnl']:>11,.0f} "
              f"{w['wr']:>5.1f} {w['pf']:>6.2f} {w['rr']:>5.2f} "
              f"${w['max_dd']:>9,.0f} {w['pnl_dd']:>5.1f}x "
              f"{w['max_lose']:>5} {w['tpd']:>6.0f} "
              f"{w['positions']:>4} {w['top3_pct']:>4.0f}% "
              f"{w['crypto_pct']:>4.0f}% {w['sports_pct']:>4.0f}% "
              f"{verdict:>8}")

    # Detailed view of top candidates
    print("\n")
    print("=" * 110)
    print("DETAILED VIEW — TOP CANDIDATES (score >= 5)")
    print("=" * 110)

    for w in results:
        if w['score'] < 5:
            continue
        print(f"\n--- {w['name']} (Score: {w['score']}/10) ---")
        print(f"  Address: {w['addr']}")
        print(f"  Leaderboard: ${w['lb_profit']:,.0f} profit / ${w['lb_volume']:,.0f} vol = {w['lb_margin']:.1f}% margin")
        print(f"  Positions API: {w['positions']} positions | P/L: ${w['total_pnl']:,.2f}")
        print(f"  Win Rate: {w['wr']:.1f}% ({w['wins']}W / {w['losses']}L)")
        print(f"  PF: {w['pf']:.2f} | R:R: {w['rr']:.2f}")
        print(f"  Avg Win: ${w['avg_win']:,.2f} | Avg Loss: ${w['avg_loss']:,.2f}")
        print(f"  Max Win: ${w['max_win_pnl']:,.2f} | Max Loss: ${w['max_loss_pnl']:,.2f}")
        print(f"  Max DD: ${w['max_dd']:,.2f} | P/L:DD: {w['pnl_dd']:.1f}x")
        print(f"  Max Win Streak: {w['max_win']} | Max Lose Streak: {w['max_lose']}")
        print(f"  Top 3 concentration: {w['top3_pct']:.1f}%")
        print(f"  Frequency: {w['tpd']:.0f} trades/day over {w['span_days']:.1f} days")
        print(f"  Buy/Sell: {w['buys']}/{w['sells']} {'(BUY ONLY)' if w['buy_only'] else ''}")
        print(f"  Markets: {w['markets']} unique | Crypto: {w['crypto_pct']:.0f}% | Sports: {w['sports_pct']:.0f}%")
        print(f"  Size: Avg ${w['avg_size']:,.2f} | Med ${w['med_size']:,.2f} | Max ${w['max_size']:,.2f}")
        print(f"  Scoring: {' | '.join(w['reasons'])}")

    # Red flags for all
    print("\n")
    print("=" * 110)
    print("RED FLAGS SUMMARY")
    print("=" * 110)
    for w in results:
        flags = []
        if w['positions'] <= 3:
            flags.append("THIN DATA")
        if w['total_pnl'] < 0:
            flags.append(f"NEGATIVE P/L (${w['total_pnl']:,.0f})")
        if w['pf'] < 1.0 and w['positions'] > 5:
            flags.append(f"UNPROFITABLE (PF={w['pf']:.2f})")
        if w['max_lose'] > 10:
            flags.append(f"LONG LOSE STREAK ({w['max_lose']})")
        if w['tpd'] > 200:
            flags.append(f"VERY HIGH FREQ ({w['tpd']:.0f}/day)")
        if w['top3_pct'] > 90 and w['total_pnl'] > 0:
            flags.append(f"CONCENTRATED ({w['top3_pct']:.0f}%)")
        if w['buy_only']:
            flags.append("BUY ONLY")
        if not flags:
            flags.append("CLEAN")
        verdict = "KEEP" if w['score'] >= 7 else ("MAYBE" if w['score'] >= 5 else "DROP")
        print(f"  {w['name']:<22} [{verdict}] {' | '.join(flags)}")


if __name__ == '__main__':
    main()

"""Vet 9 Polymarket wallets across multiple dimensions."""
import requests
import time
import statistics
from collections import defaultdict

WALLETS = [
    ('WoofMaster', '0x916f7165c2c836aba22edb6453cdbb5f3ea253ba'),
    ('bcda', '0xb45a797faa52b0fd8adc56d30382022b7b12192c'),
    ('gatorr', '0x93abbc022ce98d6f45d4444b594791cc4b7a9723'),
    ('majorexploiter', '0x019782cab5d844f02bafb71f512758be78579f3c'),
    ('jtwyslljy', '0x9cb990f1862568a63d8601efeebe0304225c32f2'),
    ('MinorKey4', '0xb90494d9a5d8f71f1930b2aa4b599f95c344c255'),
    ('therighteousdog', '0x3fd9a838ded6eb832baab3ccbcb5e934e3871ef0'),
    ('UAEVALORANTFAN', '0xc65ca4755436f82d8eb461e65781584b8cadea39'),
    ('Supah9ga', '0x57cd939930fd119067ca9dc42b22b3e15708a0fb'),
]

CRYPTO_KW = ['bitcoin', 'btc', 'ethereum', 'eth', 'sol ', 'xrp', 'crypto',
             'up or down', 'doge', 'above', 'below', 'price of']
SPORTS_KW = ['vs.', 'vs ', 'spread:', 'o/u', 'win on', 'nfl', 'nba', 'nhl',
             'mlb', 'ncaa', 'premier', 'laliga', 'ufc', 'tennis', 'soccer',
             'bulls', 'lakers', 'celtics', 'warriors', 'nuggets', 'eagles',
             'chiefs', 'heat', 'nets', 'mavericks', 'hornets', 'tigers',
             'hurricanes', 'sabres', 'kraken', 'knights', 'volunteers']
POLITICS_KW = ['trump', 'biden', 'election', 'president', 'congress', 'senate',
               'democrat', 'republican', 'tariff', 'fed ', 'executive order']


def categorize(title):
    t = title.lower()
    if any(k in t for k in SPORTS_KW):
        return 'sports'
    if any(k in t for k in POLITICS_KW):
        return 'politics'
    if any(k in t for k in CRYPTO_KW):
        return 'crypto'
    return 'other'


def sf(val):
    try:
        return float(val or 0)
    except (ValueError, TypeError):
        return 0.0


def fetch(url, params):
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, timeout=20)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429:
                time.sleep(5)
        except Exception:
            time.sleep(2)
    return []


def analyze(name, addr):
    print(f"  Fetching {name}...")
    positions = fetch('https://data-api.polymarket.com/positions',
                      {'user': addr, 'limit': 500})
    time.sleep(1)
    trades = fetch('https://data-api.polymarket.com/activity',
                   {'user': addr, 'type': 'TRADE', 'limit': 500,
                    'sortBy': 'TIMESTAMP', 'sortDirection': 'DESC'})
    time.sleep(1)

    if not positions:
        return None

    # P/L from positions
    pnls = [sf(p.get('cashPnl')) for p in positions]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x < 0]
    total_pnl = sum(pnls)
    wr = len(wins) / max(len(wins) + len(losses), 1) * 100
    avg_win = sum(wins) / len(wins) if wins else 0
    avg_loss = abs(sum(losses) / len(losses)) if losses else 0.01
    rr = avg_win / max(avg_loss, 0.01)
    gross_w = sum(wins)
    gross_l = abs(sum(losses))
    pf = gross_w / max(gross_l, 0.01)

    # Max drawdown
    cum = peak = max_dd = 0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
    pnl_dd = total_pnl / max(max_dd, 0.01)

    # Top 3 concentration
    sorted_pnl = sorted(pnls, reverse=True)
    top3 = sum(sorted_pnl[:3])
    top3_pct = top3 / max(total_pnl, 0.01) * 100 if total_pnl > 0 else 999

    # Losing streak
    streak = max_streak = 0
    for p in pnls:
        if p < 0:
            streak += 1
            max_streak = max(max_streak, streak)
        else:
            streak = 0

    # Market categorization
    titles = set()
    cats = defaultdict(int)
    for t in trades:
        title = t.get('title', '')
        if title:
            titles.add(title)
            cats[categorize(title)] += 1
    for p in positions:
        title = p.get('title', '')
        if title:
            titles.add(title)

    total_cat = sum(cats.values()) or 1

    # Trade sizes & frequency
    sizes = [sf(t.get('usdcSize')) for t in trades if sf(t.get('usdcSize')) > 0]
    avg_size = statistics.mean(sizes) if sizes else 0
    med_size = statistics.median(sizes) if sizes else 0
    max_size = max(sizes) if sizes else 0

    buys = sum(1 for t in trades if t.get('side') == 'BUY')
    sells = sum(1 for t in trades if t.get('side') == 'SELL')

    resolved = sum(1 for p in positions
                   if p.get('redeemable') or p.get('mergeable')
                   or sf(p.get('currentValue')) == 0)

    return {
        'name': name,
        'positions': len(positions), 'resolved': resolved,
        'open': len(positions) - resolved,
        'wr': wr, 'total_pnl': total_pnl,
        'avg_win': avg_win, 'avg_loss': avg_loss,
        'rr': rr, 'pf': pf,
        'max_win': max(pnls) if pnls else 0,
        'max_loss': min(pnls) if pnls else 0,
        'max_dd': max_dd, 'pnl_dd': pnl_dd,
        'top3_pct': top3_pct, 'max_streak': max_streak,
        'markets': len(titles),
        'crypto': cats.get('crypto', 0),
        'sports': cats.get('sports', 0),
        'politics': cats.get('politics', 0),
        'other': cats.get('other', 0),
        'crypto_pct': cats.get('crypto', 0) / total_cat * 100,
        'sports_pct': (cats.get('sports', 0) + cats.get('politics', 0)) / total_cat * 100,
        'avg_size': avg_size, 'med_size': med_size, 'max_size': max_size,
        'buys': buys, 'sells': sells, 'trades': len(trades),
    }


def main():
    print("=" * 100)
    print("POLYMARKET WALLET DEEP ANALYSIS")
    print("=" * 100)

    results = []
    for name, addr in WALLETS:
        r = analyze(name, addr)
        if r:
            results.append(r)

    # Per-wallet detail
    print()
    print("=" * 100)
    print("DETAILED BREAKDOWN")
    print("=" * 100)
    for s in results:
        n = s['name']
        mtype = f"crypto:{s['crypto']} sports:{s['sports']} politics:{s['politics']} other:{s['other']}"
        print(f"\n--- {n} ---")
        print(f"  Positions: {s['positions']} ({s['resolved']} resolved, {s['open']} open)")
        print(f"  Win Rate: {s['wr']:.1f}% | Profit Factor: {s['pf']:.2f} | R:R: {s['rr']:.2f}")
        print(f"  Total P/L: ${s['total_pnl']:,.2f} | Max DD: ${s['max_dd']:,.2f} | P/L:DD: {s['pnl_dd']:.1f}x")
        print(f"  Avg Win: ${s['avg_win']:,.2f} | Avg Loss: ${s['avg_loss']:,.2f}")
        print(f"  Max Win: ${s['max_win']:,.2f} | Max Loss: ${s['max_loss']:,.2f}")
        print(f"  Top 3 concentration: {s['top3_pct']:.1f}% of P/L | Max losing streak: {s['max_streak']}")
        print(f"  Markets: {s['markets']} unique ({mtype})")
        print(f"  Crypto: {s['crypto_pct']:.0f}% | Sports+Politics: {s['sports_pct']:.0f}%")
        print(f"  Last 500 trades: {s['trades']} | Buy/Sell: {s['buys']}/{s['sells']}")
        print(f"  Trade size - Avg: ${s['avg_size']:,.2f} | Med: ${s['med_size']:,.2f} | Max: ${s['max_size']:,.2f}")

    # Final comparison
    print()
    print("=" * 150)
    print("FINAL COMPARISON (sorted by P/L:DD ratio)")
    print("=" * 150)
    hdr = f"{'Wallet':<18} {'P/L':>12} {'WR%':>5} {'PF':>6} {'R:R':>5} {'MaxDD':>10} {'P/L:DD':>7} {'Top3%':>6} {'LStrk':>5} {'Mkts':>5} {'Crypto%':>7} {'Sport%':>7} {'AvgSz':>10}"
    print(hdr)
    print("-" * 150)
    for s in sorted(results, key=lambda x: -x['pnl_dd']):
        print(f"{s['name']:<18} ${s['total_pnl']:>10,.0f} {s['wr']:>5.1f} {s['pf']:>6.2f} {s['rr']:>5.2f} ${s['max_dd']:>8,.0f} {s['pnl_dd']:>6.1f}x {s['top3_pct']:>5.1f}% {s['max_streak']:>5} {s['markets']:>5} {s['crypto_pct']:>6.0f}% {s['sports_pct']:>6.0f}% ${s['avg_size']:>8,.0f}")


if __name__ == '__main__':
    main()

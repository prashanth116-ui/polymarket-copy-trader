"""Health check — verify dependencies, config, and connectivity."""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv


def check(label: str, ok: bool, detail: str = ""):
    status = "OK" if ok else "FAIL"
    suffix = f" ({detail})" if detail else ""
    print(f"  {label}: {status}{suffix}")
    return ok


def main():
    print("Running health check...\n")
    all_ok = True

    # 1. Python version
    v = sys.version.split()[0]
    all_ok &= check("Python", sys.version_info >= (3, 10), v)

    # 2. Dependencies
    print("\nDependencies:")
    for pkg, imp in [
        ("py-clob-client", "py_clob_client"),
        ("python-dotenv", "dotenv"),
        ("requests", "requests"),
    ]:
        try:
            __import__(imp)
            all_ok &= check(pkg, True)
        except ImportError:
            all_ok &= check(pkg, False, "pip install " + pkg)

    # 3. Config
    print("\nConfig:")
    env_path = Path(__file__).parent / "config" / ".env"
    if not env_path.exists():
        env_path = Path(__file__).parent / ".env"
    env_exists = env_path.exists()
    all_ok &= check(".env file", env_exists, str(env_path) if env_exists else "not found")

    if env_exists:
        load_dotenv(env_path)
        wallets_raw = os.getenv("TARGET_WALLETS", os.getenv("TARGET_WALLET", ""))
        wallets = [w.strip() for w in wallets_raw.split(",") if w.strip()]
        all_ok &= check("  TARGET_WALLETS", bool(wallets), f"{len(wallets)} configured")
        for var in ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]:
            val = os.getenv(var, "")
            all_ok &= check(f"  {var}", bool(val), "set" if val else "missing")

        pk = os.getenv("PRIVATE_KEY", "")
        all_ok &= check("  PRIVATE_KEY", bool(pk), "set" if pk else "missing (needed for live)")

    # 4. Data API connectivity
    print("\nConnectivity:")
    try:
        import requests

        wallets_raw = os.getenv("TARGET_WALLETS", os.getenv("TARGET_WALLET", ""))
        wallets = [w.strip() for w in wallets_raw.split(",") if w.strip()]
        if not wallets:
            wallets = ["0xd0d6053c3c37e727402d84c14069780d360993aa"]
        # Test with first wallet
        resp = requests.get(
            "https://data-api.polymarket.com/activity",
            params={"user": wallets[0], "type": "TRADE", "limit": 1},
            timeout=10,
        )
        all_ok &= check("Data API", resp.status_code == 200, f"status={resp.status_code}")
        if resp.status_code == 200:
            data = resp.json()
            all_ok &= check(f"  Wallet {wallets[0][:8]}...", len(data) > 0, f"{len(data)} trades")
    except Exception as e:
        all_ok &= check("Data API", False, str(e))

    # 5. CLOB API
    try:
        from py_clob_client.client import ClobClient

        client = ClobClient("https://clob.polymarket.com")
        ok_resp = client.get_ok()
        all_ok &= check("CLOB API", ok_resp == "OK", ok_resp)
    except Exception as e:
        all_ok &= check("CLOB API", False, str(e))

    # 6. Telegram
    try:
        import requests

        token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        if token:
            resp = requests.get(
                f"https://api.telegram.org/bot{token}/getMe",
                timeout=10,
            )
            if resp.status_code == 200:
                bot = resp.json().get("result", {})
                all_ok &= check("Telegram bot", True, f"@{bot.get('username', '?')}")
            else:
                all_ok &= check("Telegram bot", False, f"status={resp.status_code}")
        else:
            all_ok &= check("Telegram bot", False, "no token")
    except Exception as e:
        all_ok &= check("Telegram bot", False, str(e))

    # 7. CLOB auth (if private key set)
    pk = os.getenv("PRIVATE_KEY", "")
    if pk:
        try:
            from py_clob_client.client import ClobClient
            from py_clob_client.constants import POLYGON

            client = ClobClient(
                host="https://clob.polymarket.com",
                key=pk,
                chain_id=POLYGON,
                funder=os.getenv("FUNDER_ADDRESS"),
            )
            creds = client.create_or_derive_api_creds()
            client.set_api_creds(creds)
            all_ok &= check("CLOB auth", True, "API creds derived")
        except Exception as e:
            all_ok &= check("CLOB auth", False, str(e))

    # Summary
    print()
    if all_ok:
        print("ALL CHECKS PASSED")
    else:
        print("ISSUES FOUND — fix before running")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())

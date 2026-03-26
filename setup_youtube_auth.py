"""
One-time YouTube OAuth setup for VPS (no browser on server).

Flow:
  1. python setup_youtube_auth.py --print-url   → get auth URL
  2. Visit URL in local browser, authorize
  3. Copy the 'code' from the redirect URL (localhost will fail to load, that's OK)
  4. python setup_youtube_auth.py --code "PASTE_CODE_HERE"

After saving credentials/youtube_token.json, cron runs auto-refresh forever.
"""

import argparse
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))

from src import config_loader

SCOPE = "https://www.googleapis.com/auth/youtube.upload"
AUTH_URL = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--print-url", action="store_true")
    p.add_argument("--code", default=None)
    args = p.parse_args()

    cfg = config_loader.load()
    secrets_file = Path(cfg["youtube"]["client_secrets_file"])
    token_file = Path(cfg["youtube"]["token_file"])

    if not secrets_file.exists():
        print(f"ERROR: {secrets_file} not found")
        sys.exit(1)

    secrets = json.loads(secrets_file.read_text())["installed"]
    client_id = secrets["client_id"]
    client_secret = secrets["client_secret"]
    redirect_uri = "http://localhost"

    if args.code:
        # Exchange code for tokens (no PKCE)
        resp = httpx.post(TOKEN_URL, data={
            "code": args.code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        })
        resp.raise_for_status()
        token_data = resp.json()

        if "error" in token_data:
            print(f"ERROR: {token_data}")
            sys.exit(1)

        # Save in google-auth format
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(json.dumps({
            "token": token_data.get("access_token"),
            "refresh_token": token_data.get("refresh_token"),
            "token_uri": TOKEN_URL,
            "client_id": client_id,
            "client_secret": client_secret,
            "scopes": [SCOPE],
            "expiry": None,
        }), encoding="utf-8")
        print(f"Token saved to {token_file}")
        print("YouTube auth complete. Cron runs will auto-refresh from now on.")
        return

    # Build auth URL without PKCE
    import urllib.parse
    params = urllib.parse.urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
    })
    auth_url = f"{AUTH_URL}?{params}"

    print("\n── YouTube Authorization ──────────────────────────────────")
    print("1. Visit this URL in your browser:\n")
    print(f"   {auth_url}\n")
    print("2. Authorize → browser redirects to localhost (page fails, that's OK)")
    print("3. Copy the 'code' value from the address bar URL:")
    print("   http://localhost/?code=4/0AX...  ← copy this part")
    print("4. Run: python setup_youtube_auth.py --code \"PASTE_CODE_HERE\"")
    print("──────────────────────────────────────────────────────────\n")


if __name__ == "__main__":
    main()

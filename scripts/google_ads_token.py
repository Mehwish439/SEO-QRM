"""Sign in to Google once and save GOOGLE_ADS_REFRESH_TOKEN to a .env file.
Usage: python scripts/google_ads_token.py [path/to/.env]   (OAuth client type: Desktop app)"""
import getpass
import json
import secrets
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

client_id = input("Client ID: ").strip()
client_secret = getpass.getpass("Client secret (hidden): ").strip()
state, got = secrets.token_urlsafe(16), {}
redirect = "http://127.0.0.1:8765"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if urlsplit(self.path).path == "/start":  # short link that sends you on to Google
            self.send_response(302)
            self.send_header("Location", url)
            self.end_headers()
            return
        q = parse_qs(urlsplit(self.path).query)
        if q.get("state") == [state]:
            got["code"] = q.get("code", [""])[0]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Done. Return to the terminal.")

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 8765), Handler)
url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
    "response_type": "code", "client_id": client_id, "redirect_uri": redirect, "state": state,
    "scope": "https://www.googleapis.com/auth/adwords", "access_type": "offline", "prompt": "consent"})
print("Your browser should open. If not, open this short link yourself:\n" + redirect + "/start")
webbrowser.open(redirect + "/start")
while "code" not in got:
    server.handle_request()
if not got["code"]:
    sys.exit("Access was not granted.")
data = urlencode({"code": got["code"], "client_id": client_id, "client_secret": client_secret,
                  "redirect_uri": redirect, "grant_type": "authorization_code"}).encode()
token = json.load(urlopen("https://oauth2.googleapis.com/token", data))["refresh_token"]
path = sys.argv[1] if len(sys.argv) > 1 else ".env"
with open(path, "a", encoding="utf-8") as f:
    f.write(f"\nGOOGLE_ADS_CLIENT_ID={client_id}\nGOOGLE_ADS_CLIENT_SECRET={client_secret}\nGOOGLE_ADS_REFRESH_TOKEN={token}\n")
print(f"Saved to {path}. Now add GOOGLE_ADS_CUSTOMER_ID to the same file.")
import os
import json
import subprocess
import urllib.request
import urllib.parse
import urllib.error

CLIENT_ID = os.environ.get("TESLA_CLIENT_ID", "").strip()
CLIENT_SECRET = os.environ.get("TESLA_CLIENT_SECRET", "").strip()
DOMAIN = "chingarre64.github.io"
API_BASE = "https://fleet-api.prd.eu.vn.cloud.tesla.com"
TOKEN_URL = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
KEY_PATH = ".well-known/appspecific/com.tesla.3p.public-key.pem"


def post_json(url, data, headers):
    req = urllib.request.Request(
        url,
        data=json.dumps(data).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} : {e.read().decode('utf-8', errors='replace')}") from e


def main():
    os.makedirs(os.path.dirname(KEY_PATH), exist_ok=True)
    if not os.path.exists(KEY_PATH):
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "private.pem"], check=True)
        subprocess.run(["openssl", "ec", "-in", "private.pem", "-pubout", "-out", KEY_PATH], check=True)
        print("Clé publique générée.")

    if os.environ.get("DO_REGISTER") == "1":
        body = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "scope": "openid vehicle_device_data vehicle_location",
            "audience": API_BASE,
        }).encode("utf-8")
        req = urllib.request.Request(TOKEN_URL, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=30) as r:
            partner_token = json.loads(r.read().decode("utf-8"))["access_token"]

        res = post_json(
            f"{API_BASE}/api/1/partner_accounts",
            {"domain": DOMAIN},
            {"Authorization": f"Bearer {partner_token}", "Content-Type": "application/json"},
        )
        print("Enregistrement régional réussi :", res)


if __name__ == "__main__":
    main()

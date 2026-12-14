import os
import json
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime

CLIENT_ID = os.environ.get("TESLA_CLIENT_ID", "").strip()
CLIENT_SECRET = os.environ.get("TESLA_CLIENT_SECRET", "").strip()
RAW_AUTH = os.environ.get("TESLA_AUTH_CODE", "").strip()
if "code=" in RAW_AUTH:
    AUTH_CODE = urllib.parse.parse_qs(urllib.parse.urlparse(RAW_AUTH).query).get("code", [""])[0].strip()
else:
    AUTH_CODE = RAW_AUTH

REDIRECT_URI = "https://chingarre64.github.io/suivi-tesla/"
DEFAULT_TARIFF_EUR = 0.20

TOKEN_URLS = [
    "https://auth.tesla.com/oauth2/v3/token",
    "https://fleet-auth.prd.eu.vn.cloud.tesla.com/oauth2/v3/token",
    "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token",
]
API_BASE = "https://fleet-api.prd.eu.vn.cloud.tesla.com"

TOKEN_FILE = "token.json"
DATA_FILE = "data.json"


def post_form(url, data):
    encoded = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "SuiviModelY/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} sur {url} : {err_body}") from e


def get_json(url, access_token):
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "User-Agent": "SuiviModelY/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} sur {url} : {err_body}") from e


def get_city_name(lat, lon):
    if lat is None or lon is None:
        return "Position inconnue"
    try:
        url = f"https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat={lat}&lon={lon}&zoom=12&accept-language=fr"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "SuiviModelY-PersonalTracker/1.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            addr = res.get("address", {})
            city = (
                addr.get("city")
                or addr.get("town")
                or addr.get("village")
                or addr.get("municipality")
                or addr.get("suburb")
            )
            if city:
                return city
    except Exception as e:
        print(f"Géocodage ignoré : {e}")
    return f"{round(lat, 3)}, {round(lon, 3)}"


def exchange_with_fallback(payload):
    last_err = None
    for url in TOKEN_URLS:
        try:
            return post_form(url, payload)
        except Exception as e:
            last_err = e
            print(f"Tentative sur {url} échouée : {e}")
    raise last_err


def get_tokens():
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        refresh_token = saved.get("refresh_token")
        if refresh_token:
            res = exchange_with_fallback({
                "grant_type": "refresh_token",
                "client_id": CLIENT_ID,
                "refresh_token": refresh_token,
            })
            with open(TOKEN_FILE, "w", encoding="utf-8") as f:
                json.dump(res, f, indent=2)
            return res["access_token"]

    if not AUTH_CODE:
        raise RuntimeError("Aucun token.json ni code d'autorisation fourni.")

    res = exchange_with_fallback({
        "grant_type": "authorization_code",
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "code": AUTH_CODE,
        "audience": API_BASE,
        "redirect_uri": REDIRECT_URI,
    })
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    return res["access_token"]


def load_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "updated_at": None,
        "vehicle": {"name": "Model Y", "state": "unknown", "battery": 0, "odometer": 0},
        "trips": [],
        "charges": [],
        "last_snapshot": None,
    }


def main():
    access_token = get_tokens()
    vehicles = get_json(f"{API_BASE}/api/1/vehicles", access_token).get("response", [])
    if not vehicles:
        raise RuntimeError("Aucun véhicule trouvé sur le compte Tesla.")

    v = vehicles[0]
    vid = v["id"]
    state = v.get("state", "asleep")
    data = load_data()
    now_iso = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    data["updated_at"] = now_iso
    data["vehicle"]["name"] = v.get("display_name") or "Model Y"
    data["vehicle"]["state"] = state

    if state != "online":
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        print(f"Véhicule en veille ({state}). Jeton renouvelé et état sauvegardé.")
        return

    vdata = get_json(f"{API_BASE}/api/1/vehicles/{vid}/vehicle_data", access_token).get("response", {})
    charge = vdata.get("charge_state", {})
    drive = vdata.get("drive_state", {})
    vstate = vdata.get("vehicle_state", {})

    odo_km = round(vstate.get("odometer", 0) * 1.609344, 1)
    soc = charge.get("battery_level", 0)
    charging_state = charge.get("charging_state", "Disconnected")
    energy_added = charge.get("charge_energy_added", 0.0)
    lat = drive.get("latitude")
    lon = drive.get("longitude")

    data["vehicle"]["battery"] = soc
    data["vehicle"]["odometer"] = odo_km

    prev = data.get("last_snapshot")
    if prev:
        dist = round(odo_km - prev.get("odometer", odo_km), 1)
        soc_diff = prev.get("battery", soc) - soc
        if dist >= 1.0 and charging_state != "Charging":
            kwh_est = round(max(soc_diff, 0) * 0.60, 2)
            wh_km = round((kwh_est * 1000) / dist) if dist > 0 else 0
            start_city = get_city_name(prev.get("lat"), prev.get("lon"))
            end_city = get_city_name(lat, lon)
            data["trips"].insert(0, {
                "date": now_iso,
                "distance_km": dist,
                "start_soc": prev.get("battery"),
                "end_soc": soc,
                "energy_kwh": kwh_est,
                "wh_km": wh_km,
                "start_city": start_city,
                "end_city": end_city,
                "start_coords": [prev.get("lat"), prev.get("lon")],
                "end_coords": [lat, lon],
            })
        elif charging_state in ("Charging", "Complete") and energy_added > 0.2:
            if not data["charges"] or data["charges"][0].get("status") != "Charging":
                data["charges"].insert(0, {
                    "date": now_iso,
                    "status": charging_state,
                    "start_soc": prev.get("battery"),
                    "end_soc": soc,
                    "energy_added_kwh": round(energy_added, 2),
                    "tariff": "Maison",
                    "cost_eur": round(energy_added * DEFAULT_TARIFF_EUR, 2),
                })
            else:
                data["charges"][0]["status"] = charging_state
                data["charges"][0]["end_soc"] = soc
                data["charges"][0]["energy_added_kwh"] = round(energy_added, 2)
                data["charges"][0]["cost_eur"] = round(energy_added * DEFAULT_TARIFF_EUR, 2)

    data["last_snapshot"] = {
        "timestamp": now_iso,
        "odometer": odo_km,
        "battery": soc,
        "lat": lat,
        "lon": lon,
    }

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"Données mises à jour : {odo_km} km, {soc}% batterie.")


if __name__ == "__main__":
    main()

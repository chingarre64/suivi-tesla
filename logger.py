import os
import json
import time
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timezone

# Noms exacts des secrets présents dans ton workflow GitHub Actions
CLIENT_ID = os.environ.get("TESLA_CLIENT_ID", "").strip()
CLIENT_SECRET = os.environ.get("TESLA_CLIENT_SECRET", "").strip()
REFRESH_TOKEN_SECRET = os.environ.get("TESLA_REFRESH_TOKEN", "").strip()
VIN_SECRET = os.environ.get("TESLA_VIN", "").strip()
AUTH_CODE = os.environ.get("TESLA_AUTH_CODE", "").strip()
REDIRECT_URI = "https://chingarre64.github.io/suivi-tesla/"

API_BASE = "https://fleet-api.prd.eu.vn.cloud.tesla.com"
TOKEN_URL = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"

TOKEN_FILE = "token.json"
DATA_FILE = "data.json"
STATE_FILE = "state.json"

TARIF_KWH = 0.17


def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def post_form(url, params):
    encoded = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_json(url, access_token):
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_valid_token():
    token_data = load_json(TOKEN_FILE, {})
    now = time.time()

    # 1. Jeton d'accès encore valide dans token.json
    if token_data.get("access_token") and token_data.get("expires_at", 0) > now + 300:
        return token_data["access_token"]

    # 2. Rafraîchissement via token.json puis via le secret TESLA_REFRESH_TOKEN
    candidates = []
    if token_data.get("refresh_token"):
        candidates.append(("token.json", token_data["refresh_token"]))
    if REFRESH_TOKEN_SECRET and REFRESH_TOKEN_SECRET != token_data.get("refresh_token"):
        candidates.append(("TESLA_REFRESH_TOKEN", REFRESH_TOKEN_SECRET))

    for source_name, r_token in candidates:
        try:
            res = post_form(TOKEN_URL, {
                "grant_type": "refresh_token",
                "client_id": CLIENT_ID,
                "refresh_token": r_token,
            })
            res["expires_at"] = now + res.get("expires_in", 28800)
            save_json(TOKEN_FILE, res)
            print(f"Jeton rafraîchi avec succès depuis {source_name}.")
            return res["access_token"]
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="ignore")
            print(f"Échec refresh via {source_name} (HTTP {e.code}) : {body}")
        except Exception as e:
            print(f"Échec refresh via {source_name} : {e}")

    # 3. Secours via TESLA_AUTH_CODE si renseigné
    if AUTH_CODE:
        res = post_form(TOKEN_URL, {
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "code": AUTH_CODE,
            "redirect_uri": REDIRECT_URI,
            "audience": API_BASE,
        })
        res["expires_at"] = now + res.get("expires_in", 28800)
        save_json(TOKEN_FILE, res)
        print("Nouveau jeton généré depuis TESLA_AUTH_CODE.")
        return res["access_token"]

    raise RuntimeError(
        "Le secret TESLA_REFRESH_TOKEN a déjà été utilisé/expiré (401) et aucun TESLA_AUTH_CODE n'est défini."
    )


def reverse_geocode(lat, lon):
    if lat is None or lon is None:
        return "Position inconnue"
    try:
        url = (
            f"https://nominatim.openstreetmap.org/reverse?format=jsonv2"
            f"&lat={lat}&lon={lon}&zoom=14&addressdetails=1"
        )
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "SuiviTeslaModelY/1.0 (github.com/chingarre64/suivi-tesla)"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        addr = info.get("address", {})
        city = (
            addr.get("city")
            or addr.get("town")
            or addr.get("village")
            or addr.get("municipality")
            or addr.get("suburb")
        )
        return city if city else f"{round(lat, 3)}, {round(lon, 3)}"
    except Exception as e:
        print(f"Erreur géocodage : {e}")
        return f"{round(lat, 3)}, {round(lon, 3)}"


def extract_coords(vdata):
    drive = vdata.get("drive_state", {}) or {}
    loc = vdata.get("location_data", {}) or {}
    lat = drive.get("latitude") if drive.get("latitude") is not None else loc.get("latitude")
    lon = drive.get("longitude") if drive.get("longitude") is not None else loc.get("longitude")
    return lat, lon


def fetch_vehicle_data(vid, access_token):
    url_with_loc = (
        f"{API_BASE}/api/1/vehicles/{vid}/vehicle_data"
        f"?endpoints=charge_state%3Bdrive_state%3Blocation_data%3Bvehicle_state"
    )
    try:
        return get_json(url_with_loc, access_token).get("response", {})
    except urllib.error.HTTPError as e:
        if e.code == 403:
            print("Accès GPS (location_data) refusé (403) — bascule automatique sans GPS.")
            url_no_loc = (
                f"{API_BASE}/api/1/vehicles/{vid}/vehicle_data"
                f"?endpoints=charge_state%3Bdrive_state%3Bvehicle_state"
            )
            return get_json(url_no_loc, access_token).get("response", {})
        raise


def main():
    access_token = get_valid_token()

    vehicles = get_json(f"{API_BASE}/api/1/vehicles", access_token).get("response", [])
    if not vehicles:
        print("Aucun véhicule trouvé sur le compte.")
        return

    vehicle = vehicles[0]
    if VIN_SECRET:
        for v in vehicles:
            if v.get("vin") == VIN_SECRET:
                vehicle = v
                break

    vid = vehicle["id"]
    state_str = vehicle.get("state", "asleep")

    now_iso = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    now_date = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
    now_time = datetime.now(timezone.utc).astimezone().strftime("%H:%M")

    data = load_json(DATA_FILE, {
        "vehicle": {},
        "trips": [],
        "charges": [],
    })
    state = load_json(STATE_FILE, {})

    if state_str != "online":
        print(f"Véhicule en veille ({state_str}) à {now_time} — pas de réveil forcé.")
        data["vehicle"]["state"] = state_str
        data["vehicle"]["last_update"] = now_time

        if state.get("in_trip") and state.get("last_online_odo") is not None:
            dist = round(state["last_online_odo"] - state["trip_start_odo"], 1)
            if dist >= 0.5:
                soc_diff = max(0, state["trip_start_soc"] - state["last_online_soc"])
                energy_kwh = round(soc_diff * 0.60, 2)
                if energy_kwh == 0 and dist > 0:
                    energy_kwh = round(dist * 0.15, 2)
                conso = round((energy_kwh / dist) * 100, 1) if dist > 0 else 0
                start_city = reverse_geocode(state.get("trip_start_lat"), state.get("trip_start_lon"))
                end_city = reverse_geocode(state.get("last_online_lat"), state.get("last_online_lon"))
                data["trips"].insert(0, {
                    "date": state.get("trip_start_date", now_date),
                    "start_time": state.get("trip_start_time", now_time),
                    "end_time": state.get("last_online_time", now_time),
                    "start_loc": start_city,
                    "end_loc": end_city,
                    "distance_km": dist,
                    "start_soc": state["trip_start_soc"],
                    "end_soc": state["last_online_soc"],
                    "energy_kwh": energy_kwh,
                    "consumption_kwh_100": conso,
                })
            state["in_trip"] = False

        if state.get("in_charge") and state.get("last_charge_added", 0) > 0.1:
            added = round(state["last_charge_added"], 2)
            cost = round(added * TARIF_KWH, 2)
            loc_name = reverse_geocode(state.get("charge_lat"), state.get("charge_lon"))
            data["charges"].insert(0, {
                "date": state.get("charge_start_date", now_date),
                "start_time": state.get("charge_start_time", now_time),
                "end_time": state.get("last_online_time", now_time),
                "location": loc_name,
                "start_soc": state.get("charge_start_soc", 0),
                "end_soc": state.get("last_online_soc", 0),
                "energy_added_kwh": added,
                "cost_eur": cost,
            })
            state["in_charge"] = False

        save_json(DATA_FILE, data)
        save_json(STATE_FILE, state)
        return

    vdata = fetch_vehicle_data(vid, access_token)

    charge = vdata.get("charge_state", {}) or {}
    drive = vdata.get("drive_state", {}) or {}
    vstate = vdata.get("vehicle_state", {}) or {}

    soc = charge.get("battery_level", data["vehicle"].get("battery_level", 0))
    est_range_km = round(charge.get("est_battery_range", 0) * 1.60934)
    odo_km = round(vstate.get("odometer", 0) * 1.60934, 1)
    charging_state = charge.get("charging_state", "Disconnected")
    shift_state = drive.get("shift_state")
    speed = drive.get("speed") or 0
    lat, lon = extract_coords(vdata)

    data["vehicle"] = {
        "display_name": vdata.get("display_name", "Tesla Model Y"),
        "state": "online",
        "battery_level": soc,
        "est_range_km": est_range_km,
        "odometer_km": odo_km,
        "charging_state": charging_state,
        "last_update": now_time,
    }

    is_driving = shift_state in ("D", "R", "N") or speed > 0
    prev_odo = state.get("last_online_odo", odo_km)

    if is_driving or (odo_km - prev_odo >= 0.5 and not state.get("in_trip")):
        if not state.get("in_trip"):
            state["in_trip"] = True
            state["trip_start_odo"] = prev_odo if (odo_km - prev_odo >= 0.5) else odo_km
            state["trip_start_soc"] = state.get("last_online_soc", soc)
            state["trip_start_date"] = now_date
            state["trip_start_time"] = now_time
            state["trip_start_lat"] = state.get("last_online_lat", lat)
            state["trip_start_lon"] = state.get("last_online_lon", lon)
    else:
        if state.get("in_trip"):
            dist = round(odo_km - state["trip_start_odo"], 1)
            if dist >= 0.5:
                soc_diff = max(0, state["trip_start_soc"] - soc)
                energy_kwh = round(soc_diff * 0.60, 2)
                if energy_kwh == 0 and dist > 0:
                    energy_kwh = round(dist * 0.15, 2)
                conso = round((energy_kwh / dist) * 100, 1) if dist > 0 else 0
                start_city = reverse_geocode(state.get("trip_start_lat"), state.get("trip_start_lon"))
                end_city = reverse_geocode(lat, lon)
                data["trips"].insert(0, {
                    "date": state.get("trip_start_date", now_date),
                    "start_time": state.get("trip_start_time", now_time),
                    "end_time": now_time,
                    "start_loc": start_city,
                    "end_loc": end_city,
                    "distance_km": dist,
                    "start_soc": state["trip_start_soc"],
                    "end_soc": soc,
                    "energy_kwh": energy_kwh,
                    "consumption_kwh_100": conso,
                })
            state["in_trip"] = False

    if charging_state == "Charging":
        added_now = charge.get("charge_energy_added", 0) or 0
        if not state.get("in_charge"):
            state["in_charge"] = True
            state["charge_start_date"] = now_date
            state["charge_start_time"] = now_time
            state["charge_start_soc"] = soc
            state["charge_lat"] = lat
            state["charge_lon"] = lon
        state["last_charge_added"] = added_now
    else:
        if state.get("in_charge"):
            added = round(state.get("last_charge_added", 0), 2)
            if added > 0.1:
                cost = round(added * TARIF_KWH, 2)
                loc_name = reverse_geocode(state.get("charge_lat", lat), state.get("charge_lon", lon))
                data["charges"].insert(0, {
                    "date": state.get("charge_start_date", now_date),
                    "start_time": state.get("charge_start_time", now_time),
                    "end_time": now_time,
                    "location": loc_name,
                    "start_soc": state.get("charge_start_soc", soc),
                    "end_soc": soc,
                    "energy_added_kwh": added,
                    "cost_eur": cost,
                })
            state["in_charge"] = False
            state["last_charge_added"] = 0

    state["last_online_odo"] = odo_km
    state["last_online_soc"] = soc
    state["last_online_time"] = now_time
    if lat is not None and lon is not None:
        state["last_online_lat"] = lat
        state["last_online_lon"] = lon

    save_json(DATA_FILE, data)
    save_json(STATE_FILE, state)
    print(f"Mise à jour réussie à {now_iso} — Batterie {soc}%, Odo {odo_km} km, GPS: {lat}, {lon}")


if __name__ == "__main__":
    main()

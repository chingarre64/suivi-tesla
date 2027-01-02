import os
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime

API_BASE = "https://fleet-api.prd.eu.vn.cloud.tesla.com"
TOKEN_URL = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
TOKEN_FILE = "token.json"
DATA_FILE = "data.json"
DEFAULT_TARIFF_EUR = 0.20
WAKE_INTERVAL_SECONDS = 2 * 3600  # Réveille la voiture au max toutes les 2h si elle dort


def post_form(url, payload):
    data = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_json(url, token):
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_json(url, token):
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_tokens():
    client_id = os.environ["TESLA_CLIENT_ID"]
    client_secret = os.environ["TESLA_CLIENT_SECRET"]

    with open(TOKEN_FILE, "r", encoding="utf-8") as f:
        tokens = json.load(f)

    now = time.time()
    # Réutilise l'access_token s'il reste plus d'1 heure de validité
    if tokens.get("access_token") and tokens.get("expires_at", 0) > now + 3600:
        print("Utilisation de l'access_token en cache (pas de rotation).")
        return tokens["access_token"]

    refresh_token = tokens.get("refresh_token")
    if not refresh_token:
        raise RuntimeError("refresh_token manquant dans token.json")

    res = post_form(
        TOKEN_URL,
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
        },
    )

    tokens["access_token"] = res["access_token"]
    if res.get("refresh_token"):
        tokens["refresh_token"] = res["refresh_token"]
    tokens["expires_at"] = now + res.get("expires_in", 28800)
    tokens["updated_at"] = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        json.dump(tokens, f, indent=2)

    print("Nouveau jeton sauvegardé (valable ~8h).")
    return tokens["access_token"]


def wake_up_vehicle(vid, access_token):
    print("Envoi de la commande wake_up au véhicule...")
    try:
        res = post_json(f"{API_BASE}/api/1/vehicles/{vid}/wake_up", access_token)
        state = res.get("response", {}).get("state", "asleep")
        if state == "online":
            return state
    except Exception as e:
        print(f"Erreur wake_up : {e}")
        return "asleep"

    # Attend jusqu'à 45 secondes que le véhicule passe en ligne
    for attempt in range(9):
        time.sleep(5)
        try:
            vehicles = get_json(f"{API_BASE}/api/1/vehicles", access_token).get("response", [])
            if vehicles:
                state = vehicles[0].get("state", "asleep")
                print(f"Attente réveil ({attempt + 1}/9) : {state}")
                if state == "online":
                    return state
        except Exception as e:
            print(f"Erreur vérification état : {e}")
    return "asleep"


def get_city_name(lat, lon):
    if lat is None or lon is None:
        return "Position inconnue"
    try:
        url = (
            f"https://nominatim.openstreetmap.org/reverse"
            f"?format=json&lat={lat}&lon={lon}&zoom=10&addressdetails=1"
        )
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "SuiviTeslaModelY/1.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        addr = info.get("address", {})
        return (
            addr.get("city")
            or addr.get("town")
            or addr.get("village")
            or addr.get("municipality")
            or "Position inconnue"
        )
    except Exception:
        return "Position inconnue"


def load_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "updated_at": "",
        "vehicle": {
            "display_name": "Tesla Model Y",
            "name": "Model Y",
            "state": "asleep",
            "battery": 0,
            "battery_level": 0,
            "odometer": 0,
            "odometer_km": 0,
            "est_range_km": 0,
            "charging_state": "Disconnected",
        },
        "trips": [],
        "charges": [],
        "last_snapshot": None,
        "last_online_at": 0,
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
    now_ts = time.time()
    now_iso = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    data["updated_at"] = now_iso
    data["vehicle"]["name"] = v.get("display_name") or "Model Y"

    # Si le véhicule dort et que la dernière vraie lecture date de plus de 2h, on le réveille
    last_online_at = data.get("last_online_at", 0)
    if state != "online" and (now_ts - last_online_at) >= WAKE_INTERVAL_SECONDS:
        state = wake_up_vehicle(vid, access_token)

    data["vehicle"]["state"] = state

    if state != "online":
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        print(f"Véhicule en veille ({state}). État sauvegardé.")
        return

    vdata = get_json(
        f"{API_BASE}/api/1/vehicles/{vid}/vehicle_data?endpoints=charge_state%3Blocation_data%3Bvehicle_state",
        access_token,
    ).get("response", {})
    charge = vdata.get("charge_state", {})
    drive = vdata.get("drive_state", {})
    vstate = vdata.get("vehicle_state", {})

    odo_km = round(vstate.get("odometer", 0) * 1.609344, 1)
    soc = charge.get("battery_level", 0)
    charging_state = charge.get("charging_state", "Disconnected")
    energy_added = charge.get("charge_energy_added", 0.0)
    lat = drive.get("latitude")
    lon = drive.get("longitude")
    is_parked = drive.get("shift_state") in (None, "P")
    is_locked = vstate.get("locked", False)

    data["last_online_at"] = now_ts
    data["vehicle"]["battery"] = soc
    data["vehicle"]["odometer"] = odo_km
    data["vehicle"]["battery_level"] = soc
    data["vehicle"]["odometer_km"] = odo_km
    data["vehicle"]["est_range_km"] = round(charge.get("est_battery_range", 0) * 1.609344)
    data["vehicle"]["charging_state"] = charging_state

    prev = data.get("last_snapshot")
    should_update_snapshot = prev is None

    if prev:
        dist = round(odo_km - prev.get("odometer", odo_km), 1)
        soc_diff = prev.get("battery", soc) - soc
        if dist >= 1.0 and charging_state != "Charging":
            if is_parked and is_locked:
                kwh_est = round(max(soc_diff, 0) * 0.60, 2)
                wh_km = round((kwh_est * 1000) / dist) if dist > 0 else 0
                start_city = get_city_name(prev.get("lat"), prev.get("lon"))
                end_city = get_city_name(lat, lon)
                data["trips"].insert(
                    0,
                    {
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
                    },
                )
                should_update_snapshot = True
            else:
                print(
                    f"Trajet en cours ({dist} km) — en attente d'arrêt + verrouillage "
                    f"(parked={is_parked}, locked={is_locked})."
                )
        elif charging_state in ("Charging", "Complete") and energy_added > 0.2:
            if not data["charges"] or data["charges"][0].get("status") != "Charging":
                data["charges"].insert(
                    0,
                    {
                        "date": now_iso,
                        "status": charging_state,
                        "start_soc": prev.get("battery"),
                        "end_soc": soc,
                        "energy_added_kwh": round(energy_added, 2),
                        "tariff": "Maison",
                        "cost_eur": round(energy_added * DEFAULT_TARIFF_EUR, 2),
                    },
                )
            else:
                data["charges"][0]["status"] = charging_state
                data["charges"][0]["end_soc"] = soc
                data["charges"][0]["energy_added_kwh"] = round(energy_added, 2)
                data["charges"][0]["cost_eur"] = round(
                    energy_added * DEFAULT_TARIFF_EUR, 2
                )
            should_update_snapshot = True
        elif (soc - prev.get("battery", soc)) >= 2:
            bat_gain = soc - prev.get("battery", soc)
            kwh_est = round(max(energy_added, bat_gain * 0.60), 2)
            data["charges"].insert(
                0,
                {
                    "date": now_iso,
                    "status": "Complete",
                    "start_soc": prev.get("battery"),
                    "end_soc": soc,
                    "energy_added_kwh": kwh_est,
                    "tariff": "Maison",
                    "cost_eur": round(kwh_est * DEFAULT_TARIFF_EUR, 2),
                },
            )
            print(f"Recharge détectée par hausse batterie : +{bat_gain}% ({kwh_est} kWh)")
            should_update_snapshot = True
        elif is_parked and is_locked:
            should_update_snapshot = True

    if should_update_snapshot:
        data["last_snapshot"] = {
            "timestamp": now_iso,
            "odometer": odo_km,
            "battery": soc,
            "lat": lat,
            "lon": lon,
        }

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(
        f"Mise à jour réussie : {soc}% | {odo_km} km | GPS: {lat}, {lon} "
        f"| parked={is_parked} | locked={is_locked}"
    )


if __name__ == "__main__":
    main()

# Accès à Garmin Connect, calculs (forme, récap) et réglages.
"""Moteur de données : connexion Garmin, forme, récap, notifications."""
import base64
import copy
import hashlib
import json
import smtplib
import ssl
import sys
import time
import datetime as dt
from pathlib import Path
from email.message import EmailMessage
from urllib.parse import urlparse

import requests

DIR = Path.home() / ".garmin_dashboard"
DIR.mkdir(exist_ok=True)
CACHE, KEY_FILE, TOKEN_FILE = DIR / "cache.json", DIR / "api_key.txt", DIR / "token.json"
BLOCK_FILE = DIR / "token_block.json"
SETTINGS_FILE = DIR / "settings.json"
BASE = "https://personal.connectapi.garmin.com"
TOKEN_URL = BASE + "/personalapitoken-service/personal-api/personal-api-key/token"

BG, CARD, FG, MUTED = "#14171c", "#1d222a", "#e6e9ef", "#9aa4b2"
C_RUN, C_BIKE, C_ALT, C_HR = "#ff7a45", "#3ea6ff", "#7ee081", "#ff5d73"
ZONES = ["#8ecae6", "#7ee081", "#ffd166", "#ff7a45", "#ff5d73"]



def resource(name):
    return str(Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / name)


# ---------------------------------------------------------------- données
# course, vélo ou autre
def sport_of(key):
    k = (key or "").lower()
    if "running" in k:
        return "Course"
    if "cycling" in k or "biking" in k or "ride" in k:
        return "Vélo"
    return "Autre"


KEEP = ["activityId", "workoutId", "activityName", "startTimeLocal", "distance", "duration", "elapsedDuration", "movingDuration", "averageHR", "maxHR",
        "elevationGain", "calories", "activityType", "averageRunningCadenceInStepsPerMinute",
        "avgPower", "normPower", "vO2MaxValue", "activityTrainingLoad", "fastestSplit_1000",
        "fastestSplit_5000", "fastestSplit_10000", "fastestSplit_21098", "fastestSplit_42195"] + [f"hrTimeInZone_{i}" for i in range(1, 6)]


# ---------------------------------------------------------------- accès officiel (Personal API)
class ApiError(Exception):
    # kind : « key » (clé refusée), « limit » (trop de demandes), « net », « garmin »
    def __init__(self, msg, kind="garmin"):
        super().__init__(msg)
        self.kind = kind


# clé API personnelle créée sur Garmin Connect Web
def load_key():
    try:
        return KEY_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def save_key(key):
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(key.strip(), encoding="utf-8")


def connected():
    return bool(load_key())


def logout():
    for f in (KEY_FILE, TOKEN_FILE):
        try:
            f.unlink()
        except Exception:
            pass


def _jwt_exp(token):
    try:
        p = token.split(".")[1]
        p += "=" * (-len(p) % 4)
        return float(json.loads(base64.urlsafe_b64decode(p)).get("exp", 0))
    except Exception:
        return 0.0


# message et durée d'attente quand Garmin limite les demandes de jeton
def _limit_error(r):
    try:
        wait = int((r.json() or {}).get("retryInSeconds") or 0)
    except Exception:
        wait = 0
    if wait < 0:  # compte bloqué : inutile de redemander tout de suite
        return ApiError("Garmin bloque les demandes de connexion pour ce compte (trop de tentatives). "
                        "N'essaie plus pendant plusieurs heures.", "limit"), 3600
    wait = max(wait, 60)
    return ApiError(f"Garmin limite les requêtes pour le moment. Réessaie dans {max(1, round(wait / 60))} min.", "limit"), wait


# jeton d'accès (24 h), échangé contre la clé et mis en cache
def bearer(force=False):
    key = load_key()
    if not key:
        raise ApiError("Aucune clé API Garmin enregistrée.", "key")
    fp = hashlib.sha256(key.encode()).hexdigest()
    if not force:
        try:
            c = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
            if c.get("fp") == fp and float(c.get("exp", 0)) - time.time() > 3600:
                return c["token"]
        except Exception:
            pass
        try:  # Garmin vient de limiter les demandes : attendre sans redemander
            b = json.loads(BLOCK_FILE.read_text(encoding="utf-8"))
            if b.get("fp") == fp and float(b.get("until", 0)) > time.time():
                raise ApiError(b.get("msg") or "Garmin limite les requêtes pour le moment.", "limit")
        except ApiError:
            raise
        except Exception:
            pass
    for attempt in range(2):
        try:
            r = requests.post(TOKEN_URL, headers={"Authorization": "ApiKey " + key, "Accept": "*/*"}, timeout=30)
        except requests.RequestException as e:
            if attempt == 0:
                time.sleep(1.5)
                continue
            raise ApiError("Impossible de joindre Garmin. Vérifie ta connexion Internet puis réessaie.", "net") from e
        if r.status_code == 401:
            raise ApiError("Clé API Garmin refusée ou expirée. Crée une nouvelle clé sur Garmin Connect Web puis recolle-la. "
                           "Si elle est active, réessaie plus tard : Garmin refuse parfois une clé valide.", "key")
        if r.status_code == 429:
            err, wait = _limit_error(r)
            try:
                BLOCK_FILE.write_text(json.dumps({"fp": fp, "until": time.time() + wait, "msg": str(err)}), encoding="utf-8")
            except Exception:
                pass
            raise err
        if r.status_code >= 500:
            if attempt == 0:  # erreur passagère de Garmin : une seule nouvelle tentative
                time.sleep(1.5)
                continue
            raise ApiError(f"Garmin est momentanément indisponible (erreur {r.status_code}). Réessaie dans quelques minutes.")
        if not r.ok:
            if r.status_code == 403:
                raise ApiError("Garmin a bloqué la demande (403). Si tu utilises un VPN, coupe-le puis réessaie.")
            raise ApiError(f"Garmin a refusé la demande ({r.status_code}). Réessaie plus tard.")
        token = r.text.strip()
        exp = _jwt_exp(token) or time.time() + 24 * 3600
        try:
            TOKEN_FILE.write_text(json.dumps({"fp": fp, "token": token, "exp": exp}), encoding="utf-8")
            BLOCK_FILE.unlink()
        except Exception:
            pass
        return token


def api_get(path, params=None):
    for attempt in range(2):
        try:
            r = requests.get(BASE + path, params=params, timeout=40,
                             headers={"Authorization": "Bearer " + bearer(force=attempt > 0), "Accept": "*/*"})
        except ApiError:
            raise
        except requests.RequestException as e:
            raise ApiError("Impossible de joindre Garmin. Vérifie ta connexion Internet puis réessaie.", "net") from e
        if r.status_code == 401 and attempt == 0:
            continue
        if r.status_code == 429:
            raise ApiError("Garmin limite les requêtes pour le moment. Réessaie dans quelques minutes.", "limit")
        if r.status_code == 204 or (r.ok and not r.content):
            return None
        if r.status_code >= 500:
            raise ApiError(f"Garmin est momentanément indisponible (erreur {r.status_code}). Réessaie dans quelques minutes.")
        if not r.ok:
            raise ApiError(f"Garmin a refusé la demande ({r.status_code}). Réessaie plus tard.")
        try:
            return r.json()
        except ValueError as e:
            raise ApiError("Réponse Garmin illisible.") from e


# lecture seule des données Garmin via l'API officielle
class Garmin:
    def login(self, *_):
        bearer()
        return True

    # activités, de la plus récente à la plus ancienne
    def get_activities(self, start=0, limit=20):
        out, pos = [], 0
        while len(out) < start + limit:
            page = api_get("/activitylist-service/activities/search/activities", {"start": pos, "limit": 100})
            if not isinstance(page, list) or not page:
                break
            out += page
            pos += len(page)
            if len(page) < 100:
                break
        return out[start:start + limit]

    def get_activity(self, aid):
        return api_get(f"/activity-service/activity/{int(aid)}") or {}

    # tours de l'activité (résumé des splits fourni par l'API)
    def get_activity_splits(self, aid):
        laps = []
        for s in (self.get_activity(aid).get("splitSummaries") or []):
            laps.append({"distance": s.get("distance"), "duration": s.get("duration"),
                         "averageHR": s.get("averageHR"), "maxHR": s.get("maxHR"),
                         "elevationGain": s.get("elevationGain")})
        return {"lapDTOs": laps}

    def get_activity_details(self, *_a, **_k):
        return {}

    def get_sleep_data(self, day):
        return {"dailySleepDTO": api_get("/sleep-service/sleep/dailySleep", {"date": day}) or {}, "restingHeartRate": None}

    def get_heart_rates(self, day):
        d = api_get("/wellness-service/wellness/dailyHeartRate", {"date": day}) or {}
        return {"restingHeartRate": d.get("restingHeartRate")}

    # résumé d'une journée : pas, FC au repos, Body Battery, stress
    def get_stats(self, day):
        doc = api_get("/usersummary-service/v2/dailysummaries", {"startDate": day, "endDate": day}) or {}
        for d in (doc.get("data") or []):
            mv, hr = d.get("movement") or {}, d.get("heartRate") or {}
            st, bb = d.get("stress") or {}, d.get("bodyBattery") or {}
            return {"totalSteps": (mv.get("steps") or {}).get("value"), "restingHeartRate": hr.get("restingValue"),
                    "bodyBatteryHighestValue": bb.get("maxValue"), "bodyBatteryLowestValue": bb.get("minValue"),
                    "averageStressLevel": st.get("avgLevel")}
        return {}

    # santé jour par jour sur « days » jours (pas, FC au repos, Body Battery, stress, sommeil)
    def health_range(self, days):
        today = dt.date.today()
        first = today - dt.timedelta(days=days - 1)
        rows = {}
        doc = api_get("/usersummary-service/v2/dailysummaries",
                      {"startDate": first.isoformat(), "endDate": today.isoformat()}) or {}
        for d in (doc.get("data") or []):
            day = str(d.get("calendarDate") or "")[:10]
            if not day:
                continue
            mv, hr = d.get("movement") or {}, d.get("heartRate") or {}
            st, bb = d.get("stress") or {}, d.get("bodyBattery") or {}
            rows[day] = {"date": day, "steps": (mv.get("steps") or {}).get("value"),
                         "rhr": hr.get("restingValue"), "bb_high": bb.get("maxValue"),
                         "bb_low": bb.get("minValue"), "stress": st.get("avgLevel")}
        start = first
        while start <= today:  # le sommeil se demande par tranches de 31 jours
            end = min(today, start + dt.timedelta(days=30))
            for sl in (api_get("/sleep-service/sleep/dailySleepSummariesByDate",
                               {"startDate": start.isoformat(), "endDate": end.isoformat()}) or []):
                day = str((sl or {}).get("calendarDate") or "")[:10]
                if day:
                    rows.setdefault(day, {"date": day})["sleep_h"] = (sl.get("sleepTimeSeconds") or 0) / 3600 or None
            start = end + dt.timedelta(days=1)
        return [rows[k] for k in sorted(rows)]

    # VO₂max la plus récente
    def get_max_metrics_latest(self):
        today = dt.date.today()
        first = (today - dt.timedelta(days=14)).isoformat()
        data = api_get(f"/metrics-service/metrics/maxmet/daily/{first}/{today.isoformat()}") or []
        for item in reversed(data):
            g = (item or {}).get("generic") or {}
            if g.get("vo2MaxPreciseValue") or g.get("vo2MaxValue"):
                return {"generic": g}
        return {}

    # prédictions de course : absentes de l'API personnelle officielle
    def get_race_predictions(self):
        return {}

    def get_workout_by_id(self, *_):
        return None

    def get_workouts(self, *_):
        return []


# connexion puis téléchargement des activités et de la santé
def fetch_all(key, _mfa_cb=None):
    key = (key or "").strip() or load_key()  # sans nouvelle clé : réutilise celle enregistrée
    if not key:
        raise ApiError("Aucune clé API Garmin enregistrée.", "key")
    old = load_key()
    save_key(key)
    g = Garmin()
    try:
        g.login()
    except ApiError as e:
        if e.kind == "key":  # clé refusée par Garmin (401) : ne la garde pas
            if old and old != key:
                save_key(old)  # remet l'ancienne clé, encore valable
            else:
                logout()
        raise  # sinon (limite, panne, réseau) : la clé reste enregistrée
    acts = g.get_activities(0, 600)
    health = g.health_range(45)
    slim = [{k: a.get(k) for k in KEEP} for a in acts]
    CACHE.write_text(json.dumps({"acts": slim, "health": health}), encoding="utf-8")
    return slim, health


# message clair pour un échec de connexion Garmin
def login_error(e):
    if isinstance(e, ApiError):
        return str(e)
    t, low = str(e), str(e).lower()
    if any(k in low for k in ("clé", "api key", "refusée", "expirée")):
        return "Clé API Garmin refusée ou expirée. Crée une nouvelle clé sur Garmin Connect Web puis recolle-la."
    if any(k in low for k in ("limite", "429", "too many", "rate")):
        return "Garmin limite les requêtes pour le moment. Réessaie dans quelques minutes."
    if any(k in low for k in ("joindre", "connexion", "timeout", "timed out", "network", "ssl", "resolve", "http")):
        return "Impossible de joindre Garmin. Vérifie ta connexion Internet puis réessaie."
    return "La connexion a échoué : " + t


# convertit une valeur en nombre, ou None
def _float(v):
    try:
        x = float(v)
        return None if x != x else x
    except (TypeError, ValueError):
        return None


# transforme les données en listes triées par date
HEALTH_COLS = ("steps", "rhr", "sleep_h", "bb_high", "bb_low", "stress")

def build_frames(acts, health):
    rows = []
    for a in acts:
        km, mn = (a.get("distance") or 0) / 1000, (a.get("duration") or 0) / 60
        hr = _float(a.get("averageHR"))
        load = a.get("activityTrainingLoad") or (mn * (hr / 160) ** 2 * 1.5 if hr else mn * 0.7)
        try:
            date = dt.datetime.fromisoformat(str(a["startTimeLocal"]))
        except ValueError:
            continue
        r = {"date": date,
             "sport": sport_of((a.get("activityType") or {}).get("typeKey")),
             "name": a.get("activityName") or "", "km": km, "min": mn, "hr": hr,
             "elev": a.get("elevationGain") or 0, "kcal": a.get("calories") or 0,
             "pace": mn / km if km > 0.5 else None,
             "kmh": km / (mn / 60) if mn > 0 else None, "load": load,
             "cad": _float(a.get("averageRunningCadenceInStepsPerMinute")), "power": _float(a.get("avgPower")),
             "vo2": _float(a.get("vO2MaxValue")), "split1k": _float(a.get("fastestSplit_1000")),
             "split5k": _float(a.get("fastestSplit_5000")), "split10k": _float(a.get("fastestSplit_10000")),
             "split21k": _float(a.get("fastestSplit_21098")), "split42k": _float(a.get("fastestSplit_42195")),
             "aid": a.get("activityId"), "id": a["startTimeLocal"], "wid": a.get("workoutId"),
             "pause": (max(a["elapsedDuration"] - a["duration"], 0)
                       if a.get("elapsedDuration") and a.get("duration") else None)}
        for i in range(1, 6):
            r[f"z{i}"] = (a.get(f"hrTimeInZone_{i}") or 0) / 60
        rows.append(r)
    rows.sort(key=lambda r: r["date"])
    hf = []
    for h in health or []:
        d = dict(h)
        try:
            d["date"] = dt.datetime.fromisoformat(str(d.get("date"))[:10])
        except ValueError:
            continue
        for c in HEALTH_COLS:
            if c in d:
                d[c] = _float(d[c])
        hf.append(d)
    hf.sort(key=lambda r: r["date"])
    return rows, hf


# met une allure en forme
def fmt_pace(p):
    if p is None or p != p:
        return "–"
    s = int(round(p * 60))
    return f"{s // 60}:{s % 60:02d} /km"


def fmt_time(s):
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def fmt_dur(m):
    return f"{int(m // 60)}h{int(m % 60):02d}"


# calcule condition, fatigue et forme
def fitness(rows):
    """Fitness (CTL 42 j), fatigue (ATL 7 j) et forme (TSB) à partir de la charge."""
    if not rows:
        return []
    by = {}
    for r in rows:
        day = r["date"].date()
        by[day] = by.get(day, 0) + (r.get("load") or 0)
    day, end, ctl, atl, out, first = min(by), dt.date.today(), 0.0, 0.0, [], True
    while day <= end:
        load = by.get(day, 0)
        if first:
            ctl, atl, first = load, load, False
        else:
            ctl += (load - ctl) / 42
            atl += (load - atl) / 7
        out.append({"date": day, "load": load, "ctl": ctl, "atl": atl, "tsb": ctl - atl})
        day += dt.timedelta(days=1)
    return out


# ---------------------------------------------------------------- récap + notifications
DEFAULTS = {"watch": True, "interval": 10, "popup": True,
            "ntfy": {"on": False, "topic": ""},
            "telegram": {"on": False, "token": "", "chat": ""},
            "discord": {"on": False, "url": ""},
            "email": {"on": False, "host": "smtp.gmail.com", "port": "465", "user": "", "pwd": "", "to": ""}}
CHANNELS = [
    ("ntfy", "ntfy : gratuit, sans compte (recommandé)",
     "Installe l'app « ntfy » (iPhone ou Android), abonne-toi à un nom de sujet secret et difficile à deviner "
     "(ex. garmin-charles-8f3k), puis saisis exactement le même ici.", [("topic", "Sujet ntfy", False)]),
    ("telegram", "Telegram",
     "Crée un bot avec @BotFather (il te donne le token), envoie-lui un message, puis récupère ton Chat ID "
     "avec @userinfobot.", [("token", "Token du bot", True), ("chat", "Chat ID", False)]),
    ("discord", "Discord",
     "Dans un serveur privé : Paramètres du salon > Intégrations > Webhooks > Nouveau webhook, "
     "puis colle l'URL ici. Tu reçois la notif dans l'app Discord.", [("url", "URL du webhook", True)]),
    ("email", "E-mail (SMTP)",
     "Gmail : active la validation en 2 étapes puis crée un « mot de passe d'application ». "
     "Attention : il est stocké en clair sur ton PC.",
     [("host", "Serveur SMTP", False), ("port", "Port (465 ou 587)", False), ("user", "Adresse expéditeur", False),
      ("pwd", "Mot de passe d'application", True), ("to", "Destinataire", False)]),
]
JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


# lit les réglages
def load_settings():
    cfg = copy.deepcopy(DEFAULTS)
    try:
        for k, v in json.loads(SETTINGS_FILE.read_text(encoding="utf-8")).items():
            if isinstance(v, dict) and k in cfg:
                cfg[k].update(v)
            else:
                cfg[k] = v
    except Exception:
        pass
    return cfg


# secrets des canaux : jamais renvoyés à l'interface
SECRETS = {"telegram": ("token",), "discord": ("url",), "email": ("pwd",)}


# copie des réglages sans les secrets, pour l'interface
def public_settings(cfg):
    out = copy.deepcopy(cfg)
    for key in DEFAULTS:
        if not isinstance(out.get(key), dict):
            out[key] = copy.deepcopy(DEFAULTS[key])
    for key, fields in SECRETS.items():
        for f in fields:
            out[key][f] = ""
    return out


# valide les réglages reçus ; garde l'ancien secret si le champ est vide
def save_settings(cfg):
    out = copy.deepcopy(load_settings())
    if isinstance(cfg, dict):
        for key in ("watch", "popup"):
            if key in cfg:
                out[key] = bool(cfg[key])
        try:
            out["interval"] = max(2, min(1440, int(cfg.get("interval", out["interval"]))))
        except (TypeError, ValueError):
            pass
        for key, _, _, fields in CHANNELS:
            v = cfg.get(key)
            if not isinstance(v, dict):
                continue
            out[key]["on"] = bool(v.get("on", out[key]["on"]))
            for f, _, secret in fields:
                x = v.get(f)
                if not isinstance(x, str):
                    continue
                x = x.strip()
                if secret and not x:
                    continue
                out[key][f] = x
    SETTINGS_FILE.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def post_json(url, payload):
    if urlparse(url).scheme != "https":
        raise ValueError("Adresse refusée : https seulement")
    r = requests.post(url, json=payload, timeout=15, headers={"User-Agent": "GarminDashboard/2.0"})
    if not r.ok:
        raise ValueError(f"HTTP Error {r.status_code}")


def send_channel(key, c, title, text):
    if key == "ntfy":
        post_json("https://ntfy.sh/", {"topic": c["topic"].strip(), "title": title, "message": text,
                                       "tags": ["runner"]})
    elif key == "telegram":
        post_json(f"https://api.telegram.org/bot{c['token'].strip()}/sendMessage",
                  {"chat_id": c["chat"].strip(), "text": f"{title}\n\n{text}"})
    elif key == "discord":
        post_json(c["url"].strip(), {"content": f"**{title}**\n{text}"[:1900]})
    elif key == "email":
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = title, c["user"].strip(), c["to"].strip()
        msg.set_content(text)
        port = int(c["port"] or 465)
        if port == 465:
            srv = smtplib.SMTP_SSL(c["host"].strip(), port, timeout=20)
        else:
            srv = smtplib.SMTP(c["host"].strip(), port, timeout=20)
            srv.starttls(context=ssl.create_default_context())
        with srv:
            srv.login(c["user"].strip(), c["pwd"])
            srv.send_message(msg)


def send_all(cfg, title, text):
    res = []
    for key, *_ in CHANNELS:
        if cfg[key]["on"]:
            try:
                send_channel(key, cfg[key], title, text)
                res.append((key, None))
            except Exception as e:
                msg = str(e)
                for f in SECRETS.get(key, ()):  # ne jamais afficher un secret dans l'erreur
                    sec = str(cfg[key].get(f) or "")
                    if len(sec) >= 6:
                        msg = msg.replace(sec, "***")
                res.append((key, msg[:200]))
    return res


def summary(res):
    if not res:
        return "Aucun canal activé (bouton Notifications)"
    return "Récap envoyé : " + " · ".join(f"{k} {'OK' if e is None else 'échec (' + e + ')'}" for k, e in res)


# moyenne des valeurs présentes (None ignorés)
def _mean(vals):
    v = [x for x in vals if x is not None]
    return sum(v) / len(v) if v else None


# construit le récap d'une activité
def make_recap(rows, i):
    r = rows[i]
    run = r["sport"] == "Course"
    prev = [x for x in rows[:i] if x["sport"] == r["sport"]]
    last = prev[-10:]
    col = "pace" if run else "kmh"
    emoji = {"Course": "🏃", "Vélo": "🚴"}.get(r["sport"], "🏅")
    spd = fmt_pace(r["pace"]) if run else (f"{r['kmh']:.1f} km/h" if r["kmh"] is not None else "–")
    L = [("📅", f"{JOURS[r['date'].weekday()]} {r['date']:%d/%m à %Hh%M}"),
         ("📏", f"{r['km']:.1f} km en {fmt_dur(r['min'])} ({spd})")]
    if r["hr"] is not None:
        L.append(("❤️", f"FC moyenne {r['hr']:.0f} bpm"))
    z = [r[f"z{k}"] for k in range(1, 6)]
    if sum(z) > 0:
        k = max(range(5), key=lambda j: z[j])
        L.append(("📊", f"Zone principale : Z{k + 1} ({z[k] / sum(z) * 100:.0f} %)"))
    L.append(("⛰️", f"D+ {r['elev']:.0f} m · {r['kcal']:.0f} kcal · charge {r['load']:.0f}"))
    if len(last) >= 3:
        recent = _mean(x[col] for x in last)
        if r[col] is not None and recent is not None:
            d = r[col] - recent
            if run:
                L.append(("⚡", f"{abs(d * 60):.0f} s/km plus {'rapide' if d < 0 else 'lent'} que ta moyenne récente"))
            else:
                L.append(("⚡", f"{abs(d):.1f} km/h plus {'rapide' if d > 0 else 'lent'} que ta moyenne récente"))
        km_recent = _mean(x["km"] for x in last)
        if km_recent:
            L.append(("📈", f"Distance {(r['km'] / km_recent - 1) * 100:+.0f} % vs ta moyenne récente"))
    paused = r["pause"] is not None and r["pause"] > 60
    if paused:
        L.append(("⏸️", f"Pause de {r['pause'] / 60:.0f} min : sortie non comptée dans les records"))
    prevc = [x for x in prev if x["pause"] is None or x["pause"] <= 60]
    if prevc and not paused:
        if r["km"] > max(x["km"] for x in prevc):
            L.append(("🏆", f"Ta plus longue sortie en {r['sport'].lower()} !"))
        thr = 5 if run else 20
        s = [x for x in prevc if x["km"] >= thr and x[col] is not None]
        if r["km"] >= thr and r[col] is not None and s and (
                (run and r["pace"] < min(x["pace"] for x in s)) or (not run and r["kmh"] > max(x["kmh"] for x in s))):
            L.append(("🏆", f"Meilleure {'allure' if run else 'vitesse'} sur ≥ {thr} km !"))
        if r["elev"] > 0 and r["elev"] > max(x["elev"] for x in prevc):
            L.append(("🏆", "Plus gros dénivélé de ta série"))
    monday = r["date"].replace(hour=0, minute=0, second=0, microsecond=0) - dt.timedelta(days=r["date"].weekday())
    wk = [x for x in rows[:i + 1] if x["date"] >= monday]
    L.append(("🗓️", f"Semaine : {sum(x['km'] for x in wk):.0f} km · {len(wk)} séance(s) · {sum(x['min'] for x in wk) / 60:.1f} h"))
    f = fitness(rows[:i + 1])[-1]
    L.append(("💪", f"Fitness {f['ctl']:.0f} · fatigue {f['atl']:.0f} · forme {f['tsb']:+.0f}"))
    title = f"{r['name'] or r['sport']} · {r['km']:.1f} km"
    badges = [("record", b) for a, b in L if a == "🏆"]
    badges += [("good" if "rapide" in b else "bad", b) for a, b in L if a == "⚡"]
    badges += [("info", b) for a, b in L if a == "📈"]
    return {"title": title, "title_phone": f"{emoji} {title}", "badges": badges,
            "phone": "\n".join(f"{a} {b}" for a, b in L), "app": "\n".join(f"• {b}" for _, b in L)}



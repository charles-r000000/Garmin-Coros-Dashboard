# Accès à Garmin Connect, calculs (forme, récap) et réglages.
"""Moteur de données : connexion Garmin, forme, récap, notifications."""
import copy
import json
import smtplib
import ssl
import sys
import threading
import urllib.request
import datetime as dt
from pathlib import Path
from email.message import EmailMessage
from urllib.parse import urlparse

import numpy as np
import pandas as pd
from garminconnect import Garmin

DIR = Path.home() / ".garmin_dashboard"
DIR.mkdir(exist_ok=True)
CACHE, TOKENS, EMAIL_FILE = DIR / "cache.json", DIR / "tokens", DIR / "email.txt"
SETTINGS_FILE = DIR / "settings.json"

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
        "fastestSplit_5000"] + [f"hrTimeInZone_{i}" for i in range(1, 6)]


# connexion puis téléchargement des activités et de la santé
def fetch_all(email, password, mfa_cb):
    api = Garmin(email, password, prompt_mfa=mfa_cb)
    api.login(str(TOKENS))
    acts = api.get_activities(0, 600)
    health, today = [], dt.date.today()
    for i in range(45):
        d = (today - dt.timedelta(days=i)).isoformat()
        row = {"date": d}
        try:
            s = api.get_stats(d)
            row.update(steps=s.get("totalSteps"), rhr=s.get("restingHeartRate"),
                       bb_high=s.get("bodyBatteryHighestValue"),
                       bb_low=s.get("bodyBatteryLowestValue"),
                       stress=s.get("averageStressLevel"))
        except Exception:
            pass
        try:
            sl = api.get_sleep_data(d).get("dailySleepDTO", {})
            row["sleep_h"] = (sl.get("sleepTimeSeconds") or 0) / 3600 or None
        except Exception:
            pass
        health.append(row)
    slim = [{k: a.get(k) for k in KEEP} for a in acts]
    CACHE.write_text(json.dumps({"acts": slim, "health": health}), encoding="utf-8")
    return slim, health


# message clair pour un échec de connexion Garmin
def login_error(e):
    t, low = str(e), str(e).lower()
    if "mfa" in low or "verifycode" in low:
        return "Code de vérification Garmin incorrect ou expiré. Réessaie."
    if "username and password" in low:
        return "Entre ton e-mail et ton mot de passe Garmin."
    if any(k in low for k in ("429", "427", "rate limit", "too many", "captcha", "cloudflare", "blocked")):
        return "Garmin refuse la connexion pour le moment (trop d'essais ou protection anti-robot). Réessaie dans quelques minutes."
    if any(k in low for k in ("invalid username", "invalid password", "unauthorized", "authentication", "401", "credentials")):
        return "E-mail ou mot de passe Garmin incorrect."
    if "curl_cffi" in low:
        return "Connexion impossible : un composant de l'application manque. Installe la dernière version de l'APK."
    if any(k in low for k in ("timeout", "timed out", "connection", "network", "ssl", "resolve", "exhausted", "http")):
        return "Impossible de joindre Garmin. Vérifie ta connexion Internet puis réessaie."
    return "La connexion a échoué : " + t


# transforme les données en tableaux
def build_frames(acts, health):
    rows = []
    for a in acts:
        km, mn, hr = (a.get("distance") or 0) / 1000, (a.get("duration") or 0) / 60, a.get("averageHR")
        load = a.get("activityTrainingLoad") or (mn * (hr / 160) ** 2 * 1.5 if hr else mn * 0.7)
        r = {"date": pd.to_datetime(a["startTimeLocal"]),
             "sport": sport_of((a.get("activityType") or {}).get("typeKey")),
             "name": a.get("activityName") or "", "km": km, "min": mn, "hr": hr,
             "elev": a.get("elevationGain") or 0, "kcal": a.get("calories") or 0,
             "pace": mn / km if km > 0.5 else None,
             "kmh": km / (mn / 60) if mn > 0 else None, "load": load,
             "cad": a.get("averageRunningCadenceInStepsPerMinute"), "power": a.get("avgPower"),
             "vo2": a.get("vO2MaxValue"), "split1k": a.get("fastestSplit_1000"),
             "split5k": a.get("fastestSplit_5000"),
             "aid": a.get("activityId"), "id": a["startTimeLocal"], "wid": a.get("workoutId"),
             "pause": (max(a["elapsedDuration"] - a["duration"], 0)
                       if a.get("elapsedDuration") and a.get("duration") else None)}
        for i in range(1, 6):
            r[f"z{i}"] = (a.get(f"hrTimeInZone_{i}") or 0) / 60
        rows.append(r)
    df = pd.DataFrame(rows)
    if not df.empty:
        for c in ["hr", "cad", "power", "vo2", "split1k", "split5k", "pace", "kmh", "pause"]:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df = df.sort_values("date").reset_index(drop=True)
    hf = pd.DataFrame(health)
    if not hf.empty:
        hf["date"] = pd.to_datetime(hf["date"])
        hf = hf.sort_values("date")
    return df, hf


# met une allure en forme
def fmt_pace(p):
    if p is None or pd.isna(p):
        return "–"
    s = int(round(p * 60))
    return f"{s // 60}:{s % 60:02d} /km"


def fmt_time(s):
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def fmt_dur(m):
    return f"{int(m // 60)}h{int(m % 60):02d}"


# calcule condition, fatigue et forme
def fitness(df):
    """Fitness (CTL 42 j), fatigue (ATL 7 j) et forme (TSB) à partir de la charge."""
    s = df.groupby(df.date.dt.normalize())["load"].sum()
    s = s.reindex(pd.date_range(s.index.min(), pd.Timestamp.now().normalize()), fill_value=0)
    ctl, atl = s.ewm(alpha=1 / 42, adjust=False).mean(), s.ewm(alpha=1 / 7, adjust=False).mean()
    return pd.DataFrame({"load": s, "ctl": ctl, "atl": atl, "tsb": ctl - atl})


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
    req = urllib.request.Request(url, json.dumps(payload).encode("utf-8"),
                                 {"Content-Type": "application/json", "User-Agent": "GarminDashboard/2.0"})
    urllib.request.urlopen(req, timeout=15).read()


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


# construit le récap d'une activité
def make_recap(df, i):
    r = df.loc[i]
    run = r.sport == "Course"
    prev = df[(df.sport == r.sport) & (df.index < i)]
    last = prev.tail(10)
    col = "pace" if run else "kmh"
    emoji = {"Course": "🏃", "Vélo": "🚴"}.get(r.sport, "🏅")
    spd = fmt_pace(r.pace) if run else (f"{r.kmh:.1f} km/h" if pd.notna(r.kmh) else "–")
    L = [("📅", f"{JOURS[r.date.dayofweek]} {r.date:%d/%m à %Hh%M}"),
         ("📏", f"{r.km:.1f} km en {fmt_dur(r['min'])} ({spd})")]
    if pd.notna(r.hr):
        L.append(("❤️", f"FC moyenne {r.hr:.0f} bpm"))
    z = [r[f"z{k}"] for k in range(1, 6)]
    if sum(z) > 0:
        k = int(np.argmax(z))
        L.append(("📊", f"Zone principale : Z{k + 1} ({z[k] / sum(z) * 100:.0f} %)"))
    L.append(("⛰️", f"D+ {r.elev:.0f} m · {r.kcal:.0f} kcal · charge {r.load:.0f}"))
    if len(last) >= 3:
        if pd.notna(r[col]) and last[col].notna().any():
            d = r[col] - last[col].mean()
            if run:
                L.append(("⚡", f"{abs(d * 60):.0f} s/km plus {'rapide' if d < 0 else 'lent'} que ta moyenne récente"))
            else:
                L.append(("⚡", f"{abs(d):.1f} km/h plus {'rapide' if d > 0 else 'lent'} que ta moyenne récente"))
        if last.km.mean() > 0:
            L.append(("📈", f"Distance {(r.km / last.km.mean() - 1) * 100:+.0f} % vs ta moyenne récente"))
    paused = pd.notna(r.pause) and r.pause > 60
    if paused:
        L.append(("⏸️", f"Pause de {r.pause / 60:.0f} min : sortie non comptée dans les records"))
    prevc = prev[prev.pause.isna() | (prev.pause <= 60)]
    if len(prevc) and not paused:
        if r.km > prevc.km.max():
            L.append(("🏆", f"Ta plus longue sortie en {r.sport.lower()} !"))
        thr = 5 if run else 20
        s = prevc[prevc.km >= thr].dropna(subset=[col])
        if r.km >= thr and pd.notna(r[col]) and not s.empty and (
                (run and r.pace < s.pace.min()) or (not run and r.kmh > s.kmh.max())):
            L.append(("🏆", f"Meilleure {'allure' if run else 'vitesse'} sur ≥ {thr} km !"))
        if r.elev > 0 and r.elev > prevc.elev.max():
            L.append(("🏆", "Plus gros dénivélé de ta série"))
    monday = r.date.normalize() - pd.Timedelta(days=r.date.dayofweek)
    wk = df[(df.date >= monday) & (df.index <= i)]
    L.append(("🗓️", f"Semaine : {wk.km.sum():.0f} km · {len(wk)} séance(s) · {wk['min'].sum() / 60:.1f} h"))
    f = fitness(df.loc[:i]).iloc[-1]
    L.append(("💪", f"Fitness {f.ctl:.0f} · fatigue {f.atl:.0f} · forme {f.tsb:+.0f}"))
    title = f"{r['name'] or r.sport} · {r.km:.1f} km"
    badges = [("record", b) for a, b in L if a == "🏆"]
    badges += [("good" if "rapide" in b else "bad", b) for a, b in L if a == "⚡"]
    badges += [("info", b) for a, b in L if a == "📈"]
    return {"title": title, "title_phone": f"{emoji} {title}", "badges": badges,
            "phone": "\n".join(f"{a} {b}" for a, b in L), "app": "\n".join(f"• {b}" for _, b in L)}



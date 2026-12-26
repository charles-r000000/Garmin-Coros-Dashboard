"""Connexion à COROS (accès officiel MCP, OAuth) et lecture des données. Lecture seule."""
import base64, datetime as dt, hashlib, html, json, math, os, queue, re, secrets, threading, time
from urllib.parse import parse_qs, urlencode, urlparse

import requests

FILE = os.path.join(os.environ["HOME"], "coros_session.json")  # privé à l'application
NOTIF_FILE = os.path.join(os.environ["HOME"], "coros_notif.json")  # derniers éléments déjà notifiés
SETTINGS_FILE = os.path.join(os.environ["HOME"], "coros_settings.json")
LAST_BG_FILE = os.path.join(os.environ["HOME"], "coros_last_bg.txt")
BG_LOG_FILE = os.path.join(os.environ["HOME"], "coros_bg_log.json")
DEFAULTS = {"watch": True, "popup": True, "interval": 10}  # mêmes réglages que Garmin
BACK = "http://localhost:8765/callback"
session_id = None
answer = queue.Queue()
_lock = threading.Lock()  # un seul échange MCP à la fois (application + arrière-plan)


def redirect(url):
    """Appelé par Android quand COROS renvoie vers l'application."""
    answer.put(url)


def safe(url):
    """N'accepte que des adresses https de COROS."""
    u = urlparse(url)
    if u.scheme != "https" or not (u.hostname or "").endswith(".coros.com"):
        raise ValueError("Adresse inattendue : " + url)
    return url


def well_known(url, kind):
    u = urlparse(url)
    for path in (f"/.well-known/{kind}{u.path.rstrip('/')}", f"/.well-known/{kind}"):
        r = requests.get(safe(f"https://{u.netloc}{path}"), timeout=30)
        if r.ok:
            return r.json()
    raise ValueError("Configuration COROS introuvable")


def load():
    try:
        with open(FILE) as f:
            return json.load(f)
    except Exception:
        return None


def save(data):
    with open(FILE, "w") as f:
        json.dump(data, f)


def load_settings():
    """Réglages de l'application (mêmes clés que Garmin)."""
    cfg = dict(DEFAULTS)
    try:
        with open(SETTINGS_FILE) as f:
            d = json.load(f)
        for k in DEFAULTS:
            if k in d:
                cfg[k] = d[k]
    except Exception:
        pass
    return cfg


def save_settings(activity, cfg):
    """Enregistre les réglages cochés dans l'application."""
    if not isinstance(cfg, dict):
        cfg = {}
    try:
        interval = max(2, min(1440, int(cfg.get("interval", 10))))
    except (TypeError, ValueError):
        interval = 10
    out = {"watch": bool(cfg.get("watch", True)), "popup": bool(cfg.get("popup", True)),
           "interval": interval}
    with open(SETTINGS_FILE, "w") as f:
        json.dump(out, f)
    return out


def ask_token(s, form):
    r = requests.post(safe(s["token_url"]), data={**form, "client_id": s["client"], "resource": s["url"]}, timeout=30)
    r.raise_for_status()
    t = r.json()
    s.update(access=t["access_token"], refresh=t.get("refresh_token", s.get("refresh")),
             until=time.time() + t.get("expires_in", 3600) - 60)
    save(s)


def login(activity, _):
    """COROS indique lui-même le bon serveur (Europe, etc.)."""
    res = well_known("https://mcp.coros.com/mcp", "oauth-protected-resource")
    url = safe(res["resource"])
    res = well_known(url, "oauth-protected-resource")
    issuer = res["authorization_servers"][0]
    try:
        conf = well_known(issuer, "oauth-authorization-server")
    except ValueError:
        conf = well_known(issuer, "openid-configuration")
    r = requests.post(safe(conf["registration_endpoint"]), timeout=30, json={
        "client_name": "Coros Dashboard", "redirect_uris": [BACK], "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})
    r.raise_for_status()
    client = r.json()["client_id"]
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(16)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = {"response_type": "code", "client_id": client, "redirect_uri": BACK, "state": state,
             "code_challenge": challenge, "code_challenge_method": "S256", "resource": url}
    if res.get("scopes_supported"):
        query["scope"] = " ".join(res["scopes_supported"])
    while not answer.empty():
        answer.get()
    activity.browse(safe(conf["authorization_endpoint"]) + "?" + urlencode(query))
    try:
        back = answer.get(timeout=600)  # attend la fin de la connexion
    except queue.Empty:
        back = ""
    activity.closeLogin()
    got = {k: v[0] for k, v in parse_qs(urlparse(back).query).items()}
    if got.get("state") != state or "code" not in got:
        raise ValueError("Connexion annulée : " + got.get("error_description", got.get("error", "page fermée")))
    ask_token({"url": url, "client": client, "token_url": conf["token_endpoint"]},
              {"grant_type": "authorization_code", "code": got["code"], "redirect_uri": BACK, "code_verifier": verifier})
    return True


def rpc(s, method, params=None, notify=False):
    """Un message MCP : requête JSON, réponse JSON ou flux d'événements."""
    global session_id
    head = {"Authorization": "Bearer " + s["access"], "Accept": "application/json, text/event-stream"}
    if session_id:
        head["Mcp-Session-Id"] = session_id
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if not notify:
        body["id"] = 1
    r = requests.post(safe(s["url"]), json=body, headers=head, timeout=90)
    r.raise_for_status()
    session_id = r.headers.get("Mcp-Session-Id", session_id)
    if notify:
        return None
    r.encoding = "utf-8"
    if "event-stream" in r.headers.get("Content-Type", ""):
        msgs = [json.loads(l[5:]) for l in r.text.splitlines() if l.startswith("data:")]
        out = next(m for m in msgs if m.get("id") == 1)
    else:
        out = r.json()
    if "error" in out:
        raise ValueError(out["error"].get("message", "Erreur COROS"))
    return out["result"]


def tool(name, args=None):
    global session_id
    with _lock:
        s = load()
        if not s:
            raise ValueError("Non connecté")
        if time.time() > s["until"]:
            ask_token(s, {"grant_type": "refresh_token", "refresh_token": s["refresh"]})
            session_id = None
        if not session_id:
            rpc(s, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": "Coros Dashboard", "version": "1.0"}})
            rpc(s, "notifications/initialized", notify=True)
        text = "\n".join(c.get("text", "") for c in rpc(s, "tools/call", {"name": name, "arguments": args or {}})["content"])
        if text.startswith('"'):
            text = json.loads(text)
        # Aucune position ni numéro de série n'est affiché
        return "\n".join(l for l in text.split("\n") if not re.search("(?i)location|coordinates|latitude|longitude|serial", l))


def activities(activity, _):
    today = dt.date.today()
    text = tool("querySportRecords", {"startDate": f"{today - dt.timedelta(days=365):%Y%m%d}",
                                      "endDate": f"{today:%Y%m%d}", "limit": 500})
    out = []
    for block in re.split(r"\n(?=\d+\. )", text):
        head = re.match(r"\d+\. (.+?) — (\d{4}-\d\d-\d\d)", block)
        ident = re.search(r"LabelId: (\d+) \| SportType: (\d+)", block)
        if not head or not ident:
            continue
        dur = re.search(r"Duration: ([\d:]+)", block)
        km = re.search(r"Distance: ([\d.,]+) km", block)
        sec = 0
        for part in (dur[1].split(":") if dur else []):
            sec = sec * 60 + int(part)
        out.append({"name": head[1], "date": head[2], "sec": sec, "km": float(km[1].replace(",", "")) if km else 0,
                    "id": ident[1], "type": int(ident[2]), "text": block})
    return out


def number(pattern, block):
    """Valeur chiffrée d'une ligne COROS, ou 0 si elle est absente."""
    m = re.search("(?i)(?:" + pattern + r")[^\d\n]*([\d.,]+)", block)
    return float(m[1].replace(",", "")) if m else 0


SPORTS = {100: "Course", 101: "Course sur tapis", 102: "Trail", 103: "Course sur piste", 104: "Randonnée",
          105: "Alpinisme", 200: "Vélo", 201: "Vélo d'intérieur", 203: "Gravel", 204: "VTT", 205: "VTT électrique",
          300: "Natation en piscine", 301: "Natation en eau libre", 400: "Cardio", 401: "Cardio GPS",
          402: "Musculation", 500: "Ski", 501: "Snowboard", 502: "Ski de fond", 503: "Ski de randonnée",
          700: "Rameur", 701: "Rameur d'intérieur", 800: "Escalade en salle", 900: "Marche",
          901: "Corde à sauter", 10000: "Triathlon", 10001: "Multisport"}


def duration(label, text):
    """Lit une durée comme « 9h 13min » ou « 13 min », en secondes."""
    m = re.search(re.escape(label) + r": *(?:(\d+) *h)? *(?:(\d+) *min)?", text)
    return int(m[1] or 0) * 3600 + int(m[2] or 0) * 60 if m else 0


def sleep_nights(days):
    """Nuits de sommeil COROS sur « days » jours, la plus récente en premier."""
    text = tool("querySleepOverview", {"days": days})
    nights = []
    for block in re.split(r"\n(?=\d{4}-\d\d-\d\d\s*\n)", text):
        day = re.match(r"\s*(\d{4}-\d\d-\d\d)", block)
        total = duration("Main Sleep (asleep)", block)
        if not day or not total:
            continue
        period = duration("Main Sleep Period (incl. awake)", block) or total
        score = int(number("Sleep Score:", block))
        window = re.search(r"Main Sleep Window: \S+ (\d\d:\d\d) - \S+ (\d\d:\d\d)", block)
        quality = ("non notée" if not score else "excellente" if score >= 90 else
                   "bonne" if score >= 80 else "correcte" if score >= 60 else "faible")
        nights.append({"date": day[1], "label": f"{dt.date.fromisoformat(day[1]):%d/%m/%Y}", "total": total,
                       "score": score or "–", "quality": quality, "estimated": False, "rhr": 0,
                       "start": window[1] if window else "–", "end": window[2] if window else "–",
                       "deep": period * number("Deep Sleep Ratio:", block) / 100,
                       "light": period * number("Light Sleep Ratio:", block) / 100,
                       "rem": period * number("REM Ratio:", block) / 100,
                       "awake": duration("Awake Time", block)})
    return sorted(nights, key=lambda n: n["date"], reverse=True)


def get_nights(activity, _):
    """Les 7 dernières nuits, la plus récente en premier."""
    return sleep_nights(7)


def health(activity):
    """Pas, stress et sommeil jour par jour."""
    days = {}
    parts = re.split(r"-{2,} *(\d{8}) *-{2,}|—+ *(\d{8}) *—+", tool("queryDailyHealthData", {"days": 30}))
    for i in range(1, len(parts), 3):
        d, block = parts[i] or parts[i + 1], parts[i + 2]
        key = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        days[key] = {"date": key + "T12:00:00", "steps": number("Steps:", block) or None,
                     "stress": number("Average Stress:", block) or None}
    for n in sleep_nights(30):
        days.setdefault(n["date"], {"date": n["date"] + "T12:00:00"})["sleep_h"] = n["total"] / 3600
    return [days[k] for k in sorted(days)]


EVOLAB_KEYS = (("VO2max", "VO₂max"), ("Running Level", "Niveau course"), ("Threshold Pace", "Allure au seuil"),
               ("5 km Prediction", "Prévision 5 km"), ("10 km Prediction", "Prévision 10 km"),
               ("Half Marathon Prediction", "Prévision semi"), ("Marathon Prediction", "Prévision marathon"),
               ("Resting HR (current)", "FC au repos"), ("HRV Baseline", "VRC de référence"))


def evo_values(keys, text):
    """Valeurs EvoLab demandées, dans l'ordre de « keys »."""
    out = []
    for key, label in keys:
        m = re.search(r"(?<![\w ])" + re.escape(key) + r": *([^|\n]+)|\| *" + re.escape(key) + r": *([^|\n]+)", text)
        if m:
            out.append([label, (m[1] or m[2]).strip()])
    return out


def predictions(activity, _):
    """Valeurs EvoLab de l'onglet Prévision (VO₂max, niveau, seuil, temps prévus, FC au repos, VRC)."""
    return evo_values(EVOLAB_KEYS, tool("queryEvoLab") + "\n" + tool("queryDailyHealthData", {"days": 1}))


def get_state(activity, _):
    """Données au format attendu par l'interface (le même que Garmin)."""
    out, days = [], []
    if load():
        for a in activities(activity, _):
            minutes, kind = a["sec"] / 60, a["type"]
            if minutes <= 0:
                continue
            sport = "run" if kind in (100, 101, 102, 103) and a["km"] > 0 else \
                    "bike" if 200 <= kind < 300 and a["km"] > 0 else "other"
            out.append({"id": a["id"], "aid": a["id"], "type": kind, "name": html.escape(a["name"]),
                        "label": SPORTS.get(kind, f"Autre sport ({kind})"),
                        "date": a["date"] + "T12:00:00", "sport": sport, "km": a["km"], "min": minutes,
                        "pace": minutes / a["km"] if a["km"] else 0, "kmh": a["km"] / minutes * 60, "z": [0] * 5,
                        "hr": number(r"avg\.? (?:hr|heart rate)|average (?:hr|heart rate)", a["text"]),
                        "elev": number("elevation gain|total ascent|ascent", a["text"]),
                        "load": number("training load", a["text"])})
        try:
            days = health(activity)
        except Exception:
            pass  # la santé ne doit pas bloquer les activités
    out.sort(key=lambda a: a["date"])
    return {"acts": out, "health": days, "cfg": load_settings(), "connected": load() is not None,
            "last_bg": last_bg(), "bg_log": bg_log()}


INFOS = {"Workout Time": "Durée", "Distance": "Distance", "Average Pace": "Allure moyenne",
         "Moving Average Pace": "Allure en mouvement", "Average Speed": "Vitesse moyenne", "Steps": "Pas",
         "Average Heart Rate": "FC moyenne", "Max Heart Rate": "FC max", "Average Cadence": "Cadence",
         "Elevation Gain": "Dénivelé positif", "Calories": "Calories", "Training Load": "Charge",
         "Average Power": "Puissance moyenne"}


def fields(text):
    """Transforme des lignes « Clé: valeur » en dictionnaire."""
    return dict(re.findall(r"(?m)^\s*([A-Za-z][A-Za-z .]*?): *(.+?) *$", text))


def laps(text, total):
    """Tours lus dans le JSON de COROS (distance en cm). « total » : durée de l'activité en secondes."""
    start = text.find('{"source"')
    if start < 0:
        return []
    try:
        groups = json.JSONDecoder().raw_decode(text[start:])[0]["lapGroups"]
        rows = groups[0]["laps"]
        raw = sum(r.get("time", 0) for r in rows)
        # l'unité du temps n'est pas précisée : on prend celle qui colle à la durée totale
        unit = min((1, 100, 1000), key=lambda u: abs(math.log(raw / u / total))) if raw and total else 1
        return [{"n": r.get("lapIndex"), "km": r.get("distance", 0) / 100000,
                 "sec": r.get("time", 0) / unit, "hr": r.get("avgHr", 0)} for r in rows]
    except (ValueError, KeyError, IndexError, TypeError):
        return []


def detail(activity, arg):
    ident, kind = arg.split("|")
    a = {"labelId": ident, "sportType": int(kind)}
    values = fields(tool("queryActivitySummary", a))
    total = 0
    for part in values.get("Workout Time", "").split(":"):
        total = total * 60 + int(part or 0)
    return {"infos": [[fr, values[en]] for en, fr in INFOS.items() if en in values],
            "laps": laps(tool("queryActivityLapData", a), total)}


def page(activity, name):
    """Texte de chaque onglet."""
    if name == "records":
        return "\n\n".join(tool("queryPersonalRecords", {"sport": s}) for s in ("run", "cycle"))
    if name == "sleep":
        return tool("querySleepOverview", {"days": 7}) + "\n\n" + tool("querySleepHrv", {"days": 7})
    if name == "health":
        return tool("queryEvoLab") + "\n\n" + tool("queryDailyHealthData", {"days": 7})
    return tool("queryWorkoutLibrary")


def workout(activity, ident):
    return tool("queryWorkoutDetails", {"workoutId": ident})


# ---------------------------------------------------------------- notifications
def hm(sec):
    """Durée en heures et minutes, ex. « 7 h 32 »."""
    sec = int(sec or 0)
    return f"{sec // 3600} h {sec % 3600 // 60:02d}"


def activity_text(a):
    """Texte d'une notification de nouvelle activité."""
    parts = [SPORTS.get(a["type"], f"Sport {a['type']}")]
    if a["km"]:
        parts.append(f"{a['km']:.1f} km")
    if a["sec"]:
        parts.append(hm(a["sec"]))
    line = " · ".join(parts)
    return f"{a['name']}\n{line}" if a["name"] else line


def night_text(n):
    """Texte d'une notification de nuit."""
    text = f"{n['label']} : {hm(n['total'])} de sommeil"
    if n["score"] != "–":
        text += f" · score {n['score']}/100 ({n['quality']})"
    if n["start"] != "–" and n["end"] != "–":
        text += f" · {n['start']} → {n['end']}"
    return text


def last_bg():
    """Heure de la dernière vérification automatique."""
    try:
        with open(LAST_BG_FILE) as f:
            return f.read().strip()
    except Exception:
        return ""


def log_check(result, error=""):
    """Ajoute une ligne au journal des vérifications automatiques (20 dernières)."""
    try:
        try:
            with open(BG_LOG_FILE) as f:
                entries = json.load(f)
        except Exception:
            entries = []
        entries.append({"time": dt.datetime.now().strftime("%d/%m %H:%M"),
                        "result": result, "error": error or ""})
        with open(BG_LOG_FILE, "w") as f:
            json.dump(entries[-20:], f, ensure_ascii=False)
    except Exception:
        pass


def bg_log():
    """Journal des vérifications automatiques, du plus ancien au plus récent."""
    try:
        with open(BG_LOG_FILE) as f:
            entries = json.load(f)
        return entries if isinstance(entries, list) else []
    except Exception:
        return []


def background(context):
    """Appelé par Android environ toutes les 15 min : notifie chaque nouvelle activité et nouvelle nuit."""
    try:
        with open(LAST_BG_FILE, "w") as f:
            f.write(dt.datetime.now().strftime("%d/%m %H:%M"))
    except Exception:
        pass
    cfg = load_settings()
    if not cfg["watch"]:
        log_check("Veille désactivée")
        return
    if not load():
        log_check("Non connecté à COROS")
        return
    try:
        with open(NOTIF_FILE) as f:
            state = json.load(f)
    except Exception:
        state = {"acts": [], "night": "", "ready": False}
    first = not state.get("ready")  # premier passage : on note l'existant sans notifier
    notes, ok_acts, errs, new_acts, night_note = [], False, [], 0, False
    try:
        acts = activities(None, None)
        known = set(state.get("acts") or [])
        new = [a for a in acts if a["id"] not in known]
        state["acts"] = sorted(known | {a["id"] for a in acts})
        ok_acts = True
        if not first:
            today = dt.date.today()
            for a in new:
                try:
                    day = dt.date.fromisoformat(a["date"])
                except ValueError:
                    continue
                if (today - day).days <= 2:  # pas de notification pour une activité ancienne
                    new_acts += 1
                    if cfg["popup"]:
                        notes.append((a["id"], "Nouvelle activité", activity_text(a)))
    except Exception as e:
        errs.append("Activités : " + str(e)[:160])
    try:
        nights = get_nights(None, None)
        if nights:
            n = nights[0]
            prev = state.get("night") or ""
            state["night"] = max(prev, n["date"])
            if prev and not first and n["date"] > prev:
                notes.append(("sleep", "🌙 Ta nuit", night_text(n)))
                night_note = True
    except Exception as e:
        errs.append("Sommeil : " + str(e)[:160])
    if ok_acts:
        state["ready"] = True
    try:
        with open(NOTIF_FILE, "w") as f:
            json.dump(state, f)
    except Exception as e:
        errs.append("Enregistrement : " + str(e)[:160])
    if notes:
        from java import jclass
        notifier = jclass("fr.charles.coros.Notifier")
        for ident, title, text in notes:
            try:
                notifier.show(context, ident, title, text)
            except Exception as e:
                errs.append("Notification : " + str(e)[:160])
    if first and ok_acts:
        res = "Premier passage : existant enregistré"
    else:
        parts = []
        if new_acts:
            parts.append(f"{new_acts} nouvelle(s) activité(s)" +
                         (" · notification envoyée" if cfg["popup"] else ""))
        if night_note:
            parts.append("Notification de sommeil envoyée")
        res = " · ".join(parts) or ("Échec" if errs else "Rien de nouveau")
    log_check(res, " ; ".join(errs))


def test_notif(activity, _):
    """Bouton Réglages : envoie une notification de test."""
    from java import jclass
    notifier = jclass("fr.charles.coros.Notifier")
    if not notifier.enabled(activity):
        return "Notifications désactivées pour cette app : autorise-les dans les réglages Android."
    notifier.show(activity, "test", "Test Coros Dashboard", "Si tu lis ceci, les notifications fonctionnent !")
    return "Notification de test envoyée."


def logout(activity, _):
    global session_id
    session_id = None
    for f in (FILE, NOTIF_FILE):
        if os.path.exists(f):
            os.remove(f)
    return True


def connected(activity, _):
    return load() is not None


def call(activity, name, arg):
    fns = {f.__name__: f for f in (login, get_state, get_nights, predictions, save_settings, detail, page, workout, logout, test_notif)}
    if name not in fns:
        return json.dumps({"error": "Action inconnue"})
    try:
        try:
            value = json.loads(arg) if arg else ""
        except Exception:
            value = ""
        return json.dumps({"ok": fns[name](activity, value)})
    except Exception as e:
        return json.dumps({"error": str(e)[:300]})

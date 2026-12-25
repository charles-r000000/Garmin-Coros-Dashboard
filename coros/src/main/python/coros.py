"""Connexion à COROS (accès officiel MCP, OAuth) et lecture des données. Lecture seule."""
import base64, datetime as dt, hashlib, json, os, queue, re, secrets, time
from urllib.parse import parse_qs, urlencode, urlparse

import requests

FILE = os.path.join(os.environ["HOME"], "coros_session.json")  # privé à l'application
BACK = "http://localhost:8765/callback"
session_id = None
answer = queue.Queue()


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


def get_state(activity, _):
    """Données au format attendu par l'interface (le même que Garmin)."""
    out = []
    if load():
        for a in activities(activity, _):
            sport = {1: "run", 2: "bike"}.get(a["type"] // 100)  # 1xx course, 2xx vélo
            minutes = a["sec"] / 60
            if not sport or a["km"] <= 0 or minutes <= 0:
                continue
            out.append({"id": a["id"], "aid": a["id"], "type": a["type"], "name": a["name"],
                        "date": a["date"] + "T12:00:00", "sport": sport, "km": a["km"], "min": minutes,
                        "pace": minutes / a["km"], "kmh": a["km"] / minutes * 60, "z": [0] * 5,
                        "hr": number(r"avg\.? (?:hr|heart rate)|average (?:hr|heart rate)", a["text"]),
                        "elev": number("elevation gain|total ascent|ascent", a["text"]),
                        "load": number("training load", a["text"])})
    out.sort(key=lambda a: a["date"])
    return {"acts": out, "health": [], "cfg": {}, "connected": load() is not None}


def detail(activity, arg):
    ident, kind = arg.split("|")
    a = {"labelId": ident, "sportType": int(kind)}
    return tool("queryActivitySummary", a) + "\n\n" + tool("queryActivityLapData", a)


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


def logout(activity, _):
    global session_id
    session_id = None
    if os.path.exists(FILE):
        os.remove(FILE)
    return True


def connected(activity, _):
    return load() is not None


def call(activity, name, arg):
    try:
        fn = {f.__name__: f for f in (login, get_state, detail, page, workout, logout)}[name]
        return json.dumps({"ok": fn(activity, arg)})
    except Exception as e:
        return json.dumps({"error": str(e)})

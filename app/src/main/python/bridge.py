# Lien entre Android et le moteur : ce qui est propre au téléphone.
import datetime as dt
import json
import shutil
import threading

from java import jclass
import app
import garmin_core as gc

api = None
activity = None
context = None
lock = threading.RLock()


class Window:
    def evaluate_js(self, code):
        activity.js(code)


class MobileApi(app.Api):
    def open_workouts(self):
        activity.page("#workouts")

    def open_popup(self, ident):
        self._status("Le récap est déjà affiché ici.")

    # notification Android d'une nouvelle activité
    def _popup(self, ident):
        rc = gc.make_recap(self._df, self._index(ident))
        jclass("fr.charles.garmin.Notifier").show(context, ident, rc["title_phone"], rc["phone"])

    def close_popup(self):
        activity.page("")

    focus_main = close_popup

    # envoie toutes les données à l'interface
    def get_state(self):
        s = super().get_state()
        s["connected"] = gc.TOKENS.exists() and any(gc.TOKENS.iterdir())
        return s

    # efface la session Garmin
    def logout(self):
        shutil.rmtree(gc.TOKENS, ignore_errors=True)
        activity.page("")

    # les 7 dernières nuits (gardées en cache)
    def get_nights(self):
        cache_file = gc.DIR / "sleep_v2.json"
        try:
            cache = json.loads(cache_file.read_text())
        except Exception:
            cache = {}
        today = dt.date.today()
        try:
            g = app.Garmin()
            g.login(str(gc.TOKENS))
            for i in range(7):
                d = (today - dt.timedelta(days=i)).isoformat()
                if i < 2 or d not in cache:
                    cache[d] = night(g, d)
            oldest = (today - dt.timedelta(days=6)).isoformat()
            cache = {d: n for d, n in cache.items() if d >= oldest}
            cache_file.write_text(json.dumps(cache))
        except Exception as e:
            self._status(f"Sommeil : {e}")
        return [cache[d] for d in sorted(cache, reverse=True)[:7] if cache[d]]

    # notification de sommeil, une fois par matin
    def _morning(self):
        flag, now = gc.DIR / "sleep_sent.txt", dt.datetime.now()
        today = now.date().isoformat()
        if not 6 <= now.hour < 13 or (flag.exists() and flag.read_text() == today):
            return
        g = app.Garmin()
        g.login(str(gc.TOKENS))
        n = night(g, today)
        if n:
            text = f'{duration(n["total"])} de sommeil ({n["start"]} → {n["end"]})'
            if n["score"]:
                text += f'\nScore {n["score"]}/100{" (estimé)" if n["estimated"] else ""} : {n["quality"]}'
            if n["rhr"]:
                text += f'\nFC au repos : {n["rhr"]} bpm'
            text += "".join(f'\n{label} : {duration(n[k])}' for k, label in
                            (("deep", "Profond"), ("light", "Léger"), ("rem", "Paradoxal"), ("awake", "Éveil")))
            jclass("fr.charles.garmin.Notifier").show(context, "sleep", "🌙 Ta nuit", text)
            flag.write_text(today)

    # cherche de nouvelles activités
    def _check(self):
        with lock:
            super()._check()

    # connexion de secours avec les jetons du PC
    def import_tokens(self, text):
        json.loads(text)
        gc.TOKENS.mkdir(parents=True, exist_ok=True)
        (gc.TOKENS / "garmin_tokens.json").write_text(text, encoding="utf-8")
        self.sync("", "")


# secondes vers heures et minutes
def duration(s):
    return f"{int(s // 3600)} h {int(s % 3600 // 60):02d}"


# résume une nuit (score, phases, FC au repos)
def night(g, day):
    raw = g.get_sleep_data(day) or {}
    d = raw.get("dailySleepDTO") or {}
    if not d.get("sleepTimeSeconds"):
        return None
    score = (d.get("sleepScores") or {}).get("overall") or {}
    hour = lambda k: dt.datetime.fromtimestamp(d[k] / 1000, dt.timezone.utc).strftime("%H:%M") if d.get(k) else "?"
    words = {"EXCELLENT": "excellent", "GOOD": "bon", "FAIR": "moyen", "POOR": "mauvais"}
    date = dt.date.fromisoformat(day)
    total, value = d["sleepTimeSeconds"], score.get("value")
    estimated = value is None
    if estimated:
        deep_rem = (d.get("deepSleepSeconds") or 0) + (d.get("remSleepSeconds") or 0)
        value = round(50 * min(total / 28800, 1) + 30 * min(deep_rem / total / 0.4, 1)
                      + 20 * max(0, 1 - (d.get("awakeSleepSeconds") or 0) / 3600))
    quality = words.get(score.get("qualifierKey")) or (
        "excellent" if value >= 90 else "bon" if value >= 80 else "moyen" if value >= 60 else "mauvais")
    rhr = raw.get("restingHeartRate")
    if not rhr:
        try:
            rhr = (g.get_heart_rates(day) or {}).get("restingHeartRate")
        except Exception:
            pass
    return {"rhr": rhr, "estimated": estimated, "label": f"Nuit du {date:%d/%m/%Y}", "total": d["sleepTimeSeconds"],
            "deep": d.get("deepSleepSeconds") or 0, "light": d.get("lightSleepSeconds") or 0,
            "rem": d.get("remSleepSeconds") or 0, "awake": d.get("awakeSleepSeconds") or 0,
            "score": value, "quality": quality,
            "start": hour("sleepStartTimestampLocal"), "end": hour("sleepEndTimestampLocal")}


# crée le moteur une seule fois
def get_api():
    global api
    with lock:
        if api is None:
            api = MobileApi()
            api._main = Window()
        return api


# appelé à l'ouverture de l'application
def init(a):
    global activity, context
    activity = a
    context = a.getApplicationContext()
    get_api()._boot()


# vérification en arrière-plan
def background(c):
    global context
    context = c
    a = get_api()
    if a._cfg["watch"] and a._acts:
        a._check()
    if a._cfg["watch"] and gc.TOKENS.exists():
        a._morning()


# l'interface appelle une fonction Python
def call(name, args):
    try:
        if name.startswith("_"):
            return "null"
        return json.dumps(getattr(api, name)(*json.loads(args)), default=str)
    except Exception as e:
        api._status(f"Erreur : {e}")
        return "null"

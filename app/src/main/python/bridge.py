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
        s["last_bg"] = last_bg()
        s["bg_log"] = bg_log()
        return s

    # efface la session Garmin
    def logout(self):
        self._stop.set()
        shutil.rmtree(gc.TOKENS, ignore_errors=True)
        activity.page("")

    # les 7 dernières nuits (gardées en cache)
    def get_nights(self):
        with lock:
            return self._nights()

    def _nights(self):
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

    # bouton « Tester les notifications »
    def test_notif(self):
        try:
            n = jclass("fr.charles.garmin.Notifier")
            if not n.enabled(context):
                return "Notifications désactivées pour cette app : autorise-les dans les réglages Android."
            n.show(context, "test", "Test Garmin Dashboard", "Si tu lis ceci, les notifications fonctionnent !")
            return "Notification de test envoyée."
        except Exception as e:
            return "Impossible d’envoyer la notification : " + str(e)[:120]

    # notification de sommeil, une fois par matin
    def _morning(self):
        flag, now = gc.DIR / "sleep_sent.txt", dt.datetime.now()
        today = now.date().isoformat()
        if not 6 <= now.hour < 13 or (flag.exists() and flag.read_text() == today):
            return False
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
            return True
        return False

    # met à jour les stats et le sommeil des 2 derniers jours (app fermée)
    def _refresh_health(self):
        g = app.Garmin()
        g.login(str(gc.TOKENS))
        by = {h["date"]: h for h in self._health}
        today = dt.date.today()
        for i in range(2):
            d = (today - dt.timedelta(days=i)).isoformat()
            row = {"date": d}
            try:
                s = g.get_stats(d)
                row.update(steps=s.get("totalSteps"), rhr=s.get("restingHeartRate"),
                           bb_high=s.get("bodyBatteryHighestValue"),
                           bb_low=s.get("bodyBatteryLowestValue"),
                           stress=s.get("averageStressLevel"))
            except Exception:
                pass
            try:
                sl = g.get_sleep_data(d).get("dailySleepDTO", {})
                row["sleep_h"] = (sl.get("sleepTimeSeconds") or 0) / 3600 or None
            except Exception:
                pass
            for k, v in (by.get(d) or {}).items():  # garde l'ancienne valeur si la montre n'a rien envoyé
                if k != "date" and row.get(k) in (None, 0):
                    row[k] = v
            by[d] = row
        health = [by[k] for k in sorted(by)]
        if health != self._health:
            self._set_data(self._acts, health)
            gc.CACHE.write_text(json.dumps({"acts": self._acts, "health": health}), encoding="utf-8")
            self._js("reload()")

    # cherche de nouvelles activités
    def _check(self):
        with lock:
            return super()._check()

    # connexion de secours avec les jetons du PC
    def import_tokens(self, text):
        try:
            json.loads(text)
        except Exception:
            self._status("Erreur : les jetons collés sont illisibles. Copie tout le contenu du fichier garmin_tokens.json.")
            return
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
BG_LOG = gc.DIR / "bg_log.json"


# ajoute une ligne au journal des vérifications automatiques (20 dernières)
def log_check(result, error=""):
    try:
        try:
            entries = json.loads(BG_LOG.read_text(encoding="utf-8"))
        except Exception:
            entries = []
        entries.append({"time": dt.datetime.now().strftime("%d/%m %H:%M"),
                        "result": result, "error": error or ""})
        BG_LOG.write_text(json.dumps(entries[-20:], ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


# journal des vérifications automatiques, du plus ancien au plus récent
def bg_log():
    try:
        entries = json.loads(BG_LOG.read_text(encoding="utf-8"))
        return entries if isinstance(entries, list) else []
    except Exception:
        return []


def background(c):
    global context
    context = c
    try:
        (gc.DIR / "last_bg.txt").write_text(dt.datetime.now().strftime("%d/%m %H:%M"))
    except Exception:
        pass
    msgs, errs = [], []
    try:
        a = get_api()
        a._cfg = gc.load_settings()
        if not a._cfg["watch"]:
            log_check("Veille désactivée")
            return
        if not gc.TOKENS.exists():
            log_check("Non connecté à Garmin")
            return
        try:
            n, err = a._check()
            if err:
                errs.append(gc.login_error(Exception(err))[:200])
            elif n:
                msgs.append(f"{n} nouvelle(s) activité(s)" +
                            (" · notification envoyée" if a._cfg["popup"] else ""))
            else:
                msgs.append("Rien de nouveau")
        except Exception as e:
            errs.append(str(e)[:200])
        try:
            with lock:
                if a._morning():
                    msgs.append("Notification de sommeil envoyée")
        except Exception as e:
            errs.append("Sommeil : " + str(e)[:160])
        try:
            with lock:
                a._refresh_health()
        except Exception as e:
            errs.append("Santé : " + str(e)[:160])
        log_check(" · ".join(msgs) or ("Échec" if errs else "Vérification terminée"), " ; ".join(errs))
    except Exception as e:
        log_check("Échec", str(e)[:200])


# heure de la dernière vérification automatique
def last_bg():
    try:
        return (gc.DIR / "last_bg.txt").read_text()
    except Exception:
        return ""


# seules ces fonctions peuvent être appelées par l'interface
CALLS = {"get_state", "get_predictions", "sync", "mfa_submit", "save_settings", "test_channel",
         "send_recap", "get_route", "get_splits", "get_steps", "get_workouts", "open_workouts",
         "open_popup", "close_popup", "focus_main", "logout", "get_nights", "test_notif",
         "import_tokens"}


# l'interface appelle une fonction Python
def call(name, args):
    if name not in CALLS:
        return "null"
    try:
        return json.dumps(getattr(get_api(), name)(*json.loads(args)), default=str)
    except Exception as e:
        try:
            get_api()._status(f"Erreur : {e}")
        except Exception:
            pass
        return "null"

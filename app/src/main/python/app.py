# Moteur de l'application (repris de la version PC) : synchronisation, entraînements, splits.
"""Garmin Dashboard : fenêtre native (pywebview) + moteur Python.
Lancer : python app.py
"""
import datetime as dt
import html
import json
import sys
import threading
import urllib.parse
from pathlib import Path

import pandas as pd
import webview
from garminconnect import Garmin

import garmin_core as gc

UI = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "ui" / "index.html"


# convertit une valeur en nombre
def num(v):
    return None if v is None or pd.isna(v) else float(v)


# prépare les activités pour l'interface
def act_list(df):
    """Activités course et vélo au format attendu par l'interface."""
    if df.empty:
        return []
    d = df[df.sport.isin(["Course", "Vélo"]) & (df.km >= 0.5) & (df["min"] > 0)]
    return [{
        "id": r["id"], "aid": int(r["aid"]) if pd.notna(r["aid"]) else None,
        "date": r["date"].isoformat(), "sport": "run" if r.sport == "Course" else "bike",
        "name": html.escape(str(r["name"])), "km": float(r.km), "min": float(r["min"]),
        "hr": num(r.hr) or 0, "elev": float(r.elev), "load": float(r.load),
        "z": [float(r[f"z{k}"]) for k in range(1, 6)], "pace": num(r.pace), "kmh": num(r.kmh),
        "vo2": num(r.vo2), "s1": num(r.split1k), "pause": num(r.pause),
        "wid": int(r.wid) if pd.notna(r.wid) else None,
    } for _, r in d.iterrows()]


# prépare les données de santé
def health_list(hf):
    if hf.empty:
        return []
    cols = ["steps", "rhr", "sleep_h", "bb_high", "bb_low", "stress"]
    return [{"date": r["date"].strftime("%Y-%m-%d"),
             **{c: (num(r[c]) if c in hf.columns else None) for c in cols}} for _, r in hf.iterrows()]


LABEL = {"warmup": "Échauffement", "interval": "Effort", "active": "Effort", "recovery": "Récup",
         "rest": "Repos", "cooldown": "Retour au calme", "other": "Autre"}


# met les tours Garmin au même format
def norm_splits(d):
    """Tours / splits d'une activité (intervalles inclus) au format de l'interface."""
    out = []
    for i, l in enumerate((d or {}).get("lapDTOs") or []):
        out.append({"n": i + 1, "type": str(l.get("intensityType") or "").lower(),
                    "km": (l.get("distance") or 0) / 1000, "sec": l.get("duration") or 0,
                    "hr": l.get("averageHR"), "hrmax": l.get("maxHR"), "elev": l.get("elevationGain"), "step": l.get("wktStepIndex")})
    return out


# écrit les tours en texte
def split_lines(L, run):
    out = []
    for l in L[:14]:
        if l["km"] <= 0 or l["sec"] <= 0:
            continue
        spd = gc.fmt_pace(l["sec"] / 60 / l["km"]) if run else f"{l['km'] / l['sec'] * 3600:.1f} km/h"
        hr = f", {l['hr']:.0f} bpm" if l["hr"] else ""
        out.append(f"{l['n']}. {LABEL.get(l['type'], 'Tour')} : {l['km']:.2f} km en {gc.fmt_time(l['sec'])} ({spd}{hr}){tgt_text(l)}")
    return "\n".join(out)


# déplie les étapes répétées d'un entraînement
def flat_steps(steps):
    """Étapes d'un entraînement dans l'ordre réel, répétitions dépliées."""
    out = []
    for s in steps:
        if s.get("numberOfIterations"):
            for _ in range(int(s["numberOfIterations"])):
                out += flat_steps(s.get("workoutSteps", []))
        else:
            out.append(s)
    return out


# lit la cible d'une étape
def step_target(s, run=True):
    """Cible d'une étape : allure (min/km, lo = rapide), vitesse (km/h) ou fréquence cardiaque (bpm)."""
    try:
        t = (s.get("targetType") or {}).get("workoutTargetTypeKey", "")
        v1, v2 = s.get("targetValueOne"), s.get("targetValueTwo")
        if not t or t == "no.target" or v1 is None or v2 is None:
            return None
        lo, hi = sorted((float(v1), float(v2)))
        if t in ("pace.zone", "speed.zone") and lo > 0:  # Garmin stocke l'allure en m/s
            return {"kind": "pace", "lo": 1000 / hi / 60, "hi": 1000 / lo / 60} if run \
                else {"kind": "speed", "lo": lo * 3.6, "hi": hi * 3.6}
        if t == "heart.rate.zone":
            return {"kind": "hr", "lo": lo, "hi": hi}
    except Exception:
        pass
    return None


# associe chaque tour à sa cible
def attach_targets(L, w, run=True):
    """Associe à chaque tour la cible de l'étape correspondante."""
    try:
        flat = flat_steps(w["workoutSegments"][0]["workoutSteps"])
    except Exception:
        return
    idx = [l["step"] for l in L if l.get("step") is not None]
    base = 1 if idx and min(idx) == 1 else 0
    alias = {"active": "interval", "rest": "recovery"}
    for i, l in enumerate(L):
        st = None
        if len(flat) == len(L):
            st = flat[i]
        elif l.get("step") is not None and 0 <= l["step"] - base < len(flat):
            st = flat[l["step"] - base]
        else:
            key = alias.get(l["type"], l["type"])
            st = next((s for s in flat if (s.get("stepType") or {}).get("stepTypeKey") == key), None)
        l["tgt"] = step_target(st, run) if st else None


# écrit une cible en texte
def tgt_text(l):
    t = l.get("tgt")
    if not t or l["km"] <= 0 or l["sec"] <= 0:
        return ""
    if t["kind"] == "pace":
        v, lo, hi, tol = l["sec"] / 60 / l["km"], t["lo"], t["hi"], .033
        rng, u = f"{gc.fmt_pace(lo).split()[0]}–{gc.fmt_pace(hi)}", lambda d: f"{abs(d) * 60:.0f} s/km"
        fast = lambda d: d < 0
    elif t["kind"] == "speed":
        v, lo, hi, tol = l["km"] / l["sec"] * 3600, t["lo"], t["hi"], .3
        rng, u = f"{lo:.0f}–{hi:.0f} km/h", lambda d: f"{abs(d):.1f} km/h"
        fast = lambda d: d > 0
    else:
        if not l.get("hr"):
            return ""
        v, lo, hi, tol = l["hr"], t["lo"], t["hi"], 2
        rng, u = f"{lo:.0f}–{hi:.0f} bpm", lambda d: f"{abs(d):.0f} bpm"
        fast = lambda d: d > 0
    d = v - lo if v < lo - tol else v - hi if v > hi + tol else 0
    if d == 0:
        verdict = "dans la cible"
    elif t["kind"] == "hr":
        verdict = f"{u(d)} {'au-dessus' if d > 0 else 'en dessous'}"
    else:
        verdict = f"{u(d)} {'plus vite' if fast(d) else 'plus lent'}"
    return f" [cible {rng} : {verdict}]"


# décrit une étape
def step_text(s, run=True):
    try:
        if s.get("numberOfIterations"):
            return f"{s['numberOfIterations']} × (" + " + ".join(step_text(x, run) for x in s.get("workoutSteps", [])) + ")"
        name = LABEL.get((s.get("stepType") or {}).get("stepTypeKey", ""), "Étape")
        ec, v = (s.get("endCondition") or {}).get("conditionTypeKey"), s.get("endConditionValue")
        if ec == "time" and v:
            dur = f"{v / 60:g} min" if v >= 60 else f"{v:g} s"
        elif ec == "distance" and v:
            dur = f"{v / 1000:g} km" if v >= 1000 else f"{v:g} m"
        else:
            dur = "manuel"
        t, tx = step_target(s, run), ""
        if t:
            tx = (f" à {gc.fmt_pace(t['lo']).split()[0]}–{gc.fmt_pace(t['hi'])}" if t["kind"] == "pace" else
                  f" à {t['lo']:.0f}–{t['hi']:.0f} km/h" if t["kind"] == "speed" else f" à {t['lo']:.0f}–{t['hi']:.0f} bpm")
        return f"{name} {dur}{tx}"
    except Exception:
        return ""


# résume un entraînement
def steps_summary(w):
    try:
        run = "cycl" not in ((w.get("sportType") or {}).get("sportTypeKey") or "")
        return " · ".join(t for t in (step_text(s, run) for s in w["workoutSegments"][0]["workoutSteps"]) if t)
    except Exception:
        return ""


class Api:
    """Méthodes publiques = appelables depuis l'interface. Tout l'état est privé (préfixe _)."""

    def __init__(self):
        self._cfg = gc.load_settings()
        self._acts, self._health = [], []
        self._df, self._hf = pd.DataFrame(), pd.DataFrame()
        self._main, self._popups = None, []
        self._mfa_ev, self._mfa_code = threading.Event(), ""
        self._stop = threading.Event()
        self._sp, self._wd = {}, {}
        if gc.CACHE.exists():
            d = json.loads(gc.CACHE.read_text(encoding="utf-8"))
            self._set_data(d["acts"], d["health"])

    # --- outils internes
    # remplace les données chargées
    def _set_data(self, acts, health):
        self._acts, self._health = acts, health
        self._df, self._hf = gc.build_frames(acts, health)

    # exécute du JavaScript dans l'interface
    def _js(self, code):
        try:
            self._main.evaluate_js(code)
        except Exception:
            pass

    # affiche un message d'état
    def _status(self, msg):
        self._js(f"setStatus({json.dumps(msg)})")

    def _index(self, ident):
        return int(self._df.index[self._df.id == ident][0])

    # démarrage
    def _boot(self):
        self._restart_poll()

    # demande le code de double authentification
    def _ask_mfa(self):
        self._mfa_ev.clear()
        self._js("askMfa()")
        self._mfa_ev.wait(300)
        return self._mfa_code

    # notification Android d'une nouvelle activité
    def _popup(self, ident):
        url = UI.as_uri() + "#popup=" + urllib.parse.quote(ident)
        self._popups.append(webview.create_window(
            "Nouvelle activité", url, js_api=self, width=1120, height=900, min_size=(760, 600),
            on_top=True, background_color="#0d1420"))

    # --- veille des nouvelles activités
    def _restart_poll(self):
        self._stop.set()
        self._stop = threading.Event()
        if self._cfg["watch"] and self._acts:
            threading.Thread(target=self._poll, args=(self._stop,), daemon=True).start()

    def _poll(self, stop):
        delay = 20
        while not stop.wait(delay):
            self._check()
            delay = max(2, int(self._cfg["interval"])) * 60

    # cherche de nouvelles activités ; renvoie (nombre, erreur ou None)
    def _check(self):
        try:
            g = Garmin()
            g.login(str(gc.TOKENS))
            latest = g.get_activities(0, 10)
        except Exception as e:
            self._status(f"Veille : session expirée, relance une synchronisation ({e})")
            return 0, str(e)
        known = {a["startTimeLocal"] for a in self._acts}
        new = sorted(({k: a.get(k) for k in gc.KEEP} for a in latest if a.get("startTimeLocal") not in known),
                     key=lambda a: a["startTimeLocal"])
        if not new:
            self._status(f"Veille : rien de nouveau ({dt.datetime.now():%H:%M})")
            return 0, None
        self._set_data(new + self._acts, self._health)
        gc.CACHE.write_text(json.dumps({"acts": self._acts, "health": self._health}), encoding="utf-8")
        self._js("reload()")
        limit = pd.Timestamp.now() - pd.Timedelta(hours=48)
        for a in new:  # pas de récap pour les activités de plus de 48 h
            if pd.to_datetime(a["startTimeLocal"]) < limit:
                continue
            if self._cfg["popup"]:
                self._popup(a["startTimeLocal"])
            rc = gc.make_recap(self._df, self._index(a["startTimeLocal"]))
            self._status(gc.summary(gc.send_all(self._cfg, rc["title_phone"], rc["phone"] + self._extra(a["startTimeLocal"]))))
        return len(new), None

    # --- appelées par l'interface
    # envoie toutes les données à l'interface
    def get_state(self):
        email = gc.EMAIL_FILE.read_text().strip() if gc.EMAIL_FILE.exists() else ""
        return {"acts": act_list(self._df), "health": health_list(self._hf), "cfg": gc.public_settings(self._cfg), "email": email}

    # temps prévus en course et VO₂max (onglet Prévision)
    def get_predictions(self):
        out, vo2 = [], None
        if not self._df.empty and self._df.vo2.notna().any():
            vo2 = round(float(self._df.vo2.dropna().iloc[-1]), 1)
        try:
            g = Garmin()
            g.login(str(gc.TOKENS))
            try:
                m = (g.get_max_metrics_latest() or {}).get("generic") or {}
                v = m.get("vo2MaxPreciseValue") or m.get("vo2MaxValue")
                if v:
                    vo2 = round(float(v), 1)
            except Exception:
                pass
            r = g.get_race_predictions() or {}
            for key, label in (("time5K", "5 km"), ("time10K", "10 km"),
                               ("timeHalfMarathon", "Semi-marathon"), ("timeMarathon", "Marathon")):
                sec = r.get(key)
                if sec:
                    out.append([label, gc.fmt_time(float(sec))])
        except Exception:
            pass
        return ([['VO₂max', f'{vo2:g}']] if vo2 is not None else []) + out

    # télécharge les données Garmin
    def sync(self, email, pwd):
        def work():
            self._status("Connexion à Garmin… (environ 1 minute)")
            try:
                gc.EMAIL_FILE.write_text(email)
                acts, health = gc.fetch_all(email, pwd, self._ask_mfa)
                self._set_data(acts, health)
                self._js("reload()")
                self._status(f"{len(acts)} activités chargées")
                self._restart_poll()
            except Exception as e:
                self._status("Erreur : " + gc.login_error(e))
        threading.Thread(target=work, daemon=True).start()
        return True

    def mfa_submit(self, code):
        self._mfa_code = code
        self._mfa_ev.set()

    # enregistre les réglages
    def save_settings(self, cfg):
        self._cfg = gc.save_settings(cfg)
        self._restart_poll()
        return True

    def test_channel(self, key, c):
        try:
            gc.send_channel(key, c, "Test Garmin Dashboard", "Si tu lis ceci, les notifications fonctionnent !")
            return "ok"
        except Exception as e:
            return str(e)

    def send_recap(self, ident):
        rc = gc.make_recap(self._df, self._index(ident))
        return gc.summary(gc.send_all(self._cfg, rc["title_phone"], rc["phone"] + self._extra(ident)))

    # récupère le tracé GPS
    def get_route(self, aid):
        """Tracé GPS et altitude : [[lat, lon, altitude, distance_m], ...]."""
        try:
            g = Garmin()
            g.login(str(gc.TOKENS))
            poly = (g.get_activity_details(int(aid), maxchart=800, maxpoly=1500).get("geoPolylineDTO") or {}).get("polyline") or []
            step = max(1, len(poly) // 250)
            pts = [[p.get("lat"), p.get("lon"), p.get("altitude"), p.get("distanceInMeters")]
                   for p in poly[::step] if p.get("lat") is not None]
            return pts or None
        except Exception:
            return None

    def _wdef(self, wid):
        if wid not in self._wd:
            try:
                g = Garmin()
                g.login(str(gc.TOKENS))
                self._wd[wid] = g.get_workout_by_id(int(wid))
            except Exception:
                self._wd[wid] = None
        return self._wd[wid]

    def _splits(self, aid, wid=None, run=True):
        key = (aid, wid, run)
        if key not in self._sp:
            g = Garmin()
            g.login(str(gc.TOKENS))
            L = norm_splits(g.get_activity_splits(int(aid)))
            if wid:
                attach_targets(L, self._wdef(wid), run)
            self._sp[key] = L
        return self._sp[key]

    def _extra(self, ident):
        """Splits (et écart à la cible) en texte pour les séances d'entraînement structuré."""
        try:
            r = self._df.loc[self._index(ident)]
            if pd.isna(r.wid) or pd.isna(r.aid):
                return ""
            run = r.sport == "Course"
            txt = split_lines(self._splits(int(r.aid), int(r.wid), run), run)
            return "\n\nSplits de l’entraînement :\n" + txt if txt else ""
        except Exception:
            return ""

    # récupère les tours d'une séance
    def get_splits(self, aid, wid=None, run=True):
        try:
            return self._splits(aid, wid, run)
        except Exception:
            return None

    def get_steps(self, wid):
        w = self._wdef(wid)
        return html.escape(steps_summary(w)) if w else ""

    # classe les entraînements par nombre d'utilisations
    def get_workouts(self):
        """Entraînements enregistrés dans Garmin, classés par nombre d'utilisations."""
        lib = {}
        try:
            g = Garmin()
            g.login(str(gc.TOKENS))
            for w in g.get_workouts(0, 100):
                lib[int(w["workoutId"])] = w
        except Exception:
            pass
        out, d = [], self._df
        used = d[d.wid.notna() & d.sport.isin(["Course", "Vélo"]) & (d.km >= 0.5)] if not d.empty else d
        for wid, grp in used.groupby("wid"):
            grp, w = grp.sort_values("date"), lib.get(int(wid), {})
            out.append({"wid": int(wid), "name": html.escape(w.get("workoutName") or str(grp.iloc[-1]["name"])),
                        "sport": "run" if grp.iloc[-1].sport == "Course" else "bike", "uses": len(grp),
                        "desc": html.escape(w.get("description") or ""), "steps": html.escape(steps_summary(w)),
                        "sessions": act_list(grp)})
        out.sort(key=lambda x: -x["uses"])
        seen = {o["wid"] for o in out}
        for wid, w in lib.items():
            if wid not in seen:
                key = ((w.get("sportType") or {}).get("sportTypeKey") or "")
                out.append({"wid": wid, "name": html.escape(w.get("workoutName") or "Sans nom"),
                            "sport": "bike" if "cycl" in key else "run", "uses": 0,
                            "desc": html.escape(w.get("description") or ""), "steps": html.escape(steps_summary(w)), "sessions": []})
        return out[:60]

    def open_workouts(self):
        webview.create_window("Mes entraînements", UI.as_uri() + "#workouts", js_api=self, width=1240, height=880,
                              min_size=(860, 600), background_color="#0d1420")

    def open_popup(self, ident):
        self._popup(ident)

    def close_popup(self):
        for w in self._popups:
            try:
                w.destroy()
            except Exception:
                pass
        self._popups = []

    def focus_main(self):
        try:
            self._main.restore()
        except Exception:
            pass
        self.close_popup()


def main():
    api = Api()
    api._main = webview.create_window("Garmin Dashboard", UI.as_uri(), js_api=api, width=1400, height=920,
                                      min_size=(1000, 680), background_color="#0d1420")
    webview.start(api._boot)


if __name__ == "__main__":
    main()

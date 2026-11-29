"""
jambe_banc.py – Mise au point d'une jambe complète de LEO-S au banc (PC, adaptateur Waveshare cavalier sur B),
et marche simulée sur le PC.

Jambe fixée par le haut au bord d'une table, pied dans le vide (sauf « charge »). Les zéros sont faits
(sts_banc.py zero : jambe tendue, pied à plat = 2048 sur chaque servo).

  python jambe_banc.py marche --sim         marche des deux jambes animée sur le PC (sans robot)
  python jambe_banc.py butees               relève les limites de chaque articulation à la main
  python jambe_banc.py sens                 vérifie le sens de chaque articulation (+10°)
  python jambe_banc.py cycle                plie et déplie chaque articulation sur toute sa course
  python jambe_banc.py pied 40 30           pied 40 mm devant, 30 mm plus haut que la position debout
  python jambe_banc.py marche               la vraie jambe joue son rôle dans la marche (pied dans le vide)
  python jambe_banc.py marche --rythme max  rythmes : lent, moyen (défaut), max (le plus vite que les servos suivent)
  python jambe_banc.py rythmes              enchaîne lent → moyen → max sur la vraie jambe
  python jambe_banc.py retards              mesure le retard de chaque articulation et règle l'anticipation
                                            (marche et endurance l'utilisent ; --sans-avance pour comparer)
  python jambe_banc.py endurance            marche dans le vide 5 min (rythme moyen) : CSV, bilan par minute, graphique
  python jambe_banc.py charge               pied posé : flexions 0→60° pendant 5 min, mesures dans un CSV
  python jambe_banc.py repos                couple coupé sur la jambe

Options : --jambe D (ID 1–4, défaut) ou G (ID 5–8), --port, --baud.
Réglages enregistrés dans jambe_D.json / jambe_G.json (butées, sens, rapports des bielles).
"""
import argparse
import csv
import json
import math
import os
import sys
import time

# ── Géométrie (CAO Rév. J, docs/cad/jambe_cad.py) ─────────────────────────────
CUISSE, TIBIA = 200.0, 200.0          # entraxes hanche → genou → cheville (mm)
H_ROULIS = 63.5                       # axe de roulis au-dessus de l'axe de tangage de hanche
H_PIED = 53.25                        # cheville → dessous de la semelle
TALON, POINTE = 35.0, 65.0            # longueur du pied derrière / devant la cheville
H_DEBOUT = 380.0                      # hanche → cheville en position debout (genou plié ~36°)
ECART_HANCHES = 90.0                  # distance entre les deux hanches

ARTIC = ("roulis", "hanche", "genou", "cheville")
IDS = {"D": (1, 2, 3, 4), "G": (5, 6, 7, 8)}
BUTEES_CAO = {"roulis": (-20, 30), "hanche": (-30, 90), "genou": (0, 110), "cheville": (-40, 40)}
MARGE = 5.0                           # degrés gardés avant chaque butée relevée
PAS_PAR_DEGRE = 4096 / 360
SENS_ATTENDU = {"roulis": "la jambe s'écarte vers l'extérieur",
                "hanche": "la jambe part vers l'avant",
                "genou": "le genou se plie (tibia vers l'arrière)",
                "cheville": "la pointe du pied monte"}


# ── Cinématique ────────────────────────────────────────────────────────────────
def cinematique_inverse(x, z, y=0.0):
    """Cheville en (x devant, z sous la hanche, y vers l'extérieur) → angles en degrés, pied à plat.
    Conventions : hanche + = jambe vers l'avant, genou + = flexion, cheville + = pointe vers le haut,
    roulis + = jambe vers l'extérieur."""
    d = min(math.hypot(x, z), CUISSE + TIBIA - 0.1)
    genou = math.pi - math.acos(max(-1.0, min(1.0, (CUISSE ** 2 + TIBIA ** 2 - d * d) / (2 * CUISSE * TIBIA))))
    alpha = math.atan2(x, z)                                    # direction hanche → cheville (z positif vers le bas)
    beta = math.acos(max(-1.0, min(1.0, (CUISSE ** 2 + d * d - TIBIA ** 2) / (2 * CUISSE * d))))
    hanche = alpha + beta
    cheville = genou - hanche                                   # garde le pied parallèle au sol
    roulis = math.atan2(y, z + H_ROULIS)
    return {"roulis": math.degrees(roulis), "hanche": math.degrees(hanche),
            "genou": math.degrees(genou), "cheville": math.degrees(cheville)}


def cinematique_directe(q):
    """Angles (degrés) → points du plan sagittal : hanche, genou, cheville, talon, pointe (x, z vers le haut)."""
    h, g, c = (math.radians(q[k]) for k in ("hanche", "genou", "cheville"))
    genou = (CUISSE * math.sin(h), -CUISSE * math.cos(h))
    t = h - g                                                   # orientation du tibia
    cheville = (genou[0] + TIBIA * math.sin(t), genou[1] - TIBIA * math.cos(t))
    p = t + c                                                   # inclinaison du pied (0 = à plat)
    sol = (cheville[0] + H_PIED * math.sin(p), cheville[1] - H_PIED * math.cos(p))
    talon = (sol[0] - TALON * math.cos(p), sol[1] - TALON * math.sin(p))
    pointe = (sol[0] + POINTE * math.cos(p), sol[1] + POINTE * math.sin(p))
    return {"hanche": (0.0, 0.0), "genou": genou, "cheville": cheville, "talon": talon, "pointe": pointe}


def trajectoire_pied(phase, pas=50.0, levee=25.0, appui=0.6):
    """Position de la cheville (x, dz) sur un cycle de marche : appui (le pied recule au sol), puis vol (il revient)."""
    phase %= 1.0
    if phase < appui:
        return pas / 2 - pas * phase / appui, 0.0
    s = (phase - appui) / (1 - appui)
    return -pas / 2 + pas * (1 - math.cos(math.pi * s)) / 2, levee * math.sin(math.pi * s)


def pose_marche(phase, pas=50.0, levee=25.0, roulis=4.0, cote="D"):
    """Angles d'une jambe à un instant du cycle ; la jambe gauche est décalée d'un demi-cycle."""
    if cote == "G":
        phase += 0.5
    x, dz = trajectoire_pied(phase, pas, levee)
    q = cinematique_inverse(x, H_DEBOUT - dz)
    q["roulis"] = roulis * math.sin(2 * math.pi * (phase % 1.0))   # bascule du bassin vers la jambe d'appui
    return q


# ── Rythmes de marche ─────────────────────────────────────────────────────────
VITESSE_MAX = 200.0                   # °/s par articulation (≈ 75 % du STS3215 à vide en 12 V)
RYTHMES = {"lent": {"periode": 2.0, "pas": 40.0, "levee": 20.0, "roulis": 3.0},
           "moyen": {"periode": 1.2, "pas": 50.0, "levee": 25.0, "roulis": 4.0},
           "max": {"periode": None, "pas": 60.0, "levee": 25.0, "roulis": 4.0}}   # période calculée


def vitesses_pic(periode, pas, levee, roulis, n=400):
    """Vitesse angulaire maximale de chaque articulation (°/s) sur un cycle de marche."""
    pic = {k: 0.0 for k in ARTIC}
    prec = pose_marche(0.0, pas, levee, roulis)
    for i in range(1, n + 1):
        q = pose_marche(i / n, pas, levee, roulis)
        for k in ARTIC:
            pic[k] = max(pic[k], abs(q[k] - prec[k]) * n / periode)
        prec = q
    return pic


def periode_min(pas, levee, roulis, vmax=VITESSE_MAX):
    """Période la plus courte pour laquelle aucune articulation ne dépasse vmax."""
    lo, hi = 0.2, 5.0
    for _ in range(40):
        m = (lo + hi) / 2
        if max(vitesses_pic(m, pas, levee, roulis).values()) > vmax:
            lo = m
        else:
            hi = m
    return hi


def vitesse_robot(periode, pas, appui=0.6):
    """Vitesse d'avance du robot (km/h) : le pied d'appui recule de `pas` pendant la phase d'appui."""
    return pas / (appui * periode) * 3.6 / 1000


def regler_rythme(a):
    """Complète les réglages de marche avec ceux du rythme choisi (les options données gardent la priorité)."""
    pre = RYTHMES[a.rythme]
    for k in ("pas", "levee", "roulis", "periode"):
        if getattr(a, k) is None:
            setattr(a, k, pre[k])
    if a.periode is None:
        a.periode = round(periode_min(a.pas, a.levee, a.roulis), 2)
    v = vitesses_pic(a.periode, a.pas, a.levee, a.roulis)
    print(f"Rythme {a.rythme} : un pas toutes les {a.periode:.2f} s, pas de {a.pas:.0f} mm, levée {a.levee:.0f} mm "
          f"→ ≈ {vitesse_robot(a.periode, a.pas):.2f} km/h")
    print("  vitesses max : " + ", ".join(f"{k} {v[k]:.0f}°/s" for k in ARTIC) + f"  (limite {VITESSE_MAX:.0f}°/s)")
    return a


# ── Anticipation : chaque articulation reçoit sa consigne en avance de son propre retard ─────────────────
# Mesuré le 22/11 (rythme moyen, servos + vidéo) : sans ça le genou arrive ~0,1 s après les autres et le pied
# bascule de −10° à +14° pendant le pas au lieu de rester à plat. « retards » remesure et corrige ces valeurs.
AVANCE_DEFAUT_MS = {"roulis": 80, "hanche": 130, "genou": 215, "cheville": 90}


def avance_ms(r, rythme):
    return r.get("avance_ms_par_rythme", {}).get(rythme) or r.get("avance_ms") or AVANCE_DEFAUT_MS


def pose_commande(t, a, cote, avance):
    """Consigne envoyée à l'instant t : chaque articulation vise la pose voulue à t + son retard."""
    q = {}
    for k in ARTIC:
        q[k] = pose_marche((t + avance[k] / 1000) / a.periode, a.pas, a.levee, a.roulis, cote)[k]
    return q


def pose_voulue(t, a, cote):
    return pose_marche(t / a.periode, a.pas, a.levee, a.roulis, cote)


def commande_marche(r, a, cote):
    """Fonction t → consigne, avec ou sans anticipation selon a.sans_avance."""
    if getattr(a, "sans_avance", False):
        return lambda t: pose_voulue(t, a, cote)
    av = avance_ms(r, a.rythme)
    return lambda t: pose_commande(t, a, cote, av)


# ── Réglages de la jambe ──────────────────────────────────────────────────────
def fichier_reglages(cote):
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), f"jambe_{cote}.json")


def charger(cote):
    r = {"butees": {k: list(v) for k, v in BUTEES_CAO.items()}, "sens": {k: 1 for k in ARTIC},
         "rapport": {k: 1.0 for k in ARTIC}, "butees_relevees": False}
    try:
        with open(fichier_reglages(cote)) as f:
            r.update(json.load(f))
    except FileNotFoundError:
        pass
    return r


def sauver(cote, r):
    with open(fichier_reglages(cote), "w") as f:
        json.dump(r, f, indent=2)


def borne(r, artic, deg):
    lo, hi = r["butees"][artic]
    m = MARGE if r.get("butees_relevees") else 0.0
    return max(lo + m, min(hi - m, deg))


def vers_pas(r, artic, deg):
    deg = borne(r, artic, deg)
    return int(round(2048 + r["sens"][artic] * r["rapport"][artic] * deg * PAS_PAR_DEGRE))


def vers_deg(r, artic, pas):
    return (pas - 2048) / (r["sens"][artic] * r["rapport"][artic] * PAS_PAR_DEGRE)


# ── Pilotage ──────────────────────────────────────────────────────────────────
def envoyer(bus, S, r, ids, q):
    """Une trame SYNC WRITE pour les 4 servos (vitesse maximale : la trajectoire fait le lissage)."""
    params = [S.CONSIGNE, 6]
    for artic, sid in zip(ARTIC, ids):
        p = vers_pas(r, artic, q[artic])
        params += [sid, p & 0xFF, p >> 8, 0, 0, 0, 0]
    bus.echange(S.DIFFUSION, 0x83, params)


def aller_doucement(bus, S, r, ids, q, vitesse=400):
    for artic, sid in zip(ARTIC, ids):
        bus.aller(sid, vers_pas(r, artic, q[artic]), vitesse=vitesse)
    for artic, sid in zip(ARTIC, ids):
        bus.attendre(sid, vers_pas(r, artic, q[artic]), vitesse=vitesse)


class ServoBloque(Exception):
    """Un servo force contre un obstacle (charge ≥ 95 % deux fois de suite) : couple coupé partout."""


def jouer(bus, S, r, ids, q_de_t, duree, hz=50):
    """Joue une trajectoire q(t) pendant `duree` secondes à `hz` consignes par seconde.
    Températures aberrantes (saut de plus de 8 °C en 0,2 s) ignorées ; arrêt si un servo force (≥ 95 %)."""
    for sid in ids:
        bus.ecrire8(sid, S.ACCEL, 0)
        bus.ecrire8(sid, S.COUPLE_ON, 1)
    t0 = time.monotonic()
    pics = {sid: [0.0, 0, 0] for sid in ids}
    temp, force = {}, {sid: 0 for sid in ids}
    n = 0
    while True:
        t = time.monotonic() - t0
        if t >= duree:
            break
        envoyer(bus, S, r, ids, q_de_t(t))
        n += 1
        if n % 10 == 0:                                         # mesures 5 fois par seconde
            for sid in ids:
                try:
                    e = bus.etat(sid)
                except S.ErreurBus:
                    continue
                tp = e["temp_C"]
                if sid in temp and abs(tp - temp[sid]) > 8:
                    tp = temp[sid]                              # lecture fausse
                temp[sid] = tp
                ch = abs(e["charge_%"])
                p = pics[sid]
                p[0], p[1], p[2] = max(p[0], ch), max(p[1], abs(e["courant_mA"])), max(p[2], tp)
                force[sid] = force[sid] + 1 if ch >= 95 else 0
                if force[sid] >= 2:
                    for s_ in ids:
                        try:
                            bus.ecrire8(s_, S.COUPLE_ON, 0)
                        except S.ErreurBus:
                            pass
                    raise ServoBloque(f"ID {sid} force contre un obstacle ({ch:.0f} %, {abs(e['courant_mA'])} mA) : couple coupé. "
                                      "Regarde ce qui bloque, puis refais « butees » en t'arrêtant avant le contact.")
        time.sleep(max(0.0, n / hz - (time.monotonic() - t0)))
    return pics


def afficher_pics(pics, ids, noms=ARTIC):
    for artic, sid in zip(noms, ids):
        c, i, t = pics[sid]
        alerte = "  ⚠ force beaucoup" if c > 60 else ("  ⚠ chaud" if t > 50 else "")
        print(f"  {artic:9s} (ID {sid}) : charge max {c:5.1f} %, courant max {i:5d} mA, {t} °C{alerte}")


def cmd_butees(bus, S, r, ids, cote, saisie=None):
    saisie = saisie or input
    print("Couple coupé : amène chaque articulation à la main jusqu'à sa limite, doucement.")
    for sid in ids:
        bus.ecrire8(sid, S.COUPLE_ON, 0)
    for artic, sid in zip(ARTIC, ids):
        mesures = []
        for bout in ("une limite", "l'autre limite"):
            saisie(f"→ {artic} : amène-le à {bout}, puis Entrée…")
            mesures.append(vers_deg(r, artic, bus.lire16(sid, S.POSITION)))
        lo, hi = sorted(mesures)
        r["butees"][artic] = [round(lo, 1), round(hi, 1)]
        print(f"  {artic} : {lo:+.1f}° → {hi:+.1f}°  (la jambe s'arrêtera à {MARGE:.0f}° de chaque butée)")
    r["butees_relevees"] = True
    sauver(cote, r)
    print(f"✓ Butées enregistrées dans {os.path.basename(fichier_reglages(cote))}")


def cmd_sens(bus, S, r, ids, cote, saisie=None):
    saisie = saisie or input
    aller_doucement(bus, S, r, ids, {k: 0.0 for k in ARTIC})
    for artic, sid in zip(ARTIC, ids):
        q = {k: 0.0 for k in ARTIC}
        q[artic] = 10.0 if artic != "genou" else 20.0
        aller_doucement(bus, S, r, ids, q, vitesse=300)
        rep = saisie(f"→ {artic} : est-ce que {SENS_ATTENDU[artic]} ? (o/n) ").strip().lower()
        if rep == "n":
            r["sens"][artic] *= -1
            lo, hi = r["butees"][artic]
            r["butees"][artic] = [-hi, -lo]                     # mêmes butées physiques, dans le nouveau sens
            print(f"  sens de {artic} inversé (butées : {-hi:+.1f}° → {-lo:+.1f}°)")
        aller_doucement(bus, S, r, ids, {k: 0.0 for k in ARTIC}, vitesse=300)
    sauver(cote, r)
    print("✓ Sens enregistrés.")


def cmd_cycle(bus, S, r, ids):
    if not r.get("butees_relevees"):
        print("⚠ butées pas encore relevées : je prends celles de la CAO (lance « butees » d'abord pour être tranquille)")
    for artic, sid in zip(ARTIC, ids):
        lo, hi = r["butees"][artic]
        a, b = lo + MARGE, hi - MARGE
        print(f"→ {artic} : {a:+.0f}° ↔ {b:+.0f}°")

        def q_de_t(t, a=a, b=b, artic=artic):
            q = {k: 0.0 for k in ARTIC}
            q[artic] = a + (b - a) * (1 - math.cos(2 * math.pi * t / 4.0)) / 2     # aller-retour en 4 s
            return q
        q0 = q_de_t(0)
        aller_doucement(bus, S, r, ids, q0)
        afficher_pics(jouer(bus, S, r, ids, q_de_t, 8.0), [sid], [artic])
    aller_doucement(bus, S, r, ids, {k: 0.0 for k in ARTIC})
    print("✓ Cycle fini. Normal : 30–50 % de charge (la jambe est soulevée, les ressorts tirent au genou) ;\n"
          "  à surveiller : un pic soudain, un claquement, ou plus de 50 °C.")


def cmd_pied(bus, S, r, ids, dx, dz, dy):
    q = cinematique_inverse(dx, H_DEBOUT - dz, dy)
    print("  angles : " + ", ".join(f"{k} {v:+.1f}°" for k, v in q.items()))
    aller_doucement(bus, S, r, ids, q)
    print("✓ Le pied doit être à la position demandée et rester parallèle à la table.")


def cmd_marche_reelle(bus, S, r, ids, cote, a):
    q_de_t = commande_marche(r, a, cote)
    if getattr(a, "sans_avance", False):
        print("Sans anticipation (consignes brutes).")
    else:
        av = avance_ms(r, a.rythme)
        print("Anticipation : " + ", ".join(f"{k} {av[k]:.0f} ms" for k in ARTIC))
    print(f"Position de départ (lentement)… puis {a.cycles} pas de {a.periode:.2f} s. Ctrl+C pour arrêter.")
    aller_doucement(bus, S, r, ids, q_de_t(0.0))
    afficher_pics(jouer(bus, S, r, ids, q_de_t, a.cycles * a.periode), ids)
    aller_doucement(bus, S, r, ids, cinematique_inverse(0, H_DEBOUT))
    print("✓ Marche finie, jambe en position debout.")


def cmd_endurance(bus, S, r, ids, cote, a):
    """Marche dans le vide pendant a.minutes : consignes à 50 Hz, mesures des 4 servos ~5 fois par seconde,
    CSV complet, bilan par minute, dérive début → fin, graphique PNG."""
    regler_rythme(a)
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), f"endurance_{cote}_{a.rythme}_{time.strftime('%Y%m%d_%H%M%S')}")
    q_de_t = commande_marche(r, a, cote)
    print(f"Endurance {a.minutes:g} min, jambe dans le vide, " + ("sans anticipation" if getattr(a, "sans_avance", False) else "avec anticipation")
          + ". Ctrl+C pour arrêter (les mesures sont gardées).")
    aller_doucement(bus, S, r, ids, q_de_t(0.0))
    for sid in ids:
        bus.ecrire8(sid, S.ACCEL, 0)
    lignes = []                                    # (t, {artic: (consigne, mesure, charge, courant, temp)}, tension)
    t0 = time.monotonic()
    duree = a.minutes * 60
    n, hz, arret = 0, 50, None
    derniere_temp, aberrantes, chaud = {}, {k: 0 for k in ARTIC}, {k: 0 for k in ARTIC}
    try:
        while True:
            t = time.monotonic() - t0
            if t >= duree:
                break
            envoyer(bus, S, r, ids, q_de_t(t))
            q = pose_voulue(t, a, cote)                 # ce que la jambe DOIT faire : l'écart mesuré porte là-dessus
            n += 1
            if n % 10 == 0:
                mes, tension = {}, None
                for artic, sid in zip(ARTIC, ids):
                    try:
                        e = bus.etat(sid)
                    except S.ErreurBus:
                        continue
                    tp = e["temp_C"]
                    if artic in derniere_temp and abs(tp - derniere_temp[artic]) > 8:
                        aberrantes[artic] += 1                 # saut impossible en 0,2 s : lecture fausse, ignorée
                        tp = derniere_temp[artic]
                    derniere_temp[artic] = tp
                    mes[artic] = (borne(r, artic, q[artic]), vers_deg(r, artic, e["position"]), abs(e["charge_%"]),
                                  abs(e["courant_mA"]), tp)
                    tension = e["tension_V"] if tension is None else min(tension, e["tension_V"])
                    chaud[artic] = chaud[artic] + 1 if tp >= 60 else 0
                lignes.append((t, mes, tension))
                if any(c >= 2 for c in chaud.values()):    # deux lectures de suite à 60 °C ou plus
                    arret = "un servo atteint 60 °C (" + ", ".join(k for k, c in chaud.items() if c >= 2) + ")"
                    break
                if tension is not None and tension < 10.5:
                    arret = f"batterie faible ({tension:.1f} V)"
                    break
                if n % 250 == 0:                       # toutes les 5 s
                    print(f"  {t:5.0f} s / {duree:.0f} s · " + " | ".join(
                        f"{k} {m[2]:.0f} % {m[4]} °C" for k, m in mes.items()) + f" · {tension:.1f} V   ", end="\r")
            time.sleep(max(0.0, n / hz - (time.monotonic() - t0)))
    except KeyboardInterrupt:
        arret = "Ctrl+C"
    aller_doucement(bus, S, r, ids, cinematique_inverse(0, H_DEBOUT))
    print()
    if arret:
        print(f"⚠ arrêt avant la fin : {arret}")
    if not lignes:
        print("Aucune mesure.")
        return None

    # CSV complet
    with open(base + ".csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t_s", "tension_V"] + [f"{k}_{c}" for k in ARTIC for c in ("consigne_deg", "mesure_deg", "ecart_deg", "charge_%", "courant_mA", "temp_C")])
        for t, mes, v in lignes:
            ligne = [round(t, 2), v]
            for k in ARTIC:
                if k in mes:
                    c, m, ch, i, tp = mes[k]
                    ligne += [round(c, 2), round(m, 2), round(m - c, 2), ch, i, tp]
                else:
                    ligne += [""] * 6
            w.writerow(ligne)

    # bilan par minute
    def stats(sel):
        out = {}
        for k in ARTIC:
            v = [mes[k] for _, mes, _ in sel if k in mes]
            if v:
                out[k] = {"charge_moy": sum(x[2] for x in v) / len(v), "charge_max": max(x[2] for x in v),
                          "courant_moy": sum(x[3] for x in v) / len(v), "temp_max": max(x[4] for x in v),
                          "ecart_max": max(abs(x[1] - x[0]) for x in v)}
        return out
    print("\nMinute | " + " | ".join(f"{k:^24s}" for k in ARTIC))
    print("       | " + " | ".join(f"{'charge moy/max  °C écart':^24s}" for _ in ARTIC))
    nb_min = int(lignes[-1][0] // 60) + 1
    for mi in range(nb_min):
        st = stats([l for l in lignes if mi * 60 <= l[0] < (mi + 1) * 60])
        print(f"  {mi + 1:4d} | " + " | ".join(
            f"{st[k]['charge_moy']:5.1f}/{st[k]['charge_max']:5.1f} %  {st[k]['temp_max']:3d}  {st[k]['ecart_max']:4.1f}°"
            if k in st else f"{'—':^24s}" for k in ARTIC))
    debut = stats([l for l in lignes if l[0] < 60])
    fin = stats([l for l in lignes if l[0] >= lignes[-1][0] - 60])
    tensions = [v for _, _, v in lignes if v is not None]
    print(f"\nBatterie : {max(tensions):.1f} V → {min(tensions):.1f} V")
    if any(aberrantes.values()):
        print("Lectures de température aberrantes ignorées : " + ", ".join(f"{k} {v}" for k, v in aberrantes.items() if v))
    if lignes[-1][0] < 120:
        print("(test de moins de 2 min : pas de dérive à calculer)")
    print("Dérive entre la 1re et la dernière minute :")
    alertes = []
    for k in ARTIC:
        if k in debut and k in fin:
            dch = fin[k]["charge_moy"] - debut[k]["charge_moy"]
            dtp = fin[k]["temp_max"] - debut[k]["temp_max"]
            dec = fin[k]["ecart_max"] - debut[k]["ecart_max"]
            print(f"  {k:9s} charge {dch:+5.1f} pts · température {dtp:+3d} °C · écart de suivi {dec:+4.1f}°")
            if dch > 5:
                alertes.append(f"{k} : la charge monte (frottement qui augmente, pièce qui se déforme, vis qui se desserre ?)")
            if fin[k]["temp_max"] > 50:
                alertes.append(f"{k} : chauffe au-delà de 50 °C")
            if dec > 2:
                alertes.append(f"{k} : le suivi se dégrade (jeu qui apparaît ?)")
    print("\n".join("⚠ " + x for x in alertes) if alertes else "✓ Aucune dérive notable.")

    # graphique
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, axs = plt.subplots(3, 1, figsize=(11, 9), sharex=True)
        for k in ARTIC:
            tt = [t for t, mes, _ in lignes if k in mes]
            axs[0].plot(tt, [mes[k][2] for _, mes, _ in lignes if k in mes], lw=0.8, label=k)
            axs[1].plot(tt, [mes[k][4] for _, mes, _ in lignes if k in mes], lw=1.2, label=k)
            axs[2].plot(tt, [mes[k][1] - mes[k][0] for _, mes, _ in lignes if k in mes], lw=0.8, label=k)
        for ax, y in zip(axs, ("charge (%)", "température (°C)", "écart mesure − consigne (°)")):
            ax.set_ylabel(y); ax.grid(alpha=0.3); ax.legend(fontsize=8, ncol=4)
        axs[2].set_xlabel("temps (s)")
        fig.suptitle(f"Endurance jambe {cote} · rythme {a.rythme} · {a.periode:.2f} s par pas")
        fig.tight_layout(); fig.savefig(base + ".png"); plt.close(fig)
        print(f"\nMesures : {os.path.basename(base)}.csv · graphique : {os.path.basename(base)}.png")
    except ImportError:
        print(f"\nMesures : {os.path.basename(base)}.csv (pip install matplotlib pour le graphique)")
    print("\nÀ regarder maintenant sur la jambe (et à me renvoyer) :\n"
          "  • traces blanches sur le PETG (genou, bras de servo, levier de talon) = matière qui fatigue\n"
          "  • jeu nouveau : secoue doucement le pied, le genou, la hanche\n"
          "  • vis desserrées (palonniers, rotules des bielles), roulements qui accrochent\n"
          "  • fissure, pièce chaude au toucher, odeur")
    return base


def cmd_retards(bus, S, r, ids, cote, a):
    """Marche avec l'anticipation actuelle, lit une articulation à chaque consigne (chacune à 12,5 Hz),
    mesure le retard qui reste sur chaque articulation, et corrige l'anticipation de ce reste."""
    regler_rythme(a)
    av = dict(avance_ms(r, a.rythme))
    a.sans_avance = False
    print("Anticipation actuelle : " + ", ".join(f"{k} {av[k]:.0f} ms" for k in ARTIC))
    q_de_t = lambda t: pose_commande(t, a, cote, av)
    aller_doucement(bus, S, r, ids, q_de_t(0.0))
    for sid in ids:
        bus.ecrire8(sid, S.ACCEL, 0)
    mes = {k: [] for k in ARTIC}
    duree, hz, n = a.cycles * a.periode, 50, 0
    t0 = time.monotonic()
    while True:
        t = time.monotonic() - t0
        if t >= duree:
            break
        envoyer(bus, S, r, ids, q_de_t(t))
        k = ARTIC[n % 4]
        try:
            p = bus.lire16(ids[n % 4], S.POSITION)
            mes[k].append((time.monotonic() - t0, vers_deg(r, k, p)))
        except S.ErreurBus:
            pass
        n += 1
        time.sleep(max(0.0, n / hz - (time.monotonic() - t0)))
    aller_doucement(bus, S, r, ids, cinematique_inverse(0, H_DEBOUT))
    print(f"\n{'articulation':12s} {'avance':>8s} {'reste':>8s} {'nouvelle':>9s} {'amplitude':>10s}")
    nouv = {}
    for k in ARTIC:
        pts = [(t, d) for t, d in mes[k] if t > a.periode]          # on ignore le premier pas (mise en route)
        if len(pts) < 20:
            print(f"{k:12s} pas assez de mesures, avance inchangée")
            nouv[k] = av[k]
            continue
        tt = [p[0] for p in pts]; dd = [p[1] for p in pts]
        best = None
        for retard in range(0, 451, 5):                              # retard réel du servo (ms) : mesure ≈ consigne(t − retard)
            v = [pose_voulue(x + (av[k] - retard) / 1000, a, cote)[k] for x in tt]
            mv, md = sum(v) / len(v), sum(dd) / len(dd)
            sv = sum((x - mv) ** 2 for x in v)
            if sv < 1e-9:
                continue
            gain = sum((x - mv) * (y - md) for x, y in zip(v, dd)) / sv
            err = sum((y - md - gain * (x - mv)) ** 2 for x, y in zip(v, dd)) / len(v)
            if best is None or err < best[0]:
                best = (err, retard, gain)
        if best is None:                                              # articulation immobile à ce rythme
            nouv[k] = av[k]
            continue
        err, retard, gain = best
        reste = retard - av[k]
        nouv[k] = retard
        print(f"{k:12s} {av[k]:6.0f} ms {reste:+6.0f} ms {nouv[k]:6.0f} ms {gain * 100:8.0f} %")
    r.setdefault("avance_ms_par_rythme", {})[a.rythme] = nouv
    sauver(cote, r)
    restes = [abs(nouv[k] - av[k]) for k in ARTIC]
    print(f"\n✓ Anticipation du rythme {a.rythme} enregistrée.")
    print("  Relance « retards » une fois pour vérifier : le reste doit être à moins de ±20 ms partout."
          if max(restes) > 20 else "  Les restes sont sous ±20 ms : réglage bon.")
    return nouv


def cmd_rythmes(bus, S, r, ids, cote, cycles, saisie=None):
    saisie = saisie or input
    for nom in RYTHMES:
        a = argparse.Namespace(rythme=nom, cycles=cycles, periode=None, pas=None, levee=None, roulis=None, sans_avance=False)
        print()
        regler_rythme(a)
        if saisie(f"Entrée pour lancer le rythme {nom}, « s » + Entrée pour arrêter là : ").strip().lower() == "s":
            break
        cmd_marche_reelle(bus, S, r, ids, cote, a)


def cmd_charge(bus, S, r, ids, cote, minutes, saisie=None):
    saisie = saisie or input
    saisie("Pose le pied sur la balance (environ 1,2 kg d'appui), puis Entrée…")
    nom = os.path.join(os.path.dirname(os.path.abspath(__file__)), f"charge_{cote}_{time.strftime('%Y%m%d_%H%M%S')}.csv")
    q_de_t = lambda t: cinematique_inverse(0, 398 - 52 * (1 - math.cos(2 * math.pi * t / 3.0)) / 2)   # genou ≈ 5° → 60°, 3 s
    aller_doucement(bus, S, r, ids, q_de_t(0))
    for sid in ids:
        bus.ecrire8(sid, S.ACCEL, 0)
    t0 = time.monotonic()
    pire = {sid: [0.0, 0] for sid in ids}
    with open(nom, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t_s"] + [f"{a}_{m}" for a in ARTIC for m in ("pos", "charge_%", "courant_mA", "temp_C")])
        while time.monotonic() - t0 < minutes * 60:
            t = time.monotonic() - t0
            envoyer(bus, S, r, ids, q_de_t(t))
            ligne = [round(t, 2)]
            for sid in ids:
                try:
                    e = bus.etat(sid)
                    ligne += [e["position"], e["charge_%"], e["courant_mA"], e["temp_C"]]
                    pire[sid] = [max(pire[sid][0], abs(e["charge_%"])), max(pire[sid][1], e["temp_C"])]
                except S.ErreurBus:
                    ligne += ["", "", "", ""]
            w.writerow(ligne)
            if any(p[1] >= 60 for p in pire.values()):
                print("\n⚠ un servo atteint 60 °C : arrêt du test")
                break
            print(f"  {t:5.0f} s / {minutes * 60:.0f} s · pires : " +
                  " | ".join(f"{a} {pire[s][0]:.0f} % {pire[s][1]} °C" for a, s in zip(ARTIC, ids)), end="\r")
            time.sleep(0.1)
    print()
    for sid in ids:
        bus.ecrire8(sid, S.COUPLE_ON, 0)
    ok = all(p[0] < 60 and p[1] < 50 for p in pire.values())
    print(("✓ Test réussi" if ok else "⚠ À regarder") + f" (objectif : < 60 % de charge, < 50 °C). Mesures : {os.path.basename(nom)}")


# ── Simulation (sans robot) ───────────────────────────────────────────────────
def simuler(a, gif=None, images=None):
    """Marche des deux jambes animée : vue de côté (tapis roulant) et vue de face (bascule du bassin)."""
    import matplotlib
    if gif or images is not None:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import animation
    r = {"butees": {k: list(v) for k, v in BUTEES_CAO.items()}, "butees_relevees": False}
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 6), gridspec_kw={"width_ratios": [2, 1]})
    sol = -(H_DEBOUT + H_PIED)
    for ax, titre in ((ax1, "côté : marche sur tapis roulant"), (ax2, "face : bascule du bassin")):
        ax.set_aspect("equal"); ax.axhline(sol, color="0.6", lw=1); ax.set_title(titre, fontsize=10)
        ax.set_ylim(sol - 30, 110)
    ax1.set_xlim(-160, 180); ax2.set_xlim(-150, 150)
    traits = {c: ax1.plot([], [], "-o", lw=4, ms=5, color=col, label=f"jambe {c}")[0] for c, col in (("D", "tab:blue"), ("G", "tab:orange"))}
    face = {c: ax2.plot([], [], "-o", lw=4, ms=5, color=col)[0] for c, col in (("D", "tab:blue"), ("G", "tab:orange"))}
    bassin, = ax2.plot([], [], "-", lw=6, color="0.3")
    texte = ax1.text(-155, 75, "", fontsize=8, va="center")
    ax1.legend(loc="lower left", fontsize=8)
    nb = int(a.cycles * a.periode * 25)

    def image(i):
        t = i / 25
        phase = t / a.periode
        for c in ("D", "G"):
            q = pose_marche(phase, a.pas, a.levee, a.roulis, c)
            q = {k: borne(r, k, v) for k, v in q.items()}
            p = cinematique_directe(q)
            xs = [p[k][0] for k in ("hanche", "genou", "cheville", "talon", "pointe", "cheville")]
            zs = [p[k][1] for k in ("hanche", "genou", "cheville", "talon", "pointe", "cheville")]
            traits[c].set_data(xs, zs)
            s = 1 if c == "G" else -1                           # vue de face : la jambe G apparaît à droite de l'image
            hx = s * ECART_HANCHES / 2
            ro = math.radians(q["roulis"]) * s
            L = -p["cheville"][1] + H_ROULIS
            face[c].set_data([hx, hx + L * math.sin(ro)], [H_ROULIS, H_ROULIS - L * math.cos(ro)])
        qd = pose_marche(phase, a.pas, a.levee, a.roulis, "D")
        bassin.set_data([-ECART_HANCHES / 2 - 10, ECART_HANCHES / 2 + 10], [H_ROULIS, H_ROULIS])
        texte.set_text(f"t = {t:4.1f} s · pas {a.pas:.0f} mm · levée {a.levee:.0f} mm · période {a.periode:.1f} s\n"
                       f"jambe D : hanche {qd['hanche']:+5.1f}° genou {qd['genou']:5.1f}° cheville {qd['cheville']:+5.1f}°")
        return list(traits.values()) + list(face.values()) + [bassin, texte]

    if images is not None:                                     # pour les tests
        for i in images:
            image(i)
        plt.close(fig)
        return True
    anim = animation.FuncAnimation(fig, image, frames=nb, interval=40, blit=False)
    if gif:
        anim.save(gif, writer=animation.PillowWriter(fps=25))
        print(f"✓ Animation enregistrée : {gif}")
    else:
        plt.show()
    return True


# ── Programme ─────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="Mise au point d'une jambe de LEO-S")
    ap.add_argument("--jambe", choices=["D", "G"], default="D")
    ap.add_argument("--port")
    ap.add_argument("--baud", type=int, default=1_000_000)
    sp = ap.add_subparsers(dest="cmd", required=True)
    for nom in ("butees", "sens", "cycle", "repos"):
        sp.add_parser(nom)
    s = sp.add_parser("pied"); s.add_argument("dx", type=float); s.add_argument("dz", type=float)
    s.add_argument("dy", type=float, nargs="?", default=0.0)
    s = sp.add_parser("marche")
    s.add_argument("--sim", action="store_true", help="animation sur le PC, sans robot")
    s.add_argument("--gif", help="avec --sim : enregistre l'animation dans ce fichier au lieu de l'afficher")
    s.add_argument("--rythme", choices=list(RYTHMES), default="moyen", help="lent, moyen ou max")
    s.add_argument("--cycles", type=int, default=6)
    s.add_argument("--periode", type=float, help="durée d'un pas complet (s), remplace celle du rythme")
    s.add_argument("--pas", type=float, help="longueur du pas (mm)")
    s.add_argument("--levee", type=float, help="hauteur de levée du pied (mm)")
    s.add_argument("--roulis", type=float, help="bascule du bassin (degrés)")
    s.add_argument("--sans-avance", action="store_true", help="consignes brutes, sans anticipation (pour comparer)")
    s = sp.add_parser("retards", help="mesure le retard de chaque articulation en marche et règle l'anticipation")
    s.add_argument("--rythme", choices=list(RYTHMES), default="moyen")
    s.add_argument("--cycles", type=int, default=8)
    for k in ("periode", "pas", "levee", "roulis"):
        s.add_argument("--" + k, type=float)
    s = sp.add_parser("rythmes", help="la jambe enchaîne lent, moyen et max (Entrée entre chaque)")
    s.add_argument("--cycles", type=int, default=5)
    s = sp.add_parser("charge"); s.add_argument("--minutes", type=float, default=5.0)
    s = sp.add_parser("endurance", help="marche dans le vide pendant N minutes, mesures + graphique")
    s.add_argument("--minutes", type=float, default=5.0)
    s.add_argument("--rythme", choices=list(RYTHMES), default="moyen")
    for k in ("periode", "pas", "levee", "roulis"):
        s.add_argument("--" + k, type=float)
    s.add_argument("--sans-avance", action="store_true")
    a = ap.parse_args()

    if a.cmd == "marche":
        regler_rythme(a)
        if a.sim:
            simuler(a, a.gif)
            return

    import sts_banc as S
    port = a.port or S.trouver_port()
    bus = S.Bus(port, a.baud)
    ids = IDS[a.jambe]
    r = charger(a.jambe)
    print(f"Port {port} · jambe {a.jambe} (ID {ids[0]}–{ids[-1]})")
    try:
        manquants = [i for i in ids if not bus.ping(i)]
        if manquants:
            sys.exit(f"✗ servo(s) {manquants} absent(s) : alimentation, câble de la chaîne, cavalier sur B ?")
        if a.cmd == "butees":
            cmd_butees(bus, S, r, ids, a.jambe)
        elif a.cmd == "sens":
            cmd_sens(bus, S, r, ids, a.jambe)
        elif a.cmd == "cycle":
            cmd_cycle(bus, S, r, ids)
        elif a.cmd == "pied":
            cmd_pied(bus, S, r, ids, a.dx, a.dz, a.dy)
        elif a.cmd == "marche":
            cmd_marche_reelle(bus, S, r, ids, a.jambe, a)
        elif a.cmd == "retards":
            cmd_retards(bus, S, r, ids, a.jambe, a)
        elif a.cmd == "endurance":
            cmd_endurance(bus, S, r, ids, a.jambe, a)
        elif a.cmd == "rythmes":
            cmd_rythmes(bus, S, r, ids, a.jambe, a.cycles)
        elif a.cmd == "charge":
            cmd_charge(bus, S, r, ids, a.jambe, a.minutes)
        elif a.cmd == "repos":
            for sid in ids:
                bus.ecrire8(sid, S.COUPLE_ON, 0)
            print("✓ Couple coupé, jambe libre.")
    except S.ErreurBus as e:
        sys.exit(f"✗ {e}")
    except ServoBloque as e:
        sys.exit(f"\n⚠ {e}")
    except KeyboardInterrupt:
        print("\nArrêt demandé : couple coupé.")
        for sid in ids:
            try:
                bus.ecrire8(sid, S.COUPLE_ON, 0)
            except S.ErreurBus:
                pass
    finally:
        bus.close()


if __name__ == "__main__":
    main()

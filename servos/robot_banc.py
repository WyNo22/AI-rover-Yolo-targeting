"""
robot_banc.py – Premiers pas du robot complet (les 2 jambes sur le bassin), pilotés depuis le PC.

Sans Pico, sans FSR, sans centrale : marche « quasi-statique » en boucle ouverte. À chaque pas, le bassin se déporte
au-dessus d'un pied (les deux roulis de hanche), l'autre pied se lève, avance et se repose, puis on bascule de
l'autre côté. TIENS LE ROBOT (ficelle ou main au-dessus du bassin) pendant les premiers essais.

Les deux jambes doivent avoir été réglées avec jambe_banc.py (zéros, butées, sens) : jambe_D.json et jambe_G.json.
Adaptateur cavalier sur B, les deux jambes sur le bus (ID 1–4 et 5–8).

  python robot_banc.py debout                 les deux jambes en position debout (genoux pliés ~36°), couple tenu
  python robot_banc.py equilibre              avance / recule le bassin au-dessus des pieds jusqu'à ce que le robot
                                              tienne seul (+5 / -5 puis Entrée) ; enregistré dans robot.json
  python robot_banc.py bascule                le bassin se déporte d'un pied sur l'autre, pieds au sol (4 fois)
  python robot_banc.py pas                    marche sur place : bascule + lever un pied, puis l'autre
  python robot_banc.py marche                 quelques pas vers l'avant
  python robot_banc.py repos                  couple coupé sur les 8 servos (le robot s'effondre : tiens-le)

Mesures (chaque essai est enregistré dans essais/ : CSV + graphique + résumé, puis poussé sur git) :
  python robot_banc.py appui                  JALON : se tient sur le pied G (--cote D), l'autre pied levé de 2, 5, 10,
                                              20 mm (--paliers), 5 s à chaque palier (--tenue) ; la centrale recale
                                              lentement le bassin (--ki 1.0 --kp 0.5, --sans-recalage pour mesurer seul)
  python robot_banc.py cdm                    centre de masse : penche-le à la main sur chaque bord des pieds jusqu'au
                                              point d'équilibre (--pied-avant 60 --pied-arriere 35 --pied-largeur 47)
  python robot_banc.py balancier              marche en balancier rythmée par la centrale : chaque pied ne se lève que
                                              quand le robot penche sur l'autre (--seuil 2 --crete 7 --levee --avance 0
                                              --decalage --duree) ; jamais sur un pied à l'arrêt
  python robot_banc.py jeu                    debout sans correction : pousse-le dans les 4 directions (mesure du jeu)
  python robot_banc.py envoyer                renvoie sur git les essais qui n'ont pas pu partir (--sans-envoi : jamais)

Équilibre actif (centrale branchée sur le Pico, pico/imu_usb.py copié en main.py, Pico en USB sur le PC) :
  python robot_banc.py imu                    apprend l'orientation de la centrale (penche le robot à gauche, puis en avant)
  python robot_banc.py tenir                  debout avec l'équilibre actif : pousse-le doucement, il se redresse
  python robot_banc.py --actif pas            (et bascule, marche) : la marche corrigée en continu par la centrale
  gains : --kr 0.8 --kdr 0.05 (roulis) --kt 0.8 --kdt 0.05 (tangage)

Réglages : --periode 6.0 (s par pas complet D + G) --decalage 15 (mm de déport du bassin) --levee 15 (mm)
           --ecart 35 (pieds à ±35 mm du centre, rapprochés sous le corps : sans roulis de cheville, un petit déport
           suffit alors pour mettre le poids sur un pied et les pieds penchent à peine)
           --attente 0.4 (pause au-dessus du pied d'appui avant de lever l'autre pied, en part de la phase)
           --compense 10 (mm de déport en plus pendant la levée : le bassin s'affaisse côté pied levé sinon)
           --pas 30 (mm, marche) --cycles 2 --avant (mm, sinon celui d'« equilibre »)
Ctrl+C : le robot revient lentement debout et garde le couple (il ne s'effondre pas).
"""
import argparse
import json
import math
import os
import sys
import threading
import time

import jambe_banc as JB
import journal as JR

ECART = 45.0                    # hanche → plan médian (CAO : hanches à ±45 mm)
FICHIER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "robot.json")


def charger_reglages():
    try:
        with open(FICHIER) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"avant": 20.0}


def sauver_reglages(r):
    with open(FICHIER, "w") as f:
        json.dump(r, f, indent=2)


def lisse(u):
    """0 → 1 en douceur (vitesse nulle aux deux bouts)."""
    u = max(0.0, min(1.0, u))
    return (1 - math.cos(math.pi * u)) / 2


def pieds(phase, a):
    """Position des deux chevilles par rapport à leur hanche, sur un cycle de marche (phase 0 → 1) :
    A [0 ; ¼[  bassin au-dessus du pied G, le pied D se lève et avance
    B [¼ ; ½[  le bassin passe au-dessus du pied D
    C [½ ; ¾[  le pied G se lève et avance
    D [¾ ; 1[  le bassin repasse au-dessus du pied G
    Renvoie {cote: (x devant, z sous la hanche, y vers l'extérieur de la jambe)}."""
    S, L, h, H = a.decalage, a.pas, a.levee, JB.H_DEBOUT
    w = getattr(a, "attente", 0.4)           # part de la phase de pas passée immobile avant de lever le pied
    p = phase % 1.0

    def vol(v):                              # v ∈ [0, 1] sur la phase de pas → (avancée 0→1, levée 0→1→0)
        if v < w:
            return 0.0, 0.0
        x = (v - w) / (1 - w)
        return lisse(x), math.sin(math.pi * x)

    c = getattr(a, "compense", 0.0)          # déport en plus pendant la levée (affaissement de la jambe d'appui)
    if p < 0.25:
        u, l = vol(p / 0.25)
        s = S + c * l
        xd, zd = -L / 2 + L * u, H - h * l
        xg, zg = L / 2 - L * u, H
    elif p < 0.5:
        s = S - 2 * S * lisse((p - 0.25) / 0.25)
        xd, zd, xg, zg = L / 2, H, -L / 2, H
    elif p < 0.75:
        u, l = vol((p - 0.5) / 0.25)
        s = -S - c * l
        xg, zg = -L / 2 + L * u, H - h * l
        xd, zd = L / 2 - L * u, H
    else:
        s = -S + 2 * S * lisse((p - 0.75) / 0.25)
        xd, zd, xg, zg = -L / 2, H, L / 2, H
    # bassin déporté de s vers la gauche (s > 0) : le pied D est plus à l'extérieur de sa hanche, le pied G plus à l'intérieur
    # bassin avancé de a.avant au-dessus des pieds : les pieds sont d'autant plus en arrière des hanches
    # pieds rapprochés sous le corps : à a.ecart du plan médian au lieu de ECART (sous les hanches)
    e = a.ecart - ECART
    s += getattr(a, "biais", 0.0)
    return {"D": (xd - a.avant, zd, e + s), "G": (xg - a.avant, zg, e - s)}


def angles(pp):
    return {c: JB.cinematique_inverse(x, z, y) for c, (x, z, y) in pp.items()}


def debout(avant=0.0, ecart=ECART):
    e = ecart - ECART
    return {"D": (-avant, JB.H_DEBOUT, e), "G": (-avant, JB.H_DEBOUT, e)}


def mix(p0, p1, u):
    return {c: tuple(a + (b - a) * u for a, b in zip(p0[c], p1[c])) for c in p0}


# ── Centrale inertielle lue par le Pico (pico/imu_usb.py) ──────────────────────
class Centrale:
    """Lit en continu les lignes « I roulis tangage v_roulis v_tangage » envoyées par le Pico sur son USB.
    Les axes de la carte sont convertis en axes du robot grâce à la calibration « imu » (robot.json) :
    roulis > 0 = le robot penche vers SA gauche, tangage > 0 = il penche vers l'avant."""

    def __init__(self, port=None, axes=None, serie=None):
        import serial
        from serial.tools import list_ports
        if serie is None:
            if port is None:
                pico = [p.device for p in list_ports.comports() if p.vid == 0x2E8A]
                if not pico:
                    raise RuntimeError("Pico introuvable en USB (python sts_banc.py ports, puis --imu COMx)")
                port = pico[0]
            serie = serial.Serial(port, 115200, timeout=0.1)
        self.serie, self.port = serie, port
        self.axes = axes or {"roulis": ["r", 1], "tangage": ["p", 1]}
        self.brut = None
        self.calib = None
        self.t = 0.0
        self.ref = (0.0, 0.0)
        self._fin = False
        self._fil = threading.Thread(target=self._lire, daemon=True)
        self._fil.start()

    def _lire(self):
        reste = b""
        while not self._fin:
            try:
                d = self.serie.read(256)
            except Exception:
                break
            if not d:
                continue
            reste += d
            *lignes, reste = reste.split(b"\n")
            for l in lignes:
                m = l.decode(errors="ignore").split()
                if len(m) == 5 and m[0] == "C":
                    try:
                        self.calib = tuple(float(x) for x in m[1:])
                    except ValueError:
                        pass
                elif len(m) == 5 and m[0] == "I":
                    try:
                        r, p_, vr, vp = (float(x) for x in m[1:])
                    except ValueError:
                        continue
                    self.brut = {"r": (r, vr), "p": (p_, vp)}
                    self.t = time.monotonic()

    def attendre(self, delai=5.0):
        t0 = time.monotonic()
        while self.brut is None:
            if time.monotonic() - t0 > delai:
                raise RuntimeError(f"le Pico ({self.port}) n'envoie rien : imu_usb.py copié sous le nom main.py ? Thonny fermé ?")
            time.sleep(0.05)

    def _axe(self, nom):
        cle, signe = self.axes[nom]
        a, v = self.brut[cle]
        return signe * a, signe * v

    def mesure(self):
        """(roulis, tangage, vitesse de roulis, vitesse de tangage) par rapport à la référence, en ° et °/s."""
        r, vr = self._axe("roulis")
        p_, vp = self._axe("tangage")
        return r - self.ref[0], p_ - self.ref[1], vr, vp

    def calibrer(self, delai=4.0):
        """Demande au Pico un nouveau biais du gyroscope (robot immobile). Renvoie (bx, by, bz, g) ou None."""
        self.attendre()
        self.calib = None
        try:
            self.serie.write(b"C")
        except Exception:
            return None
        t0 = time.monotonic()
        while self.calib is None and time.monotonic() - t0 < delai:
            time.sleep(0.02)
        if self.calib is not None:
            time.sleep(0.3)                     # le filtre se recale sur l'accéléromètre
        return self.calib

    def zero(self, duree=1.0):
        """La position actuelle devient la référence (robot debout, d'aplomb)."""
        self.attendre()
        n, sr, sp = 0, 0.0, 0.0
        t0 = time.monotonic()
        while time.monotonic() - t0 < duree:
            r, _ = self._axe("roulis"); p_, _ = self._axe("tangage")
            sr += r; sp += p_; n += 1
            time.sleep(0.01)
        self.ref = (sr / n, sp / n)

    def fermer(self):
        self._fin = True
        try:
            self.serie.close()
        except Exception:
            pass


class Chute(Exception):
    pass


class Equilibre:
    """Corrections à partir de la centrale :
    - roulis : les deux roulis de hanche ramènent le bassin du côté opposé à la chute ;
    - tangage : les deux chevilles appuient sur la pointe (chute en avant) ou le talon (chute en arrière)."""

    def __init__(self, centrale, kr=0.4, kdr=0.03, kt=0.4, kdt=0.03, limite=8.0, chute=25.0, zone=1.0, lissage=0.1):
        self.c, self.kr, self.kdr, self.kt, self.kdt = centrale, kr, kdr, kt, kdt
        self.limite, self.chute = limite, chute
        self.zone, self.lissage = zone, lissage      # zone morte (°) · constante de temps du lissage (s)
        self.dernier = (0.0, 0.0, 0.0, 0.0)
        self._w = self._dc = 0.0
        self._t = None

    def _morte(self, x):
        """Pas de correction sous ±zone degrés (le robot oscillait autour de 0) ; au-delà, part de 0 sans saut."""
        return 0.0 if abs(x) <= self.zone else x - self.zone * (1 if x > 0 else -1)

    def correction(self):
        r, p_, vr, vp = self.c.mesure()
        if abs(r) > self.chute or abs(p_) > self.chute:
            raise Chute(f"chute détectée (roulis {r:+.0f}°, tangage {p_:+.0f}°)")
        w = max(-self.limite, min(self.limite, -(self.kr * self._morte(r) + self.kdr * vr)))
        dc = max(-self.limite, min(self.limite, -(self.kt * self._morte(p_) + self.kdt * vp)))
        maintenant = time.monotonic()
        if self.lissage > 0 and self._t is not None:          # lissage : pas de coups secs aux servos
            a = min(1.0, (maintenant - self._t) / self.lissage)
            w = self._w + a * (w - self._w)
            dc = self._dc + a * (dc - self._dc)
        self._t, self._w, self._dc = maintenant, w, dc
        self.dernier = (r, p_, w, dc)
        return w, dc


class Robot:
    def __init__(self, bus, S, equilibre=None, centrale=None, journal=None, lectures=2, chute=25.0):
        self.bus, self.S = bus, S
        self.r = {c: JB.charger(c) for c in ("D", "G")}
        self.ids = {c: JB.IDS[c] for c in ("D", "G")}
        self.equilibre = equilibre
        self.centrale = centrale              # pour enregistrer l'inclinaison (et détecter une chute) même sans correction
        self.journal = journal
        self.lectures = lectures              # servos relus par consigne (à tour de rôle) pour le journal
        self.chute = chute
        self.recalage = None                  # (latéral mm, avant mm) appliqué par « appui », pour le journal
        self._tour = 0
        self._mes = {}
        self._t_prec = None
        self._aff = 0.0

    def tous(self):
        return list(self.ids["D"]) + list(self.ids["G"])

    def envoyer(self, pp):
        """Une seule trame SYNC WRITE pour les 8 servos."""
        q = angles(pp)
        if self.equilibre is not None:
            w, dc = self.equilibre.correction()
            q["D"]["roulis"] += w                       # w > 0 : bassin vers la gauche (D vers l'extérieur, G vers l'intérieur)
            q["G"]["roulis"] -= w
            q["D"]["cheville"] += dc                    # dc > 0 : pointe des pieds vers le haut
            q["G"]["cheville"] += dc
            if time.monotonic() - self._aff > 0.25:
                self._aff = time.monotonic()
                r, p_, w, dc = self.equilibre.dernier
                print(f"  roulis {r:+5.1f}° tangage {p_:+5.1f}° → hanches {w:+4.1f}° chevilles {dc:+4.1f}°   ", end="\r")
        imu = None
        if self.centrale is not None:
            imu = self.centrale.mesure()
            if abs(imu[0]) > self.chute or abs(imu[1]) > self.chute:
                if self.journal is not None:
                    self._journaliser(q, imu)
                raise Chute(f"chute détectée (roulis {imu[0]:+.0f}°, tangage {imu[1]:+.0f}°)")
        params = [self.S.CONSIGNE, 6]
        for c in ("D", "G"):
            for artic, sid in zip(JB.ARTIC, self.ids[c]):
                p = JB.vers_pas(self.r[c], artic, q[c][artic])
                params += [sid, p & 0xFF, p >> 8, 0, 0, 0, 0]
        self.bus.echange(self.S.DIFFUSION, 0x83, params)
        if self.journal is not None:
            self._journaliser(q, imu)

    def _journaliser(self, q, imu):
        """Relit `lectures` servos (à tour de rôle) et écrit une ligne du journal."""
        maintenant = time.monotonic()
        boucle = None if self._t_prec is None else (maintenant - self._t_prec) * 1000
        self._t_prec = maintenant
        tous = [(c, artic, sid) for c in ("D", "G") for artic, sid in zip(JB.ARTIC, self.ids[c])]
        mes, charge = {"D": {}, "G": {}}, {"D": {}, "G": {}}
        for _ in range(self.lectures):
            c, artic, sid = tous[self._tour % len(tous)]
            self._tour += 1
            try:
                b = self.bus.lire(sid, self.S.POSITION, 6)          # position, vitesse, charge
            except self.S.ErreurBus:
                continue
            pos = b[0] | (b[1] << 8)
            mes[c][artic] = JB.vers_deg(self.r[c], artic, pos)
            charge[c][artic] = self.S.signe(b[4] | (b[5] << 8), 10) / 10
        corr = self.equilibre.dernier[2:] if self.equilibre is not None else None
        self.journal.ligne(imu=imu, corr=corr, recalage=self.recalage, cmd=q, mes=mes, charge=charge,
                           retard_boucle=boucle)

    def jouer(self, pp_de_t, duree, hz=50):
        t0, n = time.monotonic(), 0
        while True:
            t = time.monotonic() - t0
            if t >= duree:
                break
            self.envoyer(pp_de_t(t))
            n += 1
            time.sleep(max(0.0, n / hz - (time.monotonic() - t0)))

    def couple(self, actif):
        for sid in self.tous():
            self.bus.ecrire8(sid, self.S.COUPLE_ON, 1 if actif else 0)

    def aller_debout(self, avant=0.0, ecart=ECART, vitesse=300):
        """Mise en position debout lente, servo par servo (au départ, la jambe peut être n'importe où)."""
        q = angles(debout(avant, ecart))
        for c in ("D", "G"):
            for artic, sid in zip(JB.ARTIC, self.ids[c]):
                self.bus.aller(sid, JB.vers_pas(self.r[c], artic, q[c][artic]), vitesse=vitesse)
        for c in ("D", "G"):
            for artic, sid in zip(JB.ARTIC, self.ids[c]):
                self.bus.attendre(sid, JB.vers_pas(self.r[c], artic, q[c][artic]), vitesse=vitesse)
        for sid in self.tous():
            self.bus.ecrire8(sid, self.S.ACCEL, 0)

    def transition(self, p0, p1, duree):
        self.jouer(lambda t: mix(p0, p1, lisse(t / duree)), duree)
        self.envoyer(p1)                                  # position finale exacte


def cycle_marche(robot, a, pas):
    """Debout → départ → cycles → debout, toujours en douceur."""
    a.pas = pas
    depart = pieds(0.0, a)
    j = getattr(robot, "journal", None)
    noms = ("A pied D leve", "B bascule vers D", "C pied G leve", "D bascule vers G")

    def etape(nom):
        if j is not None:
            j.etape_(nom)

    def pose(t):
        ph = t / a.periode
        etape(f"c{int(ph) + 1} {noms[min(3, int((ph % 1.0) * 4))]}")
        return pieds(ph, a)

    print(f"Départ : déport du bassin de {a.decalage:.0f} mm vers la gauche ({a.periode / 2:.1f} s)…")
    etape("depart")
    robot.transition(debout(a.avant, a.ecart), depart, a.periode / 2)
    print(f"{a.cycles} cycles de {a.periode:.1f} s (un pas D + un pas G chacun)…")
    robot.jouer(pose, a.cycles * a.periode)
    etape("retour")
    robot.transition(pieds(0.0, a), debout(a.avant, a.ecart), a.periode / 2)
    print("✓ Fini, robot debout (couple tenu). « repos » pour couper le couple.")


class Recalage:
    """Recalage LENT du bassin par la centrale (commande « appui ») : au lieu de tourner les hanches d'un coup,
    on déplace doucement tout le bassin (par la cinématique des deux jambes) pour ramener le poids au-dessus du
    pied d'appui. Penche vers SA gauche (roulis > 0) → bassin poussé vers la droite ; penche en avant → bassin reculé.
    lat = −(ki·∫roulis·dt + kp·roulis), même chose en tangage ; limité à ±lim mm et à vmax mm/s."""

    def __init__(self, centrale, ki=1.0, kp=0.5, lim=20.0, vmax=15.0):
        self.c, self.ki, self.kp, self.lim, self.vmax = centrale, ki, kp, lim, vmax
        self.i_lat = self.i_av = 0.0
        self.lat = self.av = 0.0
        self._t = None

    def maj(self):
        if self.c is None:
            return 0.0, 0.0
        r, p_, _, _ = self.c.mesure()
        t = time.monotonic()
        dt = 0.0 if self._t is None else min(0.1, t - self._t)
        self._t = t
        borne = lambda x: max(-self.lim, min(self.lim, x))
        self.i_lat = borne(self.i_lat - self.ki * r * dt)
        self.i_av = borne(self.i_av - self.ki * p_ * dt)
        cible_lat = borne(self.i_lat - self.kp * r)
        cible_av = borne(self.i_av - self.kp * p_)
        pas_max = self.vmax * dt
        self.lat += max(-pas_max, min(pas_max, cible_lat - self.lat))
        self.av += max(-pas_max, min(pas_max, cible_av - self.av))
        return self.lat, self.av


def pose_appui(a, s, h_d, h_g, lat=0.0, av=0.0):
    """Les deux pieds sous le bassin (x = 0), bassin déporté de s (+ = vers la gauche) + recalage, pieds levés de h."""
    e = a.ecart - ECART
    s = s + lat
    x = -(a.avant + av)
    H = JB.H_DEBOUT
    return {"D": (x, H - h_d, e + s), "G": (x, H - h_g, e - s)}


def cmd_appui(robot, a, journal=None):
    """Jalon « tenir sur un pied » : déport au-dessus du pied d'appui, puis l'autre pied levé par paliers,
    tenue de a.tenue secondes à chaque palier, en mesurant tout. Renvoie [(palier mm, tenu ?)]."""
    cote = a.cote                                             # pied d'appui
    sg = 1.0 if cote == "G" else -1.0                         # bassin vers la gauche pour s'appuyer sur G
    leve = "D" if cote == "G" else "G"
    paliers = [float(v) for v in str(a.paliers).split(",") if v.strip()]
    rec = Recalage(robot.centrale if not a.sans_recalage else None, a.ki, a.kp)
    etat = {"s": 0.0, "h": 0.0, "k": 1.0}                    # k : part du recalage appliquée (ramenée à 0 au retour)

    def pose():
        lat, av = rec.maj()
        lat, av = lat * etat["k"], av * etat["k"]
        robot.recalage = (lat, av) if robot.centrale is not None and not a.sans_recalage else None
        h = etat["h"]
        return pose_appui(a, etat["s"], h if leve == "D" else 0.0, h if leve == "G" else 0.0, lat, av)

    def rampe(cle, cible, duree, nom, autres=None):
        if journal:
            journal.etape_(nom)
        cibles = {cle: cible, **(autres or {})}
        v0 = {k: etat[k] for k in cibles}
        t0 = time.monotonic()
        while True:
            u = (time.monotonic() - t0) / duree
            for k, c_ in cibles.items():
                etat[k] = v0[k] + (c_ - v0[k]) * lisse(u)
            robot.envoyer(pose())
            if u >= 1:
                break
            time.sleep(0.02)

    def tenir(duree, nom):
        if journal:
            journal.etape_(nom)
        t0 = time.monotonic()
        while time.monotonic() - t0 < duree:
            robot.envoyer(pose())
            time.sleep(0.02)

    print(f"Appui sur le pied {cote} : déport du bassin de {a.decalage:.0f} mm, puis pied {leve} levé de "
          f"{', '.join(f'{p:g}' for p in paliers)} mm, {a.tenue:g} s à chaque palier."
          + ("" if robot.centrale is None or a.sans_recalage else f" Recalage lent par la centrale (ki {a.ki}, kp {a.kp})."))
    resultats = []
    rampe("s", sg * a.decalage, 3.0, f"deport {cote}")
    tenir(1.0, f"deport {cote} stable")
    for h in paliers:
        t_l = max(1.0, abs(h - etat["h"]) / 10)              # ~10 mm/s
        # le compense est ajouté pendant la première levée
        if etat["h"] == 0.0 and a.compense:
            rampe("s", sg * (a.decalage + a.compense), 1.0, f"compense {cote}")
        rampe("h", h, t_l, f"levee {h:g} mm")
        print(f"  pied {leve} levé de {h:g} mm : tenue {a.tenue:g} s…", end="", flush=True)
        tenir(a.tenue, f"tenue {h:g} mm")
        print(" ✓ tenu")
        resultats.append((h, True))
    rampe("h", 0.0, max(1.0, etat["h"] / 10), "pose")
    rampe("s", 0.0, 3.0, "retour", {"k": 0.0})              # bassin recentré, recalage annulé en douceur
    robot.recalage = None
    return resultats


def cmd_balancier(robot, a, journal=None):
    """Marche en balancier, rythmée par la centrale (pas par une horloge).
    Le robot n'a jamais besoin de tenir sur un pied : il se balance d'un pied sur l'autre, et chaque pied ne se lève
    QUE quand la centrale voit le robot penché sur l'autre pied ; il se repose dès que le balancement repart dans
    l'autre sens (ou s'il penche du côté du pied levé : rattrapage). La penche est anticipée de `anticipe` secondes
    pour compenser le retard des servos.
      bascule : le bassin part vers le pied d'appui (±decalage mm) jusqu'à ce que la penche dépasse `seuil`
      levee   : pied levé (et avancé de `avance` mm) ; se repose si la penche atteint `crete`, si le robot repart
                dans l'autre sens, ou au bout de `vol_max` s
      pose    : pied reposé, puis on change de côté."""
    c = robot.centrale
    sg = 1.0                                       # +1 : appui sur G (penche > 0 vers SA gauche), pied D levé
    etat, t_etat = "bascule", time.monotonic()
    s, h = 0.0, 0.0
    x = {"D": 0.0, "G": 0.0}
    L = a.avance
    v_s = max(a.decalage, 1.0) / a.t_bascule       # mm/s du déport
    v_h = a.levee / 0.12                            # le pied monte en ~0,12 s
    v_x = max(L, 1.0) / 0.35
    pas_faits, debuts = 0, []
    e = a.ecart - ECART
    H = JB.H_DEBOUT
    t0 = time.monotonic()
    print(f"Balancier {a.duree:.0f} s : déport ±{a.decalage:g} mm, levée {a.levee:g} mm, avance {L:g} mm par pas, "
          f"levée dès {a.seuil:g}° de penche, repose à {a.crete:g}° (anticipation {a.anticipe * 1000:.0f} ms).")
    n = 0
    while time.monotonic() - t0 < a.duree:
        r, p_, vr, vp = c.mesure()
        penche = sg * (r + vr * a.anticipe)        # > 0 : penché sur le pied d'appui
        v_retour = sg * vr                          # < 0 : le balancement repart vers le pied levé
        leve = "D" if sg > 0 else "G"
        appui = "G" if sg > 0 else "D"
        dt = 0.02
        maintenant = time.monotonic()
        # cible du déport : vers le pied d'appui, + biais (le robot penche plus d'un côté), + rappel si le robot reste
        # penché du côté du pied qui va se lever (il est sur le bord de l'autre pied et ne revient pas tout seul)
        cible = sg * (a.decalage + min(a.rappel_max, a.rappel * max(0.0, -penche))) + a.biais
        if etat == "bascule":
            s += max(-v_s * dt, min(v_s * dt, cible - s))
            # pieds au sol, déporter le bassin ne penche PAS le robot : on lève quand il penche déjà sur le pied
            # d'appui (balancement lancé), sinon à la fin du déport s'il ne penche pas du mauvais côté
            if penche >= a.seuil or (maintenant - t_etat >= a.t_bascule + a.attente_bal and penche > -a.seuil):
                etat, t_etat = "levee", maintenant
                debuts.append(maintenant - t0)
        elif etat == "levee":
            s += max(-v_s * dt, min(v_s * dt, sg * a.decalage + a.biais - s))
            h = min(a.levee, h + v_h * dt)
            x[leve] += max(-v_x * dt, min(v_x * dt, L / 2 - x[leve]))
            x[appui] += max(-v_x * dt, min(v_x * dt, -L / 2 - x[appui]))
            vol = maintenant - t_etat
            if (penche <= -a.rattrape                                  # tombe vers le pied levé : on le repose
                    or penche >= a.crete                               # trop penché sur l'appui
                    or (vol > 0.15 and h >= a.levee and v_retour < -a.v_retour)   # le balancement repart
                    or vol > a.vol_max):
                etat, t_etat = "pose", maintenant
        elif etat == "pose":
            h = max(0.0, h - v_h * dt)
            if h <= 0.0:
                pas_faits += 1
                sg = -sg
                etat, t_etat = "bascule", maintenant
        leve, appui = ("D", "G") if sg > 0 else ("G", "D")
        if journal:
            journal.etape_(f"bascule vers {appui}" if etat == "bascule" else f"{etat} {leve}")
        hd = h if leve == "D" else 0.0
        hg = h if leve == "G" else 0.0
        robot.envoyer({"D": (x["D"] - a.avant, H - hd, e + s), "G": (x["G"] - a.avant, H - hg, e - s)})
        n += 1
        time.sleep(max(0.0, t0 + n * dt - time.monotonic()))
    # fin : pied reposé, bassin et pieds recentrés doucement
    if journal:
        journal.etape_("retour")
    p0 = {"D": (x["D"] - a.avant, H, e + s), "G": (x["G"] - a.avant, H, e - s)}
    robot.transition(p0, debout(a.avant, a.ecart), 1.5)
    periode = (debuts[-1] - debuts[0]) / (len(debuts) - 1) * 2 if len(debuts) > 2 else None
    res = {"pas": pas_faits, "periode_s": round(periode, 2) if periode else None}
    if journal:
        journal.meta["balancier"] = res
    print(f"✓ {pas_faits} pas" + (f", un cycle (pas D + pas G) toutes les {periode:.2f} s" if periode else ""))
    return res


def cmd_jeu(robot, a, journal=None):
    """Mesure du jeu et de la souplesse : robot debout, aucune correction, on le pousse à la main dans les
    4 directions pendant que tout est enregistré (centrale + servos relus plus souvent)."""
    pp = debout(a.avant, a.ecart)
    consignes = [("repos", "ne touche pas"), ("pousse_gauche", "pousse le bassin vers SA GAUCHE, fermement mais doucement"),
                 ("lache_1", "lâche"), ("pousse_droite", "pousse vers SA DROITE"), ("lache_2", "lâche"),
                 ("pousse_avant", "pousse vers l'AVANT"), ("lache_3", "lâche"),
                 ("pousse_arriere", "pousse vers l'ARRIÈRE"), ("lache_4", "lâche")]
    print("Mesure du jeu : suis les consignes (4 s chacune). Pousse au niveau du bassin, sans le faire tomber.")
    for nom, texte in consignes:
        print(f"  → {texte}")
        if journal:
            journal.etape_(nom)
        robot.jouer(lambda t: pp, getattr(a, "pousse", 4.0))
    print("✓ Fini.")


def cmd_equilibre(robot, a, saisie=None):
    """Debout, on avance / recule le bassin au-dessus des pieds jusqu'à ce que le robot tienne seul."""
    saisie = saisie or input
    av = a.avant
    print("Trouve le réglage où le robot tient debout SEUL (lâche-le doucement, garde la main près).")
    print("  Le mieux : note la valeur où il commence à tomber EN AVANT et celle où il tombe EN ARRIÈRE,")
    print("  puis règle-le au milieu des deux.")
    print("  +5 / -5 (ou +10, -3…) : avancer / reculer le bassin de autant de mm · Entrée vide : enregistrer et finir")
    while True:
        rep = saisie(f"Bassin à {av:+.0f} mm en avant des pieds > ").strip().replace(",", ".")
        if not rep:
            break
        try:
            d = float(rep)
        except ValueError:
            print("  tape un nombre, par exemple +5 ou -5")
            continue
        nouveau = max(-20.0, min(120.0, av + d))
        robot.transition(debout(av, a.ecart), debout(nouveau, a.ecart), 1.0)
        av = nouveau
    r = charger_reglages(); r["avant"] = av; sauver_reglages(r)
    print(f"✓ Réglage enregistré : bassin à {av:+.0f} mm en avant des pieds (robot.json). Toutes les commandes l'utilisent.")
    return av


def cmd_tenir(robot, a):
    """Debout avec l'équilibre actif pendant a.duree secondes : pousse-le doucement, il doit se redresser."""
    duree = a.duree if a.duree > 0 else 1e9
    print(("Équilibre actif jusqu'à Ctrl+C" if a.duree <= 0 else f"Équilibre actif pendant {a.duree:.0f} s")
          + " : pousse doucement le bassin sur le côté ou en avant / arrière.")
    pp = debout(a.avant, a.ecart)
    try:
        robot.jouer(lambda t: pp, duree)
    except KeyboardInterrupt:                       # Ctrl+C : fin normale, il reste debout avec le couple
        pass
    print("\n✓ Fini, robot debout (couple tenu).")


def cmd_cdm(robot, centrale, a, journal=None, saisie=None):
    """Centre de masse par basculement : robot debout (couple tenu), on le penche à la main sur un bord du pied
    jusqu'au point d'équilibre (il ne pèse plus rien dans la main) ; à cet instant le centre de masse est juste
    au-dessus du bord, et la centrale donne l'angle. 4 bords → hauteur, décalage latéral et avant / arrière."""
    saisie = saisie or input
    pp = debout(a.avant, a.ecart)
    bord_lat = a.ecart + a.pied_largeur / 2                   # plan médian → bord extérieur d'un pied (mm)
    gestes = [("G", "sur le bord EXTÉRIEUR du pied G (penche-le vers SA GAUCHE, le pied D décolle)", 0, 1),
              ("D", "sur le bord EXTÉRIEUR du pied D (vers SA DROITE, le pied G décolle)", 0, -1),
              ("avant", "sur la POINTE des pieds (penche-le en AVANT, les talons décollent)", 1, 1),
              ("arriere", "sur les TALONS (penche-le en ARRIÈRE, les pointes décollent)", 1, -1)]
    print("Centre de masse : pour chaque bord, penche le robot TRÈS doucement jusqu'au point où il tient tout seul en")
    print("équilibre sur ce bord (ta main ne sent plus aucun poids, ni d'un côté ni de l'autre), puis Entrée en le")
    print("gardant immobile 1 s. Garde l'autre main prête : au-delà, il tombe.")
    angles_ = {}
    for nom, texte, axe, sens in gestes:
        saisie(f"→ Penche-le {texte}, trouve l'équilibre, puis Entrée…")
        if journal:
            journal.etape_(f"bord {nom}")
        v, t0 = [], time.monotonic()
        while time.monotonic() - t0 < 1.0:
            robot.envoyer(pp)
            v.append(centrale.mesure()[axe] * sens)
            time.sleep(0.02)
        angles_[nom] = sum(v) / len(v)
        print(f"   {nom} : {angles_[nom]:.1f}° (étalement {max(v) - min(v):.1f}°)")
        if journal:
            journal.etape_("redresse")
        saisie("   Redresse-le, puis Entrée…")
    if min(angles_.values()) < 1.0:
        print("✗ un des angles est presque nul ou dans le mauvais sens : recommence en penchant plus franchement.")
        return None
    tn = {k: math.tan(math.radians(v)) for k, v in angles_.items()}
    h = 2 * bord_lat / (tn["G"] + tn["D"])                    # hauteur du centre de masse au-dessus du sol
    y = h * (tn["D"] - tn["G"]) / 2                           # > 0 : décalé vers SA gauche
    x_av = a.pied_avant - h * tn["avant"]                     # position avant / arrière par rapport à la cheville
    x_ar = -a.pied_arriere + h * tn["arriere"]
    x = (x_av + x_ar) / 2
    h2 = (a.pied_avant + a.pied_arriere) / (tn["avant"] + tn["arriere"])
    res = {"hauteur_mm": round(h, 1), "hauteur_controle_mm": round(h2, 1), "lateral_mm": round(y, 1),
           "avant_cheville_mm": round(x, 1), "ecart_avant_arriere_mm": round(x_av - x_ar, 1),
           "angles_deg": {k: round(v, 2) for k, v in angles_.items()}, "bassin_avant_mm": a.avant,
           "ecart_mm": a.ecart, "pied": [a.pied_arriere, a.pied_avant, a.pied_largeur],
           "date": time.strftime("%Y-%m-%d %H:%M")}
    centre_pied = (a.pied_avant - a.pied_arriere) / 2
    print(f"\n✓ Centre de masse (robot debout, bassin à {a.avant:+.0f} mm) :")
    print(f"   hauteur au-dessus du sol : {h:.0f} mm (contrôle par les bords avant / arrière : {h2:.0f} mm)")
    print(f"   latéral : {abs(y):.1f} mm vers sa {'gauche' if y > 0 else 'droite'}")
    print(f"   avant / arrière : {x:+.0f} mm par rapport aux chevilles, {x - centre_pied:+.0f} mm par rapport au milieu du pied")
    print(f"   temps de chute caractéristique : {1000 * math.sqrt(h / 9810):.0f} ms ; "
          f"1° de jeu déplace le centre de masse de {h * math.pi / 180:.1f} mm (marge sur un pied : ±{a.pied_largeur / 2:.0f} mm)")
    r = charger_reglages(); r["cdm"] = res; sauver_reglages(r)
    if journal:
        journal.meta["cdm"] = res
    return res


def cmd_imu(centrale, saisie=None):
    """Apprend l'orientation de la centrale sur le bassin : on penche le robot à gauche, puis en avant."""
    saisie = saisie or input
    centrale.attendre()
    def moyenne(duree=1.0):
        n, s_ = 0, {"r": 0.0, "p": 0.0}
        t0 = time.monotonic()
        while time.monotonic() - t0 < duree:
            for k in "rp":
                s_[k] += centrale.brut[k][0]
            n += 1
            time.sleep(0.01)
        return {k: v / n for k, v in s_.items()}
    saisie("Tiens le robot bien droit, immobile, puis Entrée…")
    zero = moyenne()
    axes = {}
    for nom, geste in (("roulis", "penche le robot d'environ 15° vers SA GAUCHE (sa gauche à lui)"),
                       ("tangage", "penche le robot d'environ 15° vers l'AVANT")):
        saisie(f"Maintenant, {geste}, garde-le penché, puis Entrée…")
        m = moyenne()
        d = {k: m[k] - zero[k] for k in "rp"}
        k = max(d, key=lambda x: abs(d[x]))
        if abs(d[k]) < 5:
            print(f"  ⚠ la centrale n'a presque pas bougé ({d[k]:+.1f}°) : est-elle bien fixée sur le bassin ?")
        axes[nom] = [k, 1 if d[k] > 0 else -1]
        print(f"  {nom} = axe {k} de la carte, sens {'+' if d[k] > 0 else '−'} ({d[k]:+.1f}°)")
        saisie("Redresse-le, puis Entrée…")
    if axes["roulis"][0] == axes["tangage"][0]:
        print("✗ roulis et tangage tombent sur le même axe de la carte : recommence en penchant plus franchement.")
        return None
    r = charger_reglages(); r["imu"] = axes; sauver_reglages(r)
    print(f"✓ Orientation de la centrale enregistrée dans robot.json : {axes}")
    return axes


def main():
    ap = argparse.ArgumentParser(description="Premiers pas de LEO-S depuis le PC")
    ap.add_argument("--port")
    ap.add_argument("--baud", type=int, default=1_000_000)
    ap.add_argument("--periode", type=float, default=6.0, help="durée d'un cycle complet (pas D + pas G), s")
    ap.add_argument("--decalage", type=float, default=15.0, help="déport latéral du bassin (mm)")
    ap.add_argument("--ecart", type=float, default=35.0, help="pieds à ±ecart mm du centre (45 = sous les hanches)")
    ap.add_argument("--compense", type=float, default=10.0,
                    help="déport en plus vers le pied d'appui pendant que l'autre pied est levé (mm) : contre l'affaissement")
    ap.add_argument("--attente", type=float, default=0.4, help="part de chaque phase de pas passée immobile avant de lever le pied (0–0,8)")
    ap.add_argument("--levee", type=float, default=15.0, help="hauteur de levée du pied (mm)")
    ap.add_argument("--pas", type=float, default=30.0, help="longueur d'un pas (mm), commande marche")
    ap.add_argument("--cycles", type=int, default=2)
    ap.add_argument("--avant", type=float, help="bassin en avant des pieds (mm) ; par défaut celui trouvé avec « equilibre »")
    ap.add_argument("--actif", action="store_true", help="équilibre actif avec la centrale du Pico")
    ap.add_argument("--imu", help="port série du Pico (sinon trouvé tout seul)")
    ap.add_argument("--kr", type=float, default=0.25, help="gain roulis (° de hanche par ° de penche)")
    ap.add_argument("--kdr", type=float, default=0.02, help="gain vitesse de roulis (° par °/s)")
    ap.add_argument("--kt", type=float, default=0.25, help="gain tangage (° de cheville par ° de penche)")
    ap.add_argument("--kdt", type=float, default=0.02, help="gain vitesse de tangage")
    ap.add_argument("--zone", type=float, default=1.0, help="zone morte de l'équilibre (°) : rien sous cette penche")
    ap.add_argument("--lissage", type=float, default=0.1, help="lissage des corrections (s) ; 0 = aucun")
    ap.add_argument("--duree", type=float, default=20.0, help="durée de « tenir » (s) ; 0 = jusqu'à Ctrl+C")
    ap.add_argument("--cote", choices=["D", "G"], default="G", help="appui : pied sur lequel il se tient")
    ap.add_argument("--paliers", default="2,5,10,20", help="appui : hauteurs de levée successives (mm)")
    ap.add_argument("--tenue", type=float, default=5.0, help="appui : durée de tenue à chaque palier (s)")
    ap.add_argument("--ki", type=float, default=1.0, help="appui : recalage lent du bassin (mm par °·s de penche)")
    ap.add_argument("--kp", type=float, default=0.5, help="appui : recalage immédiat du bassin (mm par ° de penche)")
    ap.add_argument("--sans-recalage", action="store_true", help="appui : la centrale mesure mais ne corrige pas")
    ap.add_argument("--lectures", type=int, default=2, help="servos relus par consigne pour le journal (0 = aucun)")
    ap.add_argument("--pousse", type=float, default=4.0, help="jeu : durée de chaque consigne (s)")
    ap.add_argument("--pied-avant", type=float, default=60.0, help="cdm : cheville → bout de la semelle (mm)")
    ap.add_argument("--pied-arriere", type=float, default=35.0, help="cdm : cheville → talon (mm)")
    ap.add_argument("--pied-largeur", type=float, default=47.0, help="cdm : largeur de la semelle (mm)")
    ap.add_argument("--seuil", type=float, default=2.0, help="balancier : penche (°) sur le pied d'appui pour lever l'autre")
    ap.add_argument("--crete", type=float, default=7.0, help="balancier : penche (°) à laquelle on repose le pied")
    ap.add_argument("--anticipe", type=float, default=0.12, help="balancier : anticipation de la penche (s)")
    ap.add_argument("--v-retour", type=float, default=5.0, help="balancier : repose dès que le robot revient à plus de x °/s")
    ap.add_argument("--rattrape", type=float, default=3.0, help="balancier : repose le pied si le robot penche de x° vers lui")
    ap.add_argument("--attente-bal", type=float, default=0.2, help="balancier : attente après le déport avant de lever (s)")
    ap.add_argument("--biais", type=float, default=0.0,
                    help="balancier / pas / marche : bassin décalé en permanence de x mm vers SA gauche (− : droite)")
    ap.add_argument("--rappel", type=float, default=0.0,
                    help="balancier : déport en plus (mm par °) si le robot reste penché du mauvais côté")
    ap.add_argument("--rappel-max", type=float, default=12.0, help="balancier : déport en plus au maximum (mm)")
    ap.add_argument("--vol-max", type=float, default=0.6, help="balancier : durée max d'un pied en l'air (s)")
    ap.add_argument("--t-bascule", type=float, default=0.35, help="balancier : durée du déport du bassin (s)")
    ap.add_argument("--avance", type=float, default=0.0, help="balancier : longueur de pas (mm), 0 = sur place")
    ap.add_argument("--sans-question", action="store_true", help="ne pas demander à la fin s'il est tombé")
    ap.add_argument("--sans-envoi", action="store_true", help="ne pas pousser l'essai sur git à la fin")
    ap.add_argument("cmd", choices=["debout", "equilibre", "imu", "tenir", "bascule", "pas", "marche", "appui", "jeu",
                                    "balancier", "cdm", "envoyer", "repos"])
    a = ap.parse_args()
    reg = charger_reglages()
    if a.avant is None:
        a.avant = reg["avant"]

    if a.cmd == "envoyer":
        ok, txt = JR.envoyer_tout()
        sys.exit("✓ Essais envoyés." if ok else f"✗ envoi impossible : {txt}")
    if a.cmd == "imu":
        try:
            c = Centrale(a.imu)
        except RuntimeError as e:
            sys.exit(f"✗ {e}")
        try:
            cmd_imu(c)
        except RuntimeError as e:
            sys.exit(f"✗ {e}")
        finally:
            c.fermer()
        return
    centrale = None
    obligatoire = a.actif or a.cmd in ("tenir", "cdm", "balancier")
    if obligatoire and "imu" not in reg:
        sys.exit("✗ orientation de la centrale inconnue : lance d'abord « python robot_banc.py imu ».")
    if "imu" in reg and a.cmd not in ("repos", "debout"):
        try:
            centrale = Centrale(a.imu, reg["imu"])          # même sans --actif : pour le journal et la détection de chute
            centrale.attendre()
        except Exception as e:
            if centrale is not None:
                centrale.fermer()
            centrale = None
            if obligatoire:
                sys.exit(f"✗ {e}")
            print(f"⚠ centrale absente ({e}) : essai sans inclinaison.")

    import sts_banc as S
    port = a.port or S.trouver_port()
    bus = S.Bus(port, a.baud)
    robot = Robot(bus, S, centrale=centrale, lectures=a.lectures)
    journal = None
    resultat, detail = "fini", ""
    try:
        manquants = [i for i in robot.tous() if not bus.ping(i)]
        if manquants:
            sys.exit(f"✗ servo(s) {manquants} absent(s) : les deux jambes sur le bus, 12 V, cavalier sur B ?")
        for c in ("D", "G"):
            if not robot.r[c].get("butees_relevees"):
                sys.exit(f"✗ jambe {c} pas réglée : lance d'abord « python jambe_banc.py --jambe {c} butees » puis « sens ».")
        if a.cmd == "repos":
            robot.couple(False)
            print("✓ Couple coupé sur les 8 servos.")
            return
        print(f"Port {port} · 8 servos · bassin à {a.avant:+.0f} mm en avant des pieds · TIENS LE ROBOT. Ctrl+C = retour debout, couple tenu.")
        robot.aller_debout(a.avant, a.ecart)
        if centrale is not None:
            print("Calibration de la centrale : robot debout, NE LE TOUCHE PAS ~2 s…")
            time.sleep(0.5)
            c = centrale.calibrer()
            if c is None:
                print("  ⚠ le Pico n'a pas répondu à la calibration (ancien main.py ?) : on garde celle du démarrage.")
            else:
                print(f"  gyro biais {c[0]:+.2f} {c[1]:+.2f} {c[2]:+.2f} °/s · gravité {c[3]:.2f} g"
                      + ("" if 0.9 < c[3] < 1.1 else "  ⚠ devrait être ~1,00 g"))
            centrale.zero()
            if obligatoire and a.cmd not in ("appui", "jeu", "cdm", "balancier"):
                robot.equilibre = Equilibre(centrale, a.kr, a.kdr, a.kt, a.kdt, zone=a.zone, lissage=a.lissage)
                print(f"Équilibre actif : gains roulis {a.kr} / {a.kdr}, tangage {a.kt} / {a.kdt}, zone morte {a.zone}°, lissage {a.lissage} s.")
        if a.cmd in ("tenir", "bascule", "pas", "marche", "appui", "jeu", "cdm", "balancier"):
            journal = JR.Journal(a.cmd, {k: v for k, v in vars(a).items()}, reg,
                                 {c: robot.r[c] for c in ("D", "G")})
            robot.journal = journal
        if a.cmd == "cdm":
            if cmd_cdm(robot, centrale, a, journal) is None:
                resultat = "rate"
        elif a.cmd == "balancier":
            cmd_balancier(robot, a, journal)
        elif a.cmd == "appui":
            cmd_appui(robot, a, journal)
            print("✓ Fini, robot debout (couple tenu).")
        elif a.cmd == "jeu":
            cmd_jeu(robot, a, journal)
        elif a.cmd == "tenir":
            cmd_tenir(robot, a)
        elif a.cmd == "debout":
            print("✓ Debout, couple tenu.")
        elif a.cmd == "equilibre":
            cmd_equilibre(robot, a)
        elif a.cmd == "bascule":
            b = argparse.Namespace(**vars(a)); b.levee = 0.0
            cycle_marche(robot, b, 0.0)
        elif a.cmd == "pas":
            cycle_marche(robot, a, 0.0)
        elif a.cmd == "marche":
            cycle_marche(robot, a, a.pas)
    except S.ErreurBus as e:
        resultat, detail = "erreur_bus", str(e)
        print(f"✗ {e}")
    except (KeyboardInterrupt, Chute) as e:
        resultat, detail = ("chute", str(e)) if isinstance(e, Chute) else ("arret", "Ctrl+C")
        print(f"\n{e if isinstance(e, Chute) else 'Arrêt'} : retour debout en douceur (couple tenu)…")
        robot.equilibre = None
        robot.journal = None
        try:
            robot.aller_debout(a.avant, a.ecart, vitesse=200)
        except S.ErreurBus:
            pass
    finally:
        bus.close()
        if centrale is not None:
            centrale.fermer()
        if journal is not None:
            fin_essai(journal, resultat, detail, envoi=not a.sans_envoi and reg.get("envoi", True),
                      demander=not a.sans_question)
    if resultat == "erreur_bus":
        sys.exit(1)


def question(msg):
    """Question posée à la fin de l'essai (remplacée dans les tests)."""
    try:
        return input(msg).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def fin_essai(journal, resultat, detail, envoi=True, demander=True):
    """Demande ce qui s'est passé, écrit les fichiers de l'essai et, si possible, les pousse sur git."""
    if resultat != "fini":
        detail = f"{detail} (étape : {journal.etape})".strip()
    if demander:
        print()
        rep = question("Il est tombé, ou tu l'as rattrapé / retenu ? [o = oui, Entrée = non] ").lower()
        tombe = rep.startswith(("o", "y", "1"))
        quand = question("  À peu près quand / à quel moment ? (Entrée pour passer) ") if tombe else ""
        remarque = question("Une remarque sur l'essai ? (Entrée pour passer) ")
        journal.meta["observation"] = {"tombe_ou_rattrape": tombe, "quand": quand, "remarque": remarque}
        if tombe and resultat == "fini":
            resultat = "rattrape"
        detail = "; ".join(x for x in (detail, f"rattrapé : {quand}" if tombe else "", remarque) if x)
    fichiers = journal.fermer(resultat, detail)
    print(f"Essai enregistré : essais/{journal.nom}.csv ({len(journal.lignes)} lignes)"
          + (" + graphique .png" if any(f.endswith(".png") for f in fichiers) else ""))
    if envoi:
        print("Envoi de l'essai sur git…", end=" ", flush=True)
        ok, txt = JR.envoyer(fichiers, f"Essai {journal.nom} : {resultat}")
        print("✓ envoyé" if ok else f"⚠ pas envoyé ({txt[:200]}) — « python robot_banc.py envoyer » pour réessayer")


if __name__ == "__main__":
    main()

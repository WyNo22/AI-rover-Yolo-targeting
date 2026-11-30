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
    def __init__(self, bus, S, equilibre=None):
        self.bus, self.S = bus, S
        self.r = {c: JB.charger(c) for c in ("D", "G")}
        self.ids = {c: JB.IDS[c] for c in ("D", "G")}
        self.equilibre = equilibre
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
        params = [self.S.CONSIGNE, 6]
        for c in ("D", "G"):
            for artic, sid in zip(JB.ARTIC, self.ids[c]):
                p = JB.vers_pas(self.r[c], artic, q[c][artic])
                params += [sid, p & 0xFF, p >> 8, 0, 0, 0, 0]
        self.bus.echange(self.S.DIFFUSION, 0x83, params)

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
    print(f"Départ : déport du bassin de {a.decalage:.0f} mm vers la gauche ({a.periode / 2:.1f} s)…")
    robot.transition(debout(a.avant, a.ecart), depart, a.periode / 2)
    print(f"{a.cycles} cycles de {a.periode:.1f} s (un pas D + un pas G chacun)…")
    robot.jouer(lambda t: pieds(t / a.periode, a), a.cycles * a.periode)
    robot.transition(pieds(0.0, a), debout(a.avant, a.ecart), a.periode / 2)
    print("✓ Fini, robot debout (couple tenu). « repos » pour couper le couple.")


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
    print(f"Équilibre actif pendant {a.duree:.0f} s : pousse doucement le bassin sur le côté ou en avant / arrière.")
    pp = debout(a.avant, a.ecart)
    robot.jouer(lambda t: pp, a.duree)
    print("\n✓ Fini.")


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
    ap.add_argument("--kr", type=float, default=0.4, help="gain roulis (° de hanche par ° de penche)")
    ap.add_argument("--kdr", type=float, default=0.03, help="gain vitesse de roulis (° par °/s)")
    ap.add_argument("--kt", type=float, default=0.4, help="gain tangage (° de cheville par ° de penche)")
    ap.add_argument("--kdt", type=float, default=0.03, help="gain vitesse de tangage")
    ap.add_argument("--zone", type=float, default=1.0, help="zone morte de l'équilibre (°) : rien sous cette penche")
    ap.add_argument("--lissage", type=float, default=0.1, help="lissage des corrections (s) ; 0 = aucun")
    ap.add_argument("--duree", type=float, default=20.0, help="durée de « tenir » (s)")
    ap.add_argument("cmd", choices=["debout", "equilibre", "imu", "tenir", "bascule", "pas", "marche", "repos"])
    a = ap.parse_args()
    reg = charger_reglages()
    if a.avant is None:
        a.avant = reg["avant"]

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
    if a.actif or a.cmd == "tenir":
        if "imu" not in reg:
            sys.exit("✗ orientation de la centrale inconnue : lance d'abord « python robot_banc.py imu ».")
        try:
            centrale = Centrale(a.imu, reg["imu"])
            centrale.attendre()
        except RuntimeError as e:
            sys.exit(f"✗ {e}")

    import sts_banc as S
    port = a.port or S.trouver_port()
    bus = S.Bus(port, a.baud)
    robot = Robot(bus, S)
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
            robot.equilibre = Equilibre(centrale, a.kr, a.kdr, a.kt, a.kdt, zone=a.zone, lissage=a.lissage)
            print(f"Équilibre actif : gains roulis {a.kr} / {a.kdr}, tangage {a.kt} / {a.kdt}, zone morte {a.zone}°, lissage {a.lissage} s.")
        if a.cmd == "tenir":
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
        sys.exit(f"✗ {e}")
    except (KeyboardInterrupt, Chute) as e:
        print(f"\n{e if isinstance(e, Chute) else 'Arrêt'} : retour debout en douceur (couple tenu)…")
        robot.equilibre = None
        try:
            robot.aller_debout(a.avant, a.ecart, vitesse=200)
        except S.ErreurBus:
            pass
    finally:
        bus.close()
        if centrale is not None:
            centrale.fermer()


if __name__ == "__main__":
    main()

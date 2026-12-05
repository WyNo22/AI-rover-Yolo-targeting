"""Tests de robot_banc.py sans matériel : trajectoire continue, bon côté de déport, commandes sur un bus simulé.

  python test_robot_banc.py
"""
import contextlib
import io
import json
import os
import shutil
import sys

import robot_banc as RB
import jambe_banc as JB
import sts_banc as S
from test_sts_banc import FauxServo
from test_jambe_banc import FauxSerieSync


def lancer(servos, *args):
    S.serial.Serial = lambda port, baud, timeout: FauxSerieSync(servos, timeout)
    sys.argv = ["robot_banc.py", "--port", "FAUX", *args]
    f = io.StringIO()
    with contextlib.redirect_stdout(f):
        try:
            RB.main()
        except SystemExit as e:
            print(f"[sortie] {e}")
    return f.getvalue()


def test():
    import tempfile
    import journal as JR
    dossier_essais = tempfile.mkdtemp()
    JR.DOSSIER = dossier_essais                      # les essais des tests ne vont pas dans servos/essais
    envois = []
    reponses = []                                    # réponses aux questions de fin d'essai (vide = Entrée)
    RB.question = lambda msg: reponses.pop(0) if reponses else ""
    JR.envoyer = lambda fichiers, message, racine=None: (envois.append((fichiers, message)), (True, ""))[1]
    class A: decalage, pas, levee, periode, avant, ecart, attente = 35.0, 30.0, 15.0, 4.0, 0.0, 45.0, 0.4
    # biais : tout le cycle décalé de x mm vers la gauche
    class Ab(A): biais = 5.0
    for ph in (0.1, 0.4, 0.6, 0.9):
        p0, p1 = RB.pieds(ph, A), RB.pieds(ph, Ab)
        assert abs(p1["D"][2] - p0["D"][2] - 5) < 1e-9 and abs(p1["G"][2] - p0["G"][2] + 5) < 1e-9
    # continuité : pas de saut de position entre deux instants proches, sur tout le cycle
    prec = RB.pieds(0.0, A)
    for i in range(1, 4001):
        cur = RB.pieds(i / 4000, A)
        for c in "DG":
            assert max(abs(u - v) for u, v in zip(cur[c], prec[c])) < 0.5, (i, cur, prec)
        prec = cur
    # pendant que le pied D est en l'air, le bassin est au-dessus du pied G (et inversement)
    assert RB.pieds(0.05, A)["D"][1] == JB.H_DEBOUT               # pause : pied encore au sol au début de sa phase
    p = RB.pieds(0.16, A)
    assert p["D"][1] < JB.H_DEBOUT - 10 and p["D"][2] > 30 and p["G"][2] < -30 and p["G"][1] == JB.H_DEBOUT
    p = RB.pieds(0.66, A)
    assert p["G"][1] < JB.H_DEBOUT - 10 and p["G"][2] > 30 and p["D"][2] < -30 and p["D"][1] == JB.H_DEBOUT
    q = RB.angles(RB.pieds(0.16, A))
    assert 3 < q["D"]["roulis"] < 6 and -6 < q["G"]["roulis"] < -3, q     # D vers l'extérieur, G vers l'intérieur
    # commandes sur un bus simulé avec les réglages des deux jambes
    d = os.path.dirname(os.path.abspath(JB.__file__))
    sauve = {}
    for c in "DG":
        f = JB.fichier_reglages(c)
        if os.path.exists(f):
            sauve[c] = f + ".sauve"; shutil.copy(f, sauve[c])
        r = JB.charger(c); r["butees_relevees"] = True; JB.sauver(c, r)
    try:
        robot = [FauxServo(i, 2048) for i in range(1, 9)]
        out = lancer(robot, "debout")
        assert "Debout, couple tenu" in out, out
        out = lancer(robot, "--periode", "0.8", "--cycles", "1", "bascule")
        assert "Fini, robot debout" in out, out
        out = lancer(robot, "--periode", "0.8", "--cycles", "1", "pas")
        assert "Fini, robot debout" in out, out
        out = lancer(robot, "--periode", "0.8", "--cycles", "1", "marche")
        assert "Fini, robot debout" in out, out
        qd = RB.angles(RB.debout(RB.charger_reglages()["avant"], 35.0))["D"]
        assert abs(robot[2].m[S.POSITION] | (robot[2].m[S.POSITION + 1] << 8)) == JB.vers_pas(JB.charger("D"), "genou", qd["genou"])
        # equilibre : +10 puis -5, puis Entrée → 25 mm (départ 20) enregistrés, puis utilisés par debout
        import builtins
        reps = iter(["+10", "-5", ""])
        builtins.input = lambda msg="": next(reps)
        fr = RB.FICHIER
        sauve_r = fr + ".sauve" if os.path.exists(fr) else None
        if sauve_r:
            shutil.copy(fr, sauve_r)
        try:
            if os.path.exists(fr):
                os.remove(fr)
            out = lancer(robot, "equilibre")
            assert "+25 mm" in out and RB.charger_reglages()["avant"] == 25.0, out
            out = lancer(robot, "debout")
            assert "bassin à +25 mm" in out, out
            qa = RB.angles(RB.debout(25.0))["D"]
            assert qa["hanche"] < RB.angles(RB.debout(0.0))["D"]["hanche"]       # bassin en avant : hanche moins fléchie
        finally:
            os.remove(fr)
            if sauve_r:
                shutil.move(sauve_r, fr)
        out = lancer(robot, "repos")
        assert "Couple coupé" in out and all(s.m[S.COUPLE_ON] == 0 for s in robot)
        # équilibre actif de bout en bout : fausse centrale, « tenir » puis « --actif pas », puis une chute
        class FausseCentrale:
            m = (0.0, 0.0, 0.0, 0.0)
            def __init__(self, port=None, axes=None, serie=None): pass
            def attendre(self, delai=5.0): pass
            def zero(self, duree=1.0): pass
            def calibrer(self, delai=4.0): return (0.1, -0.2, 0.0, 1.0)
            def mesure(self): return FausseCentrale.m
            def fermer(self): pass
        vraie = RB.Centrale; RB.Centrale = FausseCentrale
        fr = RB.FICHIER; sauve_r = fr + ".sauve2" if os.path.exists(fr) else None
        if sauve_r: shutil.copy(fr, sauve_r)
        try:
            out = lancer(robot, "tenir")
            assert "orientation de la centrale inconnue" in out, out
            RB.sauver_reglages({"avant": 20.0, "imu": {"roulis": ["r", 1], "tangage": ["p", 1]}})
            out = lancer(robot, "--duree", "0.3", "tenir")
            assert "Équilibre actif pendant" in out and "✓ Fini, robot debout" in out, out
            # --duree 0 : jusqu'à Ctrl+C, qui finit proprement (essai « fini », robot debout)
            class CtrlC(FausseCentrale):
                n = 0
                def mesure(self):
                    CtrlC.n += 1
                    if CtrlC.n > 40:
                        raise KeyboardInterrupt
                    return (0.0, 0.0, 0.0, 0.0)
            RB.Centrale = CtrlC
            out = lancer(robot, "--duree", "0", "tenir")
            RB.Centrale = FausseCentrale
            assert "jusqu'à Ctrl+C" in out and "✓ Fini, robot debout" in out and "Arrêt" not in out, out
            der = open(os.path.join(dossier_essais, "journal.csv")).read().strip().splitlines()[-1]
            assert ",tenir,fini," in der, der
            out = lancer(robot, "--actif", "--periode", "0.8", "--cycles", "1", "pas")
            assert "Équilibre actif : gains" in out and "Fini, robot debout" in out, out
            # journal : un essai = CSV + JSON (+ PNG) + une ligne de journal.csv, puis envoyé
            n0 = len(envois)
            out = lancer(robot, "--tenue", "0.3", "--paliers", "2,5", "appui")
            assert "Fini, robot debout" in out and "Essai enregistré" in out and "✓ envoyé" in out, out
            assert len(envois) == n0 + 1
            js = sorted(f for f in os.listdir(dossier_essais) if f.endswith("_appui.json"))
            meta = json.load(open(os.path.join(dossier_essais, js[-1])))
            assert meta["resultat"] == "fini", meta
            noms = [e["etape"] for e in meta["etapes"]]
            assert "tenue 2 mm" in noms and "tenue 5 mm" in noms and "retour" in noms, noms
            ten = [e for e in meta["etapes"] if e["etape"] == "tenue 5 mm"][0]
            assert ten["charge_max_pct"] and ten["ecart_suivi_max_deg"], ten          # servos relus
            import csv as _csv
            lignes = list(_csv.DictReader(open(os.path.join(dossier_essais, js[-1][:-5] + ".csv"), encoding="utf-8")))
            assert lignes and lignes[0]["roulis"] != "" and any(l["mes_G_genou"] != "" for l in lignes)
            # pied G d'appui : bassin vers la gauche, pied D levé
            class N: ecart, avant = 35.0, 20.0
            pa = RB.pose_appui(N, 15.0, 5.0, 0.0)
            assert pa["D"][1] == JB.H_DEBOUT - 5.0 and pa["G"][1] == JB.H_DEBOUT and pa["D"][2] > pa["G"][2], pa
            # recalage : penche à gauche (roulis +3°) → bassin poussé vers la droite (recalage latéral < 0)
            FausseCentrale.m = (3.0, 0.0, 0.0, 0.0)
            out = lancer(robot, "--tenue", "0.5", "--paliers", "2", "--ki", "5", "appui")
            meta = json.load(open(os.path.join(dossier_essais, sorted(f for f in os.listdir(dossier_essais) if f.endswith("_appui.json"))[-1])))
            ten = [e for e in meta["etapes"] if e["etape"] == "tenue 2 mm"][0]
            assert ten["recalage_lat_fin_mm"] < -1, ten
            # sans recalage : rien ne bouge
            out = lancer(robot, "--tenue", "0.3", "--paliers", "2", "--sans-recalage", "appui")
            meta = json.load(open(os.path.join(dossier_essais, sorted(f for f in os.listdir(dossier_essais) if f.endswith("_appui.json"))[-1])))
            assert "recalage_lat_fin_mm" not in [e for e in meta["etapes"] if e["etape"] == "tenue 2 mm"][0]
            # chute pendant l'appui : enregistrée avec l'étape
            FausseCentrale.m = (30.0, 0.0, 0.0, 0.0)
            out = lancer(robot, "--tenue", "0.3", "--paliers", "2", "appui")
            assert "chute détectée" in out, out
            der = open(os.path.join(dossier_essais, "journal.csv")).read().strip().splitlines()[-1]
            assert ",chute," in der and "deport" in der, der
            # centre de masse : on fabrique les 4 angles d'un centre de masse connu (h 400, 5 mm à gauche, +20 mm)
            import builtins, math as _m
            h_, y_, x_ = 400.0, 5.0, 20.0
            bl = 35.0 + 23.5
            angs = [(_m.degrees(_m.atan((bl - y_) / h_)), 0), (-_m.degrees(_m.atan((bl + y_) / h_)), 0),
                    (0, _m.degrees(_m.atan((60 - x_) / h_))), (0, -_m.degrees(_m.atan((x_ + 35) / h_)))]
            suite = iter(angs)
            def saisie_cdm(msg=""):
                if "Penche" in msg:
                    r_, p__ = next(suite); FausseCentrale.m = (r_, p__, 0.0, 0.0)
                return ""
            builtins.input = saisie_cdm
            out = lancer(robot, "--ecart", "35", "cdm")
            cdm = RB.charger_reglages()["cdm"]
            assert abs(cdm["hauteur_mm"] - 400) < 1 and abs(cdm["lateral_mm"] - 5) < 0.5, (cdm, out)
            assert abs(cdm["avant_cheville_mm"] - 20) < 1 and abs(cdm["hauteur_controle_mm"] - 400) < 1, cdm
            assert "Centre de masse" in out and "Essai enregistré" in out, out
            # balancier : une centrale qui se balance (±6°, 1 s) → les pieds ne se lèvent que du bon côté
            import time as _tt, math as _mm
            t_b = _tt.monotonic()
            class Balance(FausseCentrale):
                def mesure(self):
                    w = 2 * _mm.pi / 1.0; t = _tt.monotonic() - t_b
                    return (6 * _mm.sin(w * t), 0.0, 6 * w * _mm.cos(w * t) * 57.3 / 57.3 * 1.0, 0.0)
            RB.Centrale = Balance
            out = lancer(robot, "--duree", "3", "--levee", "8", "balancier")
            RB.Centrale = FausseCentrale
            assert "pas" in out and "Essai enregistré" in out, out
            jb = sorted(f for f in os.listdir(dossier_essais) if f.endswith("_balancier.csv"))[-1]
            lb = list(_csv.DictReader(open(os.path.join(dossier_essais, jb), encoding="utf-8")))
            mb = json.load(open(os.path.join(dossier_essais, jb[:-4] + ".json"), encoding="utf-8"))
            assert mb["balancier"]["pas"] >= 3, mb["balancier"]
            for l in lb:                                   # pied D levé → le robot penche à gauche (sur G), et inversement
                if l["etape"].startswith(("levee", "pose")) and l["roulis"]:
                    r_ = float(l["roulis"])
                    hd_ = float(l["cmd_D_genou"]); 
                    if l["etape"].endswith("D"):
                        assert r_ > -3, (l["t"], l["etape"], r_)
                    else:
                        assert r_ < 3, (l["t"], l["etape"], r_)
            # robot qui ne penche pas du tout (pieds au sol) : les pas partent quand même, au rythme du déport
            FausseCentrale.m = (0.0, 0.0, 0.0, 0.0)
            out = lancer(robot, "--duree", "3", "--levee", "8", "balancier")
            jb = sorted(f for f in os.listdir(dossier_essais) if f.endswith("_balancier.json"))[-1]
            assert json.load(open(os.path.join(dossier_essais, jb), encoding="utf-8"))["balancier"]["pas"] >= 2, out
            out = lancer(robot, "--pousse", "0.05", "jeu")
            assert "Fini" in out and "Essai enregistré" in out, out
            reponses[:] = ["o", "au 2e pas", "pied D accroché"]
            out = lancer(robot, "--periode", "0.8", "--cycles", "1", "--sans-envoi", "pas")
            der = open(os.path.join(dossier_essais, "journal.csv")).read().strip().splitlines()[-1]
            assert ",pas,rattrape," in der and "au 2e pas" in der and "pied D accroch" in der, der
            out = lancer(robot, "--periode", "0.8", "--cycles", "1", "--sans-envoi", "marche")
            der = open(os.path.join(dossier_essais, "journal.csv")).read().strip().splitlines()[-1]
            assert ",marche,fini," in der and "pas envoyé" not in out and "Envoi" not in out, (der, out)
            FausseCentrale.m = (40.0, 0.0, 0.0, 0.0)
            out = lancer(robot, "--duree", "0.3", "tenir")
            assert "chute détectée" in out and "retour debout" in out, out
        finally:
            RB.Centrale = vraie
            os.remove(fr)
            if sauve_r: shutil.move(sauve_r, fr)
        out = lancer(robot[:4], "debout")
        assert "absent" in out, out
        r = JB.charger("G"); r["butees_relevees"] = False; JB.sauver("G", r)
        out = lancer(robot, "debout")
        assert "jambe G pas réglée" in out, out
    finally:
        for c in "DG":
            os.remove(JB.fichier_reglages(c))
            if c in sauve:
                shutil.move(sauve[c], JB.fichier_reglages(c))
    # pieds rapprochés (±35) : debout, les deux jambes rentrent un peu vers l'intérieur ; avec 15 mm de déport,
    # le poids passe au-dessus du pied d'appui (le centre du bassin reste dans la largeur du pied)
    class B: decalage, pas, levee, periode, avant, ecart, attente = 15.0, 0.0, 15.0, 6.0, 0.0, 35.0, 0.4
    q0 = RB.angles(RB.debout(0.0, 35.0))
    assert q0["D"]["roulis"] < 0 and q0["G"]["roulis"] < 0, q0
    p = RB.pieds(0.125, B)                       # pied D en l'air, bassin à +15 mm vers la gauche
    pied_g_monde = RB.ECART + B.decalage + p["G"][2]   # position du pied G dans le repère du robot (gauche = +)
    assert abs(pied_g_monde - 35.0) < 1e-6 and 35.0 - 32.5 < B.decalage < 35.0 + 32.5
    # compensation : pendant la levée du pied D, le bassin va encore plus vers la gauche (au maximum de la levée)
    class C: decalage, pas, levee, periode, avant, ecart, attente, compense = 12.0, 0.0, 10.0, 8.0, 0.0, 35.0, 0.4, 10.0
    sans = RB.pieds(0.05, C)["G"][2]; pic = min(RB.pieds(i / 1000, C)["G"][2] for i in range(0, 250))
    assert abs(sans - (-10 - 12)) < 1e-6 and abs(pic - (-10 - 22)) < 0.1, (sans, pic)
    # ── équilibre actif ──
    import time as _t
    class FauxPico:
        """Port série du Pico : renvoie des lignes « I r p vr vp » qu'on peut changer en cours de route."""
        def __init__(self):
            self.ligne = b"I 0.00 0.00 0.0 0.0\n"
            self.envoi = b""
        def read(self, n):
            _t.sleep(0.005)
            if self.envoi == b"C":                 # demande de calibration → réponse « C bx by bz g »
                self.envoi = b""; return b"C 0.12 -0.30 0.05 1.002\n" + self.ligne
            return self.ligne
        def write(self, d):
            self.envoi = d
        def close(self):
            pass
    fp = FauxPico()
    c = RB.Centrale(axes={"roulis": ["p", -1], "tangage": ["r", 1]}, serie=fp)
    assert c.calibrer(2.0) == (0.12, -0.30, 0.05, 1.002), c.calib
    c.attendre(); c.zero(0.1)
    fp.ligne = b"I 3.00 -5.00 10.0 -20.0\n"; _t.sleep(0.05)
    r, p_, vr, vp = c.mesure()
    assert (r, p_, vr, vp) == (5.0, 3.0, 20.0, 10.0), (r, p_, vr, vp)        # axes échangés + signe inversé
    eq = RB.Equilibre(c, kr=0.8, kdr=0.05, kt=0.8, kdt=0.05, zone=0, lissage=0)
    w, dc = eq.correction()
    assert abs(w - (-(0.8 * 5 + 0.05 * 20))) < 1e-9 and abs(dc - (-(0.8 * 3 + 0.05 * 10))) < 1e-9, (w, dc)
    # zone morte : rien sous 1°, puis on part de 0 sans saut
    class Cst:
        def __init__(self, m): self.m = m
        def mesure(self): return self.m
    assert RB.Equilibre(Cst((0.8, -0.9, 0, 0)), zone=1.0, lissage=0).correction() == (0.0, 0.0)
    w, _ = RB.Equilibre(Cst((3.0, 0, 0, 0)), kr=0.5, kdr=0, zone=1.0, lissage=0).correction()
    assert abs(w - (-1.0)) < 1e-9, w
    # lissage : une marche de 10° n'est pas appliquée d'un coup
    cc = Cst((0.0, 0, 0, 0)); eq2 = RB.Equilibre(cc, kr=1.0, kdr=0, zone=0, lissage=0.1)
    eq2.correction(); cc.m = (5.0, 0, 0, 0); _t.sleep(0.02)
    w, _ = eq2.correction()
    assert -5.0 < w < -0.3, w
    fp.ligne = b"I 0.00 -30.00 0.0 0.0\n"; _t.sleep(0.05)
    try:
        eq.correction(); assert False, "chute non détectée"
    except RB.Chute:
        pass
    c.fermer()
    # la correction s'ajoute bien aux angles envoyés : penche à gauche → bassin ramené à droite (D vers l'intérieur)
    for c_ in "DG":
        r_ = JB.charger(c_) if os.path.exists(JB.fichier_reglages(c_)) else None
    class CentraleFixe:
        def __init__(self, m): self.m = m
        def mesure(self): return self.m
    robot = [FauxServo(i, 2048) for i in range(1, 9)]
    S.serial.Serial = lambda port, baud, timeout: FauxSerieSync(robot, timeout)
    bus = S.Bus("FAUX")
    rb = RB.Robot(bus, S, RB.Equilibre(CentraleFixe((5.0, 0.0, 0.0, 0.0)), kr=0.8, kdr=0.0, zone=0, lissage=0))
    rb._aff = _t.monotonic() + 100            # pas d'affichage pendant le test
    rb.couple(True)
    pp = RB.debout(0.0, 35.0)
    rb.envoyer(pp)
    q = RB.angles(pp)
    pos = lambda s_: s_.m[S.POSITION] | (s_.m[S.POSITION + 1] << 8)
    assert pos(robot[0]) == JB.vers_pas(rb.r["D"], "roulis", q["D"]["roulis"] - 4.0)
    assert pos(robot[4]) == JB.vers_pas(rb.r["G"], "roulis", q["G"]["roulis"] + 4.0)
    # calibration de l'orientation : on « penche » la fausse centrale à gauche (axe p négatif) puis en avant (axe r positif)
    fp2 = FauxPico(); c2 = RB.Centrale(serie=fp2)
    etapes = iter([(b"I 0.0 0.0 0 0\n"), (b"I 0.5 -14.0 0 0\n"), (b"I 0.0 0.0 0 0\n"), (b"I 15.0 0.3 0 0\n"), (b"I 0.0 0.0 0 0\n")])
    def saisie(msg=""):
        fp2.ligne = next(etapes); _t.sleep(0.05); return ""
    fr = RB.FICHIER
    sauve_r = fr + ".sauve" if os.path.exists(fr) else None
    if sauve_r:
        shutil.copy(fr, sauve_r)
    try:
        axes = RB.cmd_imu(c2, saisie)
        assert axes == {"roulis": ["p", -1], "tangage": ["r", 1]}, axes
        assert RB.charger_reglages()["imu"] == axes
    finally:
        c2.fermer()
        if os.path.exists(fr):
            os.remove(fr)
        if sauve_r:
            shutil.move(sauve_r, fr)
    # envoi git réel sur un dépôt jetable : commit des seuls fichiers d'essai, pull --rebase si le distant a avancé
    test_envoi_git()
    print("tous les tests passent")


def test_envoi_git():
    import subprocess, tempfile, importlib
    import journal as JR
    JR = importlib.reload(JR)
    d = tempfile.mkdtemp()
    g = lambda cwd, *a: subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True).stdout
    nu, pc, moi = os.path.join(d, "nu.git"), os.path.join(d, "pc"), os.path.join(d, "moi")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "b", nu], check=True)
    for rep in (pc, moi):
        subprocess.run(["git", "clone", "-q", nu, rep], check=True, capture_output=True)
        g(rep, "config", "user.email", "t@t"); g(rep, "config", "user.name", "t")
    open(os.path.join(moi, "code.py"), "w").write("v1\n"); g(moi, "add", "."); g(moi, "commit", "-qm", "c1")
    g(moi, "push", "-q", "-u", "origin", "HEAD:b")
    g(pc, "fetch", "-q"); g(pc, "checkout", "-q", "-b", "b", "--track", "origin/b")
    open(os.path.join(moi, "code.py"), "w").write("v2\n"); g(moi, "commit", "-qam", "c2"); g(moi, "push", "-q")
    open(os.path.join(pc, "local.json"), "w").write("{}")            # fichier non suivi : ne doit pas partir
    os.makedirs(os.path.join(pc, "servos", "essais"))
    f = os.path.join(pc, "servos", "essais", "e1.csv"); open(f, "w").write("t\n")
    ok, txt = JR.envoyer([f], "Essai e1", racine=pc)
    assert ok, txt
    g(moi, "pull", "-q")
    assert os.path.exists(os.path.join(moi, "servos", "essais", "e1.csv"))
    assert not os.path.exists(os.path.join(moi, "local.json"))
    assert open(os.path.join(pc, "code.py")).read() == "v2\n"         # le PC a récupéré le nouveau code au passage


if __name__ == "__main__":
    test()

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
    class A: decalage, pas, levee, periode, avant, ecart, attente = 35.0, 30.0, 15.0, 4.0, 0.0, 45.0, 0.4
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
    print("tous les tests passent")


if __name__ == "__main__":
    test()

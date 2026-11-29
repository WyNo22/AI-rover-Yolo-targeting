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
    class A: decalage, pas, levee, periode = 35.0, 30.0, 15.0, 4.0
    # continuité : pas de saut de position entre deux instants proches, sur tout le cycle
    prec = RB.pieds(0.0, A)
    for i in range(1, 4001):
        cur = RB.pieds(i / 4000, A)
        for c in "DG":
            assert max(abs(u - v) for u, v in zip(cur[c], prec[c])) < 0.5, (i, cur, prec)
        prec = cur
    # pendant que le pied D est en l'air, le bassin est au-dessus du pied G (et inversement)
    p = RB.pieds(0.125, A)
    assert p["D"][1] < JB.H_DEBOUT - 10 and p["D"][2] > 30 and p["G"][2] < -30 and p["G"][1] == JB.H_DEBOUT
    p = RB.pieds(0.625, A)
    assert p["G"][1] < JB.H_DEBOUT - 10 and p["G"][2] > 30 and p["D"][2] < -30 and p["D"][1] == JB.H_DEBOUT
    q = RB.angles(RB.pieds(0.125, A))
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
        qd = RB.angles(RB.debout())["D"]
        assert abs(robot[2].m[S.POSITION] | (robot[2].m[S.POSITION + 1] << 8)) == JB.vers_pas(JB.charger("D"), "genou", qd["genou"])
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
    print("tous les tests passent")


if __name__ == "__main__":
    test()

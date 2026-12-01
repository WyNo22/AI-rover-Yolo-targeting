"""
journal.py – Enregistre chaque essai du robot (robot_banc.py) pour pouvoir l'analyser après coup.

Pour chaque essai, dans servos/essais/ :
  AAAAMMJJ_HHMMSS_<commande>.csv   une ligne par consigne (~50 par seconde) :
      t, étape, inclinaison (roulis, tangage et leurs vitesses), corrections, recalage du bassin,
      pour chacun des 8 servos : angle demandé, angle mesuré, charge (mesurés à tour de rôle : cases vides sinon)
  AAAAMMJJ_HHMMSS_<commande>.json  réglages de l'essai (options, robot.json, jambes), résultat, résumé par étape
  AAAAMMJJ_HHMMSS_<commande>.png   graphique (si matplotlib est installé)
  journal.csv                       une ligne par essai : date, commande, résultat, durée, penche maximale…

Envoi automatique : à la fin de l'essai, les fichiers sont ajoutés au dépôt git et poussés (git pull puis push),
pour pouvoir les lire sans copier-coller. Désactiver : --sans-envoi, ou "envoi": false dans robot.json.
"""
import csv
import json
import os
import subprocess
import time

DOSSIER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "essais")
ARTIC = ("roulis", "hanche", "genou", "cheville")
COTES = ("D", "G")


def _ascii(v):
    import unicodedata
    return unicodedata.normalize("NFKD", str(v)).encode("ascii", "ignore").decode()


def _f(v, n=2):
    return "" if v is None else f"{v:.{n}f}"


class Journal:
    def __init__(self, commande, options, reglages=None, jambes=None, dossier=None):
        dossier = dossier or DOSSIER
        os.makedirs(dossier, exist_ok=True)
        self.dossier = dossier
        self.nom = time.strftime("%Y%m%d_%H%M%S") + "_" + commande
        self.commande = commande
        self.meta = {"commande": commande, "debut": time.strftime("%Y-%m-%d %H:%M:%S"),
                     "options": options, "robot_json": reglages or {}, "jambes": jambes or {}}
        self.t0 = time.monotonic()
        self.etape = "debut"
        self.lignes = []
        self.etapes = []                     # [(nom, t_debut)]
        self.notes = []
        self._ouvrir_etape("debut")

    # ── pendant l'essai ──
    def _ouvrir_etape(self, nom):
        t = round(time.monotonic() - self.t0, 3)
        if self.etapes and not any(l[1] == self.etape for l in self.lignes[-1:]):
            self.etapes.pop()                    # l'étape précédente n'a aucune ligne : on la remplace
        self.etape = nom
        self.etapes.append([nom, t])

    def etape_(self, nom):
        """Change le nom de l'étape en cours (il est écrit sur chaque ligne et sur le graphique)."""
        if nom != self.etape:
            self._ouvrir_etape(nom)

    def note(self, texte):
        self.notes.append([round(time.monotonic() - self.t0, 3), texte])

    def ligne(self, imu=None, corr=None, recalage=None, cmd=None, mes=None, charge=None, retard_boucle=None):
        """imu = (roulis, tangage, v_roulis, v_tangage) ; corr = (hanches, chevilles) ;
        recalage = (lateral_mm, avant_mm) ; cmd / mes / charge = {cote: {artic: valeur ou None}}."""
        t = time.monotonic() - self.t0
        imu = imu or (None,) * 4
        corr = corr or (None, None)
        recalage = recalage or (None, None)
        l = [_f(t, 3), self.etape, *(_f(v) for v in imu), *(_f(v) for v in corr), *(_f(v, 1) for v in recalage),
             _f(retard_boucle, 1)]
        for c in COTES:
            for a in ARTIC:
                l += [_f((cmd or {}).get(c, {}).get(a)), _f((mes or {}).get(c, {}).get(a)),
                      _f((charge or {}).get(c, {}).get(a), 0)]
        self.lignes.append(l)

    @staticmethod
    def entete():
        e = ["t", "etape", "roulis", "tangage", "v_roulis", "v_tangage", "corr_hanches", "corr_chevilles",
             "recalage_lat_mm", "recalage_avant_mm", "retard_boucle_ms"]
        for c in COTES:
            for a in ARTIC:
                e += [f"cmd_{c}_{a}", f"mes_{c}_{a}", f"charge_{c}_{a}"]
        return e

    # ── fin d'essai ──
    def _colonnes(self):
        e = self.entete()
        cols = {k: [] for k in e}
        for l in self.lignes:
            for k, v in zip(e, l):
                cols[k].append(v)
        return cols

    def resume(self):
        """Par étape : durée, penche max, recalage final, écart de suivi max et charge max par servo."""
        e = self.entete()
        idx = {k: i for i, k in enumerate(e)}
        out = []
        for nom, t_deb in self.etapes:
            ls = [l for l in self.lignes if l[1] == nom and float(l[0]) >= t_deb - 1e-6]
            if not ls:
                continue
            def vals(k):
                return [float(l[idx[k]]) for l in ls if l[idx[k]] != ""]
            r, p = vals("roulis"), vals("tangage")
            d = {"etape": nom, "t_debut": t_deb, "duree": round(float(ls[-1][0]) - float(ls[0][0]), 2)}
            if r:
                d["roulis_max"] = round(max(r, key=abs), 1)
                d["roulis_moyen"] = round(sum(r) / len(r), 1)
                d["tangage_max"] = round(max(p, key=abs), 1)
                d["tangage_moyen"] = round(sum(p) / len(p), 1)
            rl = vals("recalage_lat_mm")
            if rl:
                d["recalage_lat_fin_mm"] = rl[-1]
                d["recalage_avant_fin_mm"] = vals("recalage_avant_mm")[-1]
            ecarts, charges = {}, {}
            for c in COTES:
                for a in ARTIC:
                    paires = [(float(l[idx[f"cmd_{c}_{a}"]]), float(l[idx[f"mes_{c}_{a}"]]))
                              for l in ls if l[idx[f"mes_{c}_{a}"]] != "" and l[idx[f"cmd_{c}_{a}"]] != ""]
                    if paires:
                        ecarts[f"{c}_{a}"] = round(max(abs(m - q) for q, m in paires), 1)
                    ch = vals(f"charge_{c}_{a}")
                    if ch:
                        charges[f"{c}_{a}"] = round(max(ch, key=abs))
            if ecarts:
                d["ecart_suivi_max_deg"] = ecarts
            if charges:
                d["charge_max_pct"] = charges
            rb = vals("retard_boucle_ms")
            if rb:
                d["boucle_ms_max"] = round(max(rb), 1)
            out.append(d)
        return out

    def fermer(self, resultat, detail=""):
        """Écrit le CSV, le JSON, le graphique et la ligne du journal. Renvoie la liste des fichiers écrits."""
        base = os.path.join(self.dossier, self.nom)
        with open(base + ".csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(self.entete())
            w.writerows(self.lignes)
        duree = round(time.monotonic() - self.t0, 1)
        resume = self.resume()
        self.meta.update({"resultat": resultat, "detail": detail, "duree_s": duree, "etapes": resume,
                          "notes": self.notes, "lignes": len(self.lignes)})
        with open(base + ".json", "w", encoding="utf-8") as f:
            json.dump(self.meta, f, indent=1, ensure_ascii=False)
        fichiers = [base + ".csv", base + ".json"]
        if self.graphique(base + ".png"):
            fichiers.append(base + ".png")
        jr = os.path.join(self.dossier, "journal.csv")
        nouveau = not os.path.exists(jr)
        rmax = max((abs(d.get("roulis_max", 0)) for d in resume), default=0)
        pmax = max((abs(d.get("tangage_max", 0)) for d in resume), default=0)
        opts = " ".join(f"{k}={v}" for k, v in sorted(self.meta["options"].items())
                        if k not in ("port", "imu", "baud", "cmd"))
        with open(jr, "a", newline="", encoding="ascii", errors="replace") as f:   # ASCII : lisible partout
            w = csv.writer(f)
            if nouveau:
                w.writerow(["essai", "commande", "resultat", "duree_s", "derniere_etape", "roulis_max", "tangage_max",
                            "detail", "options"])
            w.writerow([_ascii(v) for v in (self.nom, self.commande, resultat, duree, self.etape, rmax, pmax, detail, opts)])
        fichiers.append(jr)
        return fichiers

    def graphique(self, chemin):
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
        except ImportError:
            return False
        if not self.lignes:
            return False
        cols = self._colonnes()
        t = [float(v) for v in cols["t"]]

        def serie(k):
            xs, ys = [], []
            for x, v in zip(t, cols[k]):
                if v != "":
                    xs.append(x); ys.append(float(v))
            return xs, ys

        fig, ax = plt.subplots(5, 1, figsize=(13, 13), sharex=True)
        for k, c in (("roulis", "tab:red"), ("tangage", "tab:blue")):
            ax[0].plot(*serie(k), color=c, label=k)
        ax[0].set_ylabel("penche (°)\nroulis > 0 : vers SA gauche")
        rec = serie("recalage_lat_mm")
        if rec[0]:
            a2 = ax[0].twinx()
            a2.plot(*rec, color="tab:green", ls="--", label="recalage latéral (mm)")
            a2.plot(*serie("recalage_avant_mm"), color="tab:olive", ls="--", label="recalage avant (mm)")
            a2.set_ylabel("recalage du bassin (mm)")
            a2.legend(loc="upper right", fontsize=8)
        ax[0].legend(loc="upper left", fontsize=8)
        for i, a in enumerate(("roulis", "hanche", "genou")):
            for c, coul in (("D", "tab:orange"), ("G", "tab:purple")):
                ax[i + 1].plot(*serie(f"cmd_{c}_{a}"), color=coul, lw=1, label=f"{c} demandé")
                xs, ys = serie(f"mes_{c}_{a}")
                ax[i + 1].plot(xs, ys, ".", color=coul, ms=3, label=f"{c} mesuré")
            ax[i + 1].set_ylabel(f"{a} (°)")
            ax[i + 1].legend(loc="upper left", fontsize=8, ncol=4)
        for c, coul in (("D", "tab:orange"), ("G", "tab:purple")):
            ax[4].plot(*serie(f"cmd_{c}_cheville"), color=coul, lw=1, label=f"cheville {c} demandée")
            ax[4].plot(*serie(f"mes_{c}_cheville"), ".", color=coul, ms=3, label=f"cheville {c} mesurée")
        ax[4].set_ylabel("cheville (°)")
        ax[4].set_xlabel("temps (s)")
        ax[4].legend(loc="upper left", fontsize=8, ncol=4)
        for nom, td in self.etapes:
            for a in ax:
                a.axvline(td, color="0.75", lw=0.8)
            ax[0].text(td, 1.01, nom, transform=ax[0].get_xaxis_transform(), fontsize=7, rotation=30, va="bottom")
        fig.suptitle(f"{self.nom} · {self.meta.get('resultat', '')} {self.meta.get('detail', '')}", y=0.995)
        fig.tight_layout()
        fig.savefig(chemin, dpi=90)
        plt.close(fig)
        return True


def envoyer(fichiers, message, racine=None):
    """git add / commit (ces fichiers seulement) / pull --rebase / push. Renvoie (ok, texte)."""
    racine = racine or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def git(*args, timeout=60):
        return subprocess.run(["git", *args], cwd=racine, capture_output=True, text=True, timeout=timeout)

    try:
        rel = [os.path.relpath(f, racine) for f in fichiers]
        r = git("add", "-f", "--", *rel)
        if r.returncode:
            return False, r.stderr.strip()
        r = git("commit", "-q", "-m", message, "--", *rel)
        if r.returncode and "nothing" not in (r.stdout + r.stderr):
            return False, (r.stderr or r.stdout).strip()
        r = git("pull", "-q", "--rebase", "--autostash")
        if r.returncode:
            git("rebase", "--abort")
            return False, "git pull : " + (r.stderr or r.stdout).strip()
        r = git("push", "-q", timeout=120)
        if r.returncode:
            return False, "git push : " + (r.stderr or r.stdout).strip()
        return True, ""
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)


def envoyer_tout(racine=None):
    """Envoie tous les essais pas encore envoyés (commande « envoyer »)."""
    if not os.path.isdir(DOSSIER):
        return False, "aucun essai"
    fichiers = [os.path.join(DOSSIER, f) for f in sorted(os.listdir(DOSSIER))]
    return envoyer(fichiers, "Essais du robot", racine)

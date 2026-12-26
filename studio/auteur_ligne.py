"""Ecrit un gag tout seul puis lance son calcul : anecdote (R2) -> Gemini et Groq -> fiche -> brouillon -> Kaggle -> video haute definition sur R2.
NOM=jaws python studio/auteur_ligne.py      L'anecdote est dans gags/anecdotes/<nom>.json sur R2. Rien de prive n'est affiche.
NOM=manuel : pas de gag, seulement l'essai du manuel (cuisine.py) sur un petit modele ; bilan dans auteur/manuel/ sur R2.
       Si gags/episode/ existe, NOM=manuel lance la chaine d'episode (dossier, moment drole, script et gag ensemble) sur les trois histoires de histoires.json ; resultats dans auteur/episodes/.
NOM=dix : les dix anecdotes de gags/anecdotes a la suite, chaque gag entre en memoire (019-D) ; bilan dans auteur/dix/."""
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

import gag
from connexions import BUCKET, manque, note, resume


def essai_manuel(c3, d: str, mode: str = "manuel") -> int:
    """Le manuel tient-il avec un petit modele seul ? Aucun rendu : une quarantaine de questions."""
    if not os.path.exists(os.path.join(d, "cuisine.py")) or not any(os.path.exists(os.path.join(d, x)) for x in ("index.json", "catalogue.json")):
        note("Manuel", False, "gags/cuisine.py ou gags/index.json absent de R2")
        return 1
    t = os.path.join(d, "travail")
    meca = os.path.exists(os.path.join(d, "chaine.txt"))          # la chaine des mecaniques emploie les grands modeles et reprend ce qu'un passage precedent a laisse
    for o in c3.list_objects_v2(Bucket=BUCKET, Prefix=f"auteur/{mode}/").get("Contents", []) if meca else []:
        n = o["Key"][len(f"auteur/{mode}/"):]
        if n == "reserve.json" or n.endswith(("/etat.json", "/paquet.json")):
            os.makedirs(os.path.dirname(os.path.join(t, n)), exist_ok=True)
            c3.download_file(BUCKET, o["Key"], os.path.join(t, n))
    env = dict(os.environ, GAG_DISCRET="1")
    if not meca:
        env["MODELES_SEUL"] = os.environ.get("MODELES_SEUL") or "gemini-3.5-flash-lite"
    an = sorted(glob.glob(os.path.join(d, "anecdotes", "*.json")) if mode == "dix" else glob.glob(os.path.join(d, "manuel", "essais", "*.json")))
    p = subprocess.run([sys.executable, os.path.join(d, "cuisine.py"), "dix" if mode == "dix" else "essai", t, *an], cwd=d, env=env, capture_output=True, text=True, errors="replace")
    for racine, _, fs in os.walk(t):
        for f in fs:
            q = os.path.join(racine, f)
            c3.upload_file(q, BUCKET, f"auteur/{mode}/" + os.path.relpath(q, t).replace(os.sep, "/"))
    faits = len(glob.glob(os.path.join(t, "*", "paquet.json")))
    if not p.returncode and not faits and glob.glob(os.path.join(t, "*", "etat.json")):          # quota du jour vide : rien n'est perdu, la prochaine demande reprend
        note("Manuel", True, f"en attente du quota de demain ; relancer {mode} reprendra ou c'etait")
        return 0
    note("Manuel", p.returncode == 0 and faits > 0, f"{faits} paquet(s) sur {len(an)} ; bilan : auteur/{mode}/bilan.md" if not p.returncode else "panne : " + " ".join(p.stderr[-300:].replace("|", "/").split()))
    return p.returncode or int(not faits)


def essai_episodes(c3, d: str) -> int:
    """Trois histoires tirees au sort, ecrites par les grands Gemini gratuits. Un passage reprend ce que le precedent a laisse. Aucun rendu, rien de publie."""
    e, t, pre = os.path.join(d, "episode"), os.path.join(d, "travail_episodes"), "auteur/episodes/"
    os.makedirs(t)
    for o in c3.list_objects_v2(Bucket=BUCKET, Prefix=pre).get("Contents", []):
        n = o["Key"][len(pre):]
        if n == "reserve.json" or n.endswith(("/etat.json", "/paquet.json")):
            os.makedirs(os.path.dirname(os.path.join(t, n)), exist_ok=True)
            c3.download_file(BUCKET, o["Key"], os.path.join(t, n))
    p = subprocess.run([sys.executable, os.path.join(e, "chaine_episode.py"), t], cwd=e, capture_output=True, text=True, errors="replace")
    for racine, _, fs in os.walk(t):
        for f in fs:
            q = os.path.join(racine, f)
            c3.upload_file(q, BUCKET, pre + os.path.relpath(q, t).replace(os.sep, "/"))
    n = len(glob.glob(os.path.join(t, "*", "paquet.json")))
    note("Episodes", p.returncode == 0, f"{n} histoire(s) finie(s) ; bilan : {pre}bilan.md" if not p.returncode else "panne : " + " ".join(p.stderr[-300:].replace("|", "/").split()))
    return p.returncode


def main() -> int:
    nom = os.environ.get("NOM", "").strip()
    if not re.fullmatch(r"[a-z0-9_]{1,40}", nom):
        note("Auteur", False, "nom non reconnu (lettres minuscules, chiffres, _)")
        return 1
    m = manque("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "GEMINI_API_KEY", "GROQ_API_KEY")
    if m:
        note("Secrets", False, "absents : " + ", ".join(m))
        return 1
    c3, d = gag.client_r2(), tempfile.mkdtemp()
    for o in c3.list_objects_v2(Bucket=BUCKET, Prefix="gags/").get("Contents", []):
        n = o["Key"][5:]
        if n and not n.endswith("/") and not n.startswith("assets/"):
            q = os.path.join(d, n)
            os.makedirs(os.path.dirname(q), exist_ok=True)
            c3.download_file(BUCKET, o["Key"], q)
    if nom == "manuel" and os.path.exists(os.path.join(d, "episode", "chaine_episode.py")):
        return essai_episodes(c3, d)
    if nom in ("manuel", "dix"):
        return essai_manuel(c3, d, nom)
    an = os.path.join(d, "anecdotes", nom + ".json")
    if not os.path.exists(an) or not os.path.exists(os.path.join(d, "auteur.py")):
        note("Auteur", False, f"gags/anecdotes/{nom}.json ou gags/auteur.py absent de R2")
        return 1
    t, vieux = os.path.join(d, "travail"), os.path.join(d, "anciens")
    os.makedirs(vieux)
    for o in c3.list_objects_v2(Bucket=BUCKET, Prefix="brouillons/").get("Contents", []):
        c3.download_file(BUCKET, o["Key"], os.path.join(vieux, os.path.basename(o["Key"])))
    code = subprocess.run([sys.executable, os.path.join(d, "auteur.py"), t, an], cwd=d, env=dict(os.environ, GAG_DISCRET="1", GAG_ANCIENS=vieux, BLENDER_PYTHON=sys.executable)).returncode
    for racine, _, fs in os.walk(t):
        for f in fs:
            q = os.path.join(racine, f)
            r = os.path.relpath(q, t).replace(os.sep, "/")
            if f.endswith((".json", ".mp4")) or f == "planche.jpg":
                c3.upload_file(q, BUCKET, f"auteur/{nom}/{r}")
    with open(os.path.join(t, "journal.json"), encoding="utf-8") as f:
        j = json.load(f)
    qui = ", ".join(sorted({f"{a[0]} {a[1]}" for a in j.get("appels", [])}))
    if code == 2:
        note(f"Auteur {nom}", True, f"pas de gag assez bon : image d'archive ({len(j.get('appels', []))} appels, {qui})")
        return 0
    if code:
        note(f"Auteur {nom}", False, " ".join(str(j.get("resultat", "panne"))[:500].replace("|", "/").split()))
        return 1
    c3.upload_file(os.path.join(t, "gag.json"), BUCKET, f"gags/fiches/{nom}.json")
    c3.upload_file(os.path.join(t, "brouillon.mp4"), BUCKET, f"brouillons/{nom}.mp4")
    p = os.path.join(d, "memoire_gags.json")
    with open(p, encoding="utf-8") as f:
        mem = [x for x in json.load(f) if x["nom"] != nom] + [j["resultat"]["empreinte"]]
    c3.put_object(Bucket=BUCKET, Key="gags/memoire_gags.json", Body=json.dumps(mem, ensure_ascii=False, indent=1).encode())
    note(f"Auteur {nom}", True, f"gag ecrit, note {j['resultat']['note']}/10, {len(j['appels'])} appels ({qui}) ; brouillon : auteur/{nom}/brouillon.mp4")
    os.environ.update(GAG=nom, LARGEUR="1080", RELANCER="true")
    return gag.main()


if __name__ == "__main__":
    code_ = main()
    resume("Auteur automatique")
    sys.exit(code_)

"""Envoie le calcul des prises d'Ambroisia a Kaggle (tache privee, carte graphique gratuite). GitHub n'attend pas : Kaggle depose lui-meme les images et son bilan sur R2.
Lit ambroisia/ordre.json et ambroisia/moteur.tar.NN dans R2 prive. N'affiche jamais une adresse ni une cle : le journal du depot est public."""
import hashlib
import json
import os
import re
import sys
import tempfile

from connexions import BUCKET, ICI, commande, manque, note, resume
from gag import client_r2

PAR_LOT = 12


def propre(t: str) -> str:
    """Un journal sans adresse signee ni jeton."""
    return re.sub(r"https?://[^\s\"'\\]+", "<adresse>", t)


def main() -> int:
    m = manque("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "KAGGLE_USERNAME", "KAGGLE_API_TOKEN")
    if m:
        note("Secrets", False, "absents : " + ", ".join(m))
        return 1
    c3 = client_r2()
    f = {o["Key"].split("/", 1)[1]: o["ETag"] for o in c3.list_objects_v2(Bucket=BUCKET, Prefix="ambroisia/").get("Contents", [])}
    if "ordre.json" not in f:
        note("Ordre", False, "ordre absent de R2")
        return 1
    o = json.loads(c3.get_object(Bucket=BUCKET, Key="ambroisia/ordre.json")["Body"].read())
    n, mode = int(o["morceaux"]), str(o["mode"])
    P = [f"moteur.tar.{i:02d}" for i in range(n)]
    if mode not in ("essai", "final") or not 0 < n < 30 or any(p not in f for p in P):
        note("Ordre", False, "mode inconnu ou morceaux absents")
        return 1
    with open(os.path.join(ICI, "kaggle_ambroisia", "tache.py"), encoding="utf-8") as h:
        tache = h.read()
    ident = hashlib.sha256(json.dumps([tache, o, [f[p] for p in P]], sort_keys=True).encode()).hexdigest()[:12]
    base = f"rendus/ambroisia/{mode}_{ident}/"
    if c3.list_objects_v2(Bucket=BUCKET, Prefix=base + "bilan.json").get("KeyCount"):
        r = json.loads(c3.get_object(Bucket=BUCKET, Key=base + "bilan.json")["Body"].read())
        note("Ambroisia", "erreur" not in r, "deja calcule" if "erreur" not in r else "la derniere tentative a echoue, voir le bilan prive")
        if "erreur" not in r or os.environ.get("RELANCER", "") != "true":
            return 0 if "erreur" not in r else 1
    moi, nom = os.environ["KAGGLE_USERNAME"].strip(), "hermes-ambroisia-" + mode
    c, etat = commande("kaggle", "kernels", "status", f"{moi}/{nom}")
    vieux = int(mode == "essai")                  # l'essai du 26/12 est parti avant que la trace envoi.json existe
    if c == 0 and re.search("running|queued", etat.lower()):
        c3.put_object(Bucket=BUCKET, Key=base + "etat.json", Body=json.dumps({"etat": "en cours", "kaggle": propre(etat)}).encode())
        note("Ambroisia", True, "calcul deja en cours sur Kaggle")
        return 0
    if c == 0 and c3.list_objects_v2(Bucket=BUCKET, Prefix=base + "envoi.json").get("KeyCount", 0) + vieux and os.environ.get("RELANCER", "") != "true":
        s = tempfile.mkdtemp()                     # fini sans bilan : on range le journal de Kaggle dans R2 prive et on ne recommence pas
        c, t = commande("kaggle", "kernels", "output", f"{moi}/{nom}", "-p", s, limite=300)
        L = {}
        for x in sorted(os.listdir(s)):
            if x.endswith((".log", ".json")):
                with open(os.path.join(s, x), encoding="utf-8", errors="replace") as h:
                    L[x] = propre(h.read())[-12000:]
        c3.put_object(Bucket=BUCKET, Key=base + "etat.json", Body=json.dumps({"etat": "fini sans bilan", "kaggle": propre(etat), "sortie": propre(t)[-1500:], "journaux": L}, ensure_ascii=False, indent=1).encode())
        note("Ambroisia", False, "fini sans bilan sur Kaggle ; journal range dans R2 prive")
        return 1
    images = sum(int(p["a"]) - int(p["de"]) + 1 for p in o["reglages"])
    signer = lambda quoi, cle: c3.generate_presigned_url(quoi, Params={"Bucket": BUCKET, "Key": cle}, ExpiresIn=86400)
    ordre = {**{k: o[k] for k in ("episode", "reglages", "largeur", "echantillons", "heures_max")}, "id": ident, "par_lot": PAR_LOT,
             "entrees": [signer("get_object", "ambroisia/" + p) for p in P],
             "depots": [signer("put_object", f"{base}images_{i:02d}.tar") for i in range(images // PAR_LOT + 2)], "bilan": signer("put_object", base + "bilan.json")}
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "tache.py"), "w", encoding="utf-8") as h:
        h.write(tache.replace("__ORDRE__", json.dumps(ordre)))
    with open(os.path.join(d, "kernel-metadata.json"), "w") as h:
        json.dump({"id": f"{moi}/{nom}", "title": nom, "code_file": "tache.py", "language": "python", "kernel_type": "script", "is_private": "true",
                   "enable_gpu": "true", "enable_internet": "true", "machine_shape": "NvidiaTeslaT4", "dataset_sources": [], "competition_sources": [], "kernel_sources": []}, h)
    c, t = commande("kaggle", "kernels", "push", "-p", d)
    ok = not c and "error" not in t.lower()
    c3.put_object(Bucket=BUCKET, Key=base + ("envoi.json" if ok else "refus.json"), Body=json.dumps({"reponse": propre(t)[-1500:]}).encode())
    note("Ambroisia", ok, f"{mode} envoye a Kaggle, {images} images au plus" if ok else "envoi refuse par Kaggle")
    return 0 if ok else 1


if __name__ == "__main__":
    code = main()
    resume("Ambroisia")
    sys.exit(code)

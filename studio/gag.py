"""Envoie le calcul d'un gag a Kaggle, ou lit le resultat s'il est pret. GitHub n'attend jamais Kaggle.
GAG=toilettes LARGEUR=1080 python studio/gag.py     Les scripts et objets viennent du dossier prive gags/ sur R2 ; rien n'est affiche de leurs adresses."""
import hashlib
import json
import os
import re
import sys
import tempfile

from connexions import BILAN, BUCKET, ICI, commande, manque, note, resume


def client_r2():
    import boto3
    from botocore.config import Config
    return boto3.client("s3", endpoint_url=f"https://{os.environ['CLOUDFLARE_ACCOUNT_ID'].strip()}.r2.cloudflarestorage.com", region_name="auto", config=Config(signature_version="s3v4"),
                        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"].strip(), aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"].strip())


def main() -> int:
    gag, largeur = os.environ.get("GAG", "toilettes").strip(), os.environ.get("LARGEUR", "1080").strip()
    images = os.environ.get("IMAGES", "").strip() or "tout"
    if not re.fullmatch(r"[a-z0-9_]{1,40}", gag) or largeur not in ("360", "720", "1080") or not re.fullmatch(r"tout|[\d:,]{1,60}", images):
        note("Reglages", False, "gag, largeur ou images non reconnus")
        return 1
    m = manque("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "KAGGLE_USERNAME", "KAGGLE_API_TOKEN")
    if m:
        note("Secrets", False, "absents : " + ", ".join(m))
        return 1
    c3 = client_r2()
    fichiers = {o["Key"][5:]: o["ETag"] for o in c3.list_objects_v2(Bucket=BUCKET, Prefix="gags/").get("Contents", []) if not o["Key"].endswith("/")}
    # Deux sortes de gags : un script fait main (toilettes.py) ou une fiche ecrite par l'auteur automatique (fiches/jaws.json).
    fiche = f"fiches/{gag}.json"
    if gag + ".py" not in fichiers and not (fiche in fichiers and "moteur.py" in fichiers):
        note("Gag", False, f"{gag} absent de R2 ; presents : {', '.join(sorted(fichiers)) or 'aucun'}")
        return 1
    if fiche in fichiers:
        script, args, fichiers = "moteur.py", ["fiche=" + fiche], {n: e for n, e in fichiers.items() if n in ("moteur.py", "atelier.py", fiche)}
    else:
        script, args, fichiers = gag + ".py", [], {n: e for n, e in fichiers.items() if not n.startswith("fiches/")}
    with open(os.path.join(ICI, "kaggle_gag", "tache.py"), encoding="utf-8") as f:
        tache = f.read()
    ident = hashlib.sha256(json.dumps([tache, sorted(fichiers.items()), gag, largeur, images]).encode()).hexdigest()[:16]
    video = f"rendus/gags/{gag}_{largeur}{'' if images == 'tout' else '_essai'}.mp4"
    moi, nom = os.environ["KAGGLE_USERNAME"].strip(), "hermes-gag-" + gag.replace("_", "-")
    c, etat = commande("kaggle", "kernels", "status", f"{moi}/{nom}")
    bas, r = etat.lower(), {}
    if c == 0 and ("running" in bas or "queued" in bas):
        note(f"Gag {gag}", True, "calcul en cours sur Kaggle, relancer plus tard pour lire le resultat")
        return 0
    if c == 0 and ("complete" in bas or "error" in bas):
        s = tempfile.mkdtemp()
        commande("kaggle", "kernels", "output", f"{moi}/{nom}", "-p", s, limite=300)
        p = os.path.join(s, "resultat.json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                r = json.load(f)
    if r.get("id") == ident:
        if "erreur" not in r:
            note(f"Gag {gag}", True, f"video prete sur R2 : {video} ; {r['images']} images, {r['secondes_par_image']} s par image et par carte, {r['minutes']} min en tout")
            return 0
        if os.environ.get("RELANCER", "") != "true":
            note(f"Gag {gag}", False, "panne : " + " ".join(r["erreur"].replace("|", "/").split()) + " ; cocher Relancer pour recommencer")
            return 1
    ordre = {"id": ident, "gag": gag, "script": script, "args": args, "largeur": largeur, "echantillons": 32 if largeur == "1080" else 24, "images": images, "heures_max": 3,
             "entrees": {n: c3.generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": "gags/" + n}, ExpiresIn=86400) for n in fichiers},
             "depot": c3.generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": video}, ExpiresIn=86400)}
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "tache.py"), "w", encoding="utf-8") as f:
        f.write(tache.replace("__ORDRE__", json.dumps(ordre)))
    with open(os.path.join(d, "kernel-metadata.json"), "w") as f:
        json.dump({"id": f"{moi}/{nom}", "title": nom, "code_file": "tache.py", "language": "python", "kernel_type": "script", "is_private": "true",
                   "enable_gpu": "true", "enable_internet": "true", "machine_shape": "NvidiaTeslaT4", "dataset_sources": [], "competition_sources": [], "kernel_sources": []}, f)
    c, t = commande("kaggle", "kernels", "push", "-p", d)
    ok = not c and "error" not in t.lower()
    note(f"Gag {gag}", ok, "calcul envoye a Kaggle, relancer plus tard pour lire le resultat" if ok else "envoi refuse : " + " ".join(t[-300:].split()))
    return 0 if ok else 1


if __name__ == "__main__":
    code = main()
    resume("Gag")
    sys.exit(code)

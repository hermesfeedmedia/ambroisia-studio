"""Verifie que GitHub sait parler a R2, Kaggle et Modal, puis lance un essai de Blender sur Kaggle.
python studio/connexions.py [--sans-kaggle-gpu]     N'affiche jamais une cle : le journal du depot est public."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

BUCKET = "ambroisia-studio"
ICI = os.path.dirname(os.path.abspath(__file__))
BILAN = []


def note(nom: str, ok: bool, detail: str = "") -> bool:
    BILAN.append((nom, ok, detail))
    print(("OK    " if ok else "ECHEC ") + nom + (" : " + detail if detail else ""), flush=True)
    return ok


def manque(*noms: str) -> list:
    return [n for n in noms if not os.environ.get(n, "").strip()]


def r2() -> None:
    m = manque("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    if m:
        note("R2", False, "secret absent : " + ", ".join(m))
        return
    import boto3
    try:
        c = boto3.client("s3", endpoint_url=f"https://{os.environ['CLOUDFLARE_ACCOUNT_ID'].strip()}.r2.cloudflarestorage.com", region_name="auto",
                         aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"].strip(), aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"].strip())
        cle, mot = f"_essai/{uuid.uuid4().hex}.txt", uuid.uuid4().hex.encode()
        c.put_object(Bucket=BUCKET, Key=cle, Body=mot)
        lu = c.get_object(Bucket=BUCKET, Key=cle)["Body"].read()
        c.delete_object(Bucket=BUCKET, Key=cle)
        note("R2", lu == mot, "ecriture, lecture et effacement")
    except Exception as e:
        note("R2", False, type(e).__name__ + " " + str(getattr(e, "response", {}).get("Error", {}).get("Code", "")))


def commande(*a: str, limite: int = 120) -> tuple:
    try:
        p = subprocess.run(a, capture_output=True, text=True, timeout=limite)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, type(e).__name__


def modal() -> None:
    m = manque("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
    if m:
        note("Modal", False, "secret absent : " + ", ".join(m))
        return
    c, _ = commande("modal", "app", "list", "--json")
    note("Modal", c == 0, "connexion" if c == 0 else "jeton refuse")


def kaggle(gpu: bool) -> None:
    m = manque("KAGGLE_USERNAME", "KAGGLE_API_TOKEN")
    if m:
        note("Kaggle", False, "secret absent : " + ", ".join(m))
        return
    c, t = commande("kaggle", "quota")
    if not note("Kaggle", c == 0, "connexion" if c == 0 else "jeton refuse"):
        return
    print(t, flush=True)
    if not gpu:
        return
    moi, nom = os.environ["KAGGLE_USERNAME"].strip(), "hermes-studio-essai"
    # GitHub n'attend jamais Kaggle (minutes comptees) : un premier lancement envoie l'essai, un second lit le resultat.
    c, etat = commande("kaggle", "kernels", "status", f"{moi}/{nom}")
    bas = etat.lower()
    if c == 0 and ("running" in bas or "queued" in bas):
        note("Blender sur Kaggle", True, "calcul en cours, relancer ce test dans quelques minutes pour lire le resultat")
        return
    s = os.path.join(os.getcwd(), "essai_kaggle")
    os.makedirs(s, exist_ok=True)
    r = {}
    if c == 0 and ("complete" in bas or "error" in bas):
        commande("kaggle", "kernels", "output", f"{moi}/{nom}", "-p", s, limite=300)
        for n in sorted(os.listdir(s)):
            if n.endswith(".log"):
                with open(os.path.join(s, n), encoding="utf-8", errors="replace") as f:
                    print(f.read()[-6000:], flush=True)
        p = os.path.join(s, "resultat.json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                r = json.load(f)
    source = os.path.join(ICI, "kaggle_essai", "essai.py")
    with open(source, encoding="utf-8") as f:
        version = int(re.search(r"^VERSION = (\d+)", f.read(), re.M).group(1))
    if r.get("version") == version and "erreur" not in r:
        note("Blender sur Kaggle", r["moteur"] != "processeur", f"{r['moteur']}, {len(r['cartes'])} carte(s) {', '.join(r['cartes'])}, {r['secondes']} s par image, installation {r['installation']} s")
        return
    # Pas encore de resultat pour cette version, ou une panne : on montre la panne et on renvoie l'essai.
    panne = " ".join(str(r.get("erreur", "")).replace("|", "/").split())
    d = tempfile.mkdtemp()
    shutil.copy(source, d)
    with open(os.path.join(d, "kernel-metadata.json"), "w") as f:
        json.dump({"id": f"{moi}/{nom}", "title": nom, "code_file": "essai.py", "language": "python", "kernel_type": "script", "is_private": "true",
                   "enable_gpu": "true", "enable_internet": "true", "machine_shape": "NvidiaTeslaT4", "dataset_sources": [], "competition_sources": [], "kernel_sources": []}, f)
    c, t = commande("kaggle", "kernels", "push", "-p", d)
    print(t, flush=True)
    if c or "error" in t.lower():
        note("Blender sur Kaggle", False, "envoi refuse : " + " ".join(t[-300:].split()))
    elif panne:
        note("Blender sur Kaggle", False, "panne : " + panne + " (essai renvoye)")
    else:
        note("Blender sur Kaggle", True, "essai envoye, relancer ce test dans une dizaine de minutes pour lire le resultat")


def resume(titre: str) -> None:
    p = os.environ.get("GITHUB_STEP_SUMMARY")
    if p:
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"## {titre}\n\n| Service | Etat | Detail |\n|---|---|---|\n" + "".join(f"| {n} | {'OK' if ok else 'ECHEC'} | {d} |\n" for n, ok, d in BILAN))


def main() -> int:
    r2()
    modal()
    kaggle("--sans-kaggle-gpu" not in sys.argv)
    resume("Connexions du studio")
    return 0 if all(ok for _, ok, _ in BILAN) else 1


if __name__ == "__main__":
    sys.exit(main())

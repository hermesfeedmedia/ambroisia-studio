"""Adaptateur de production. Une invocation suit un lot privé jusqu'au retour."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

from PIL import Image
import tache

ICI = Path(__file__).resolve().parent
sys.path.insert(0, str(next(p for p in ICI.parents if (p / "magasin_ligne.py").exists())))
import magasin_ligne as magasin
from connexions import BUCKET, commande

SOURCE = (ICI / "tache.py").read_text(encoding="utf8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def preparer(liste, lire, ranges):
    if not isinstance(liste, list) or not liste:
        raise ValueError("liste vide")
    lot = {}
    vus = set()
    for ligne in liste:
        x = magasin.completer(ligne)
        nom = x["id"]
        if not isinstance(nom, str) or nom in vus or x["genre"] != "objet":
            raise ValueError("doublon ou type")
        vus.add(nom)
        if nom in ranges:
            continue
        if x.get("droits_reference") != "interne" or not isinstance(x.get("source_reference"), str) or not x["source_reference"].strip():
            raise ValueError("reference sans provenance interne")
        image = lire("images/" + nom + ".jpg")
        with Image.open(io.BytesIO(image)) as im:
            if im.format != "JPEG" or max(im.size) > 8192:
                raise ValueError("image")
            im.load()
            tampon = io.BytesIO()
            im.thumbnail((1024, 1024))
            im.convert("RGB").save(tampon, "JPEG", quality=94)
        cle = sha(SOURCE.encode() + nom.encode() + image)
        lot[cle] = (x, tampon.getvalue())
        if len(lot) > magasin.PLAFOND:
            raise ValueError("scinder la liste avant envoi")
    return lot


def paquet(lot, compte, slug):
    images = {k: base64.b64encode(v[1]).decode() for k, v in lot.items()}
    script = SOURCE.replace("LOT = {}  # INJECTION", "LOT = " + repr(images))
    meta = dict(id=compte + "/" + slug, title=slug, code_file="tache.py", language="python",
                kernel_type="script", is_private=True, enable_gpu=True, enable_internet=True,
                machine_shape="NvidiaTeslaT4", dataset_sources=[], competition_sources=[], kernel_sources=[])
    return script, meta


def verifier(data, empreinte):
    if (sha(data) != empreinte or data[:8] != b"glTF\x02\x00\x00\x00"
            or int.from_bytes(data[8:12], "little") != len(data) or data[16:20] != b"JSON"):
        raise ValueError("GLB invalide")
    contenu = json.loads(data[20:20 + int.from_bytes(data[12:16], "little")])
    if not contenu.get("meshes") or any("uri" in d for k in ("buffers", "images") for d in contenu.get(k, [])):
        raise ValueError("maillage absent ou ressource externe")


VERROU = "verrous/kaggle.json"
TERMINAUX = {"COMPLETE", "ERROR", "CANCEL_ACKNOWLEDGED"}


def client_kaggle():
    from kaggle import api
    return api


def verifier_disponibilite(api, compte):
    jeton = None
    vus = set()
    while True:
        page = api.kernels_list_with_response(mine=True, page_size=100, page_token=jeton)
        if not isinstance(page.kernels, list):
            raise RuntimeError("inventaire Kaggle illisible")
        for t in page.kernels:
            if not t.ref.startswith(compte + "/"):
                raise RuntimeError("compte Kaggle inattendu")
            if api.kernels_status(t.ref).status.name not in TERMINAUX:
                raise RuntimeError("Kaggle occupe ou statut inconnu")
        jeton = page.next_page_token
        if not jeton:
            return
        if jeton in vus:
            raise RuntimeError("inventaire Kaggle incomplet")
        vus.add(jeton)


def reserver(c, ident):
    # M?me cl? et m?me protocole conditionnel que kaggle_scenes.
    import uuid
    try:
        actuel = c.get_object(Bucket=BUCKET, Key=VERROU)
    except c.exceptions.NoSuchKey:
        condition = {"IfNoneMatch": "*"}
    else:
        if json.loads(actuel["Body"].read()) != {"libre": True}:
            raise RuntimeError("reservation Kaggle active")
        condition = {"IfMatch": actuel["ETag"]}
    corps = json.dumps(dict(base=ident, tentative=uuid.uuid4().hex)).encode()
    return c.put_object(Bucket=BUCKET, Key=VERROU, Body=corps, **condition)["ETag"]


def liberer(c, tag):
    c.put_object(Bucket=BUCKET, Key=VERROU, Body=b'{"libre":true}', IfMatch=tag)


def kaggle(r, base, lot, dossier, relancer):
    etat = r.lire(base + "envoi.json", {})
    numero = etat.get("numero", 0)
    if etat.get("termine") and not relancer:
        raise RuntimeError("tentative terminee")
    nouveau = not numero or etat.get("termine")
    if nouveau:
        numero += 1
        etat = dict(numero=numero, cles=list(lot))
    slug = "hermes-trellis-" + sha((base + str(numero)).encode())[:16]
    ident = os.environ["KAGGLE_USERNAME"].strip() + "/" + slug
    trace = base + str(numero) + "/"
    if nouveau:
        script, meta = paquet(lot, ident.split("/")[0], slug)
        (dossier / "tache.py").write_text(script, encoding="utf8")
        (dossier / "kernel-metadata.json").write_text(json.dumps(meta))
        tag = reserver(r.c, ident)
        try:
            verifier_disponibilite(client_kaggle(), ident.split("/")[0])
        except Exception:
            liberer(r.c, tag)
            raise
        etat.update(verrou=tag, ident=ident)
        r.ecrire(base + "envoi.json", etat)
        code, msg = commande("kaggle", "kernels", "push", "-p", str(dossier))
        if code or "error" in msg.lower():
            r.ecrire(trace + "etat.json", {"phase": "envoi incertain", "code": code})
            raise RuntimeError("envoi incertain")
    if etat.get("ident") != ident:
        raise RuntimeError("compte ou ancien suivi a verifier")
    api = client_kaggle()
    for _ in range(90):
        phase = api.kernels_status(ident).status.name
        r.ecrire(trace + "etat.json", dict(phase=phase, heure=time.time()))
        if phase in TERMINAUX:
            break
        time.sleep(60)
    else:
        raise TimeoutError("reprendre le suivi")
    actuel = r.c.get_object(Bucket=BUCKET, Key=VERROU)
    if actuel["ETag"] == etat["verrou"]:
        liberer(r.c, etat["verrou"])
    retour = dossier / "retour"
    retour.mkdir()
    code, _ = commande("kaggle", "kernels", "output", ident, "-p", str(retour), limite=300)
    journal = retour / "journal.jsonl"
    lignes = journal.read_text().splitlines() if journal.exists() else []
    r.ecrire(trace + "journal.json", dict(phase=phase, code=code, lignes=lignes))
    if code and phase == "COMPLETE":
        raise RuntimeError("lecture interrompue")
    bilan = retour / "bilan.json"
    resultats = json.loads(bilan.read_bytes()) if bilan.exists() else {}
    r.ecrire(trace + "bilan.json", resultats)
    if resultats.get("modele") == tache.MODELE:
        for cle, (_, image) in lot.items():
            obj = resultats["objets"].get(cle, {})
            if obj.get("image") != sha(image):
                continue
            fichier = retour / (cle + ".glb")
            if not fichier.exists():
                continue
            data = fichier.read_bytes()
            try:
                verifier(data, obj["sha256"])
            except ValueError:
                continue
            r.c.upload_file(str(fichier), BUCKET, "magasin/trellis/" + cle + ".glb")
            r.ecrire("trellis/" + cle + ".json", obj)
    r.ecrire(base + "envoi.json", dict(etat, termine=True))


def ranger(r, dossier, x, cle, data, index, prefixe):
    nom = x["id"]
    brut = dossier / (nom + ".glb")
    brut.write_bytes(data)
    dos, fiche = magasin.alleger(str(dossier), x, str(brut))
    dos = Path(dos)
    magasin.regarder((dos / (nom + ".jpg")).read_bytes(), x,
                     "the finished 3D model seen from four sides on a grey background")
    fiche.update(origine="reference+trellis", source_reference=x["source_reference"],
                 modele=tache.MODELE, calcul=cle)
    (dos / (nom + ".json")).write_text(json.dumps(fiche), encoding="utf8")
    for ext in ("glb", "jpg", "json"):
        fichier = dos / (nom + "." + ext)
        r.c.upload_file(str(fichier), BUCKET, "magasin/" + prefixe + "objets/" + nom + "/" + fichier.name)
    index["objets"][nom] = {k: v for k, v in fiche.items() if k not in ("v", "fidelite", "secondes", "controle")}
    r.ecrire(prefixe + "objets/index.json", index)


def traiter(r, nom, dossier, relancer=False):
    def lire(cle):
        return r.c.get_object(Bucket=BUCKET, Key="magasin/" + cle)["Body"].read()

    base = "trellis/listes/" + nom + "/"
    bilan = {}
    phase = "preparation"
    try:
        prefixe = "essais/duo/" if nom == "duo" else ""
        index = r.lire(prefixe + "objets/index.json", {"v": 1, "objets": {}} if prefixe else None)
        liste = r.lire("listes/" + nom + ".json", None)
        if prefixe and sorted(x["id"] for x in liste) not in (["ordinateur", "percolateur"], ["jukebox"]):
            raise ValueError("duo reserve aux objets de qualification")
        lot = preparer(liste, lambda k: lire(prefixe + k), index["objets"])
        if not lot:
            return 0
        suivi = base + "suivi.json"
        actif = r.lire(suivi, {})
        outils = dossier / "outils"
        outils.mkdir()
        for k in r.liste("outils/"):
            if re.fullmatch(r"outils/[A-Za-z0-9_]+\.(py|json)", k):
                (dossier / k).write_bytes(lire(k))
        sys.path.insert(0, str(outils))
        for outil in ("fabriquer.py", "chaine.py", "mesures.py", "saisir.py", "style.json", "modeles.py", "quotas.json"):
            if not (outils / outil).is_file():
                raise FileNotFoundError(outil)
        manque = {}
        for cle, (x, image) in lot.items():
            if not r.lire("trellis/" + cle + ".json", None):
                phase = "reference"
                magasin.regarder(image, x, "the reference image of a single object")
                manque[cle] = (x, image)
        if actif.get("attente"):
            if not set(actif["cles"]).issubset(lot):
                raise ValueError("liste modifiee en cours de calcul")
            manque = {k: lot[k] for k in actif["cles"]}
        if manque:
            phase = "kaggle"
            envoi = dossier / "envoi"
            envoi.mkdir()
            chemin = "trellis/lots/" + sha("".join(sorted(manque)).encode()) + "/"
            if not actif.get("attente") and r.lire(chemin + "envoi.json", {}).get("termine") and not relancer:
                raise RuntimeError("tentative terminee")
            r.ecrire(suivi, dict(attente=True, cles=list(manque), chemin=chemin))
            if not (actif.get("attente") and r.lire(chemin + "envoi.json", {}).get("termine")):
                kaggle(r, chemin, manque, envoi, relancer)
            r.ecrire(suivi, dict(attente=False, cles=list(manque), chemin=chemin))
        bilan = {k: v for k, v in r.lire(base + "bilan.json", {}).items()
                 if k in index["objets"] and k in [x["id"] for x in liste]}
        for cle, (x, image) in lot.items():
            phase = "controle"
            recu = r.lire("trellis/" + cle + ".json", None)
            etat = dict(cle=cle, etat="absent")
            bilan[x["id"]] = etat
            if recu:
                data = lire("trellis/" + cle + ".glb")
                verifier(data, recu["sha256"])
                try:
                    # l'image de reference, a cote : couleurs et nettete comparees a elle
                    (dossier / "images").mkdir(exist_ok=True)
                    (dossier / "images" / (x["id"] + ".jpg")).write_bytes(image)
                    ranger(r, dossier, x, cle, data, index, prefixe)
                    etat.update(etat="range", secondes=recu["secondes"])
                except magasin.Refus as exc:
                    etat.update(etat="refus", motif=str(exc))
            r.ecrire(base + "bilan.json", bilan)
        if any(v["etat"] != "range" for v in bilan.values()):
            return 2
        return 0
    except Exception as exc:
        r.ecrire(base + "panne.json", dict(phase=phase, erreur=type(exc).__name__, heure=time.time(), bilan=bilan))
        raise


if __name__ == "__main__":
    try:
        nom = os.environ["LISTE"]
        if not re.fullmatch("[a-z0-9_]{1,40}", nom):
            raise ValueError()
        reserve = magasin.Reserve(magasin.gag.client_r2())
        with tempfile.TemporaryDirectory() as d:
            sys.exit(traiter(reserve, nom, Path(d), os.getenv("RELANCER") == "true"))
    except Exception as exc:
        print("Panne TRELLIS", type(exc).__name__)
        sys.exit(1)

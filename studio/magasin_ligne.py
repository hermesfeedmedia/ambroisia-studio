"""Fabrique en ligne ce qui manque au magasin, sans personne : image (FLUX) -> regard (Gemini ou Groq) -> objet 3D (TRELLIS, Modal) -> allegement et controle (fabriquer.py) -> regard -> R2.
LISTE=cafe python studio/magasin_ligne.py
La liste est dans magasin/listes/<nom>.json sur R2 : [{"id","genre":"objet|toile","texte","hauteur","nature","place","role"}] ; nature, place et role sont facultatifs. LISTE=installer : range seulement les paquets deposes.
Rien de prive n'est affiche : le journal du depot est public. Un refus n'est pas une panne : l'element est ecarte, avec son motif dans magasin/refus.json."""
import base64
import datetime
import glob
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

import gag
from connexions import BUCKET, manque, note, resume

SUR_CARTE = "Acces Hugging Face OK"
PLAFOND = 3            # objets 3D calcules par lancement
PLAFOND_MOIS = 8      # par mois civil. Accord de LH du 24/12 : jamais au-dela des 30 $ gratuits de Modal, partages avec la voix. Au pire (30 min de H100) 8 calculs = 17 $, et la voix a pris 9 $ en decembre ; a relever quand le cout reel est mesure
ESSAIS = 2             # un seul nouvel essai pour la 3D
IMAGES = 5             # dessins tentes avant de renoncer : une image coute environ 60 unites sur 10 000 par jour
STYLE = {"objet": ". Single object, centered, full object visible, three-quarter front view, plain light grey background, soft even studio light, realistic materials, muted natural colours, smooth unmarked surfaces.",
         "toile": ". Wide establishing view, painted film backdrop, soft focus, eye-level horizon in the middle, warm natural colours, empty deserted scenery, plain bare walls."}
NATURES, PLACES, ROLES = ("siege", "table", "tenu", "porte", "vehicule", "lumiere", "decor"), ("sol", "sur", "mur", "plafond", "main", "corps", "pied"), ("heros", "meuble", "accessoire", "ornement")
DEFAUTS = ["texte", "logo_ou_marque", "personne_reelle_ou_personnage_connu", "humain", "plusieurs_objets", "objet_coupe", "mauvais_sujet", "piece_cassee"]
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ce_que_je_vois", "defauts"],
          "properties": {"ce_que_je_vois": {"type": "string"}, "defauts": {"type": "array", "items": {"type": "string", "enum": DEFAUTS}}}}


class Refus(Exception):
    """L'element ne convient pas. Un autre essai peut reussir."""


class SansImage(Refus):
    """Aucun dessin acceptable : inutile de passer a la 3D."""


class Arret(Exception):
    """Un service manque : inutile d'insister, et rien ne doit etre depense."""


class AvantCarte(Arret):
    """La 3D s'est arretee avant tout calcul : rien n'a ete depense."""


def peindre(texte: str) -> bytes:
    q = urllib.request.Request(f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CLOUDFLARE_ACCOUNT_ID'].strip()}/ai/run/@cf/black-forest-labs/flux-1-schnell",
                               json.dumps({"prompt": texte[:2000], "steps": 6}).encode(),      # Cloudflare refuse "seed" (vu le 24/12) : chaque image est differente
                               {"Authorization": "Bearer " + os.environ["CLOUDFLARE_AI_TOKEN"].strip(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=120) as r:
            return base64.b64decode(json.load(r)["result"]["image"])
    except urllib.error.HTTPError as e:
        try:                                      # le motif de Cloudflare : son numero et son texte, jamais une cle
            m = json.loads(e.read().decode("utf-8", "replace"))["errors"]
            m = [k for z in m for k in [z] + (z.get("error_chain") or [])]
            nums, motif = {int(k.get("code", 0)) for k in m}, " ; ".join(f"{k.get('code')} {k.get('message')}" for k in m)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            nums, motif = set(), "motif illisible"
        for c in ("CLOUDFLARE_AI_TOKEN", "CLOUDFLARE_ACCOUNT_ID"):
            motif = motif.replace(os.environ[c].strip(), "***")
        cle = bool(nums & {6003, 6103, 6111, 7003, 9106, 9109, 10000, 10001})      # cle ou compte mal ecrit : un autre dessin n'y changera rien
        raise (Refus if e.code == 400 and not cle else Arret)(f"image refusee par Cloudflare (code {e.code}) : " + re.sub(r"[^\w .,;:'()*-]", " ", motif)[:200]) from None
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Arret(f"image : {type(e).__name__}") from None


def regarder(image: bytes, x: dict, quoi: str) -> None:
    """Un modele gratuit regarde. Sans regard disponible, on s'arrete : personne n'aurait verifie les logos (D-002)."""
    import modeles
    q = (f"You check one picture for a film prop store. Requested: \"{x['texte']}\". The picture shows {quoi}.\n"
         "List only the defects you are sure to see, from the closed list; an empty list means the picture is good. "
         "texte: readable letters or numbers. logo_ou_marque: a real brand sign or logo. personne_reelle_ou_personnage_connu: a real person or a known fictional character. "
         + ("humain: any person. plusieurs_objets: more than the one requested object. objet_coupe: the object is cut by the frame. mauvais_sujet: not what was requested. piece_cassee: floating, melted or missing part."
            if x["genre"] == "objet" else "humain: any person. mauvais_sujet: not what was requested. Do not use the other words: this is a landscape."))
    try:
        r = modeles.demander("consultant", q, [image], .1, SCHEMA, niveau="petit")
        d = [k for k in r["defauts"] if k in DEFAUTS]
    except (modeles.Panne, KeyError, TypeError, AttributeError) as e:
        raise Arret(f"aucun regard disponible ({type(e).__name__})") from None
    if d:
        e = Refus("vu sur l'image : " + ", ".join(d))
        e.vu = str(r.get("ce_que_je_vois", ""))[:300]
        raise e


def chronometrer(*a: str, limite: int = 2400) -> tuple:
    """Lance la commande et rend (code, texte, secondes de carte). trellis2_modal.py ecrit SUR_CARTE juste avant d'appeler la carte : le chrono part a cette ligne et s'arrete a la fin.
    C'est un peu plus que la facture (l'attente d'une carte libre est comprise), jamais moins. None : la carte n'a pas ete appelee."""
    L, depart = [], [None]
    try:
        p = subprocess.Popen(a, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", env=dict(os.environ, PYTHONUNBUFFERED="1"))
    except OSError as e:
        return 1, type(e).__name__, None

    def ecouter():
        for z in p.stdout:
            L.append(z)
            if SUR_CARTE in z and depart[0] is None:
                depart[0] = time.time()

    f = threading.Thread(target=ecouter, daemon=True)
    f.start()
    try:
        c = p.wait(timeout=limite)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        c = -9
        L.append("\nTimeoutError: delai depasse")
    fin = time.time()
    f.join(5)
    return c, "".join(L).strip(), None if depart[0] is None else round(max(0., fin - depart[0]), 1)


def sculpter(d: str, image: str, glb: str, graine: int) -> tuple:
    """Rend (secondes de carte chronometrees, details ecrits par TRELLIS). En cas d'echec, l'erreur porte les secondes deja prises."""
    with open(image, "rb") as f:                   # une photo de regarder/ ne devient jamais un objet (D-038). La marque est dans le fichier, le nom n'y change rien
        if b"PRIVE-REGARDER" in f.read():
            raise Refus("photo privee, pour regarder seulement")
    if os.path.exists(glb):
        os.rename(glb, glb + ".vieux")
    c, t, carte = chronometrer("modal", "run", os.path.join(d, "trellis2_modal.py"), "--image", image, "--out", glb, "--resolution", "1024", "--faces", "200000", "--texture", "2048", "--seed", str(graine), limite=2400)
    if c or not os.path.exists(glb):
        # Sans la ligne SUR_CARTE, rien n'a tourne ; sauf si le programme a ete coupe (code negatif) : dans le doute, il compte.
        propre = [z for z in t.splitlines() if "Arret avant GPU" in z or "Error" in z or "ECHEC" in z]
        e = (AvantCarte if carte is None and c >= 0 else Arret)("TRELLIS : " + (re.sub(r"[^\w .,:'()-]", " ", propre[-1])[:160] if propre else f"code {c}"))
        e.secondes = carte or 0.
        raise e
    try:
        with open(glb[:-4] + ".json", encoding="utf-8") as f:
            m = json.load(f)
        return carte if carte is not None else float(m.get("seconds", 0)), {k: m[k] for k in ("seconds", "chargement", "gpu") if k in m}
    except (OSError, ValueError, TypeError):
        return carte or 0., {}


def alleger(d: str, x: dict, glb: str) -> tuple:
    """Passe le modele dans la chaine du magasin, dans un autre processus. Rend (dossier de l'objet, fiche)."""
    dem, sortie = os.path.join(d, "demande.json"), os.path.join(d, "sortie")
    y = {k: x[k] for k in ("id", "nature", "place", "role", "hauteur")}
    y.update(nom_en=x["texte"][:120], mots_en=x["mots_en"], source=glb, origine="flux+trellis", licence="interne", cap_a_verifier=True, **({"feuillage": True} if x.get("feuillage") else {}))
    im = os.path.join(d, "images", x["id"] + ".jpg")  # posee par l'appelant : sert seulement a juger les couleurs
    if os.path.exists(im):
        y["image"] = im
    with open(dem, "w", encoding="utf-8") as f:
        json.dump({"objets": [y]}, f)
    p = subprocess.run([sys.executable, os.path.join(d, "outils", "fabriquer.py"), "--demandes", dem, "--sortie", sortie, "--refaire", x["id"]], capture_output=True, text=True, errors="replace")
    f = os.path.join(sortie, x["id"], x["id"] + ".json")
    if p.returncode == 1 or not os.path.exists(f):
        z = [k for k in p.stdout.splitlines() if k.startswith("PANNE")]
        raise Refus("chaine : " + (re.sub(r"[^\w .,:'()-]", " ", z[-1])[:160] if z else "panne"))
    with open(f, encoding="utf-8") as h:
        fiche = json.load(h)
    if fiche["controle"]["verdict"] != "accepte":
        raise Refus("controle : " + ", ".join(fiche["controle"]["motifs"]))
    return os.path.dirname(f), fiche


# ------------------------------------------------------------------ ce qui est range sur R2
class Reserve:
    def __init__(s, c3):
        s.c = c3

    def lire(s, cle, defaut):
        try:
            return json.loads(s.c.get_object(Bucket=BUCKET, Key="magasin/" + cle)["Body"].read())
        except Exception as e:
            if type(e).__name__ in ("NoSuchKey", "ClientError") and ("NoSuchKey" in str(e) or "404" in str(e) or type(e).__name__ == "NoSuchKey"):
                return defaut
            raise Arret(f"lecture de R2 : {type(e).__name__}") from None       # ne jamais prendre une panne pour un fichier absent : l'index serait efface

    def ecrire(s, cle, v):
        s.c.put_object(Bucket=BUCKET, Key="magasin/" + cle, Body=json.dumps(v, ensure_ascii=False, indent=1).encode())

    def liste(s, prefixe=""):
        L, k = [], {}
        while True:
            r = s.c.list_objects_v2(Bucket=BUCKET, Prefix="magasin/" + prefixe, **k)
            L += [(o["Key"][8:], o["ETag"]) for o in r.get("Contents", [])]
            if not r.get("IsTruncated"):
                return dict(L)
            k = {"ContinuationToken": r["NextContinuationToken"]}

    def installer(s) -> int:
        """Un paquet .zip depose dans magasin/paquets/ est range une seule fois : magasin_*.zip dans objets/, outils_*.zip dans outils/."""
        faits, n = s.lire("paquets/faits.json", {}), 0
        for cle, tag in s.liste("paquets/").items():
            nom = os.path.basename(cle)
            m = re.fullmatch(r"(magasin|outils)_[a-z0-9]+\.zip", nom)
            if not m or faits.get(nom) == tag:
                continue
            z = zipfile.ZipFile(io.BytesIO(s.c.get_object(Bucket=BUCKET, Key="magasin/" + cle)["Body"].read()))
            for f in z.namelist():
                if f.endswith("/") or f == "index.json" or not re.fullmatch(r"[A-Za-z0-9_./]{1,120}", f) or ".." in f:
                    continue
                s.c.put_object(Bucket=BUCKET, Key=f"magasin/{'objets' if m[1] == 'magasin' else 'outils'}/{f}", Body=z.read(f))
                n += 1
            if m[1] == "magasin":
                i = s.lire("objets/index.json", {"v": 1, "objets": {}})
                i["objets"].update(json.loads(z.read("index.json"))["objets"])
                s.ecrire("objets/index.json", i)
            faits[nom] = tag
            s.ecrire("paquets/faits.json", faits)
        return n


def completer(x: dict) -> dict:
    """Verifie une ligne de la liste et devine ce qui manque. Rien n'est calcule pour une ligne mal ecrite."""
    x = dict(x)
    if not re.fullmatch(r"[a-z0-9_]{1,40}", str(x.get("id", ""))) or x.get("genre", "objet") not in STYLE or not isinstance(x.get("texte"), str) or not 3 <= len(x["texte"]) <= 400:
        raise Refus("fiche mal ecrite")
    x.setdefault("genre", "objet")
    if x["genre"] == "toile":
        return x
    h = x.get("hauteur")
    if not isinstance(h, (int, float)) or isinstance(h, bool) or not .01 <= h <= 8:
        raise Refus("hauteur absente ou impossible")
    x.setdefault("nature", "decor")
    x.setdefault("place", "main" if x["nature"] == "tenu" else "sol" if h > .65 or x["nature"] in ("siege", "table", "vehicule") else "sur")
    x.setdefault("role", "heros" if h > 1.4 else "meuble" if h > .3 else "accessoire")
    if x["nature"] not in NATURES or x["place"] not in PLACES or x["role"] not in ROLES:
        raise Refus("nature, place ou role inconnu")
    x["mots_en"] = [m for m in dict.fromkeys(re.findall("[a-z]{3,}", x["texte"].lower())) if m not in ("the", "with", "and", "for", "from", "old")][:8]
    return x


def dessiner(x: dict, r: Reserve) -> tuple:
    """Dessine jusqu'a une image acceptee. Les refusees restent sur R2 (magasin/images_refusees/), pour voir qui se trompe : le peintre ou le regard."""
    vus, dernier = [], None
    for k in range(1, IMAGES + 1):
        im = peindre(x["texte"] + STYLE[x["genre"]])
        try:
            regarder(im, x, "the freshly painted reference image")
            return im, k
        except Refus as e:
            dernier = e
            vus.append({"image": k, "motif": str(e), "vu": getattr(e, "vu", "")})
            r.c.put_object(Bucket=BUCKET, Key=f"magasin/images_refusees/{x['id']}_{k}.jpg", Body=im)
            r.ecrire(f"images_refusees/{x['id']}.json", vus)
    raise SansImage(f"{IMAGES} images refusees, la derniere : {dernier}")


def images_seules(L: list, r: Reserve) -> int:
    """Liste nommee images_... : dessine et fait regarder les images de reference, puis s'arrete. Ni carte graphique ni Modal. Elles vont dans magasin/images/, d'ou part la 3D sur Kaggle."""
    la, pannes = set(r.liste("images/")), 0
    for i, x in enumerate(L):
        qui = f"Image {i + 1}"
        try:
            x = completer(x) if isinstance(x, dict) else completer({})
            if x["genre"] != "objet":
                raise Refus("cette liste ne sert qu'aux objets")
            if f"images/{x['id']}.jpg" in la:
                note(qui, True, "deja dessinee")
                continue
            im, k = dessiner(x, r)
            r.c.put_object(Bucket=BUCKET, Key=f"magasin/images/{x['id']}.jpg", Body=im)
            note(qui, True, f"acceptee, essai {k}")
        except Refus as e:
            note(qui, True, f"ecartee : {e}")
        except Arret as e:
            pannes += 1
            note(qui, False, str(e))
        except Exception as e:                    # une surprise sur une image n'emporte pas les autres
            pannes += 1
            note(qui, False, type(e).__name__)
    return 1 if pannes else 0


def compter(compte: dict, qui: str, secondes: float, fin: str, details: dict) -> None:
    """Le total du mois, et une ligne par calcul : c'est elle qui dira le vrai cout, avec la carte employee."""
    compte["secondes"] = round(compte.get("secondes", 0.) + secondes, 1)
    compte.setdefault("calculs", []).append({"id": qui, "le": f"{datetime.datetime.now():%Y-%m-%d %H:%M}", "secondes": round(secondes, 1), "fin": fin, **({"trellis": details} if details else {})})


def fabriquer(x: dict, d: str, r: Reserve, compte: dict, etat: dict) -> str:
    """Un element, deux essais au plus. Rend ce qui a ete fait ; leve Refus ou Arret."""
    base = int(hashlib.sha256(x["id"].encode()).hexdigest()[:6], 16)
    dernier = None
    for essai in range(ESSAIS):
        try:
            t0, graine = time.time(), base + 101 * essai
            im, k = dessiner(x, r)
            p = os.path.join(d, x["id"] + ".jpg")
            with open(p, "wb") as f:
                f.write(im)
            if x["genre"] == "toile":
                r.c.upload_file(p, BUCKET, f"magasin/toiles/{x['id']}.jpg")
                r.ecrire(f"toiles/{x['id']}.json", {"id": x["id"], "nom_en": x["texte"]})
                return f"toile rangee, image {k}, {time.time() - t0:.0f} s"
            r.c.upload_file(p, BUCKET, f"magasin/images/{x['id']}.jpg")
            if etat["faits"] >= PLAFOND:
                raise Arret("image faite ; objet 3D au prochain lancement (plafond du lancement atteint)")
            if compte["objets"] >= PLAFOND_MOIS:
                raise Arret(f"plafond du mois atteint ({PLAFOND_MOIS} objets)")
            etat["faits"] += 1
            compte["objets"] += 1
            r.ecrire("depenses.json", etat["depenses"])       # compte avant de lancer : une panne ne doit pas cacher une depense
            g = os.path.join(d, x["id"] + ".glb")
            try:
                s, details = sculpter(d, p, g, graine)
            except AvantCarte:                                # rien n'a tourne : l'objet ne compte ni dans le lancement ni dans le mois
                etat["faits"] -= 1
                compte["objets"] -= 1
                r.ecrire("depenses.json", etat["depenses"])
                raise
            except Arret as e:                                # panne sur la carte : le temps pris est ecrit, meme sans objet
                compter(compte, x["id"], getattr(e, "secondes", 0.), "panne", {})
                r.ecrire("depenses.json", etat["depenses"])
                raise
            compter(compte, x["id"], s, "calcule", details)
            r.ecrire("depenses.json", etat["depenses"])
            dos, fiche = alleger(d, x, g)
            with open(os.path.join(dos, x["id"] + ".jpg"), "rb") as f:
                regarder(f.read(), x, "the finished 3D model, the same single object seen from four sides, on a grey background")
            for e in ("glb", "jpg", "json"):
                r.c.upload_file(os.path.join(dos, f"{x['id']}.{e}"), BUCKET, f"magasin/objets/{x['id']}/{x['id']}.{e}")
            i = r.lire("objets/index.json", {"v": 1, "objets": {}})
            i["objets"][x["id"]] = {k: v for k, v in fiche.items() if k not in ("v", "fidelite", "secondes", "controle")}
            r.ecrire("objets/index.json", i)
            return f"objet range, essai {essai + 1}, image {k}, {s:.0f} s de carte, {(time.time() - t0) / 60:.1f} min en tout, {fiche['triangles']} triangles, {fiche['octets'] / 1e6:.1f} Mo"
        except SansImage:
            raise
        except Refus as e:
            dernier = e
    raise dernier


def main() -> int:
    nom = os.environ.get("LISTE", "").strip()
    if not re.fullmatch(r"[a-z0-9_]{1,40}", nom):
        note("Magasin", False, "nom de liste non reconnu")
        return 1
    m = manque("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", *(() if nom == "installer" else ("CLOUDFLARE_AI_TOKEN",) if nom.startswith("images_") else ("CLOUDFLARE_AI_TOKEN", "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")))
    if nom != "installer" and len(manque("GEMINI_API_KEY", "GROQ_API_KEY")) == 2:
        m.append("GEMINI_API_KEY ou GROQ_API_KEY")
    if m:
        note("Secrets", False, "absents : " + ", ".join(m))
        return 1
    r, d = Reserve(gag.client_r2()), tempfile.mkdtemp()
    try:
        n = r.installer()
        if n or nom == "installer":
            note("Paquets", True, f"{n} fichiers ranges ; {len(r.lire('objets/index.json', {'objets': {}})['objets'])} objets au magasin")
        if nom == "installer":
            return 0
        L = r.lire(f"listes/{nom}.json", None)
        if not isinstance(L, list):
            note("Magasin", False, f"magasin/listes/{nom}.json absent de R2 ou mal ecrit")
            return 1
        os.makedirs(os.path.join(d, "outils"))
        la = r.liste()
        for k in la:
            if re.fullmatch(r"outils/[A-Za-z0-9_]+\.(py|json)", k):
                r.c.download_file(BUCKET, "magasin/" + k, os.path.join(d, k))
        absents = [f for f in ("fabriquer.py", "chaine.py", "mesures.py", "saisir.py", "style.json", "modeles.py", "quotas.json") if not os.path.exists(os.path.join(d, "outils", f))]
        if absents or "trellis2_modal.py" not in la:
            note("Magasin", False, "outils absents de R2 : " + ", ".join(absents + ([] if "trellis2_modal.py" in la else ["trellis2_modal.py"])))
            return 1
        r.c.download_file(BUCKET, "magasin/trellis2_modal.py", os.path.join(d, "trellis2_modal.py"))
        sys.path.insert(0, os.path.join(d, "outils"))
        if nom.startswith("images_"):
            return images_seules(L, r)
        dep = r.lire("depenses.json", {})
        refus = r.lire("refus.json", {})
    except Arret as e:
        note("Magasin", False, str(e))
        return 1
    compte = dep.setdefault(f"{datetime.date.today():%Y-%m}", {"objets": 0, "secondes": 0.})
    etat = {"faits": 0, "depenses": dep}
    pannes = 0
    for i, x in enumerate(L):
        qui = f"Element {i + 1}"
        try:
            x = completer(x) if isinstance(x, dict) else completer({})
            if (f"toiles/{x['id']}.jpg" if x["genre"] == "toile" else f"objets/{x['id']}/{x['id']}.glb") in la:
                note(qui, True, "deja au magasin")
                continue
            note(qui, True, fabriquer(x, d, r, compte, etat))
            refus.pop(x["id"], None)
        except Refus as e:
            note(qui, True, f"ecarte : {e}")
            refus[str(x.get("id", f"ligne_{i + 1}")) if isinstance(x, dict) else f"ligne_{i + 1}"] = {"motif": str(e), "le": f"{datetime.date.today()}"}
        except Arret as e:
            attendu = "plafond" in str(e)
            pannes += not attendu
            note(qui, attendu, str(e))
        except Exception as e:                    # une surprise sur un element n'emporte pas les autres
            pannes += 1
            note(qui, False, type(e).__name__)
    r.ecrire("refus.json", refus)
    note("Depense du mois", True, f"{compte['objets']} objets 3D sur {PLAFOND_MOIS}, {compte['secondes'] / 60:.1f} min de carte")
    return 1 if pannes else 0


if __name__ == "__main__":
    code = main()
    resume("Magasin")
    sys.exit(code)

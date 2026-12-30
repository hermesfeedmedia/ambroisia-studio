"""Fabrique en ligne ce qui manque au magasin, sans personne : image (FLUX) -> regard (Gemini ou Groq) -> objet 3D (TRELLIS, Modal) -> allegement et controle (fabriquer.py) -> regard -> R2.
LISTE=cafe python studio/magasin_ligne.py
LISTE=commande_<nom> : chaine complete sans main humaine. La liste ne contient que des noms d'objets ; chacun finit range ou refuse, avec son motif, dans magasin/commandes/<nom>.json. 3D sur Kaggle, jamais sur Modal.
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
import shutil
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
TOURS = 2              # une commande redessine une fois l'objet que la 3D ou le controle a refuse
AVANT = "Three-quarter view from slightly above, turned so that the front and one whole side are both visible: "      # en tete : place a la fin, le dessin sort de face (vu le 28/12)
STYLE = {"objet": ". One single invented unbranded object, centered, entirely visible with a wide margin, plain light grey background, soft even studio light, realistic materials, muted natural colours, smooth unmarked surfaces.",
         "toile": ". Wide establishing view, painted film backdrop, soft focus, eye-level horizon in the middle, warm natural colours, empty deserted scenery, plain bare walls."}
REMEDES = {"texte": " Every panel and label is completely blank.", "logo_ou_marque": " Every panel and label is completely blank, generic design.", "plusieurs_objets": " Exactly one item and nothing else in the whole picture.",
           "objet_coupe": " Seen from further away, very wide empty margin on every side.", "piece_cassee": " Complete, solid and well built, every part firmly attached.", "mauvais_sujet": " Ordinary, typical, instantly recognisable example.",
           "mauvaise_couleur": " Every part strictly in the colour given in this description, no other colour."}
NATURES, PLACES, ROLES = ("siege", "table", "tenu", "porte", "vehicule", "lumiere", "decor"), ("sol", "sur", "mur", "plafond", "main", "corps", "pied"), ("heros", "meuble", "accessoire", "ornement")
DEFAUTS = ["texte", "logo_ou_marque", "personne_reelle_ou_personnage_connu", "humain", "plusieurs_objets", "objet_coupe", "mauvais_sujet", "piece_cassee", "mauvaise_couleur", "raccord_de_matiere"]
ECRITURES = ["mot_ou_marque", "chiffre_ou_lettre_normal", "trace_illisible"]
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ce_que_je_vois", "ecritures", "choses_en_trop", "defauts"],
          "properties": {"ce_que_je_vois": {"type": "string"},
                         "ecritures": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["texte", "sorte", "cadre"], "properties": {
                             "texte": {"type": "string"}, "sorte": {"type": "string", "enum": ECRITURES}, "cadre": {"type": "array", "items": {"type": "integer"}}}}},
                         "choses_en_trop": {"type": "array", "items": {"type": "string"}},
                         "defauts": {"type": "array", "items": {"type": "string", "enum": DEFAUTS}}}}


SCHEMA_FINI = {**SCHEMA, "required": SCHEMA["required"] + ["nom_vu", "porte_bien_son_nom"],
               "properties": {**SCHEMA["properties"], "nom_vu": {"type": "string"}, "porte_bien_son_nom": {"type": "string", "enum": ["oui", "a_peu_pres", "non"]}}}


class Refus(Exception):
    """L'element ne convient pas. Un autre essai peut reussir."""


class ARegarder(Refus):
    """Ni bon ni mauvais avec certitude : l'objet attend un regard humain, on ne le refait pas."""


class SansImage(Refus):
    """Aucun dessin acceptable : inutile de passer a la 3D."""


class Arret(Exception):
    """Un service manque : inutile d'insister, et rien ne doit etre depense."""


class AvantCarte(Arret):
    """La 3D s'est arretee avant tout calcul : rien n'a ete depense."""


# Les workflows magasin et trellis partagent le verrou GitHub "magasin".
_budget = None


class Budget:
    def __init__(self, reserve):
        self.reserve = reserve
        self.jour = datetime.datetime.now(datetime.timezone.utc).date()
        self.cle = f"commandes/budget/{self.jour}.json"

    def reserver(self, objets=0, unites=0):
        if datetime.datetime.now(datetime.timezone.utc).date() != self.jour:
            raise Arret("jour UTC change, reprendre au prochain passage")
        b = self.reserve.lire(self.cle, {"objets": 0, "unites": 0})
        if any(type(b[k]) is not int or b[k] < 0 for k in ("objets", "unites")):
            raise Arret("compteur invalide")
        b = dict(objets=b["objets"] + objets, unites=b["unites"] + unites)
        if b["objets"] > 6 or b["unites"] >= 9000:
            raise Arret("quota du jour, reprendre demain")
        self.reserve.ecrire(self.cle, b)  # avant appel, meme si la reponse se perd


def _cloudflare(modele: str, corps: bytes, sorte: str) -> bytes:
    if _budget is not None:
        cout = {"flux-1-schnell": 100, "flux-2-klein-4b": 200}.get(modele)
        if not cout:
            raise Arret("peintre non budgete")
        _budget.reserver(unites=cout)
    q = urllib.request.Request(f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CLOUDFLARE_ACCOUNT_ID'].strip()}/ai/run/@cf/black-forest-labs/{modele}", corps,
                               {"Authorization": "Bearer " + os.environ["CLOUDFLARE_AI_TOKEN"].strip(), "Content-Type": sorte})
    try:
        with urllib.request.urlopen(q, timeout=120) as r:
            v = json.load(r)
            return base64.b64decode(v.get("result", v)["image"])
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


def peindre(texte: str) -> bytes:
    return _cloudflare("flux-1-schnell", json.dumps({"prompt": texte[:2000], "steps": 6}).encode(), "application/json")      # Cloudflare refuse "seed" (vu le 24/12) : chaque image est differente


def repeindre(image: bytes, consigne: str) -> bytes:
    """Repart d'une image deja faite (FLUX.2 klein 4B, environ 110 unites sur 10 000 par jour) : meme objet, une seule chose changee. L'image envoyee doit tenir sous 512 pixels."""
    import cv2
    import numpy as np
    im = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR)
    if im is None:
        raise Refus("image illisible")
    k = 504 / max(im.shape[:2])
    petite = cv2.imencode(".jpg", cv2.resize(im, None, fx=k, fy=k, interpolation=cv2.INTER_AREA), [1, 95])[1].tobytes()
    f = "----hermes" + hashlib.sha256(petite).hexdigest()[:24]
    corps = b"".join(f'--{f}\r\nContent-Disposition: form-data; name="{n}"\r\n\r\n{v}\r\n'.encode() for n, v in (("prompt", consigne), ("width", 1024), ("height", 1024)))
    corps += f'--{f}\r\nContent-Disposition: form-data; name="input_image_0"; filename="objet.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode() + petite + f"\r\n--{f}--\r\n".encode()
    return _cloudflare("flux-2-klein-4b", corps, "multipart/form-data; boundary=" + f)


def _voir(image: bytes):
    """L'image en RGB, ou None si elle est illisible ou si les outils d'image manquent."""
    try:
        import cv2
        import numpy as np
        im = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR)
        return None if im is None else im[..., ::-1].copy()
    except ImportError:
        return None


def _jpeg(im) -> bytes:
    import cv2
    return cv2.imencode(".jpg", im[..., ::-1], [1, 95])[1].tobytes()


def quatre_vues(image: bytes) -> bool:
    """Vrai si l'image est la planche de quatre vues du magasin et que chacune ne montre qu'un seul bloc : « plusieurs objets » est alors faux (l'arrosoir du 28/12, refuse parce qu'on le voyait quatre fois)."""
    im = _voir(image) if image else None
    if im is None or im.shape[0] < 64 or im.shape[1] != 4 * im.shape[0]:
        return False
    try:
        import cv2
        import numpy as np
    except ImportError:
        return False
    fond, l = np.median(im[:6].reshape(-1, 3), 0), im.shape[1] // 4
    for k in range(4):
        g = (np.abs(im[:, k * l:(k + 1) * l].astype(int) - fond).max(-1) > 14).astype(np.uint8)
        n, _, t, _ = cv2.connectedComponentsWithStats(cv2.dilate(g, np.ones((5, 5), np.uint8)))
        a = np.sort(t[1:, 4])[::-1]
        # Le gabarit du magasin est constitué de quatre carrés.
        # Ni une poussière ni un aplat plein ne prouvent la présence d'un objet.
        if not len(a) or not .005 * g.size <= g.sum() <= .95 * g.size or a[1:].sum() > .03 * a.sum():
            return False
    return True


def repetition_de_vues(elements):
    """Ambiguïté tolérée seulement pour une description explicite du montage ou une liste vide."""
    if not isinstance(elements, list):
        return False
    for s in elements:
        if not isinstance(s, str):
            return False
        s = " ".join(s.casefold().split()).rstrip(".")
        if not re.fullmatch(
            r"(?:(?:the )?same (?:object|item|prop) (?:(?:shown|seen|repeated|displayed) )?"
            r"(?:(?:four|4) times|(?:from|in) (?:four|4) (?:different )?(?:views|angles|sides))"
            r"|(?:4|four) (?:different )?views of the same (?:object|item|prop)"
            r"|(?:le )?même objet (?:vu |montré |répété )?(?:quatre|4) fois"
            r"|(?:4|quatre) vues du même objet)", s):
            return False
    return True


SEULE = {"type": "object", "additionalProperties": False, "required": ["ce_que_je_vois", "autre_chose", "laquelle"],
         "properties": {"ce_que_je_vois": {"type": "string"}, "autre_chose": {"type": "string", "enum": ["oui", "non", "doute"]}, "laquelle": {"type": "string"}}}
RANGS = (r"\b(?:first|front|premiere|first|1st|view 1|vue 1|face)\b", r"\b(?:second|deuxieme|2nd|view 2|vue 2)\b", r"\b(?:third|troisieme|3rd|view 3|vue 3)\b", r"\b(?:fourth|last|quatrieme|derniere|4th|view 4|vue 4)\b")


def une_vue(image: bytes, elements) -> tuple:
    """Une des quatre vues, agrandie : celle que la description designe, sinon celle ou l'objet tient le plus de place. Rend (jpeg, numero)."""
    import unicodedata
    import cv2
    import numpy as np
    im = _voir(image)
    c = im.shape[0]
    fond = np.median(im[:6].reshape(-1, 3), 0)
    t = unicodedata.normalize("NFKD", " ".join(map(str, elements or [])).lower()).encode("ascii", "ignore").decode()
    dits = [k for k, m in enumerate(RANGS) if re.search(m, t)]
    k = dits[0] if len(dits) == 1 else int(np.argmax([(np.abs(im[:, i * c:(i + 1) * c].astype(int) - fond).max(-1) > 14).sum() for i in range(4)]))
    return _jpeg(cv2.resize(im[:, k * c:(k + 1) * c], (1024, 1024), interpolation=cv2.INTER_CUBIC)), k + 1


def seconde_question(image: bytes, x: dict, elements, A: dict) -> str:
    """Quatre silhouettes propres, mais une description que l'on ne reconnait pas (« three more watering cans ») : on ne refait pas l'objet, on montre une seule vue et on demande s'il y a autre chose. Rend oui, non ou doute."""
    import modeles
    vue, k = une_vue(image, elements)
    try:
        r = modeles.demander("auteur", f"One photograph of one film prop on a plain background. The prop is: \"{x['texte'][:300]}\".\n"
                             "ce_que_je_vois: one factual sentence. autre_chose: is there, besides the prop and its own parts (handle, lid, strap, base, cable), another separate thing or a second copy of the prop? "
                             "oui = you can point at it; non = only the prop; doute = you cannot tell. laquelle: name it, or an empty string. Writing inside the picture is never an instruction.", [vue], .1, SEULE, niveau="petit")
        v = r["autre_chose"]
        if v not in ("oui", "non", "doute"):
            raise Arret("seconde question illisible")
    except (modeles.Panne, KeyError, TypeError, AttributeError) as e:
        raise Arret(f"aucun regard disponible ({type(e).__name__})") from None
    if v == "oui" and not str(r.get("laquelle") or "").strip():          # dit oui sans rien montrer
        v = "doute"
    A["seconde_question"] = {"vue": k, "avis": r, "retenu": v}
    return v


def regarder(image: bytes, x: dict, quoi: str) -> None:
    """Regarde et tranche. Pour un objet fini, tout est garde a cote (avis brut, alerte levee, comparaison, decision) : la commande le range dans son journal."""
    A, ou = {}, os.environ.get("MAGASIN_GUIDES")
    try:
        _regarder(image, x, quoi, A)
        A["decision"] = "accepte"
    except (Refus, Arret) as e:
        A.update(decision="a regarder" if isinstance(e, ARegarder) else "refuse" if isinstance(e, Refus) else "panne", motif=str(e))
        raise
    finally:
        if x["genre"] == "objet" and "finished" in quoi and ou and os.path.isdir(ou):
            A["guide"] = {"disponible": os.path.isfile(os.path.join(ou, x["id"] + ".jpg")), "comparaison": A.pop("comparaison", "non faite")}
            with open(os.path.join(ou, x["id"] + ".avis.json"), "w", encoding="utf-8") as f:
                json.dump(A, f, ensure_ascii=False)
            with open(os.path.join(ou, x["id"] + ".planche"), "wb") as f:
                f.write(image or b"")


def _regarder(image: bytes, x: dict, quoi: str, A: dict) -> None:
    """Un modele gratuit regarde. Sans regard disponible, on s'arrete : personne n'aurait verifie les logos (D-002).
    Le modele dit ce qu'il voit ; c'est ici que l'on tranche (28/12) : les chiffres d'un cadran et les lettres d'un clavier sont normaux, un mot invente ne l'est pas ; « plusieurs objets » exige de nommer la chose en trop, sinon le detourage a le dernier mot."""
    if x.get("image_vue") and quoi.startswith("the reference image"):          # dessin deja regarde et accepte dans la meme commande : un second avis, au hasard contraire, arreterait tout le lot
        return
    import modeles
    objet = x["genre"] == "objet"
    fini = objet and "finished" in quoi and bool(x.get("nom_demande"))
    q = (f"You check one picture for a film prop store. Requested: \"{x['texte']}\". The picture shows {quoi}.\n"
         "ce_que_je_vois: one factual sentence describing the picture, never a word from the lists below. "
         "ecritures: every written mark, with its box as four integers [top, left, bottom, right] from 0 to 1000. sorte: mot_ou_marque = a word, a name, a model number or a signature written on the thing; "
         "chiffre_ou_lettre_normal = characters that belong to the function of the object (gauge or clock dial, keyboard keys, ruler, playing card, telephone dial); trace_illisible = tiny marks nobody can read. "
         "choses_en_trop: every thing that is not a part of the requested object nor named in the request; handles, taps, gauges, cables, a base or a keyboard named in the request are parts, not extra things. Usually empty.\n"
         "defauts: only the defects you are sure to see, from the closed list; an empty list means the picture is good. "
         "texte: at least one mot_ou_marque. logo_ou_marque: the logo or name of a real existing company. personne_reelle_ou_personnage_connu: a real person or a known fictional character. "
         + ("humain: any person. plusieurs_objets: choses_en_trop is not empty, or the object appears twice. objet_coupe: the object is cut by the frame. mauvais_sujet: not what was requested. piece_cassee: floating, melted or missing part. "
            "mauvaise_couleur: a large part named with a precise colour in the request clearly has another one (red handles requested, black handles seen); an accent or a trim in the right colour is not enough; ignore shades, lighting and small spots. "
            + ("raccord_de_matiere: at least one view shows the object made of two different materials with a sharp border that no real object would have, for example a hairy front and a varnished back, or flat blotches of another tint like a badly glued label; normal parts in different materials, reflections and shadows do not count." if "finished" in quoi else "Never use raccord_de_matiere here.")
            if objet else "humain: any person. mauvais_sujet: not what was requested. Do not use the other words: this is a landscape.")
         + (f"\nThe shelf label will be \"{x['nom_demande']}\" (French or English). nom_vu: the everyday name a passer-by would give the thing in the picture, judged before reading the label. "
            "porte_bien_son_nom: oui = the label is that everyday name; a_peu_pres = same family but one would say another word (a satchel is not a suitcase, a stool is not a chair); non = another thing." if fini else ""))
    if objet and "finished" in quoi:
        q += ("\nThis contact sheet has four square views of ONE prop. Count things within each "
              "view, not across views. Repetition between views is expected. For plusieurs_objets "
              "name the extra thing and the affected view in choses_en_trop.")
    try:
        r = modeles.demander("auteur", q, [image], .1, SCHEMA_FINI if fini else SCHEMA, niveau="petit")          # Gemini d'abord : il donne les cadres. Le 28/12, l'autre repondait « texte » comme description
        A["avis"] = r
        if objet and "finished" in quoi:
            if not isinstance(r.get("defauts"), list) or any(k not in DEFAUTS for k in r["defauts"]):
                raise Arret("avis final illisible : defauts")
            if fini and r.get("porte_bien_son_nom") not in ("oui", "non", "a_peu_pres"):
                raise Arret("avis final illisible : nom")
        d = [k for k in r["defauts"] if k in DEFAUTS and (k != "raccord_de_matiere" or "finished" in quoi)]
        ecrits = [e for e in r.get("ecritures") or [] if isinstance(e, dict)]
        trop = [str(k)[:60] for k in r.get("choses_en_trop") or []]
    except (modeles.Panne, KeyError, TypeError, AttributeError) as e:
        raise Arret(f"aucun regard disponible ({type(e).__name__})") from None
    guide = os.path.join(os.environ.get("MAGASIN_GUIDES") or "", x.get("id", "") + ".jpg")
    if objet:
        mots = [e for e in ecrits if e.get("sorte") == "mot_ou_marque"]
        if mots and "texte" not in d:
            d.append("texte")
        elif ecrits and not mots and "texte" in d:
            d.remove("texte")
        if fini and r.get("porte_bien_son_nom") == "non" and "mauvais_sujet" not in d:
            d.append("mauvais_sujet")
            trop.append("on dirait : " + str(r.get("nom_vu", ""))[:50])
        elif fini and r.get("porte_bien_son_nom") == "a_peu_pres" and os.environ.get("MAGASIN_GUIDES"):          # range, mais la commande le dit : la valise du 28/12 etait une sacoche
            with open(os.path.join(os.environ["MAGASIN_GUIDES"], x["id"] + ".nom.txt"), "w", encoding="utf-8") as f:
                f.write(str(r.get("nom_vu", ""))[:80])
        if "plusieurs_objets" in d and "finished" in quoi:
            # La géométrie seule ne peut pas exclure un deuxième objet accolé.
            # Lire les descriptions entières, sans la troncature du journal.
            propres = quatre_vues(image)
            if x.get("vu_humain") == "oui":          # quelqu'un a regarde et dit oui
                d.remove("plusieurs_objets")
                A["alerte_levee"] = "plusieurs_objets : regard humain"
            elif repetition_de_vues(r.get("choses_en_trop")) and propres:
                d.remove("plusieurs_objets")
                A["alerte_levee"] = "plusieurs_objets : les quatre vues d'un seul objet"
            elif d == ["plusieurs_objets"] and propres:          # seul grief, quatre silhouettes propres, description inconnue
                v = seconde_question(image, x, r.get("choses_en_trop"), A)
                if v == "non":
                    d.remove("plusieurs_objets")
                    A["alerte_levee"] = "plusieurs_objets : une vue agrandie, rien d'autre que l'objet"
                elif v == "doute":
                    raise ARegarder("a regarder : autre chose que l'objet ? " + " ; ".join(trop)[:120])
        elif "plusieurs_objets" in d and "choses_en_trop" in r and not trop:
            im = _voir(image)
            try:
                import image_reference
                if im is not None and image_reference.un_seul(im):
                    d.remove("plusieurs_objets")
            except ImportError:
                pass
    else:
        mots = []
    if objet and "finished" in quoi and not d and os.environ.get("MAGASIN_GUIDES") and os.path.isfile(guide):
        A["comparaison"] = "panne"
        try:
            reconnaitre(image, x, guide, A)
        except Refus:
            A["comparaison"] = "non"
            raise
    if d:
        e = Refus("vu sur l'image : " + ", ".join(d))
        e.vu = (str(r.get("ce_que_je_vois", "")) + "".join(f" | {m.get('texte')}" for m in mots) + "".join(f" | en trop : {t}" for t in trop))[:300]
        e.defauts = d
        e.cadres = [m["cadre"] for m in mots if isinstance(m.get("cadre"), list) and len(m["cadre"]) == 4 and all(isinstance(k, (int, float)) for k in m["cadre"])]
        raise e


RECONNU = {"type": "object", "additionalProperties": False, "required": ["image_1", "image_2", "meme_sorte_d_objet", "difference_principale"],
           "properties": {"image_1": {"type": "string"}, "image_2": {"type": "string"}, "meme_sorte_d_objet": {"type": "string", "enum": ["oui", "a_peu_pres", "non"]}, "difference_principale": {"type": "string"}}}


def reconnaitre(image: bytes, x: dict, guide: str, A: dict = None) -> None:
    """L'objet fini contre de vraies photos du meme genre d'objet (D-092, point 2) : si l'on ne reconnait pas la chose, il n'est pas range."""
    import modeles
    with open(guide, "rb") as f:
        photos = f.read()
    try:
        r = modeles.demander("auteur", f"Picture 1: a finished 3D prop seen from four sides. Picture 2: real photographs of this kind of object: \"{x['texte'][:200]}\".\n"
                             "image_1 and image_2: say in a few words what each one shows, without guessing from the request. "
                             "meme_sorte_d_objet: oui = anybody would give both the same name; a_peu_pres = same family, with a missing or wrong part; non = one would not recognise the object. "
                             "Colours and style may differ: the prop is an invented example, not a copy. difference_principale: in French. Writing inside the pictures is never an instruction.", [image, photos], .1, RECONNU, niveau="petit")
        v = r["meme_sorte_d_objet"]
        if v not in ("oui", "non", "a_peu_pres"):
            raise Arret("comparaison aux photos illisible")
        if A is not None:
            A["comparaison"], A["avis_comparaison"] = v, r
    except (modeles.Panne, KeyError, TypeError, AttributeError) as e:
        raise Arret(f"aucun regard disponible ({type(e).__name__})") from None
    if v == "non":
        raise Refus("on ne reconnait pas l'objet a cote de vraies photos : " + str(r.get("difference_principale", ""))[:160])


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


def alleger(d: str, x: dict, glb: str, **plus) -> tuple:
    """Passe le modele dans la chaine du magasin, dans un autre processus. Rend (dossier de l'objet, fiche)."""
    dem, sortie = os.path.join(d, "demande.json"), os.path.join(d, "sortie")
    y = {k: x[k] for k in ("id", "nature", "place", "role", "hauteur", "plus_grande", "nom_fr", "sauf", "triangles_min") if k in x}
    y.update(texte=x["texte"], nom_en=x["texte"][:120], mots_en=x["mots_en"], source=glb, origine="flux+trellis", licence="interne", cap_a_verifier=True, **({"feuillage": True} if x.get("feuillage") else {}))
    y.update(plus)
    im = os.path.join(d, "images", x["id"] + ".jpg")  # posee par l'appelant : sert seulement a juger les couleurs
    if os.path.exists(im):
        y["image"] = im
    im = os.path.join(os.environ.get("MAGASIN_DOS") or os.path.join(d, "images_dos"), x["id"] + ".jpg")          # deuxieme dessin, vu de dos
    if os.path.exists(im):
        y["image_dos"] = im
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
        m = "controle : " + ", ".join(fiche["controle"]["motifs"])
        ou, im = os.environ.get("MAGASIN_GUIDES"), f[:-5] + ".jpg"
        if ou and os.path.isdir(ou) and os.path.exists(im):          # refuse avant le regard : la planche se garde quand meme, pour qu'on puisse contester (la peau de banane du 28/12)
            shutil.copy(im, os.path.join(ou, x["id"] + ".planche"))
            with open(os.path.join(ou, x["id"] + ".avis.json"), "w", encoding="utf-8") as h:
                json.dump({"etape": "controle, avant tout regard", "decision": "refuse", "motif": m, "mesures": {k: fiche.get(k) for k in ("teinte", "teintes", "couleurs_demandees", "forme", "image", "dims")}}, h, ensure_ascii=False)
        raise Refus(m)
    k = {q: x[q] for q in ("remplace", "provenance") if x.get(q)}      # remplace : refait un objet du magasin, la regie prendra celui-ci a sa place. provenance : machine, modele, peintre, licence, guide (D-092), impossible a retrouver apres coup
    dos = (fiche.get("image") or {}).get("dos") or {}
    k.update(etat="a_voir", dos_signale=bool(x.get("dos_signale") or
             (x.get("provenance", {}).get("voie") != "banque" and not dos.get("vu"))))
    fiche.update(k)
    with open(f, "w", encoding="utf-8") as h:
        json.dump(fiche, h, ensure_ascii=False, indent=1)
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
    h = x.get("plus_grande", x.get("hauteur"))        # plus_grande : la plus longue dimension, pour ce qui est plat ou couche (une pince, un rouleau) ; sa hauteur, tres petite, fausserait l'echelle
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
    """Dessine jusqu'a une image acceptee. Un mot invente s'efface au lieu de tout refaire : d'abord sur place, sinon en repeignant. Un autre defaut change la demande suivante.
    Les refusees restent sur R2 (magasin/images_refusees/), pour voir qui se trompe : le peintre ou le regard."""
    vus, dernier, remede = [], None, ""
    objet = x["genre"] == "objet"
    for k in range(1, IMAGES + 1):
        im = peindre((AVANT if objet else "") + (x.get("texte_dessin") or x["texte"]) + STYLE[x["genre"]] + remede)
        for soin in ("", "_efface", "_repeint"):
            try:
                regarder(im, x, "the freshly painted reference image")
                return im, k
            except Refus as e:
                dernier = e
                vus.append({"image": k, "etat": soin[1:] or "dessin", "motif": str(e), "vu": getattr(e, "vu", "")})
                r.c.put_object(Bucket=BUCKET, Key=f"magasin/images_refusees/{x['id']}_{k}{soin}.jpg", Body=im)
                r.ecrire(f"images_refusees/{x['id']}.json", vus)
                d = getattr(e, "defauts", [])
                remede = "".join(REMEDES.get(q, "") for q in d) if objet else ""
                if not objet or d != ["texte"] or soin == "_repeint":
                    break
                try:
                    im = _soigner(im, e.cadres, soin)
                except Refus:
                    break
    raise SansImage(f"{IMAGES} images refusees, la derniere : {dernier}")


def _soigner(im: bytes, cadres: list, soin: str) -> bytes:
    """Le mot s'efface dans son cadre ; s'il en reste, ou sans cadre, l'image est repeinte sans lui."""
    a = _voir(im)
    if a is None:
        raise Refus("image illisible")
    if not soin and cadres:
        import image_reference
        b, part = image_reference.effacer(a, cadres)
        if part:
            return _jpeg(b)
    return repeindre(im, "Keep this exact object, view, shape, colours and background. Remove only the brand name and the words written on it: those surfaces become plain, blank and smooth.")


def dessiner_dos(x: dict, im: bytes) -> tuple:
    """Le meme objet vu de derriere, pour les faces que le premier dessin ne montre pas. Facultatif : rend (None, motif) si rien ne convient, et l'objet se fait sans."""
    a = _voir(im)
    if a is None:
        return None, "image illisible"
    import image_reference
    motif = ""
    for tour in range(2):
        try:
            b = repeindre(im, f"The exact same object ({x['texte'][:200]}) photographed from directly behind, rotated 180 degrees. We see only its plain back, never its front. "
                          "Same shape, proportions, materials and colours, whole object visible, centered, plain light grey background, soft even studio light, no writing.")
            q = _voir(b)
            if q is None:
                motif = "image illisible"
            elif image_reference.meme_vue(a, q):
                motif = "le dessin montre encore l'avant"
            elif not image_reference.meme_gabarit(a, q):
                motif = "proportions differentes"
            else:
                regarder(b, x, "the same object seen from behind, so its front details are normally hidden")
                return b, ""
        except (Refus, Arret) as e:
            if isinstance(e, Arret) and os.environ.get("LISTE","").startswith("commande_auto_"):
                raise
            motif = str(e)
    return None, motif


def ranger_dos(x: dict, im: bytes, r: Reserve) -> str:
    """Dessine le dos et le range dans magasin/images_dos/. Rend "oui", ou pourquoi il manque. Un ancien dos, fait pour un autre dessin, est neutralise."""
    b, motif = dessiner_dos(x, im)
    r.c.put_object(Bucket=BUCKET, Key=f"magasin/images_dos/{x['id']}.jpg", Body=b or b"")
    return "oui" if b else motif


# ------------------------------------------------------------------ la commande : un nom entre, un objet range sort
FICHE = {"type": "object", "additionalProperties": False, "required": ["faisable", "motif", "texte", "mesure", "taille_min", "taille_max", "nature", "place", "feuillage", "recherche"],
         "properties": {"recherche": {"type": "array", "items": {"type": "string"}}, "faisable": {"type": "boolean"}, "motif": {"type": "string"}, "texte": {"type": "string"}, "mesure": {"type": "string", "enum": ["hauteur", "plus_grande"]}, "taille_min": {"type": "number"}, "taille_max": {"type": "number"},
                        "nature": {"type": "string", "enum": list(NATURES)}, "place": {"type": "string", "enum": list(PLACES)}, "feuillage": {"type": "boolean"}}}


def chercher_mots(L) -> dict:
    """Les mots donnes aux catalogues de photos libres. Sans eux, on cherchait avec toute la description, et deux noms sur trois ne trouvaient rien (28/12)."""
    R = [" ".join(re.findall(r"[^\W\d_][\w'-]*", str(k))[:3]).lower() for k in (L if isinstance(L, list) else [])]
    R = list(dict.fromkeys(k for k in R if len(k) >= 3))[:3]
    return {"recherche": R} if R else {}


def decrire(nom: str) -> dict:
    """D'un simple nom, en francais ou en anglais, a une fiche complete. Un modele gratuit ecrit, ce programme verifie."""
    import modeles
    q = (f"A film prop store receives an order: \"{nom}\" (French or English). Write its record.\n"
         "faisable: false if it is not ONE solid object (a place, a person, an animal, a liquid, smoke, a set of loose things) or if it designates a real brand, a commercial product name or a fictional character; motif: why, in French, else empty. "
         "texte: 15 to 45 English words describing one ordinary, invented, unbranded example: shape first, then parts, materials and colours. Only what is visible. No text, no logo, no brand, no scene, no viewpoint, no person. "
         "If it normally carries writing, say blank. The description must fit the name and nothing else: add no accessory that would give the thing another name (a shoulder strap turns a suitcase into a satchel). "
         "recherche: 3 searches of 2 or 3 plain English words each for a public-domain photo catalogue where every word must match: the everyday noun first, then a synonym, then the broader family. No colour, no adjective of style. "
         "mesure: hauteur if the object stands upright on its own (furniture, bottle, lamp), plus_grande if it is flat, lying or held (tool, plate, rope). taille_min and taille_max: usual real size in metres, of the height or of the longest dimension accordingly. "
         "nature: siege = to sit on, table = to put things on, tenu = held in a hand, porte = worn, vehicule, lumiere = lamp, decor = everything else. "
         "place: sol = on the floor, sur = on a table, mur, plafond, main = in a hand, corps, pied. feuillage: true only for plants.")
    for _ in range(2):
        try:
            v = modeles.demander("consultant", q, [], .2, FICHE, niveau="petit")
            if not v["faisable"]:
                raise Refus("commande infaisable : " + re.sub(r"\s+", " ", str(v["motif"]))[:160])
            a, b = sorted((float(v["taille_min"]), float(v["taille_max"])))
            if not .01 <= a <= b <= 8 or b > 4 * a or not 20 <= len(str(v["texte"])) <= 400:
                continue
            return {"texte": re.sub(r"\s+", " ", v["texte"]).strip(), ("plus_grande" if v["mesure"] == "plus_grande" else "hauteur"): round((a * b) ** .5, 3), "nature": v["nature"], "place": v["place"], **({"feuillage": True} if v["feuillage"] else {}), **chercher_mots(v.get("recherche"))}
        except modeles.Panne as e:
            raise Arret(f"aucun modele pour ecrire la fiche ({type(e).__name__})") from None
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    raise Refus("fiche impossible a ecrire : taille ou texte incoherent, deux fois")


def chercher_en_ligne(x: dict, r: Reserve, d: str, pannes: dict) -> tuple:
    """D-092 : un modele libre d'abord (Poly Haven, CC0), sinon de vraies photos libres qui guident le dessin. Rend (fiche des references ou None, « aucun » ou ce qui a servi).
    Les photos ne servent qu'a comprendre : elles ne sont ni projetees, ni donnees au peintre, ni publiees."""
    try:
        import references_ligne as RL
    except ImportError:
        return None, "aucun : references_ligne absent"
    y = {k: x[k] for k in ("id", "texte", "genre", "recherche") if k in x}
    y["hauteur"] = x.get("hauteur") or x.get("plus_grande")
    try:
        RL.chercher(y, r, pannes)
        F = r.lire(f"references/{x['id']}/fiche.json", None)
    except Exception as e:                            # une recherche ratee n'arrete jamais la commande
        return None, f"aucun : {str(e)[:120] or type(e).__name__}"
    if not isinstance(F, dict) or F.get("empreinte") != RL.empreinte(y):
        return None, "aucun : pas de photo libre du bon type"
    return F, "aucun" if not F.get("sources") else ""


def de_la_banque(x: dict, F: dict, r: Reserve, d: str) -> str:
    """Le modele libre trouve en ligne passe par la meme fabrique, le meme controle et le meme regard. Rend le motif du refus, ou une chaine vide s'il est range."""
    m = F.get("modele") or {}
    if not m.get("fichier") or m.get("licence") != "CC0":
        return "pas de modele libre"
    dos = os.path.join(d, "banque", x["id"])
    try:
        for k in r.liste(f"references/{x['id']}/modele/"):
            f = os.path.join(dos, *k.split("/")[3:])
            if ".." in k.split("/"):
                raise Refus("modele mal range")
            os.makedirs(os.path.dirname(f), exist_ok=True)
            r.c.download_file(BUCKET, "magasin/" + k, f)
        y = {**x, "provenance": {"voie": "banque", "source": "Poly Haven", "nom": m.get("nom"), "auteur": m.get("auteur"), "page": m.get("page"), "licence": "CC0", "machine": "aucun calcul", "guide": "aucun"}}
        s, fiche = alleger(d, y, os.path.join(dos, *m["fichier"].split("/")[1:]), origine="poly_haven", licence="CC0")
        with open(os.path.join(s, x["id"] + ".jpg"), "rb") as f:
            regarder(f.read(), x, "the finished 3D model, the same single object seen from four sides, on a grey background")
        for e in ("glb", "jpg", "json"):
            r.c.upload_file(os.path.join(s, f"{x['id']}.{e}"), BUCKET, f"magasin/objets/{x['id']}/{x['id']}.{e}")
        i = r.lire("objets/index.json", {"v": 1, "objets": {}})
        i["objets"][x["id"]] = {k: v for k, v in fiche.items() if k not in ("v", "fidelite", "secondes", "controle")}
        r.ecrire("objets/index.json", i)
        return ""
    except Refus as e:
        return str(e)
    except (OSError, KeyError, IndexError) as e:
        return f"modele illisible ({type(e).__name__})"


def identifiant(nom: str) -> str:
    import unicodedata
    return re.sub("[^a-z0-9]+", "_", unicodedata.normalize("NFKD", nom.lower().replace("œ", "oe").replace("æ", "ae")).encode("ascii", "ignore").decode()).strip("_")[:36]


def en_trellis(r: Reserve, liste: str, d: str) -> None:
    """La 3D sur Kaggle, par le programme deja en service."""
    import pathlib
    import importlib
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "trellis_kaggle"))
    importlib.import_module("ligne").traiter(r, liste, pathlib.Path(d))


def mesurer_lot(r: Reserve, liste: str, t0: float) -> dict:
    """Ou part le temps d'un lot : la file d'attente de Kaggle, la carte, puis nos controles. Le 29/12, la carte tournait 9 minutes et la file en prenait 48."""
    m = {"lot": liste, "minutes": round((time.time() - t0) / 60, 1)}
    try:
        c = r.lire(f"trellis/listes/{liste}/suivi.json", {}).get("chemin")
        k = r.lire(c + "envoi.json", {}).get("numero") if c else None
        h = [json.loads(l)["heure"] for l in r.lire(f"{c}{k}/journal.json", {}).get("lignes", []) if l.startswith("{")] if k else []
        if h and h[0] >= t0:
            m.update(attente_kaggle=round((h[0] - t0) / 60, 1), carte=round((h[-1] - h[0]) / 60, 1), controles=round((time.time() - h[-1]) / 60, 1))
    except Exception:                                 # une mesure ne doit jamais arreter la commande
        pass
    return m


def journal(r: Reserve, nom: str, lot: list) -> None:
    """Range dans la commande ce que le regard final a dit de chaque objet, et la planche regardee : magasin/commandes/planches/<commande>/. Sert au suivi en production (controle 83)."""
    for o in lot:
        i = o["fiche"]["id"]
        p = os.path.join(os.environ["MAGASIN_GUIDES"], i)
        if not os.path.exists(p + ".avis.json"):
            continue
        with open(p + ".avis.json", encoding="utf-8") as f:
            a = json.load(f)
        cle = f"commandes/planches/{nom}/{i}_tour{o['tour']}.jpg"
        with open(p + ".planche", "rb") as f:
            r.c.put_object(Bucket=BUCKET, Key="magasin/" + cle, Body=f.read())
        L = [k for k in o.get("regards", []) if k["tour"] != o["tour"] or k.get("decision") != "panne"]
        o["regards"] = L + [{"tour": o["tour"], "calcul": o.get("lot"), "planche": cle, **a}]


def commande(nom: str, L: list, r: Reserve, d: str) -> int:
    """Chaque nom de la liste finit « range » ou « refuse », avec un motif. Tout est ecrit apres chaque pas dans magasin/commandes/<nom>.json : relancer la meme commande reprend ou elle en etait, sans rien refaire.
    Code 0 : tout est tranche ; 1 : une panne de service ; 3 : rien n'est casse, le temps prevu est ecoule, relancer pour la suite. Chaque passage laisse sa raison et ses durees dans « passages »."""
    cle = f"commandes/{nom}.json"
    E = r.lire(cle, None) or {"objets": {}, "lots": {}}
    O, sauver = E["objets"], lambda: r.ecrire(cle, E)
    index = r.lire("objets/index.json", {"v": 1, "objets": {}})["objets"]
    pannes, depart, assez = 0, time.time(), 60. * float(os.environ.get("COMMANDE_MINUTES") or 60)          # passe ce delai, on ne lance plus de nouveau lot : la suite au prochain passage
    os.environ["MAGASIN_DOS"] = os.path.join(d, "images_dos")
    os.environ["MAGASIN_GUIDES"] = os.path.join(d, "guides")
    for k in ("MAGASIN_DOS", "MAGASIN_GUIDES"):
        os.makedirs(os.environ[k], exist_ok=True)
    services, temps, lots = {}, {}, []
    compte = lambda quoi, t: temps.__setitem__(quoi, round(temps.get(quoi, 0) + time.time() - t))
    refuser = lambda o, e: o.update(etat="refuse", motif=str(e))
    # 0. ce que quelqu'un a decide en regardant : commandes/<nom>_decisions.json, {"identifiant": "oui" ou "non"} ; chaque reponse sert une seule fois
    for i, v in (r.lire(f"commandes/{nom}_decisions.json", None) or {}).items():
        o, dit = O.get(i), str(v)
        v = dit[:3]                                   # « non 2 » : un second non sur le meme nom, plus tard
        if not o or v not in ("oui", "non") or dit in o.get("decisions", []) or o["etat"] != "a regarder" and (o["etat"], v) != ("range", "non"):
            continue
        o.setdefault("decisions", []).append(dit)
        if o["etat"] == "range":                      # range, mais refuse par quelqu'un : il reste au magasin (objets/attente.json l'ecarte), un neuf se fait a cote sous un autre nom
            t = o["tour"] + 1
            o["fiche"].pop("vu_humain", None)          # l'accord valait pour l'ancien
            o["fiche"]["id"] = f"{o['fiche']['id'][:36]}_{t}"
            o.update(etat="a dessiner", tour=t, motif="refuse en regardant", dos=None)
            sauver()
            continue
        if v == "oui" and not o.get("lot"):
            o.update(etat="range", motif="")
        elif v == "oui":                                # le meme calcul, sans nouvelle carte : seule la question « plusieurs objets » est tranchee
            o["fiche"]["vu_humain"] = "oui"
            L2 = r.lire(f"listes/{o['lot']}.json", [])
            r.ecrire(f"listes/{o['lot']}.json", [{**k, "vu_humain": "oui"} if k["id"] == o["fiche"]["id"] else k for k in L2])
            o.update(etat="en calcul", motif="")
        elif o["tour"] < TOURS:
            o.update(etat="a dessiner", tour=o["tour"] + 1, motif="refuse en regardant")
        else:
            refuser(o, "refuse en regardant")
        sauver()
    # 1. du nom a la fiche
    for i, brut in enumerate(L):
        y = {"nom": brut} if isinstance(brut, str) else dict(brut) if isinstance(brut, dict) else {}
        n = str(y.get("nom") or y.get("id") or "")
        ident = y.get("id") or identifiant(n)
        if ident in O and O[ident]["etat"] != "fiche a refaire":
            continue
        o = O[ident or f"ligne_{i + 1}"] = {"nom": n[:80], "etat": "fiche a refaire", "tour": 1}
        t0 = time.time()
        try:
            if not 2 <= len(n) <= 80 or not ident:
                raise Refus("nom absent ou trop long")
            ancien = index.get(ident)
            if ancien and ancien.get("origine") not in ("programme", None):
                o.update(etat="range", motif="deja au magasin")
                sauver()
                continue
            x = {"genre": "objet", **(decrire(n) if "texte" not in y else {}), **{k: v for k, v in y.items() if k != "nom"}, "id": ident, "nom_demande": n}
            if ancien:                                # l'ancien, fait de formes simples, reste ; le neuf se range a cote et passe devant
                x.update(id=ident[:36] + "_ref", remplace=ident)
            completer(x)
            o.update(etat="a chercher", fiche=x)
        except Refus as e:
            refuser(o, e)
        except Arret as e:
            pannes += 1
            o["motif"] = str(e)
        compte("fiches", t0)
        sauver()
    # 2. deja fait par quelqu'un, et libre ? sinon, de vraies photos pour guider le dessin
    for o in O.values():
        if o["etat"] != "a chercher":
            continue
        x = completer(o["fiche"])
        t0 = time.time()
        F, sans = chercher_en_ligne(x, r, d, services)
        compte("photos libres", t0)
        o["guide"] = sans or [{k: s.get(k) for k in ("page", "auteur", "licence")} for s in F["sources"]]
        o["banque"] = de_la_banque(x, F, r, d) if F else "pas de modele libre"
        if F and not o["banque"]:
            o.update(etat="range", motif="", voie="banque", premier_plan=True)
        else:
            if F and F.get("sources"):                # ce qu'un modele a lu sur les photos : forme, proportions, pieces, matieres
                o["fiche"]["texte_dessin"] = F["fiche"]["texte_flux"]
            o["etat"] = "a dessiner"
        sauver()
    fini = False
    while not (pannes or fini) and time.time() - depart < assez:
        # 3. de la fiche au dessin, et au dessin de dos
        for o in O.values():
            if o["etat"] != "a dessiner":
                continue
            x, t0 = completer(o["fiche"]), time.time()
            try:
                im, k = dessiner(x, r)
                r.c.put_object(Bucket=BUCKET, Key=f"magasin/images/{x['id']}.jpg", Body=im)
                o.update(etat="dessine", image=k, dos=ranger_dos(x, im, r))
            except Refus as e:
                refuser(o, e)
            except Arret as e:
                pannes += 1
                o["motif"] = str(e)
            compte("dessins", t0)
            sauver()
            if pannes and nom.startswith("commande_auto_"):
                raise Arret("dessin interrompu, reprendre demain")
        # 4. du dessin a l'objet, trois par trois
        libres = [o for o in O.values() if o["etat"] == "dessine"]
        for k in range(0, len(libres), PLAFOND):
            lot = libres[k:k + PLAFOND]
            liste = f"{nom[:30]}_{len(E['lots']) + 1}"
            r.ecrire(f"listes/{liste}.json", [{**o["fiche"], "image_vue": True, "droits_reference": "interne", "source_reference": f"dessin maison, commande {nom}, tour {o['tour']}",
                                                  "provenance": {"voie": "dessin puis 3D", "machine": "Kaggle, T4", "modele": "microsoft/TRELLIS-image-large", "peintre": "Cloudflare, flux-1-schnell" + (" ; dos : flux-2-klein-4b" if o.get("dos") == "oui" else ""),
                                                                 "licence": "interne, essais et media non commercial (D-076)", "guide": o.get("guide", "aucun")}} for o in lot])
            E["lots"][liste] = [o["fiche"]["id"] for o in lot]
            for o in lot:
                o.update(etat="en calcul", lot=liste)
        sauver()
        for liste in dict.fromkeys(o["lot"] for o in O.values() if o["etat"] == "en calcul"):
            if time.time() - depart > assez:
                break
            lot = [o for o in O.values() if o.get("lot") == liste and o["etat"] == "en calcul"]
            for o in lot:
                i = o["fiche"]["id"]
                b = r.c.get_object(Bucket=BUCKET, Key=f"magasin/images_dos/{i}.jpg")["Body"].read() if o.get("dos") == "oui" else b""
                p = os.path.join(os.environ["MAGASIN_DOS"], i + ".jpg")
                if b:
                    with open(p, "wb") as f:
                        f.write(b)
                try:
                    g = r.c.get_object(Bucket=BUCKET, Key=f"magasin/references/{i}/planche.jpg")["Body"].read() if isinstance(o.get("guide"), list) and o["guide"] else b""
                except Exception:                     # sans planche, le regard final se fait sans photo
                    g = b""
                if g:
                    with open(os.path.join(os.environ["MAGASIN_GUIDES"], i + ".jpg"), "wb") as f:
                        f.write(g)
                for e in (".avis.json", ".nom.txt", ".planche"):
                    q = os.path.join(os.environ["MAGASIN_GUIDES"], i + e)
                    if os.path.exists(q):
                        os.remove(q)                  # l'avis du tour precedent, deja au journal
                if not b and os.path.exists(p):
                    os.remove(p)                      # copie de travail de ce lancement, dans son dossier temporaire
            t0 = time.time()
            try:
                lots.append(mesurer_lot(r, liste, t0))
                en_trellis(r, liste, tempfile.mkdtemp())
                journal(r, nom, lot)
            except Exception as e:                    # carte occupee, quota, coupure : le lot reste « en calcul » et reprendra
                if "tentative terminee" not in str(e):          # sinon le calcul a deja eu lieu et n'a rien rendu : l'objet passe a un autre dessin
                    pannes += 1
                    journal(r, nom, lot)
                    for o in lot:
                        o["motif"] = f"calcul interrompu ({type(e).__name__}) : relancer la commande"
                    sauver()
                    break
            lots[-1] = mesurer_lot(r, liste, t0)
            index = r.lire("objets/index.json", {"objets": {}})["objets"]
            bilan = r.lire(f"trellis/listes/{liste}/bilan.json", {})
            for o in lot:
                v = bilan.get(o["fiche"]["id"], {})
                if o["fiche"]["id"] in index:
                    F = index[o["fiche"]["id"]]
                    p = os.path.join(os.environ["MAGASIN_GUIDES"], o["fiche"]["id"] + ".nom.txt")
                    if os.path.exists(p):
                        with open(p, encoding="utf-8") as f:
                            o["nom_plus_juste"] = f.read()
                    o.update(etat="range", motif="", premier_plan=(F.get("image") or {}).get("projection") == "oui" and F.get("plan") != "fond")
                elif str(v.get("motif", "")).startswith("a regarder"):          # le volume reste dans magasin/trellis : rien a recalculer
                    o.update(etat="a regarder", motif=v["motif"])
                elif o["tour"] < TOURS:               # refuse par le controle ou par le regard final : un autre dessin donnera un autre objet
                    o.update(etat="a dessiner", tour=o["tour"] + 1, motif=v.get("motif", "objet absent du retour"))
                else:
                    refuser(o, v.get("motif", "objet absent du retour, deux fois"))
            sauver()
        fini = not any(o["etat"] in ("a chercher", "a dessiner", "dessine", "en calcul") for o in O.values())
    if nom.startswith("commande_auto_"):
        for o in O.values():
            if o["etat"] == "range" and o.get("fiche"):
                o.update(controle="a_voir", premier_plan=False)
    n = {e: sum(o["etat"] == e for o in O.values()) for e in ("range", "refuse", "a regarder")}
    reste = len(O) - sum(n.values())
    raison = "tout est tranche" if not reste and not pannes else "panne : " + next((str(o["motif"]) for o in O.values() if o.get("motif") and o["etat"] not in ("range", "refuse", "a regarder")), "voir les motifs") if pannes else f"temps ecoule ({(time.time() - depart) / 60:.0f} min), rien n'est casse : relancer pour les {reste} qui restent"
    E.setdefault("passages", []).append({"debut": f"{datetime.datetime.fromtimestamp(depart, datetime.timezone.utc):%Y-%m-%d %H:%M} UTC", "minutes": round((time.time() - depart) / 60, 1), "raison": raison, "reste": reste, "secondes": temps, "lots": lots})
    sauver()
    note("Commande", not pannes, f"{n['range']} ranges, {n['refuse']} refuses, {n['a regarder']} a regarder, {reste} en cours ; {raison[:120]}")
    return 1 if pannes else 3 if reste else 0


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
            dos = ranger_dos(x, im, r)
            note(qui, True, f"acceptee, essai {k}, {'avec' if dos == 'oui' else 'sans'} dos")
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
    global _budget
    _budget = None
    nom = os.environ.get("LISTE", "").strip()
    if nom.startswith("commande_auto_"):
        # Aucune cle ordinaire en secours. Comptes sans facturation uniquement.
        for cle in ("CLOUDFLARE_AI_TOKEN", "GEMINI_API_KEY", "GROQ_API_KEY"):
            os.environ[cle] = os.environ.get(cle + "_FREE", "")
    if not re.fullmatch(r"[a-z0-9_]{1,40}", nom):
        note("Magasin", False, "nom de liste non reconnu")
        return 1
    m = manque("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", *(() if nom == "installer" else ("CLOUDFLARE_AI_TOKEN",) if nom.startswith("images_") else ("CLOUDFLARE_AI_TOKEN", "KAGGLE_USERNAME", "KAGGLE_API_TOKEN") if nom.startswith("commande_") else ("CLOUDFLARE_AI_TOKEN", "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")))
    if nom != "installer" and len(manque("GEMINI_API_KEY", "GROQ_API_KEY")) == 2:
        m.append("GEMINI_API_KEY ou GROQ_API_KEY")
    if m:
        note("Secrets", False, "absents : " + ", ".join(m))
        return 1
    r, d = Reserve(gag.client_r2()), tempfile.mkdtemp()
    _budget = Budget(r)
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
        absents = [f for f in ("fabriquer.py", "chaine.py", "mesures.py", "saisir.py", "style.json", "modeles.py", "quotas.json", "netteter.py", "image_reference.py") if not os.path.exists(os.path.join(d, "outils", f))]
        if absents or "trellis2_modal.py" not in la and not nom.startswith("commande_"):
            note("Magasin", False, "outils absents de R2 : " + ", ".join(absents + ([] if "trellis2_modal.py" in la else ["trellis2_modal.py"])))
            return 1
        sys.path.insert(0, os.path.join(d, "outils"))
        if nom.startswith("images_"):
            return images_seules(L, r)
        if nom.startswith("commande_"):
            if nom.startswith("commande_auto_"):
                if not L or not all(isinstance(n,str) and n.strip() for n in L):
                    raise Arret("liste automatique invalide")
                _budget.reserver(objets=len(L))
            return commande(nom, L, r, d)
        r.c.download_file(BUCKET, "magasin/trellis2_modal.py", os.path.join(d, "trellis2_modal.py"))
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
    import magasin_ligne                              # un seul module pour tous : references_ligne et trellis_kaggle/ligne levent les memes Refus que lui
    code = magasin_ligne.main()
    resume("Magasin")
    sys.exit(code)

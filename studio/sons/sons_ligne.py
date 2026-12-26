"""FSD50K (Fonseca et al., CC BY 4.0), https://doi.org/10.5281/zenodo.4060432.
Depuis la racine : python scripts/studio/sons/sons_ligne.py [--r2]
"""
import argparse
import array
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import random
import re
import sys
import wave
import zipfile

import requests

RACINE = Path("docs/mandats/planches/M020_banque")
MAX = 300_000_000
HF = "https://huggingface.co/datasets/Fhrozen/FSD50k/resolve/ccf1acaff12f3f4a4c10052dddafbb6d22152c9b/clips/"
LICENCES = {"publicdomain/zero/1.0": "CC0", "licenses/by/3.0": "CC BY 3.0",
            "licenses/by/4.0": "CC BY 4.0"}
# Classe(s) admissibles puis indices de préférence dans les titres et mots-clés.
BESOINS = {
    "pet": ("Fart", "fart"),
    "chasse_eau": ("Toilet_flush", "flush"),
    "porte_grince": ("Door Squeak", "creak|squeak|squeal"),
    "porte_claque": ("Slam Door", "slam|shut"),
    "coup_feu": ("Gunshot_and_gunfire", "single|pistol|revolver"),
    "sabre": ("Whoosh_and_swoosh_and_swish Chink_and_clink", "sword|blade|sabre|knife"),
    "sable": ("Waves_and_surf Walk_and_footsteps", "pebbles|beach|sand"),
    "pas_sable": ("Walk_and_footsteps Waves_and_surf", "\\bsand\\b|beach|dirt"),
    "pas_pave": ("Walk_and_footsteps", "pavement|cobble|concrete|stone|asphalt"),
    "pas_parquet": ("Walk_and_footsteps", "wood|parquet|floorboard"),
    "pas_gravier": ("Walk_and_footsteps", "gravel|pebble|rock"),
    "foule_legere": ("Crowd Chatter", "street|paris|outside|small"),
    "souk": ("Crowd Chatter Conversation", "market|bazaar|souk|bazar"),
    "cafe": ("Chatter Crowd Conversation", "caf[eé]|restaurant|\\bbar\\b|coffee"),
    "cloche_porte": ("Doorbell Bell", "door|shop"),
    "vaisselle": ("Dishes_and_pots_and_pans Cutlery_and_silverware", "dish|plate"),
    "moteur": ("Engine_starting Engine", "car"),
    "portiere": ("Door Slam Car", "car.?door|door.?car|vehicle.?door"),
    "frein": ("Screech Car Squeak", "brak|skid"),
    "klaxon": ("Vehicle_horn_and_car_horn_and_honking", "car"),
    "velo": ("Bicycle", "pedal|cycling"),
    "pigeons": ("Bird Bird_vocalization_and_bird_call_and_bird_song", "pigeon|dove|cooing"),
    "mouettes": ("Gull_and_seagull", "gull"),
    "moutons": ("Livestock_and_farm_animals_and_working_animals Animal", "sheep|lamb|bleat"),
    "vent": ("Wind", "wind"),
    "pluie": ("Rain", "rain"),
    "eau": ("Water Stream", "stream|river"),
    "telephone": ("Telephone Ringtone", "ring"),
    "papier": ("Crumpling_and_crinkling Tearing", "paper"),
    "tampon": ("Thump_and_thud Tap Mechanisms Hammer", "stamp|rubber hammer|rubber metal|wood hit|wooden hit|wood knock"),
    "horloge": ("Clock Tick-tock", "clock"),
    "chute": ("Thump_and_thud Crushing", "fall|drop"),
    "choc": ("Thump_and_thud Boom", "impact|hit"),
    "rire": ("Laughter Chuckle_and_chortle", "laugh"),
    "applaudissement": ("Applause", "applause"),
    "souffle": ("Breathing Sigh", "exhale|breath"),
    "projecteur": ("Mechanisms Ratchet_and_pawl Printer", "projector|film|reel|rattle"),
    "clap": ("Clapping Hands", "single|clapper|slate|clap"),
    "bond": ("Thump_and_thud Wood", "jump|bounce|wood"),
    "fuite": ("Run Walk_and_footsteps", "run|fast"),
}


def sha(b):
    return hashlib.sha256(b).hexdigest()


def lire(url, limite):
    with requests.Session() as s:
        s.trust_env = False
        with s.get(url, stream=True, timeout=35) as r:
            r.raise_for_status()
            b = bytearray()
            for bloc in r.iter_content(65536):
                b.extend(bloc)
                if len(b) > limite:
                    raise ValueError("taille excessive")
            return bytes(b)


def catalogue(get=lire):
    archives = []
    for nom, empreinte in [
        ("ground_truth", "db2396260a7b1fb06feb6ccac71685794fc89917d71c3a8d64a1de85c2cc0ebf"),
        ("metadata", "9a738e032546f9a2c6e3d04566928d04a65fb79b422cc9d78bb781723537bd19"),
    ]:
        b = get(f"https://zenodo.org/records/4060432/files/FSD50K.{nom}.zip", 8_000_000)
        if sha(b) != empreinte:
            raise ValueError("archive modifiée " + nom)
        archives.append(zipfile.ZipFile(io.BytesIO(b)))
    labels, infos = archives
    for lot in ("dev", "eval"):
        meta = json.loads(infos.read(f"FSD50K.metadata/{lot}_clips_info_FSD50K.json"))
        for row in csv.DictReader(labels.read(f"FSD50K.ground_truth/{lot}.csv").decode().splitlines()):
            i = row["fname"]
            m = meta[i]
            match = re.fullmatch(r"https?://creativecommons\.org/(.+?)/?", m["license"])
            lic = LICENCES.get(match[1]) if match else None
            classes = row["labels"].split(",")
            mots = (m["title"] + " " + " ".join(m["tags"])).lower()
            if not lic or not re.fullmatch("[0-9]+", i) or not m["uploader"].strip() or not m["title"].strip():
                continue
            if {"Music", "Musical_instrument", "Singing"} & set(classes) or re.search(
                    r"\b(music|song|melody|musical|guitar|piano|singing|soundtrack|beatbox|remix|synth|midi)\b", mots.replace("_", " ")):
                continue
            yield dict(id=i, titre=m["title"], auteur=m["uploader"], licence=lic,
                       droits=m["license"], source=f"https://freesound.org/s/{i}/",
                       url=HF+lot+"/"+i+".wav", classes=classes, mots=mots)


def candidats(cat, besoin):
    classes, motif = BESOINS[besoin]
    admissibles = set(classes.split())
    groupes = {}
    for p in cat:
        if not admissibles.intersection(p["classes"]):
            continue
        if besoin == "souk" and "market street" in p["mots"]:
            continue
        score = p["id"] in FAVORIS.get(besoin, ()) or bool(re.search(motif, p["mots"]))
        if besoin.startswith("porte_"):
            score = score and "door" in p["mots"]
        groupes.setdefault((score, p["licence"] == "CC0"), []).append(p)
    choix = groupes.get((True, True)) or groupes.get((True, False), [])
    def rang(x):
        return ((FAVORIS.get(besoin, ()) + (x["id"],)).index(x["id"]), not re.search(motif, x["titre"].lower()), len(x["classes"]), int(x["id"]))
    for p in sorted(choix, key=rang):
        yield dict(p, approximation=besoin in {"cafe","tampon","sable","projecteur","bond","foule_legere","souk","pas_pave","pas_sable","clap"})

FAVORIS = {"cafe": ("174229","363712","128017","233261"), "sable": ("245674","245681","238360"),
           "pas_sable": ("74924","376797","335181"), "moteur": ("349170","401547","46918"),
           "foule_legere": ("17123","23640","274349","120229"), "moutons": ("28326","362283","414541"),
           "horloge": ("42139","81972","42137"), "clap": ("99026",), "souk": ("346960", "13647", "244947"), "projecteur": ("118209", "58928"),
           "bond": ("349263","349265","349266","349267"), "fuite": ("32939", "108537"), "tampon": ("378698", "54850")}


def traiter(b, duree_max):
    with wave.open(io.BytesIO(b)) as w:
        if w.getparams()[:3] != (1, 2, 44100) or not 0 < w.getnframes() <= 21*44100:
            raise ValueError("format WAV")
        x = array.array("h", w.readframes(w.getnframes()))
        if len(x) != w.getnframes():
            raise ValueError("WAV incomplet")
    if sys.byteorder != "little":
        x.byteswap()
    pic = max(map(abs, x))
    if pic < 100 or sum(abs(v) >= 32760 for v in x) > len(x)*.001:
        raise ValueError("silence ou saturation")
    seuil = max(50, pic/100)
    debut = max(0, next(i for i,v in enumerate(x) if abs(v)>seuil)-440)
    fin = len(x)-next(i for i,v in enumerate(reversed(x)) if abs(v)>seuil)+880
    x = x[debut:min(fin, debut+round(44100*duree_max))]
    if len(x) < 2205:
        raise ValueError("trop bref")
    rms = math.sqrt(sum(v*v for v in x)/len(x))
    gain = min(29000/pic, 32768*.1/rms)
    for i in range(220):
        x[i] = round(x[i]*i/220)
        x[-1-i] = round(x[-1-i]*i/220)
    y = array.array("h", (round(v*gain) for v in x))
    if sys.byteorder != "little":
        y.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1,2,44100,0,"NONE",""))
        w.writeframes(y.tobytes())
    return buf.getvalue(), round(len(x)/44100, 4)


def choisir(besoin, duree, graine, *, index=None):
    if index is None:
        index = json.loads((RACINE/"sons/index.json").read_bytes())
    sons = index[besoin]
    if not sons or not math.isfinite(duree) or duree <= 0:
        raise ValueError(besoin)
    ecart = min(abs(p["duree"]-duree) for p in sons)
    return random.Random(graine).choice([p for p in sons if abs(p["duree"]-duree) <= ecart+.15*duree]).copy()


def fiche(index):
    def piste(n, k, gain, **temps):
        p = index[n][k]
        return {**{c:p[c] for c in ("fichier","titre","auteur","source","licence","sha256","credit")},
                "gain_db":gain, **temps}
    return {"_note":"Raiders. Porte sur le bras. Tir proposé sur one bullet, à valider à l’écoute.",
            "ambiances":[piste("souk",0,-24,debut=9.27,fin=14.47)],
            "bruitages":[piste("bond",0,-12,instant=10.69), piste("bond",1,-10,instant=11.07),
                         piste("porte_grince",0,-14,instant=11.67), piste("fuite",0,-13,instant=12.69),
                         piste("coup_feu",0,-12,instant=25.17)]}


def construire(cat, racine, get=lire):
    index, vus, ids = {}, set(), set()
    total = 0
    for n in BESOINS:
        choix = index[n] = []
        limite = {"bond":.36,"porte_grince":.94,"fuite":1.75,"coup_feu":1.4}.get(n,20)
        for j,p in enumerate(candidats(cat,n)):
            if len(choix)>=3 or j>=25:
                break
            if p["id"] in ids:
                continue
            try:
                brut = get(p["url"], 2_500_000)
                son,d = traiter(brut,limite)
            except (requests.RequestException, ValueError, wave.Error, EOFError) as e:
                print(n,p["id"],type(e).__name__)
                continue
            if {sha(brut),sha(son)} & vus:
                continue
            total += len(son)
            if total > MAX-1_000_000:
                raise ValueError("plafond")
            vus.update([sha(brut),sha(son)])
            ids.add(p["id"])
            chemin = f"sons/{n}/{p['id']}.wav"
            (racine/chemin).parent.mkdir(parents=True,exist_ok=True)
            (racine/chemin).write_bytes(son)
            credit = "{titre} — {auteur} · {source} · {licence} {droits} · extrait, fondus et niveau adaptés".format(**p)
            p.pop("mots")
            choix.append(dict(p, fichier=chemin, duree=d, credit=credit, sha256=sha(son),
                              original_sha256=sha(brut), octets=len(son)))
        print(n,len(choix),flush=True)
    manques = [n for n in index if len(index[n])<3]
    if manques:
        raise ValueError(f"banque incomplète {manques}")
    for nom, obj in (("07_son.json",fiche(index)), ("sons/index.json",index)):
        (racine/nom).write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding="utf8")
    return index


def deposer(client, bucket, racine, index):
    # Aucun effacement. Compter aussi les objets d'une précédente exécution.
    objets = {}
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="sons/"):
        objets.update({o["Key"]:o["Size"] for o in page.get("Contents",[])})
    fichiers = {p["fichier"]:p["sha256"] for choix in index.values() for p in choix}
    cle = "sons/index.json"
    if json.loads((racine/cle).read_bytes()) != index:
        raise ValueError("index modifié")
    fichiers[cle] = sha((racine/cle).read_bytes())
    for nom, empreinte in fichiers.items():
        b = (racine/nom).read_bytes()
        if sha(b) != empreinte:
            raise ValueError("empreinte " + nom)
        objets[nom] = max(objets.get(nom,0),len(b))
    if sum(objets.values()) > MAX:
        raise ValueError("plafond R2")
    for nom, empreinte in fichiers.items():
        b = (racine/nom).read_bytes()
        if sha(b) != empreinte:
            raise ValueError(nom)
        client.put_object(Bucket=bucket,Key=nom,Body=b,Metadata={"sha256":empreinte},
                          ContentType="application/json" if nom == cle else "audio/wav")


def planche(index, racine=RACINE):
    modele = Path(__file__).with_name("planche.html").read_text(encoding="utf-8-sig")
    contenu = json.dumps(index, ensure_ascii=True).replace("<", "\\u003c")
    (racine.parent/"M020_sons.html").write_text(modele.replace("__INDEX__", contenu), encoding="utf8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--r2", action="store_true")
    args = parser.parse_args()
    index = construire(list(catalogue()), RACINE)
    if not args.r2:
        planche(index)
    if args.r2:
        import boto3
        client = boto3.client("s3", region_name="auto",
            endpoint_url=f"https://{os.environ['CLOUDFLARE_ACCOUNT_ID']}.r2.cloudflarestorage.com",
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"])
        deposer(client, "ambroisia-studio", RACINE, index)


if __name__ == "__main__":
    main()

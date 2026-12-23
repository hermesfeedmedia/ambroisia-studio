"""Essai du studio : Blender tourne-t-il sur la carte graphique de Kaggle, et en combien de temps ? Aucun modele d'Ambroisia ici."""
import json
import os
import subprocess
import sys
import time
import urllib.request

VERSION = 3

RENDU = r'''
import bpy, json, math, os, sys, time
sortie, TYPE, DEBRUITE_GPU = sys.argv[1], sys.argv[2], sys.argv[3] == '1'
bpy.ops.wm.read_factory_settings(use_empty=True)
s = bpy.context.scene
for i in range(5):
    bpy.ops.mesh.primitive_monkey_add(size=.5, location=(.32 * math.sin(i * 2.4), .1 * i, .35 + .42 * i), rotation=(0, 0, .5 * i))
    o = bpy.context.object; m = o.modifiers.new("s", "SUBSURF"); m.render_levels = 4
    c = bpy.data.materials.new("c"); c.use_nodes = True
    b = next(n for n in c.node_tree.nodes if n.type == "BSDF_PRINCIPLED"); b.inputs["Base Color"].default_value = ((.8, .25, .2, 1), (.2, .5, .5, 1), (.8, .6, .2, 1))[i % 3]
    o.data.materials.append(c)
l = bpy.data.lights.new("l", "AREA"); l.energy = 120; l.size = 1.5; q = bpy.data.objects.new("l", l); q.location = (-1.6, -2.6, 3); q.rotation_euler = (.75, 0, -.55); s.collection.objects.link(q)
k = bpy.data.objects.new("k", bpy.data.cameras.new("k")); k.location = (0, -5, 1.2); k.rotation_euler = (math.pi / 2, 0, 0); s.collection.objects.link(k); s.camera = k
r = s.render; r.engine = "CYCLES"; r.resolution_x, r.resolution_y, r.film_transparent = 1080, 1920, True
s.cycles.samples, s.cycles.max_bounces, s.cycles.use_denoising = 24, 4, True
R = {"blender": bpy.app.version_string, "moteur": "processeur", "cartes": []}
p = bpy.context.preferences.addons["cycles"].preferences
p.compute_device_type = TYPE; p.get_devices()
d = [x for x in p.devices if x.type == TYPE]
if not d: raise SystemExit("aucune carte " + TYPE)
for x in p.devices: x.use = x.type == TYPE
s.cycles.device = "GPU"; R["moteur"], R["cartes"] = TYPE, [x.name for x in d]
# Le debruiteur OptiX n'existe pas sur Kaggle (panne du 23/12) : on prend celui d'Intel, sur la carte ou sur le processeur.
s.cycles.denoiser = "OPENIMAGEDENOISE"; s.cycles.denoising_use_gpu = DEBRUITE_GPU
r.use_persistent_data = True; R["secondes"] = []
for i in range(3):
    k.location.x = .02 * i; t0 = time.time(); r.filepath = os.path.join(sortie, f"essai{i}.png"); bpy.ops.render.render(write_still=True); R["secondes"].append(round(time.time() - t0, 1))
json.dump(R, open(os.path.join(sortie, f"essai_{TYPE}_{sys.argv[3]}.json"), "w"), ensure_ascii=False, indent=1); print(R)
'''


def etape(nom: str, commande, obligatoire: bool = True) -> None:
    """Lance une commande ; si elle echoue, l'erreur remonte avec le nom de l'etape et la fin du message."""
    t = time.time()
    p = subprocess.run(commande, shell=isinstance(commande, str), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    print(f"--- {nom} : code {p.returncode}, {time.time() - t:.0f} s\n{p.stdout[-3000:]}", flush=True)
    if p.returncode and obligatoire:
        raise RuntimeError(f"{nom} : {p.stdout.strip()[-500:]}")


def main() -> None:
    sortie = os.getcwd()
    chemin = os.path.join(sortie, "resultat.json")
    t = time.time()
    r = {}
    try:
        etape("carte graphique", "nvidia-smi -L", False)
        try:
            urllib.request.urlopen("https://pypi.org/simple/uv/", timeout=20).close()
        except Exception as e:
            raise RuntimeError(f"pas d'acces a internet depuis Kaggle ({type(e).__name__}) : verifier que le telephone du compte Kaggle est valide") from e
        # Bibliotheques d'affichage dont Blender a besoin, meme sans ecran.
        etape("bibliotheques", "apt-get update -qq; apt-get install -y -qq libxrender1 libxi6 libxkbcommon0 libsm6 libice6 libgl1 libegl1 libxxf86vm1 libxfixes3", False)
        etape("uv", [sys.executable, "-m", "pip", "install", "-q", "uv"])
        # bpy 5.3 demande Python 3.13, quel que soit celui de Kaggle.
        etape("python 3.13", [sys.executable, "-m", "uv", "venv", "-q", "--clear", "-p", "3.13", "/tmp/studio"])
        etape("blender", [sys.executable, "-m", "uv", "pip", "install", "-q", "-p", "/tmp/studio/bin/python", "bpy==5.3.0"])
        installation = round(time.time() - t)
        with open("/tmp/rendu.py", "w") as f:
            f.write(RENDU)
        # Chaque reglage tourne a part : si l'un plante, les autres donnent quand meme leur temps. Le plus rapide est garde.
        reussis, pannes = [], []
        for carte in ("OPTIX", "CUDA"):
            for gpu in ("1", "0"):
                nom = f"{carte}, debruitage sur {'carte' if gpu == '1' else 'processeur'}"
                try:
                    etape(nom, ["/tmp/studio/bin/python", "/tmp/rendu.py", sortie, carte, gpu])
                    with open(os.path.join(sortie, f"essai_{carte}_{gpu}.json")) as f:
                        e = json.load(f)
                    e["moteur"] = nom
                    reussis.append(e)
                except Exception as e:
                    pannes.append(str(e)[-250:])
        if not reussis:
            raise RuntimeError(" // ".join(pannes))
        r = min(reussis, key=lambda e: e["secondes"][-1])
        r["essais"] = {e["moteur"]: e["secondes"] for e in reussis}
        r["pannes"] = pannes
        r["installation"] = installation
    except Exception as e:
        r["erreur"] = str(e)[-700:]
    r["version"] = VERSION
    with open(chemin, "w") as f:
        json.dump(r, f, ensure_ascii=False, indent=1)
    print(r, flush=True)


main()

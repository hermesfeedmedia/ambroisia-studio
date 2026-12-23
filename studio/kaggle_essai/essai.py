"""Essai du studio : Blender tourne-t-il sur la carte graphique de Kaggle, et en combien de temps ? Aucun modele d'Ambroisia ici."""
import json
import os
import subprocess
import sys
import time

RENDU = r'''
import bpy, json, math, os, sys, time
sortie = sys.argv[1]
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
for t in ("OPTIX", "CUDA"):
    try:
        p.compute_device_type = t; p.get_devices()
        d = [x for x in p.devices if x.type == t]
        if d:
            for x in p.devices: x.use = x.type == t
            s.cycles.device = "GPU"; R["moteur"], R["cartes"] = t, [x.name for x in d]
            if t == "OPTIX": s.cycles.denoiser = "OPTIX"
            break
    except Exception as e:
        R["erreur_" + t] = str(e)[:300]
r.use_persistent_data = True; R["secondes"] = []
for i in range(3):
    k.location.x = .02 * i; t0 = time.time(); r.filepath = os.path.join(sortie, f"essai{i}.png"); bpy.ops.render.render(write_still=True); R["secondes"].append(round(time.time() - t0, 1))
json.dump(R, open(os.path.join(sortie, "resultat.json"), "w"), ensure_ascii=False, indent=1); print(R)
'''


def main() -> None:
    sortie = os.getcwd()
    t = time.time()
    subprocess.run(["nvidia-smi", "-L"], check=False)
    # Bibliotheques d'affichage dont Blender a besoin, meme sans ecran.
    subprocess.run("apt-get update -qq; apt-get install -y -qq libxrender1 libxi6 libxkbcommon0 libsm6 libice6 libgl1 libegl1 libxxf86vm1 libxfixes3", shell=True, check=False)
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "uv"], check=True)
    # bpy 5.3 demande Python 3.13, quel que soit celui de Kaggle.
    subprocess.run([sys.executable, "-m", "uv", "venv", "-q", "-p", "3.13", "/tmp/studio"], check=True)
    subprocess.run([sys.executable, "-m", "uv", "pip", "install", "-q", "-p", "/tmp/studio/bin/python", "bpy==5.3.0"], check=True)
    print("installation", round(time.time() - t), "s", flush=True)
    with open("/tmp/rendu.py", "w") as f:
        f.write(RENDU)
    subprocess.run(["/tmp/studio/bin/python", "/tmp/rendu.py", sortie], check=True)


main()

"""Calcule un gag sur les cartes graphiques de Kaggle, puis depose la video sur R2. Les adresses R2 sont temporaires, aucune cle n'est ici."""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

ORDRE = json.loads(r'''__ORDRE__''')
TRAVAIL = os.environ.get("GAG_TRAVAIL", "/tmp/gag")


def etape(nom: str, commande) -> str:
    t = time.time()
    p = subprocess.run(commande, shell=isinstance(commande, str), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    print(f"--- {nom} : code {p.returncode}, {time.time() - t:.0f} s", flush=True)
    if p.returncode:
        raise RuntimeError(f"{nom} : {p.stdout.strip()[-500:]}")
    return p.stdout


def installer() -> str:
    python = os.environ.get("GAG_PYTHON", "")
    if python:
        return python
    subprocess.run("apt-get update -qq; apt-get install -y -qq libxrender1 libxi6 libxkbcommon0 libsm6 libice6 libgl1 libegl1 libxxf86vm1 libxfixes3", shell=True, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    etape("uv", [sys.executable, "-m", "pip", "install", "-q", "uv"])
    etape("python 3.13", [sys.executable, "-m", "uv", "venv", "-q", "--clear", "-p", "3.13", "/tmp/studio"])
    etape("blender", [sys.executable, "-m", "uv", "pip", "install", "-q", "-p", "/tmp/studio/bin/python", "bpy==5.3.0", "imageio-ffmpeg"])
    return "/tmp/studio/bin/python"


def calculer(python: str, images: str) -> list:
    """Une carte par processus : la premiere fait les images paires, la seconde les impaires."""
    try:
        n = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True).stdout.count("GPU ")
    except OSError:
        n = 0
    if not n and not os.environ.get("GAG_SANS_CARTE"):
        raise RuntimeError("aucune carte graphique")
    n = max(1, n)
    lances = []
    for i in range(n):
        env = dict(os.environ, CUDA_VISIBLE_DEVICES=str(i), GAG_ASSETS=os.path.join(TRAVAIL, "assets"))
        j = open(os.path.join(TRAVAIL, f"journal{i}.txt"), "w")
        lances.append((subprocess.Popen([python, os.path.join(TRAVAIL, ORDRE["script"]), images, *ORDRE["args"], f"l={ORDRE['largeur']}", f"ech={ORDRE['echantillons']}", f"images={ORDRE['images']}", f"part={i}/{n}"],
                                        stdout=j, stderr=subprocess.STDOUT, env=env, cwd=TRAVAIL), j))
    fin = time.time() + 3600 * float(ORDRE["heures_max"])
    temps, codes = [], []
    for i, (p, j) in enumerate(lances):
        try:
            codes.append(p.wait(timeout=max(1, fin - time.time())))
        except subprocess.TimeoutExpired:
            p.kill()
            codes.append("duree maximale atteinte")
        j.close()
        with open(j.name, errors="replace") as f:
            t = f.read()
        temps += [float(x) for x in re.findall(r"^IMAGE \d+ ([\d.]+)", t, re.M)]
        print(t[-1200:], flush=True)
        if codes[-1]:
            codes[-1] = f"carte {i}, {codes[-1]} : {t.strip()[-400:]}"
    if any(codes):
        raise RuntimeError(" // ".join(str(c) for c in codes if c))
    return temps


def main() -> None:
    r, t0 = {"id": ORDRE["id"]}, time.time()
    sortie = os.getcwd()
    try:
        os.makedirs(TRAVAIL, exist_ok=True)
        for nom, adresse in ORDRE["entrees"].items():
            q = os.path.join(TRAVAIL, nom)
            os.makedirs(os.path.dirname(q), exist_ok=True)
            urllib.request.urlretrieve(adresse, q)
        print("fichiers recus :", ", ".join(ORDRE["entrees"]), flush=True)
        python = installer()
        r["installation"] = round(time.time() - t0)
        images = os.path.join(TRAVAIL, "images")
        temps = calculer(python, images)
        r["images"], r["secondes_par_image"] = len(temps), round(sum(temps) / max(1, len(temps)), 1)
        video = os.path.join(sortie, ORDRE["gag"] + ".mp4")
        ff = etape("ffmpeg", [python, "-c", "import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())"]).strip().splitlines()[-1]
        etape("video", [ff, "-v", "error", "-y", "-framerate", "24", "-pattern_type", "glob", "-i", os.path.join(images, "*.jpg"), "-c:v", "libx264", "-crf", "15", "-preset", "slow", "-pix_fmt", "yuv420p", "-movflags", "+faststart", video])
        with open(video, "rb") as f:
            urllib.request.urlopen(urllib.request.Request(ORDRE["depot"], data=f.read(), method="PUT", headers={"Content-Type": "video/mp4"}), timeout=600).close()
        r["depot"] = "ok"
    except Exception as e:
        r["erreur"] = f"{type(e).__name__} {str(e)[-800:]}"
    r["minutes"] = round((time.time() - t0) / 60, 1)
    with open(os.path.join(sortie, "resultat.json"), "w") as f:
        json.dump(r, f, ensure_ascii=False, indent=1)
    print(r, flush=True)


main()

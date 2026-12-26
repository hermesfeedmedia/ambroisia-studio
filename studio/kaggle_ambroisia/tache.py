"""Calcule des plans d'Ambroisia sur les cartes graphiques de Kaggle, puis depose les images alpha sur R2. Les adresses R2 sont temporaires ; aucune cle ici. Accord de LH le 26/12 a 19:37.
ORDRE : id, episode, reglages ({"plans": ..., "de": ..., "a": ..., "cadre": ...} par prise), largeur, echantillons, heures_max, entrees (adresses des morceaux de moteur.tar, dans l'ordre), depots (une adresse par lot d'images), par_lot, bilan (adresse).
Essai sans carte : AMB_SANS_CARTE=1 AMB_PYTHON=<python avec bpy> AMB_TRAVAIL=<dossier>."""
import io, json, os, re, shutil, subprocess, sys, tarfile, time, urllib.request
ORDRE = json.loads(r'''__ORDRE__''')
TRAVAIL = os.environ.get("AMB_TRAVAIL", "/tmp/ambroisia")
SANS_CARTE = bool(os.environ.get("AMB_SANS_CARTE"))


def installer() -> str:
    if os.environ.get("AMB_PYTHON"):
        return os.environ["AMB_PYTHON"]
    subprocess.run("apt-get update -qq; apt-get install -y -qq libxrender1 libxi6 libxkbcommon0 libsm6 libice6 libgl1 libegl1 libxxf86vm1 libxfixes3", shell=True, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for c in ([sys.executable, "-m", "pip", "install", "-q", "uv"], [sys.executable, "-m", "uv", "venv", "-q", "--clear", "-p", "3.13", "/tmp/studio"],
              [sys.executable, "-m", "uv", "pip", "install", "-q", "-p", "/tmp/studio/bin/python", "bpy==5.3.0", "numpy", "pillow"]):
        p = subprocess.run(c, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        if p.returncode:
            raise RuntimeError(f"installation : {p.stdout.strip()[-400:]}")
    return "/tmp/studio/bin/python"


def calculer(python: str) -> list:
    """Une carte par processus, une image sur n chacun ; les prises se suivent."""
    try:
        n = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True).stdout.count("GPU ")
    except OSError:
        n = 0
    if not n and not SANS_CARTE:
        raise RuntimeError("aucune carte graphique")
    n, fin, temps = max(1, n), time.time() + 3600 * float(ORDRE["heures_max"]), []
    for k, prise in enumerate(ORDRE["reglages"]):
        lances = []
        for i in range(n):
            o = {"sortie": "rendu", "episode": ORDRE["episode"], **prise, "l": ORDRE["largeur"], "ech": ORDRE["echantillons"], "part": f"{i}/{n}", "reprise": 1}
            o["cpu" if SANS_CARTE else "carte"] = os.cpu_count() if SANS_CARTE else "CUDA"
            j = open(os.path.join(TRAVAIL, f"journal{k}_{i}.txt"), "w")
            lances.append((subprocess.Popen([python, os.path.join(TRAVAIL, "HFW/scripts/studio/personnages/ambroisia_scene16.py"), ",".join(f"{a}={b}" for a, b in o.items())], stdout=j, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=dict(os.environ, CUDA_VISIBLE_DEVICES=str(i))), j))
        for i, (p, j) in enumerate(lances):
            try:
                c = p.wait(timeout=max(1, fin - time.time()))
            except subprocess.TimeoutExpired:
                [q.kill() for q, _ in lances]
                raise RuntimeError(f"prise {k} : duree maximale atteinte")
            j.close()
            t = open(j.name, errors="replace").read()
            temps += [float(x) for x in re.findall(r"^IMAGE \d+ ([\d.]+)", t, re.M)]
            if c or "FINI" not in t:
                raise RuntimeError(f"prise {k}, carte {i}, code {c} : {t.strip()[-500:]}")
    return temps


def deposer(adresse: str, corps: bytes) -> None:
    for essai in range(3):
        try:
            urllib.request.urlopen(urllib.request.Request(adresse, data=corps, method="PUT", headers={"Content-Type": "application/octet-stream"}), timeout=900).close()
            return
        except OSError:
            if essai == 2:
                raise
            time.sleep(20)


def main() -> None:
    r, t0, sortie = {"id": ORDRE["id"]}, time.time(), os.getcwd()
    try:
        os.makedirs(TRAVAIL, exist_ok=True)
        q = os.path.join(TRAVAIL, "moteur.tar")
        with open(q, "wb") as h:
            for adresse in ORDRE["entrees"]:
                with urllib.request.urlopen(adresse, timeout=600) as f:
                    shutil.copyfileobj(f, h)
        with tarfile.open(q) as f:
            f.extractall(TRAVAIL, filter="data")
        python = installer()
        r["installation"] = round(time.time() - t0)
        temps = calculer(python)
        d = os.path.join(TRAVAIL, "HFW/lab/ps2/rendus/mocap_Asepties/rendu")
        L = sorted(x for x in os.listdir(d) if re.fullmatch(r"H\d{4}\.png", x))
        r["images"], r["secondes_par_image"] = len(L), round(sum(temps) / max(1, len(temps)), 1)
        n = ORDRE["par_lot"]
        for k in range(0, len(L), n):
            b = io.BytesIO()
            with tarfile.open(fileobj=b, mode="w") as f:
                for x in L[k:k + n]:
                    f.add(os.path.join(d, x), x)
            deposer(ORDRE["depots"][k // n], b.getvalue())
        r["depot"] = "ok"
    except Exception as e:
        r["erreur"] = re.sub(r"https?://\S+", "<adresse>", f"{type(e).__name__} {str(e)[-800:]}")
    r["minutes"] = round((time.time() - t0) / 60, 1)
    deposer(ORDRE["bilan"], json.dumps(r, ensure_ascii=False, indent=1).encode())
    with open(os.path.join(sortie, "resultat.json"), "w") as f:
        json.dump(r, f, ensure_ascii=False, indent=1)
    print(r, flush=True)


main()

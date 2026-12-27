"""Script privé Kaggle. Aucune connexion au magasin."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time

TRELLIS = "193e0502b5cb3eb5997ec457d5340e95d09b158e"
DINO = "7764ea0f912e53c92e82eb78a2a1631e92725fc8"
POIDS = "25e0d31ffbebe4b5a97464dd851910efc3002d96"
DINO_SHA = "36e4deffbaef061a2576705b0c36f93621e2ae20bf6274694821b0b492551b51"
MODELE = "microsoft/TRELLIS-image-large"
LOT = {}  # INJECTION
RACINE = Path("/tmp/TRELLIS")
PY = "/tmp/trellis-env/bin/python"


def installer():
    os.environ.update(MAX_JOBS="2", CUDA_VISIBLE_DEVICES="0")
    commandes = [
        ["git", "clone", "--no-checkout", "https://github.com/microsoft/TRELLIS.git", str(RACINE)],
        ["git", "-C", str(RACINE), "checkout", "--detach", TRELLIS],
        ["git", "-C", str(RACINE), "submodule", "update", "--init", "--recursive"],
        [sys.executable, "-m", "pip", "install", "uv==0.8.22"],
        [sys.executable, "-m", "uv", "venv", "-p", "3.11.13", "/tmp/trellis-env"],
        [sys.executable, "-m", "uv", "pip", "install", "--python", PY, "pip==25.2", "setuptools==80.9.0"],
        [PY, "-m", "pip", "install", "torch==2.4.0", "torchvision==0.19.0",
         "xformers==0.0.27.post2", "--index-url", "https://download.pytorch.org/whl/cu121"],
        [PY, "-m", "pip", "install", "numpy==1.26.4", "pillow==11.3.0", "scipy==1.13.1",
         "easydict==1.13", "tqdm==4.67.1", "rembg==2.0.61", "onnxruntime==1.20.1",
         "opencv-python-headless==4.11.0.86", "trimesh==4.5.3", "open3d==0.19.0",
         "plyfile==1.1.2", "spconv-cu120==2.3.6", "transformers==4.48.3",
         "huggingface_hub==0.28.1", "safetensors==0.5.2", "einops==0.8.1",
         "ninja==1.11.1.3", "imageio==2.37.0", "timm==1.0.14", "packaging==24.2",
         "git+https://github.com/EasternJournalist/utils3d.git@9a4eb15e4021b67b12c460c7057d642626897ec8"],
        [PY, "-m", "pip", "install", "kaolin==0.17.0", "-f",
         "https://nvidia-kaolin.s3.us-east-2.amazonaws.com/torch-2.4.0_cu121.html"],
    ]
    for i, cmd in enumerate(commandes):
        journal("installation", commande=i)
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run([PY, __file__, "calcul"], check=True)


def journal(etape, **infos):
    with open("journal.jsonl", "a", encoding="utf8") as f:
        f.write(json.dumps(dict(etape=etape, heure=time.time(), **infos)) + "\n")
    print("TRELLIS", etape, flush=True)


def moteur():
    os.environ.update(ATTN_BACKEND="xformers", SPCONV_ALGO="native")
    sys.path.insert(0, str(RACINE))
    import torch
    import trimesh
    from PIL import Image
    from trellis.pipelines import TrellisImageTo3DPipeline
    gpu = torch.cuda.get_device_properties(0)
    journal("carte", nom=gpu.name, octets=gpu.total_memory,
            revision=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=RACINE, text=True).strip())
    if gpu.total_memory < 15_000_000_000:
        raise MemoryError("carte trop petite")
    from huggingface_hub import snapshot_download
    from unittest.mock import patch
    chemin = snapshot_download(MODELE, revision=POIDS, allow_patterns=["pipeline.json", "ckpts/*"])
    os.environ["HF_HUB_OFFLINE"] = "1"
    fichier = Path(torch.hub.get_dir()) / "checkpoints/dinov2_vitl14_reg4_pretrain.pth"
    fichier.parent.mkdir(parents=True, exist_ok=True)
    torch.hub.download_url_to_file(
        "https://dl.fbaipublicfiles.com/dinov2/dinov2_vitl14/" + fichier.name,
        str(fichier), hash_prefix=DINO_SHA, progress=False)
    charger = torch.hub.load

    def encodeur(repo, name, pretrained):
        if (repo, name, pretrained) != ("facebookresearch/dinov2", "dinov2_vitl14_reg", True):
            raise ValueError("encodeur inattendu")
        return charger(repo + ":" + DINO, name, pretrained=True, trust_repo=True, skip_validation=True)

    with patch.object(torch.hub, "load", encodeur):
        pipeline = TrellisImageTo3DPipeline.from_pretrained(chemin)
    for nom in ("slat_decoder_gs", "slat_decoder_rf"):
        pipeline.models.pop(nom, None)
    pipeline.cuda()

    @torch.no_grad()
    def produire(image):
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        mesh = pipeline.run(Image.open(io.BytesIO(image)), seed=42, formats=["mesh"])["mesh"][0]
        xyz = mesh.vertices.detach().float().cpu().numpy()
        rgb = mesh.vertex_attrs[:, :3].float().clamp(0, 1).cpu().numpy()
        sommets = xyz[:, [0, 2, 1]].copy()
        sommets[:, 2] *= -1
        objet = trimesh.Trimesh(sommets, mesh.faces.cpu().numpy(),
                                vertex_colors=(rgb * 255).round().astype("uint8"), process=False)
        if not len(objet.faces):
            raise ValueError("maillage vide")
        journal("memoire", pic=torch.cuda.max_memory_reserved())
        return objet.export(file_type="glb")
    return produire


def calculer(lot, produire, dossier):
    bilan = {"modele": MODELE, "objets": {}}
    for cle, valeur in lot.items():
        debut = time.monotonic()
        journal("objet", cle=cle)
        try:
            image = base64.b64decode(valeur, validate=True)
            data = produire(image)
            (dossier / (cle + ".glb")).write_bytes(data)
            resultat = dict(sha256=hashlib.sha256(data).hexdigest(),
                            image=hashlib.sha256(image).hexdigest())
        except Exception as exc:
            resultat = dict(erreur=type(exc).__name__)
        resultat["secondes"] = round(time.monotonic() - debut, 2)
        bilan["objets"][cle] = resultat
        journal("fin", cle=cle, **resultat)
        (dossier / "bilan.json").write_text(json.dumps(bilan), encoding="utf8")


if __name__ == "__main__" and LOT:
    try:
        if sys.argv[1:] == ["calcul"]:
            journal("chargement")
            calculer(LOT, moteur(), Path.cwd())
        else:
            installer()
    except Exception as exc:
        journal("panne", erreur=type(exc).__name__)
        if not Path("bilan.json").exists():
            Path("bilan.json").write_text(json.dumps({"erreur": type(exc).__name__, "objets": {}}))

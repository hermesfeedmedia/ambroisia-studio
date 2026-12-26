"""Lanceur public. Les entrées exécutables sont figées par empreinte."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile

EMPREINTES = {
    "code": "96604b65288cc504b752a248f00820756bebc3b7a9bf22042772286dc638c9b7",
    "registre": "5bac2f023b81792f5d236154a9da963a157ae1d7dda1b7da5b6cfb3aabe11ff9",
}


def client_r2():
    import boto3
    from botocore.config import Config
    compte = os.environ.pop("CLOUDFLARE_ACCOUNT_ID").strip()
    return boto3.client(
        "s3", region_name="auto",
        endpoint_url=f"https://{compte}.r2.cloudflarestorage.com",
        aws_access_key_id=os.environ.pop("R2_ACCESS_KEY_ID").strip(),
        aws_secret_access_key=os.environ.pop("R2_SECRET_ACCESS_KEY").strip(),
        config=Config(signature_version="s3v4", retries={"total_max_attempts": 1}),
    )


def lancer(client, phase, dossier):
    def objet(nom):
        return dict(Bucket="ambroisia-studio", Key="exploitation/" + nom)

    def lire(nom, facultatif=False):
        try:
            reponse = client.get_object(**objet(nom))
        except client.exceptions.NoSuchKey:
            if facultatif:
                return None
            raise
        with reponse["Body"] as flux:
            contenu = flux.read()
        if nom in EMPREINTES and hashlib.sha256(contenu).hexdigest() != EMPREINTES[nom]:
            raise ValueError
        return contenu

    def creer(nom, contenu):
        client.put_object(**objet(nom), Body=contenu, IfNoneMatch="*")

    module = {"__file__": str(dossier / "module.py"), "__name__": "module"}
    exec(compile(lire("code"), module["__file__"], "exec"), module)
    module["en_ligne"](phase, lire, creer)


if __name__ == "__main__":
    # Bloquer aussi les sorties natives des sous-processus et les traces SDK.
    with open(os.devnull, "w") as nul:
        for fd in (1, 2):
            os.dup2(nul.fileno(), fd)
    try:
        lancer(client_r2(), sys.argv[1], Path(tempfile.mkdtemp()))
    except BaseException:
        sys.exit(1)

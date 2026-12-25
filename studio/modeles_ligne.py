"""Pose une vraie question a chaque modele gratuit, une seule fois, et range qui repond, en combien de temps et avec quelle qualite.
Sortie privee : R2 relecture_avis/_modeles.md. Aucun modele payant n'est appele ; aucune cle n'est affichee."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

import gag
from connexions import BUCKET, manque, note, resume

GEMINI = ["gemini-4-hydrogen", "gemini-helium", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]      # gratuits seulement
GROQ = ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"]
QUESTION = """Tu diriges un court gag muet en 3D, dix secondes, deux personnages, un decor de tournage.
Anecdote : pendant un tournage, le requin mecanique ne marchait presque jamais ; le realisateur a donc suggere sa presence au lieu de le montrer.
Mecaniques permises : chaise_soufflee, faux_pas_officiel, tout_ca_pour_ca, cadeau_dont_personne_ne_veut.
Reponds uniquement en JSON : {"mecanique": une des quatre, "pourquoi": une phrase, "temps": [trois actions visibles, sans parole], "chute": une phrase, "risque": ce qu'un spectateur pourrait ne pas comprendre}. En francais."""


def appeler(nom):
    if "/" in nom:
        url, tete = "https://api.groq.com/openai/v1/chat/completions", {"Authorization": "Bearer " + os.environ["GROQ_API_KEY"].strip()}
        corps = {"model": nom, "temperature": .7, "response_format": {"type": "json_object"}, "max_completion_tokens": 3000, "messages": [{"role": "user", "content": QUESTION}]}
    else:
        url, tete = f"https://generativelanguage.googleapis.com/v1beta/models/{nom}:generateContent", {"x-goog-api-key": os.environ["GEMINI_API_KEY"].strip()}
        corps = {"contents": [{"parts": [{"text": QUESTION}]}], "generationConfig": {"temperature": .7, "maxOutputTokens": 8000, "responseMimeType": "application/json"}}
    q = urllib.request.Request(url, json.dumps(corps).encode(), {"Content-Type": "application/json", "User-Agent": "hermes-studio/1", **tete})
    with urllib.request.urlopen(q, timeout=180) as f:
        r = json.load(f)
    s = r["choices"][0]["message"]["content"] if "/" in nom else "".join(p.get("text", "") for p in r["candidates"][0]["content"]["parts"] if not p.get("thought"))
    return json.loads(s[s.find("{"):s.rfind("}") + 1])


def main() -> int:
    m = manque("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "GEMINI_API_KEY")
    if m:
        note("Secrets", False, "absents : " + ", ".join(m))
        return 1
    L, bons = ["# Essai reel des modeles gratuits", "", f"Le {time.strftime('%d/%m/%Y %H:%M', time.gmtime())} UTC. Une question chacun, sans nouvel essai.", ""], 0
    for nom in GEMINI + (GROQ if not manque("GROQ_API_KEY") else []):
        t = time.time()
        try:
            r = appeler(nom)
            ok, d = True, f"{time.time() - t:.0f} s"
            L += [f"## {nom} : repond en {d}", "", "```json", json.dumps(r, ensure_ascii=False, indent=1), "```", ""]
        except urllib.error.HTTPError as e:
            corps = e.read()[:3000].decode(errors="replace")
            lim = "; ".join(dict.fromkeys(re.findall(r'"(?:quotaId|quotaValue)"\s*:\s*"([^"]+)"', corps)))
            ok, d = False, f"code {e.code}" + (f" ({lim})" if lim else "")
            L += [f"## {nom} : {d}", ""]
        except (OSError, ValueError, KeyError, IndexError) as e:
            ok, d = False, type(e).__name__
            L += [f"## {nom} : {d}", ""]
        bons += ok
        note(nom, ok, d)
        time.sleep(3)
    gag.client_r2().put_object(Bucket=BUCKET, Key="relecture_avis/_modeles.md", Body="\n".join(L).encode())
    resume("Modeles")
    return 0 if bons else 1


if __name__ == "__main__":
    sys.exit(main())

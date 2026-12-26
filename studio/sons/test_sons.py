import io
import json
import unittest
from unittest.mock import Mock, patch
import wave
import zipfile

import sons_ligne as s


def wav(niveau):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1,2,44100,0,"NONE",""))
        w.writeframes(bytes(8000)+niveau.to_bytes(2,"little")*4410+bytes(8000))
    return buf.getvalue()


class Banque(unittest.TestCase):
    def test_licences(self):
        def faux(url, limite):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf,"w") as z:
                for lot in ("dev","eval"):
                    licences = ["licenses/by-nc/3.0","licenses/sampling+/1.0","licenses/by/3.0",
                                "publicdomain/zero/1.0","licenses/by/4.0","licenses/by/3.0"]
                    meta = {str(i):dict(title="fart", uploader="" if i==4 else "abc", tags=[],
                              license="http://creativecommons.org/"+lic+"/") for i,lic in enumerate(licences)}
                    z.writestr(f"FSD50K.metadata/{lot}_clips_info_FSD50K.json",json.dumps(meta))
                    z.writestr(f"FSD50K.ground_truth/{lot}.csv",
                               "fname,labels\n0,Fart\n1,Fart\n2,Fart\n3,Fart\n4,Fart\n5,Music\n")
            return buf.getvalue()
        with patch.object(s,"sha",return_value=unittest.mock.ANY):
            cat=list(s.catalogue(faux))
        self.assertEqual([p["id"] for p in cat],["2","3","2","3"])
        self.assertEqual({p["id"] for p in s.candidats(cat,"pet")},{"3"})
        self.assertEqual(next(s.candidats(cat[:1],"pet"))["licence"],"CC BY 3.0")
        self.assertFalse(list(s.candidats(cat,"souk")))

    def test_audio(self):
        for v in (0,32767):
            with self.assertRaises(ValueError):
                s.traiter(wav(v),1)
        a,d = s.traiter(wav(2000),1)
        self.assertAlmostEqual(d,.13,places=3)
        self.assertEqual(a,s.traiter(wav(4000),1)[0])

    def test_choix(self):
        self.assertEqual(len(s.BESOINS),40)
        i={"pet":[{"duree":1},{"duree":3}]}
        self.assertEqual(s.choisir("pet",1,42,index=i),i["pet"][0])
        with self.assertRaises(ValueError):
            s.choisir("pet",0,42,index=i)

    def test_r2(self):
        client=Mock()
        client.get_paginator.return_value.paginate.return_value=[{"Contents":[{"Key":"sons/autre","Size":s.MAX}]}]
        i={"pet":[dict(fichier="sons/pet/1.wav",sha256=s.sha(b"audio"))]}
        def lire(p):
            return json.dumps(i).encode() if p.suffix==".json" else b"audio"
        with patch.object(s.Path,"read_bytes",lire):
            with self.assertRaises(ValueError):
                s.deposer(client,"test",s.RACINE,i)
            client.put_object.assert_not_called()
            client.get_paginator.return_value.paginate.return_value=[]
            s.deposer(client,"test",s.RACINE,i)
            self.assertEqual([a.kwargs["Key"] for a in client.put_object.call_args_list],
                             ["sons/pet/1.wav","sons/index.json"])
            i["pet"][0]["sha256"]="faux"
            with self.assertRaises(ValueError):
                s.deposer(client,"test",s.RACINE,i)

    def test_construction(self):
        def faux(cat,n):
            for i in range(4):
                ident = str(100+list(s.BESOINS).index(n)*4+i)
                yield dict(id=ident, licence="CC0", auteur="test", titre=n, mots=n,
                           source="https://example.org/"+ident, droits="CC0", url=ident)
        def telecharger(url,limite):
            # Le deuxième son de chaque série reproduit le premier à l'identique.
            i=int(url)
            if i%4==1:
                i-=1
            return wav(3000+i) + bytes(i)
        def audio(b,d):
            return b,.1
        with patch.object(s,"candidats",faux), patch.object(s,"traiter",audio), \
                patch.object(s.Path,"mkdir"), patch.object(s.Path,"write_bytes") as ecrire, \
                patch.object(s.Path,"write_text"):
            i=s.construire([],s.RACINE,telecharger)
            self.assertEqual(ecrire.call_count,120)
            self.assertEqual(len(s.fiche(i)["bruitages"]),5)
            with self.assertRaises(ValueError):
                s.construire([],s.RACINE,lambda url,limite:b"identique")

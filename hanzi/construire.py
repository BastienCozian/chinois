"""Construit la page Sinogrammes à partir de paquet.txt.

Usage :
  python -X utf8 construire.py

  1. lit paquet.txt et vérifie chaque mot (un caractère par syllabe, pinyin à chiffres) ;
  2. télécharge ce qui manque : le tracé de chaque caractère (traits/, données de Hanzi Writer),
     les sons (sons/, audio-cmn), la bibliothèque Hanzi Writer et le dictionnaire de Make Me a Hanzi (.cache/) ;
  3. tire du dictionnaire la clé et les composants de chaque caractère, et signale les composants
     sans sens français dans la section « composants » de paquet.txt ;
  4. écrit paquet.js et sw.js (cache hors ligne, version recalculée).
"""

import hashlib
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ICI = Path(__file__).resolve().parent
TRAITS = ICI / "traits"
SONS = ICI / "sons"
CACHE = ICI / ".cache"
# Un caractère (avec ou sans pinyin) suivi tout de suite de « (le son » : son sens manque.
SON_SANS_SENS = re.compile(r"[㐀-鿿\U00020000-\U0002ffff](?: [a-zāáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜü]+)? \(le son")

HANZI_WRITER = "https://cdn.jsdelivr.net/npm/hanzi-writer@3.7.2/dist/hanzi-writer.min.js"
DONNEES = "https://cdn.jsdelivr.net/npm/hanzi-writer-data@2.0.1/{}.json"
LICENCE_DONNEES = "https://cdn.jsdelivr.net/npm/hanzi-writer-data@2.0.1/ARPHICPL.TXT"
DICTIONNAIRE = "https://raw.githubusercontent.com/skishore/makemeahanzi/master/dictionary.txt"
AUDIO = "https://cdn.jsdelivr.net/gh/hugolpz/audio-cmn@master/64k/{}/cmn-{}.mp3"

RE_ID = re.compile(r"^[a-z0-9-]+$")
RE_SYLLABE = re.compile(r"^[a-zv]+[1-5]$")
# Description idéographique : opérateurs à deux ou trois composants
ARITE = {**{c: 2 for c in "⿰⿱⿴⿵⿶⿷⿸⿹⿺⿻"}, "⿲": 3, "⿳": 3}


def telecharger(url: str, cible: Path) -> bool:
    if cible.exists():
        return False
    cible.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=60) as r:
        cible.write_bytes(r.read())
    return True


def hexa(c: str) -> str:
    return f"{ord(c):X}"


def lire_paquet() -> tuple[list[dict], dict, dict, dict, list, dict]:
    listes, mots, composants, indices, confusions, contient = [], {}, {}, {}, [], {}
    erreurs, section = [], None
    for n, brute in enumerate((ICI / "paquet.txt").read_text(encoding="utf-8").splitlines(), 1):
        l = brute.strip()
        if not l or l.startswith("# ") or l == "#":
            continue
        if l.startswith("## "):
            ident, _, titre = l[3:].partition("|")
            section = ident.strip()
            if section not in ("composants", "indices", "confusions", "contient"):
                listes.append({"id": section, "titre": titre.strip(), "mots": []})
            continue
        champs = [c.strip() for c in l.split("|")]
        if section == "composants":
            composants[champs[0]] = champs[1]
            continue
        if section == "indices":
            if len(champs) != 3 or not (champs[1] or champs[2]):
                erreurs.append(f"ligne {n} : indice : « caractère | origine | astuce », l'une au moins remplie")
            elif len(champs[0]) == 1 and champs[0] in champs[1] + champs[2]:
                erreurs.append(f"ligne {n} : l'indice de {champs[0]} ne doit pas contenir ce caractère")
            elif m := SON_SANS_SENS.search(champs[1]):
                erreurs.append(f"ligne {n} : composant de son sans son sens ({m.group(0)}) : "
                               "écrire « 门 mén « porte » (le son) » (consigne du 2 décembre 2026)")
            else:
                indices[champs[0]] = {"origine": champs[1], "astuce": champs[2]}
            continue
        if section == "confusions":
            if len(champs) != 3 or not all(champs):
                erreurs.append(f"ligne {n} : confusion : « caractère | caractère | message »")
            else:
                confusions.append({"a": champs[0], "b": champs[1], "texte": champs[2]})
            continue
        if section == "contient":
            if len(champs) != 2 or len(champs[0]) != 1 or not champs[1]:
                erreurs.append(f"ligne {n} : contient : « caractère | composants séparés par des espaces »")
            else:
                contient[champs[0]] = champs[1].split()
            continue
        if section is None or len(champs) != 6:
            erreurs.append(f"ligne {n} : six champs attendus, ou ligne hors liste")
            continue
        ident, hz, py, sens, son, remarque = champs
        syllabes = py.split()
        if not RE_ID.match(ident) or ident in mots:
            erreurs.append(f"ligne {n} : id « {ident} » invalide ou déjà pris")
        if len(syllabes) != len(hz) or not all(RE_SYLLABE.match(s) for s in syllabes):
            erreurs.append(f"ligne {n} : « {py} » ne donne pas une syllabe à chiffres par caractère de {hz}")
        if son and son != "aucun" and not re.fullmatch(r"syllabe [a-zv]+[1-4]", son):
            erreurs.append(f"ligne {n} : son « {son} » : vide, « aucun » ou « syllabe zhi1 »")
        mots[ident] = {"hz": hz, "py": syllabes, "sens": sens, "son": son, "remarque": remarque, "liste": section}
        listes[-1]["mots"].append(ident)
    for m in mots.values():
        for cle in set(m["hz"]) | ({m["hz"]} if len(m["hz"]) > 1 else set()):
            if cle not in indices:
                erreurs.append(f"pas d'indice pour {cle} (section « indices »)")
    if erreurs:
        sys.exit("paquet.txt :\n  " + "\n  ".join(erreurs))
    return listes, mots, composants, indices, confusions, contient


def homophones(mots: dict) -> dict:
    """Mots qui se disent exactement pareil (mêmes syllabes, mêmes tons) : une seule carte d'écoute pour le groupe.

    Clé du groupe : « = » + les syllabes collées (=mu4), qui ne peut pas être un id de mot. Le groupe n'a de carte
    que si l'un de ses mots a un son ; on joue le premier, dans l'ordre du paquet.
    """
    par_son: dict[str, list[str]] = {}
    for ident, m in mots.items():
        par_son.setdefault("=" + "".join(m["py"]), []).append(ident)
    groupes = {}
    for cle, ids in par_son.items():
        avec_son = [i for i in ids if mots[i]["son"] != "aucun"]
        if len(ids) > 1 and avec_son:
            groupes[cle] = {"mots": ids, "son": avec_son[0]}
            for i in ids:
                mots[i]["homophone"] = cle
    return groupes


def feuilles(ids: str) -> list[str]:
    """Composants d'une description idéographique (⿰亻尔 → 亻 尔), sans les inconnus (？)."""
    pile, sortie = list(ids), []
    def lire() -> None:
        c = pile.pop(0)
        if c in ARITE:
            for _ in range(ARITE[c]):
                lire()
        elif c not in "？?":
            sortie.append(c)
    try:
        lire()
    except IndexError:
        pass
    return sortie


def caracteres(mots: dict, composants: dict, indices: dict) -> dict:
    telecharger(DICTIONNAIRE, CACHE / "dictionary.txt")
    dico = {}
    for l in (CACHE / "dictionary.txt").read_text(encoding="utf-8").splitlines():
        d = json.loads(l)
        dico[d["character"]] = d
    infos, manquants = {}, set()
    for m in mots.values():
        for c, s in zip(m["hz"], m["py"]):
            if c in infos:
                continue
            if telecharger(DONNEES.format(urllib.parse.quote(c)), TRAITS / f"{hexa(c)}.json"):
                print(f"  tracé de {c} téléchargé")
            d = dico.get(c, {})
            ety = d.get("etymology") or {}
            ids = d.get("decomposition", "？")
            # Décomposition incomplète (？) : on n'en montre rien, une partie seule tromperait (耳 → 二)
            parties = [] if "？" in ids else [p for p in feuilles(ids) if p != c]
            def decrit(p: str) -> list[str]:
                if p not in composants:
                    manquants.add(p)
                py = (dico.get(p) or {}).get("pinyin") or [""]
                return [p, py[0], composants.get(p, "")]
            infos[c] = {
                "hex": hexa(c),
                "indice": indices[c],
                "cle": d.get("radical", ""),
                "parties": [decrit(p) for p in parties],
                "semantique": ety.get("semantic", "") if ety.get("type") == "pictophonetic" else "",
                "phonetique": ety.get("phonetic", "") if ety.get("type") == "pictophonetic" else "",
            }
            if infos[c]["cle"] and infos[c]["cle"] not in parties and infos[c]["cle"] != c:
                infos[c]["cleSens"] = composants.get(infos[c]["cle"], "")
                if infos[c]["cle"] not in composants:
                    manquants.add(infos[c]["cle"])
    if manquants:
        print("Composants sans sens français (section « composants » de paquet.txt) : " + " ".join(sorted(manquants)))
    return infos


def lier_confusions(infos: dict, confusions: list, contient: dict) -> None:
    """« Ne pas confondre » : chaque caractère reçoit les numéros des confusions qui le touchent (lui-même,
    l'une de ses parties ou sa clé). La section « contient » de paquet.txt complète une décomposition
    que Make Me a Hanzi laisse incomplète (页 = ⿱？贝) ; elle vaut aussi pour les caractères qui ont ce
    composant pour partie ou pour clé (题, clé 页, contient donc 贝)."""
    vues = set()
    for c, i in infos.items():
        presents = {c, i["cle"], *(p[0] for p in i["parties"])}
        presents |= {x for p in presents for x in contient.get(p, [])}
        ks = [k for k, x in enumerate(confusions) if x["a"] in presents or x["b"] in presents]
        if ks:
            i["confusions"] = ks
            vues.update(ks)
    for k, x in enumerate(confusions):
        if k not in vues:
            print(f"Confusion {x['a']} / {x['b']} : aucun caractère du paquet ne la contient, elle ne s'affiche nulle part.")


def sons(mots: dict) -> None:
    for ident, m in mots.items():
        if m["son"] == "aucun":
            continue
        if m["son"]:
            url = AUDIO.format("syllabs", m["son"].split()[1])
        else:
            url = AUDIO.format("hsk", urllib.parse.quote(m["hz"]))
        try:
            if telecharger(url, SONS / f"{ident}.mp3"):
                print(f"  son de {m['hz']} téléchargé")
        except Exception as e:
            sys.exit(f"Son introuvable pour {m['hz']} ({url}) : {e}. Mettre « aucun » ou « syllabe … » dans paquet.txt.")


def ecrire(listes: list, mots: dict, infos: dict, indices: dict, groupes: dict, confusions: list) -> None:
    for m in mots.values():
        if len(m["hz"]) > 1:
            m["motAMot"] = indices[m["hz"]]["origine"]
        m["son"] = m["son"] != "aucun"
    paquet = {"listes": listes, "mots": mots, "caracteres": infos, "homophones": groupes, "confusions": confusions}
    (ICI / "paquet.js").write_text("// Généré par construire.py à partir de paquet.txt : ne pas modifier à la main.\n"
                                   "const PAQUET = " + json.dumps(paquet, ensure_ascii=False, indent=1) + ";\n", encoding="utf-8")
    # Manifeste et icônes : ceux de la page Pinyin, une seule appli pour les deux pages
    fichiers = ["./", "index.html", "hanzi.css", "app.js", "hanzi.js", "paquet.js", "carte.js", "hanzi-writer.min.js",
                "../manifest.json", "../icone-180.png", "../icone-512.png",
                "../style.css", "../srs.js", "../profil.js", "../niveau.js", "../ton.js", "../voix.js"]
    fichiers += sorted(f"traits/{i['hex']}.json" for i in infos.values())
    fichiers += sorted(f"sons/{p.name}" for p in SONS.glob("*.mp3") if p.stem in mots)
    h = hashlib.sha1()
    for f in fichiers[1:]:
        h.update((ICI / f).read_bytes())
    sw = (ICI / "sw.js").read_text(encoding="utf-8") if (ICI / "sw.js").exists() else ""
    corps = sw.split("// --- fin de l'en-tête ---\n", 1)[1]
    (ICI / "sw.js").write_text("// Généré par construire.py : ne pas modifier l'en-tête à la main.\n"
                               "// Cache hors ligne : la page marche sans réseau une fois ouverte.\n"
                               f'const VERSION = "hanzi-{h.hexdigest()[:10]}";\n'
                               "const FICHIERS = " + json.dumps(fichiers, ensure_ascii=False, indent=1) + ";\n"
                               "// --- fin de l'en-tête ---\n" + corps, encoding="utf-8")


def main() -> None:
    listes, mots, composants, indices, confusions, contient = lire_paquet()
    if telecharger(HANZI_WRITER, ICI / "hanzi-writer.min.js"):
        print("  Hanzi Writer téléchargé")
    telecharger(LICENCE_DONNEES, ICI / "ARPHICPL.TXT")
    infos = caracteres(mots, composants, indices)
    lier_confusions(infos, confusions, contient)
    sons(mots)
    groupes = homophones(mots)
    ecrire(listes, mots, infos, indices, groupes, confusions)
    # Écoute : une carte par mot qui a un son, sauf les homophones, qui partagent une carte par groupe
    n = 3 * len(mots) + sum(1 for m in mots.values() if m["son"] and "homophone" not in m) + len(groupes)
    print(f"{len(mots)} mots, {len(infos)} caractères, {n} cartes.")
    for cle, g in groupes.items():
        print(f"  Homophones {cle[1:]} : " + " ".join(mots[i]["hz"] for i in g["mots"]) + " (une carte d'écoute commune)")


if __name__ == "__main__":
    main()

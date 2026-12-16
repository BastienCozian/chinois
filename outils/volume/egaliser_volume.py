"""Égalise le volume des sons mp3, sans les réencoder (consigne du 16 décembre 2026 : « certains sons ne sont pas
au même volume »).

    python -X utf8 outils/volume/egaliser_volume.py hanzi/sons audio ../assets          (mesure, puis ajuste)
    python -X utf8 outils/volume/egaliser_volume.py --essai hanzi/sons                   (mesure seulement)

1. Mesure : Edge (ou Chrome) sans fenêtre décode chaque fichier et mesure son niveau « actif » (silences exclus,
   pondération proche de celle de la norme EBU R128) et sa crête (`mesure.html`, piloté par `piloter.js`, Node 22+).
   Pas de ffmpeg sur le poste : le navigateur sert de décodeur.
2. Ajustement : comme MP3Gain, on change le champ global_gain de chaque granule des trames mp3. Le décodeur
   multiplie alors tout le signal par 2^(1/4) par pas, soit 1,5 dB : rien n'est réencodé, rien ne se perd, et on
   peut revenir en arrière en appliquant le pas opposé. Seul défaut : le pas de 1,5 dB, d'où ±0,75 dB d'écart résiduel.
3. Plafond : on ne monte jamais un fichier au point que sa crête dépasse PLAFOND (pas de saturation). Un
   enregistrement très « pointu » peut donc rester un peu sous la cible ; le script le signale.

Le script est idempotent : un fichier déjà à la cible (à moins d'un demi-pas) n'est pas touché. Le relancer après
chaque nouveau son (`hanzi/construire.py` le rappelle quand il en télécharge un).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ICI = Path(__file__).resolve().parent
# dB, niveau actif visé. Les mots du HSK de Yue Tan sont vers -13,5 et les syllabes de Chen Wang vers -11, mais
# beaucoup ont déjà leurs crêtes près de la pleine échelle : à -16, 97 % des sons des Caractères peuvent l'atteindre
# sans saturer (mesure du 16 décembre 2026). Mieux vaut tout baisser un peu que laisser les sons faibles en dessous.
CIBLE = -16.0
PLAFOND = -0.5     # dB sous la pleine échelle : crête maximale après ajustement
PAS_DB = 1.505     # 20·log10(2^(1/4)) : un cran de global_gain
NAVIGATEURS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
]

DEBITS = {1: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
          2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]}
FREQUENCES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


def navigateur() -> str:
    for n in NAVIGATEURS:
        if Path(n).exists():
            return n
    for n in ("msedge", "chrome", "chromium", "google-chrome"):
        if shutil.which(n):
            return shutil.which(n)
    sys.exit("Ni Edge ni Chrome trouvé : il sert de décodeur mp3 pour la mesure.")


def mesurer(fichiers: list[Path]) -> dict[str, dict]:
    with tempfile.TemporaryDirectory() as d:
        liste, sortie = Path(d) / "liste.json", Path(d) / "mesures.json"
        liste.write_text(json.dumps([str(f) for f in fichiers]), encoding="utf-8")
        subprocess.run(["node", str(ICI / "piloter.js"), navigateur(), str(liste), str(sortie)], check=True)
        return json.loads(sortie.read_text(encoding="utf-8"))


def debut_audio(b: bytes) -> int:
    """Saute l'étiquette ID3v2 éventuelle."""
    if b[:3] == b"ID3":
        return 10 + ((b[6] << 21) | (b[7] << 14) | (b[8] << 7) | b[9])
    return 0


def changer_gain(donnees: bytes, pas: int) -> tuple[bytes, int, int]:
    """Ajoute `pas` au global_gain de chaque granule de chaque trame (MPEG 1, 2 ou 2.5, couche III, sans CRC ou avec).
    Renvoie les octets, le nombre de trames modifiées et le nombre de granules bloquées à 0 ou 255."""
    b = bytearray(donnees)
    fin = len(b) - (128 if b[-128:-125] == b"TAG" else 0)
    i, trames, bornes = debut_audio(b), 0, 0
    while i + 4 <= fin:
        if not (b[i] == 0xFF and b[i + 1] & 0xE0 == 0xE0):
            i += 1
            continue
        version, couche = (b[i + 1] >> 3) & 3, (b[i + 1] >> 1) & 3
        crc = not (b[i + 1] & 1)
        i_debit, i_freq, rembourrage = b[i + 2] >> 4, (b[i + 2] >> 2) & 3, (b[i + 2] >> 1) & 1
        mode = b[i + 3] >> 6
        if version == 1 or couche != 1 or i_debit in (0, 15) or i_freq == 3:
            i += 1  # faux synchronisme, ou format que l'on ne sait pas traiter
            continue
        mpeg1 = version == 3
        longueur = (144 if mpeg1 else 72) * DEBITS[1 if mpeg1 else 2][i_debit] * 1000 // FREQUENCES[version][i_freq] + rembourrage
        if i + longueur > fin:
            break
        nch = 1 if mode == 3 else 2
        # Position (en bits, depuis le début de l'information annexe) du global_gain de chaque granule et canal
        if mpeg1:
            tete, bloc, granules = 9 + (5 if nch == 1 else 3) + 4 * nch, 59, 2
        else:
            tete, bloc, granules = 8 + (1 if nch == 1 else 2), 63, 1
        base = (i + 4 + (2 if crc else 0)) * 8
        for g in range(granules):
            for c in range(nch):
                debut_bloc = base + tete + (g * nch + c) * bloc
                longueur_p23 = lire_bits(b, debut_bloc, 12)
                pos = debut_bloc + 21
                v = lire_bits(b, pos, 8)
                if longueur_p23 == 0:
                    continue  # granule sans données (trame Xing/Info, silence, canal latéral muet) : rien à amplifier
                n = v + pas
                if n < 0 or n > 255:
                    bornes += 1
                    n = min(255, max(0, n))
                ecrire_bits(b, pos, 8, n)
        trames += 1
        i += longueur
    return bytes(b), trames, bornes


def lire_bits(b: bytearray, pos: int, n: int) -> int:
    v = 0
    for k in range(pos, pos + n):
        v = (v << 1) | ((b[k >> 3] >> (7 - (k & 7))) & 1)
    return v


def ecrire_bits(b: bytearray, pos: int, n: int, v: int) -> None:
    for k in range(n):
        bit = (v >> (n - 1 - k)) & 1
        o, m = (pos + k) >> 3, 1 << (7 - ((pos + k) & 7))
        b[o] = (b[o] | m) if bit else (b[o] & ~m)


def pas_voulus(m: dict, cible: float, plafond: float) -> tuple[int, bool]:
    """Crans à appliquer, et si le plafond de crête a retenu la montée."""
    pas = round((cible - m["niveau"]) / PAS_DB)
    retenu = False
    while pas > 0 and m["crete"] + pas * PAS_DB > plafond:
        pas -= 1
        retenu = True
    return pas, retenu


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("chemins", nargs="+", help="dossiers ou fichiers mp3")
    ap.add_argument("--essai", action="store_true", help="mesurer et annoncer, sans rien modifier")
    ap.add_argument("--cible", type=float, default=CIBLE)
    ap.add_argument("--plafond", type=float, default=PLAFOND)
    a = ap.parse_args()
    fichiers = []
    for c in map(Path, a.chemins):
        fichiers += sorted(c.glob("*.mp3")) if c.is_dir() else [c]
    fichiers = [f.resolve() for f in fichiers]
    print(f"Mesure de {len(fichiers)} fichiers…")
    mesures = mesurer(fichiers)
    changes, retenus = [], []
    for f in fichiers:
        m = mesures.get(str(f))
        if not m or "erreur" in m:
            print(f"  {f.name} : mesure impossible ({m and m.get('erreur')})")
            continue
        pas, retenu = pas_voulus(m, a.cible, a.plafond)
        # Un granule qui buterait sur la borne (0 ou 255) ne suivrait pas les autres : un cran de moins
        brut = f.read_bytes()
        donnees, trames, bornes = changer_gain(brut, pas)
        while bornes and pas:
            pas -= 1 if pas > 0 else -1
            retenu = True
            donnees, trames, bornes = changer_gain(brut, pas)
        apres = m["niveau"] + pas * PAS_DB
        if retenu and abs(a.cible - apres) > 0.75:
            retenus.append(f"{f.name} ({apres:.1f} dB)")
        if pas == 0:
            continue
        if not trames:
            print(f"  {f.name} : aucune trame mp3 reconnue, laissé tel quel")
            continue
        changes.append((f, pas, m["niveau"], apres))
        if not a.essai:
            f.write_bytes(donnees)
    for f, pas, avant, apres in changes:
        print(f"  {f.parent.name}/{f.name} : {avant:6.1f} → {apres:6.1f} dB ({'+' if pas > 0 else ''}{pas * PAS_DB:.1f} dB)")
    print(f"{len(changes)} fichiers {'à ajuster' if a.essai else 'ajustés'} sur {len(fichiers)}, cible {a.cible} dB.")
    if retenus:
        print(f"Restés loin de la cible, faute de marge (crête ou gain) : {', '.join(retenus)}.")


if __name__ == "__main__":
    main()

"""
tools/voice_pack.py
===================

Installiert ein Voice-Pack fuer den lokalen Caller.

Unterstuetzte Quellen:
  * ZIP-Datei im darts-caller-Format (aeusseres ZIP mit Template-CSV und
    innerem ZIP; Dateinamen sind nur Nummern, die CSV liefert die Keys).
    Diese Packs gibt es z. B. hier:
    https://darts-downloads.peschi.org/soundfiles/openai/de-DE-onyx-MALE.zip
  * ZIP-Datei, deren Audiodateien bereits nach Sound-File-Keys benannt sind
    (0.mp3, t20.mp3, bull.mp3, ...).

Beispiele:
    python tools/voice_pack.py install de-DE-onyx-MALE.zip
    python tools/voice_pack.py install https://darts-downloads.peschi.org/...zip
    python tools/voice_pack.py install pack.zip --name de-DE-eigene-stimme

Der Caller spielt danach nur die Clips ab, die Vision180 wirklich braucht
(0-180, d1-d20, t1-t20, bull, outside, busted, gameon, gameshot ...).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import tempfile
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

WANTED: list[str] = [str(number) for number in range(181)]
WANTED += [f"d{number}" for number in range(1, 21)]
WANTED += [f"t{number}" for number in range(1, 21)]
WANTED += [
    "bull",
    "sbull",
    "bullseye",
    "outside",
    "busted",
    "gameon",
    "matchon",
    "matchshot",
    "you_require",
]
WANTED += [f"gameshot_l{number}_n" for number in range(1, 21)]
WANTED += [f"leg_{number}" for number in range(1, 21)]
WANTED += [f"set_{number}" for number in range(1, 21)]

AUDIO_EXTENSIONS = (".mp3", ".wav")


def _download(url: str) -> bytes:
    print(f"Lade {url} ...", flush=True)
    with urllib.request.urlopen(url, timeout=120) as response:
        return response.read()


def _read_zip(data: bytes) -> tuple[zipfile.ZipFile, str]:
    """Oeffnet das ZIP; bei darts-caller-Packs das innere Audio-ZIP."""
    outer = zipfile.ZipFile(io.BytesIO(data))
    inner_names = [
        name for name in outer.namelist() if name.lower().endswith(".zip")
    ]
    if inner_names:
        inner = zipfile.ZipFile(io.BytesIO(outer.read(inner_names[0])))
        return inner, outer.read(
            next(
                (name for name in outer.namelist() if name.lower().endswith(".csv")),
                None,
            )
            or b""
        ).decode("utf-8-sig", errors="replace")
    csv_names = [name for name in outer.namelist() if name.lower().endswith(".csv")]
    template = ""
    if csv_names:
        template = outer.read(csv_names[0]).decode("utf-8-sig", errors="replace")
    return outer, template


def _key_map(archive: zipfile.ZipFile, template: str) -> dict[str, str]:
    """Bildet Sound-File-Key -> Dateiname im ZIP."""
    entries = [name for name in archive.namelist() if not name.endswith("/")]
    audio = [
        name
        for name in entries
        if os.path.splitext(name)[1].lower() in AUDIO_EXTENSIONS
    ]
    if not audio:
        raise SystemExit("Keine Audio-Dateien im ZIP gefunden")

    rows = [line for line in template.splitlines() if line.strip()]
    key_to_entry: dict[str, str] = {}

    # darts-caller-Format: Dateinamen enthalten eine laufende Nummer, die CSV
    # listet pro Zeile die zugehoerigen Keys.
    indexed: dict[int, str] = {}
    for name in audio:
        match = re.search(r"(\d{5})", os.path.basename(name))
        if match:
            indexed.setdefault(int(match.group(1)), name)
    if rows and indexed:
        for index, row in enumerate(rows):
            entry = indexed.get(index)
            if entry is None:
                continue
            for key in (part.strip() for part in row.split(";")[1:]):
                if key and key not in key_to_entry:
                    key_to_entry[key] = entry
        if key_to_entry:
            return key_to_entry

    # Einfaches Format: Dateiname ist bereits der Key.
    for name in audio:
        stem = os.path.splitext(os.path.basename(name))[0]
        key = stem.split("+", 1)[0].strip().lower()
        if key:
            key_to_entry.setdefault(key, name)
    return key_to_entry


def install(source: str, name: str | None, out_root: str) -> int:
    if source.lower().startswith(("http://", "https://")):
        data = _download(source)
        fallback_name = os.path.splitext(os.path.basename(source))[0]
    else:
        with open(source, "rb") as handle:
            data = handle.read()
        fallback_name = os.path.splitext(os.path.basename(source))[0]

    pack_name = name or fallback_name
    archive, template = _read_zip(data)
    mapping = _key_map(archive, template)

    destination = os.path.join(out_root, pack_name)
    os.makedirs(destination, exist_ok=True)

    copied = 0
    missing: list[str] = []
    for key in WANTED:
        entry = mapping.get(key)
        if entry is None:
            missing.append(key)
            continue
        extension = os.path.splitext(entry)[1].lower() or ".mp3"
        with archive.open(entry) as source_file, open(
            os.path.join(destination, key + extension), "wb"
        ) as target:
            target.write(source_file.read())
        copied += 1

    if template:
        with open(
            os.path.join(destination, "template.csv"), "w", encoding="utf-8"
        ) as handle:
            handle.write(template)
    with open(os.path.join(destination, "pack.json"), "w", encoding="utf-8") as handle:
        json.dump(
            {
                "source": source,
                "name": pack_name,
                "keys": copied,
                "missing": missing,
            },
            handle,
            indent=2,
            ensure_ascii=False,
        )

    print(f"{copied} Clips installiert in {destination}")
    if missing:
        print(f"Ohne Clip (wird uebersprungen): {', '.join(missing)}")
    print(f'Nun in config/settings.json setzen: "voice_pack": "{pack_name}"')
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="darts-caller Voice-Pack installieren")
    parser.add_argument("command", choices=["install"])
    parser.add_argument("source", help="ZIP-Datei oder URL")
    parser.add_argument("--name", default=None, help="Zielordner unter audio/voice")
    parser.add_argument(
        "--out",
        default=os.path.join(ROOT, "audio", "voice"),
        help="Zielverzeichnis (Default: audio/voice)",
    )
    args = parser.parse_args()
    if args.command == "install":
        return install(args.source, args.name, args.out)
    return 2


if __name__ == "__main__":
    sys.exit(main())

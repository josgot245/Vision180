"""Prüft, ob alle in app.js per $('#id') angesprochenen Elemente im HTML existieren.

Ein vertippter Selektor (z. B. '#ai-average' statt '#bot-average') wirft im
hello-Handler eine Exception. Danach werden Kalibrierungswarnung und
Erkennungsstatus nie mehr aktualisiert, ohne dass es im Serverlog auffällt.
"""
from __future__ import annotations

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

js = open(os.path.join(ROOT, "web", "js", "app.js"), encoding="utf-8").read()
html = open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8").read()

selectors = {
    match.group(1)
    for match in re.finditer(r"\$\(\s*['\"]#([A-Za-z0-9_-]+)['\"]", js)
    # Dynamische Selektoren wie $('#tab-' + name) sind keine festen IDs.
    if not re.match(r"\s*\+", js[match.end():])
}
html_ids = set(re.findall(r"\bid\s*=\s*['\"]([A-Za-z0-9_-]+)['\"]", html))

missing = sorted(selectors - html_ids)
print(f"Selektoren: {len(selectors)}, HTML-IDs: {len(html_ids)}")
if missing:
    print("FEHLENDE IDs:", ", ".join(missing))
    raise SystemExit(1)
print("Alle $('#id')-Selektoren existieren im HTML.")

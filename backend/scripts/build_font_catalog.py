"""Regenerate ``app/data/font_catalog.json``: the downloadable font library behind ``/api/fonts``.

Sources (all open-licensed: OFL, Apache-2.0 and the Ubuntu Font Licence; anything else is skipped):

* **Google Fonts** - the family list with categories, subsets and popularity from
  ``https://fonts.google.com/metadata/fonts``, and the TrueType files from the ``google/fonts``
  GitHub repository (one recursive tree listing, pinned to the current commit, served from
  ``raw.githubusercontent.com``). This includes the Noto families for wide script coverage.
* **Fontsource** (``https://api.fontsource.org/v1/fonts``) - the open-licensed families that are
  *not* on Google Fonts; their per-subset TTF files come from ``cdn.jsdelivr.net``.

Usage (from ``backend/``)::

    .venv/Scripts/python scripts/build_font_catalog.py            # fetch everything live
    .venv/Scripts/python scripts/build_font_catalog.py --cache DIR  # reuse/keep raw downloads in DIR

The output is compact JSON. File references are stored as ``"<host-key>:<path>"`` and expanded
by :func:`app.tools.fonts.file_url` against the ``hosts`` table at the top of the catalog.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

import httpx

GOOGLE_META = "https://fonts.google.com/metadata/fonts"
GH_COMMIT = "https://api.github.com/repos/google/fonts/commits/main"
GH_TREE = "https://api.github.com/repos/google/fonts/git/trees/{sha}?recursive=1"
FS_LIST = "https://api.fontsource.org/v1/fonts"
FS_ONE = "https://api.fontsource.org/v1/fonts/{id}"

OUT = Path(__file__).resolve().parents[1] / "app" / "data" / "font_catalog.json"

LICENSE_DIRS = {"ofl": "OFL", "apache": "Apache-2.0", "ufl": "UFL"}
FS_LICENSES = {"OFL-1.1": "OFL", "Apache-2.0": "Apache-2.0", "UFL-1.0": "UFL"}
CATEGORIES = {
    "sans serif": "sans-serif",
    "sans-serif": "sans-serif",
    "serif": "serif",
    "display": "display",
    "handwriting": "handwriting",
    "monospace": "monospace",
}
WEIGHT_WORDS = {
    "thin": 100,
    "hairline": 100,
    "extralight": 200,
    "ultralight": 200,
    "light": 300,
    "regular": 400,
    "book": 400,
    "normal": 400,
    "": 400,
    "medium": 500,
    "semibold": 600,
    "demibold": 600,
    "bold": 700,
    "extrabold": 800,
    "ultrabold": 800,
    "black": 900,
    "heavy": 900,
}


def slug(family: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", family.lower()).strip("-")
    return s[:60]


def fetch_json(client: httpx.Client, url: str, cache: Path | None, name: str):
    if cache is not None:
        p = cache / name
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    for attempt in range(4):
        try:
            r = client.get(url, headers={"Accept": "application/json", "User-Agent": "folio-font-catalog"})
            r.raise_for_status()
            text = r.text
            if text.startswith(")]}'"):
                text = text[4:]
            data = json.loads(text)
            if cache is not None:
                (cache / name).write_text(json.dumps(data), encoding="utf-8")
            return data
        except (httpx.HTTPError, ValueError):
            if attempt == 3:
                raise
            time.sleep(1.5 * (attempt + 1))
    return None


def parse_static(stem: str) -> tuple[int, bool] | None:
    """``Amiri-BoldItalic`` -> (700, True). ``None`` when the style word is not understood."""
    style = stem.rsplit("-", 1)[1] if "-" in stem else ""
    s = style.lower()
    italic = s.endswith("italic")
    if italic:
        s = s[: -len("italic")]
    w = WEIGHT_WORDS.get(s)
    return (w, italic) if w is not None else None


def google_files(paths: list[tuple[str, int]], family: str) -> tuple[dict[str, str], int, dict[str, list[float]]]:
    """Pick the style files of one family directory. Keys: ``<weight>`` / ``<weight>i`` / ``var`` / ``vari``."""
    compact = re.sub(r"[^A-Za-z0-9]", "", family)
    by_prefix = [
        (p, sz) for p, sz in paths if re.sub(r"[^A-Za-z0-9]", "", re.split(r"[-\[]", p.rsplit("/", 1)[1])[0]) == compact
    ]
    chosen = by_prefix or paths
    files: dict[str, str] = {}
    size = 0
    axes: dict[str, list[float]] = {}
    for p, sz in sorted(chosen):
        name = p.rsplit("/", 1)[1]
        stem = name.rsplit(".", 1)[0]
        if "[" in stem:
            key = "vari" if "italic" in stem.split("[")[0].lower() else "var"
            if key in files:
                continue
            files[key] = "gh:" + p
            size += sz
            for tag in re.findall(r"\[([^\]]*)\]", stem)[0].split(","):
                axes.setdefault(tag.strip(), [])
            continue
        parsed = parse_static(stem)
        if parsed is None:
            continue
        w, it = parsed
        key = f"{w}{'i' if it else ''}"
        if key in files:
            continue
        files[key] = "gh:" + p
        size += sz
    return files, size, axes


def build(cache: Path | None) -> dict:
    client = httpx.Client(timeout=120, follow_redirects=True)
    meta = fetch_json(client, GOOGLE_META, cache, "google-metadata.json")
    commit = fetch_json(client, GH_COMMIT, cache, "gh-commit.json")
    sha = commit["sha"]
    tree = fetch_json(client, GH_TREE.format(sha=sha), cache, "gh-tree.json")
    if tree.get("truncated"):
        print("warning: GitHub tree listing was truncated; some families may be missing", file=sys.stderr)

    dirs: dict[str, list[tuple[str, int]]] = {}
    for node in tree["tree"]:
        p = node["path"]
        if node.get("type") != "blob" or not p.lower().endswith((".ttf", ".otf")):
            continue
        parts = p.split("/")
        if len(parts) != 3 or parts[0] not in LICENSE_DIRS:
            continue  # skip static/ sub-folders and non-licence trees
        dirs.setdefault(f"{parts[0]}/{parts[1]}", []).append((p, int(node.get("size") or 0)))
    by_name: dict[str, list[str]] = {}
    for d in dirs:
        by_name.setdefault(d.split("/")[1], []).append(d)

    families: list[dict] = []
    seen: set[str] = set()
    missing: list[str] = []
    for fam in meta["familyMetadataList"]:
        name = fam["family"]
        if not fam.get("isOpenSource", True):  # licence itself is checked via the repo folder below
            continue
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        cands = by_name.get(key, [])
        if not cands:
            missing.append(name)
            continue
        d = sorted(cands, key=lambda c: list(LICENSE_DIRS).index(c.split("/")[0]))[0]
        files, size, axes = google_files(dirs[d], name)
        if not files:
            missing.append(name)
            continue
        weights = sorted({int(k.rstrip("i")) for k in fam.get("fonts", {}) if k.rstrip("i").isdigit()})
        italic = (
            any(k.endswith("i") for k in fam.get("fonts", {})) or "vari" in files or any(k.endswith("i") for k in files)
        )
        for ax in fam.get("axes") or []:
            if ax.get("tag") in axes:
                axes[ax["tag"]] = [ax.get("min"), ax.get("max"), ax.get("defaultValue")]
        fid = slug(name)
        if fid in seen:
            continue
        seen.add(fid)
        entry = {
            "id": fid,
            "family": name,
            "category": CATEGORIES.get((fam.get("category") or "").lower(), "sans-serif"),
            "subsets": [s for s in fam.get("subsets", []) if s != "menu"],
            "weights": weights or [400],
            "italic": bool(italic),
            "license": LICENSE_DIRS[d.split("/")[0]],
            "rank": int(fam.get("popularity") or 99999),
            "source": "google",
            "size": size,
            "files": files,
        }
        if fam.get("isNoto"):
            entry["noto"] = True
        if axes:
            entry["axes"] = {k: v for k, v in axes.items() if v}
        families.append(entry)

    # Fontsource: open-licensed families that Google Fonts does not carry.
    fs_list = fetch_json(client, FS_LIST, cache, "fontsource-list.json")
    others = [f for f in fs_list if f.get("type") != "google" and f.get("license") in FS_LICENSES]
    for f in others:
        fid = slug(f["family"])
        if fid in seen:
            continue
        try:
            one = fetch_json(client, FS_ONE.format(id=f["id"]), cache, f"fontsource-{f['id']}.json")
        except httpx.HTTPError as e:
            print(f"warning: fontsource {f['id']}: {e}", file=sys.stderr)
            continue
        ver = one.get("npmVersion") or "latest"
        subset = one.get("defSubset") or "latin"
        files: dict[str, str] = {}
        for w, styles in (one.get("variants") or {}).items():
            if not str(w).isdigit():
                continue
            for style, subsets in styles.items():
                url = ((subsets.get(subset) or {}).get("url") or {}).get("ttf")
                if not url:
                    continue
                prefix = "https://cdn.jsdelivr.net/fontsource/fonts/"
                if not url.startswith(prefix):
                    continue
                files[f"{int(w)}{'i' if style == 'italic' else ''}"] = "fs:" + url[len(prefix) :]
        if not files:
            continue
        seen.add(fid)
        families.append(
            {
                "id": fid,
                "family": f["family"],
                "category": CATEGORIES.get((f.get("category") or "").lower(), "sans-serif"),
                "subsets": [subset],
                "weights": sorted(int(w) for w in f.get("weights", [400])),
                "italic": "italic" in (f.get("styles") or []),
                "license": FS_LICENSES[f["license"]],
                "rank": 5000,
                "source": "fontsource",
                "size": 0,
                "files": files,
                "fs_id": f["id"],
                "fs_version": ver,
            }
        )

    families.sort(key=lambda e: (e["rank"], e["family"].lower()))
    for i, e in enumerate(families, 1):
        e["rank"] = i
    if missing:
        print(
            f"note: {len(missing)} Google families had no TTF directory: {', '.join(missing[:20])}...", file=sys.stderr
        )
    return {
        "version": 1,
        "generated": dt.date.today().isoformat(),
        "hosts": {
            "gh": f"https://raw.githubusercontent.com/google/fonts/{sha}/",
            "fs": "https://cdn.jsdelivr.net/fontsource/fonts/",
        },
        "count": len(families),
        "families": families,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, help="folder to keep / reuse the raw source downloads")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    if args.cache:
        args.cache.mkdir(parents=True, exist_ok=True)
    catalog = build(args.cache)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {catalog['count']} families to {args.out}")


if __name__ == "__main__":
    main()

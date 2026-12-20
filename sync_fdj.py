import io
import json
import re
import zipfile
from pathlib import Path

import pandas as pd
import requests

DATA_DIR = Path("data")
INIT_ZIPS_DIR = DATA_DIR / "init_zips"
META_FILE = DATA_DIR / "meta.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

GAMES = {
    "loto": {
        "history_page": "https://www.fdj.fr/jeux-de-tirage/loto/historique",
        "fallback_active_url": (
            "https://www.sto.api.fdj.fr/anonymous/service-draw-info/v3/documentations/"
            "1a2b3c4d-9876-4562-b3fc-2c963f66afp6"
        ),
        "min_date": "2008-10-06",
        "ball_cols": ["boule_1", "boule_2", "boule_3", "boule_4", "boule_5"],
        "bonus_cols": ["numero_chance"],
        "payout_candidates": ["rapport_du_rang3", "rapport_du_rang4"],
    },
    "euromillions": {
        "history_page": "https://www.fdj.fr/jeux-de-tirage/euromillions-my-million/historique",
        "fallback_active_url": None,  # Découvert automatiquement ou copié depuis la page FDJ
        "min_date": "2016-09-27",
        "ball_cols": ["boule_1", "boule_2", "boule_3", "boule_4", "boule_5"],
        "bonus_cols": ["etoile_1", "etoile_2"],
        "payout_candidates": ["rapport_du_rang4", "rapport_du_rang5"],
    },
}


def discover_fdj_zip_urls(page_url: str) -> list[str]:
    """Récupère les liens directs sto.api.fdj.fr présents sur la page d'historique FDJ."""
    resp = requests.get(page_url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    pattern = r"https://www\.sto\.api\.fdj\.fr/anonymous/service-draw-info/v3/documentations/[a-zA-Z0-9\-]+"
    # Conserve l'ordre de la page (le premier lien correspond à l'archive la plus récente)
    return list(dict.fromkeys(re.findall(pattern, resp.text)))


def parse_zip_bytes(raw_zip: bytes, cfg: dict) -> pd.DataFrame:
    """Extrait, normalise et filtre les tirages d'un ZIP FDJ selon la date de coupure."""
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        csv_name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        raw_csv = zf.open(csv_name).read()

    df = None
    for enc in ("utf-8-sig", "latin-1"):
        try:
            df = pd.read_csv(io.BytesIO(raw_csv), sep=";", decimal=",", encoding=enc, low_memory=False)
            break
        except UnicodeDecodeError:
            continue
    if df is None:
        return pd.DataFrame()

    df.columns = [c.strip().lower() for c in df.columns]
    date_col = next((c for c in df.columns if "date_de_tirage" in c), None)
    needed = cfg["ball_cols"] + cfg["bonus_cols"]
    if not date_col or not all(c in df.columns for c in needed):
        return pd.DataFrame()

    df["date_iso"] = pd.to_datetime(df[date_col], dayfirst=True, errors="coerce").dt.strftime("%Y-%m-%d")
    df = df.dropna(subset=["date_iso"] + needed)
    df = df[df["date_iso"] >= cfg["min_date"]].copy()

    payout_col = next((c for c in cfg["payout_candidates"] if c in df.columns), None)
    out = pd.DataFrame({"date_iso": df["date_iso"]})
    for col in needed:
        out[col] = pd.to_numeric(df[col], errors="coerce").astype("Int64")
    if payout_col:
        out["rapport_ref"] = pd.to_numeric(
            df[payout_col].astype(str).str.replace(",", ".", regex=False).str.replace(" ", "", regex=False),
            errors="coerce",
        )
    else:
        out["rapport_ref"] = pd.NA

    return out.dropna(subset=needed)


def bootstrap_game(game: str, cfg: dict, meta: dict) -> pd.DataFrame:
    """Télécharge une seule fois tout l'historique homogène (ou lit data/init_zips/<game>/*.zip)."""
    frames = []
    local_dir = INIT_ZIPS_DIR / game
    if local_dir.exists() and list(local_dir.glob("*.zip")):
        print(f"[{game}] Initialisation depuis les ZIP locaux...")
        for zp in sorted(local_dir.glob("*.zip")):
            frames.append(parse_zip_bytes(zp.read_bytes(), cfg))
    else:
        print(f"[{game}] Initialisation automatique depuis FDJ...")
        urls = discover_fdj_zip_urls(cfg["history_page"])
        if not urls:
            raise RuntimeError(f"Aucun lien ZIP trouvé sur {cfg['history_page']}")
        meta[game] = {"active_url": urls[0]}
        for url in urls:
            r = requests.get(url, headers=HEADERS, timeout=30)
            if r.ok and r.content[:2] == b"PK":  # Signature d'un vrai fichier ZIP
                df_part = parse_zip_bytes(r.content, cfg)
                if not df_part.empty:
                    frames.append(df_part)

    df_all = pd.concat(frames, ignore_index=True)
    dedup_cols = ["date_iso"] + cfg["ball_cols"]
    return df_all.drop_duplicates(subset=dedup_cols).sort_values("date_iso").reset_index(drop=True)


def update_game_incremental(game: str, cfg: dict, csv_path: Path, meta: dict) -> bool:
    """Ne vérifie que l'archive active avec ETag et ajoute uniquement les nouveaux tirages."""
    game_meta = meta.setdefault(game, {})
    active_url = game_meta.get("active_url") or cfg["fallback_active_url"]
    if not active_url:
        urls = discover_fdj_zip_urls(cfg["history_page"])
        active_url = urls[0]
        game_meta["active_url"] = active_url

    req_headers = dict(HEADERS)
    if game_meta.get("etag"):
        req_headers["If-None-Match"] = game_meta["etag"]
    if game_meta.get("last_modified"):
        req_headers["If-Modified-Since"] = game_meta["last_modified"]

    resp = requests.get(active_url, headers=req_headers, timeout=30)
    if resp.status_code == 304:
        print(f"[{game}] Aucun nouveau tirage (HTTP 304).")
        return False
    resp.raise_for_status()

    df_new = parse_zip_bytes(resp.content, cfg)
    df_hist = pd.read_csv(csv_path)
    last_date = df_hist["date_iso"].max()
    to_add = df_new[df_new["date_iso"] > last_date].sort_values("date_iso")

    game_meta["etag"] = resp.headers.get("ETag")
    game_meta["last_modified"] = resp.headers.get("Last-Modified")

    if to_add.empty:
        print(f"[{game}] Déjà à jour au {last_date}.")
        return False

    to_add.to_csv(csv_path, mode="a", header=False, index=False)
    print(f"[{game}] +{len(to_add)} nouveau(x) tirage(s) ajouté(s).")
    return True


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    meta = json.loads(META_FILE.read_text(encoding="utf-8")) if META_FILE.exists() else {}

    for game, cfg in GAMES.items():
        csv_path = DATA_DIR / f"historique_{game}.csv"
        if not csv_path.exists():
            df_init = bootstrap_game(game, cfg, meta)
            df_init.to_csv(csv_path, index=False)
            print(f"[{game}] Base initialisée : {len(df_init)} tirages depuis {df_init['date_iso'].min()}.")
        else:
            update_game_incremental(game, cfg, csv_path, meta)

    META_FILE.write_text(json.dumps(meta, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()

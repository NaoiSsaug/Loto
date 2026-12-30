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
RECENT_FILE = DATA_DIR / "recent_draws.json"
RECENT_LIMIT = 15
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
        "max_rank": 9,
        "has_second_draw": True,
    },
    "euromillions": {
        "history_page": "https://www.fdj.fr/jeux-de-tirage/euromillions-my-million/historique",
        "fallback_active_url": None,
        "min_date": "2016-09-27",
        "ball_cols": ["boule_1", "boule_2", "boule_3", "boule_4", "boule_5"],
        "bonus_cols": ["etoile_1", "etoile_2"],
        "payout_candidates": ["rapport_du_rang4", "rapport_du_rang5"],
        "max_rank": 14,
        "has_second_draw": False,
    },
}


def parse_euro(val) -> float | None:
    if pd.isna(val):
        return None
    s = str(val).strip().replace("\u202f", "").replace("\xa0", "").replace(" ", "").replace("€", "").replace(",", ".")
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def discover_fdj_zip_urls(page_url: str) -> list[str]:
    """Récupère les liens directs sto.api.fdj.fr présents sur la page d'historique FDJ."""
    resp = requests.get(page_url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    pattern = r"https://www\.sto\.api\.fdj\.fr/anonymous/service-draw-info/v3/documentations/[a-zA-Z0-9\-]+"
    return list(dict.fromkeys(re.findall(pattern, resp.text)))


def read_raw_df_from_zip(raw_zip: bytes) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        csv_name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        raw_csv = zf.open(csv_name).read()

    for enc in ("utf-8-sig", "latin-1"):
        try:
            df = pd.read_csv(io.BytesIO(raw_csv), sep=";", decimal=",", encoding=enc, low_memory=False)
            df.columns = [c.strip().lower() for c in df.columns]
            return df
        except UnicodeDecodeError:
            continue
    return pd.DataFrame()


def parse_history_df(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    date_col = next((c for c in df.columns if "date_de_tirage" in c), None)
    needed = cfg["ball_cols"] + cfg["bonus_cols"]
    if not date_col or not all(c in df.columns for c in needed):
        return pd.DataFrame()

    work = df.copy()
    work["date_iso"] = pd.to_datetime(work[date_col], dayfirst=True, errors="coerce").dt.strftime("%Y-%m-%d")
    work = work.dropna(subset=["date_iso"] + needed)
    work = work[work["date_iso"] >= cfg["min_date"]].copy()

    payout_col = next((c for c in cfg["payout_candidates"] if c in work.columns), None)
    out = pd.DataFrame({"date_iso": work["date_iso"]})
    for col in needed:
        out[col] = pd.to_numeric(work[col], errors="coerce").astype("Int64")
    if payout_col:
        out["rapport_ref"] = work[payout_col].map(parse_euro)
    else:
        out["rapport_ref"] = pd.NA

    return out.dropna(subset=needed)


def extract_recent_payouts(df: pd.DataFrame, cfg: dict, limit: int = RECENT_LIMIT) -> list[dict]:
    """Extrait les N derniers tirages avec tous les rapports officiels par rang (+ 2nd tirage Loto)."""
    if df.empty:
        return []
    date_col = next((c for c in df.columns if "date_de_tirage" in c), None)
    needed = cfg["ball_cols"] + cfg["bonus_cols"]
    if not date_col or not all(c in df.columns for c in needed):
        return []

    work = df.copy()
    work["date_iso"] = pd.to_datetime(work[date_col], dayfirst=True, errors="coerce").dt.strftime("%Y-%m-%d")
    work = work.dropna(subset=["date_iso"] + needed)
    work = work.drop_duplicates(subset=["date_iso"] + cfg["ball_cols"]).sort_values("date_iso").tail(limit)

    rank_cols = {}
    second_rank_cols = {}
    for col in work.columns:
        m_main = re.match(r"^rapport_du_rang(\d+)$", col)
        if m_main:
            r = int(m_main.group(1))
            if 1 <= r <= cfg["max_rank"]:
                rank_cols[str(r)] = col
        m_sec = re.match(r"^rapport_du_rang(\d+)_second_tirage$", col)
        if m_sec:
            second_rank_cols[str(int(m_sec.group(1)))] = col

    sec_ball_cols = [f"boule_{i}_second_tirage" for i in range(1, 6)]
    has_sec = cfg.get("has_second_draw") and all(c in work.columns for c in sec_ball_cols)

    draws = []
    for _, row in work.iterrows():
        rapports = {}
        for r_key, col in rank_cols.items():
            val = parse_euro(row[col])
            if val is not None:
                rapports[r_key] = val

        entry = {
            "date": str(row["date_iso"]),
            "boules": sorted(int(row[c]) for c in cfg["ball_cols"]),
            "bonus": sorted(int(row[c]) for c in cfg["bonus_cols"]),
            "rapports": rapports,
            "estime": False,
        }

        if has_sec:
            sec_vals = [pd.to_numeric(row[c], errors="coerce") for c in sec_ball_cols]
            if all(pd.notna(v) for v in sec_vals):
                sec_rapports = {}
                for r_key, col in second_rank_cols.items():
                    val = parse_euro(row[col])
                    if val is not None:
                        sec_rapports[r_key] = val
                entry["second_tirage"] = {
                    "boules": sorted(int(v) for v in sec_vals),
                    "rapports": sec_rapports,
                }

        draws.append(entry)

    return draws


def load_recent_store() -> dict:
    if RECENT_FILE.exists():
        try:
            return json.loads(RECENT_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def bootstrap_game(game: str, cfg: dict, meta: dict, recent_store: dict) -> pd.DataFrame:
    """Télécharge une seule fois tout l'historique homogène (ou lit data/init_zips/<game>/*.zip)."""
    frames = []
    raw_dfs = []
    local_dir = INIT_ZIPS_DIR / game
    if local_dir.exists() and list(local_dir.glob("*.zip")):
        print(f"[{game}] Initialisation depuis les ZIP locaux...")
        for zp in sorted(local_dir.glob("*.zip")):
            raw_df = read_raw_df_from_zip(zp.read_bytes())
            raw_dfs.append(raw_df)
            frames.append(parse_history_df(raw_df, cfg))
    else:
        print(f"[{game}] Initialisation automatique depuis FDJ...")
        urls = discover_fdj_zip_urls(cfg["history_page"])
        if not urls:
            raise RuntimeError(f"Aucun lien ZIP trouvé sur {cfg['history_page']}")
        meta[game] = {"active_url": urls[0]}
        for url in urls:
            r = requests.get(url, headers=HEADERS, timeout=30)
            if r.ok and r.content[:2] == b"PK":
                raw_df = read_raw_df_from_zip(r.content)
                raw_dfs.append(raw_df)
                df_part = parse_history_df(raw_df, cfg)
                if not df_part.empty:
                    frames.append(df_part)

    if raw_dfs:
        recent_store[game] = extract_recent_payouts(pd.concat(raw_dfs, ignore_index=True), cfg)

    df_all = pd.concat(frames, ignore_index=True)
    dedup_cols = ["date_iso"] + cfg["ball_cols"]
    return df_all.drop_duplicates(subset=dedup_cols).sort_values("date_iso").reset_index(drop=True)


def update_game_incremental(game: str, cfg: dict, csv_path: Path, meta: dict, recent_store: dict) -> bool:
    """Vérifie l'archive active avec ETag (sauf si les rapports récents manquent) et ajoute les nouveautés."""
    game_meta = meta.setdefault(game, {})
    active_url = game_meta.get("active_url") or cfg["fallback_active_url"]
    if not active_url:
        urls = discover_fdj_zip_urls(cfg["history_page"])
        active_url = urls[0]
        game_meta["active_url"] = active_url

    need_recent_init = not recent_store.get(game)
    req_headers = dict(HEADERS)
    if not need_recent_init:
        if game_meta.get("etag"):
            req_headers["If-None-Match"] = game_meta["etag"]
        if game_meta.get("last_modified"):
            req_headers["If-Modified-Since"] = game_meta["last_modified"]

    resp = requests.get(active_url, headers=req_headers, timeout=30)
    if resp.status_code == 304:
        print(f"[{game}] Aucun nouveau tirage (HTTP 304).")
        return False
    resp.raise_for_status()

    raw_df = read_raw_df_from_zip(resp.content)
    recent_store[game] = extract_recent_payouts(raw_df, cfg)

    df_new = parse_history_df(raw_df, cfg)
    df_hist = pd.read_csv(csv_path)
    last_date = df_hist["date_iso"].max()
    to_add = df_new[df_new["date_iso"] > last_date].sort_values("date_iso")

    game_meta["etag"] = resp.headers.get("ETag")
    game_meta["last_modified"] = resp.headers.get("Last-Modified")

    if to_add.empty:
        print(f"[{game}] Historique à jour au {last_date} (rapports récents synchronisés).")
        return need_recent_init

    to_add.to_csv(csv_path, mode="a", header=False, index=False)
    print(f"[{game}] +{len(to_add)} nouveau(x) tirage(s) ajouté(s).")
    return True


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    meta = json.loads(META_FILE.read_text(encoding="utf-8")) if META_FILE.exists() else {}
    recent_store = load_recent_store()

    for game, cfg in GAMES.items():
        csv_path = DATA_DIR / f"historique_{game}.csv"
        if not csv_path.exists():
            df_init = bootstrap_game(game, cfg, meta, recent_store)
            df_init.to_csv(csv_path, index=False)
            print(f"[{game}] Base initialisée : {len(df_init)} tirages depuis {df_init['date_iso'].min()}.")
        else:
            update_game_incremental(game, cfg, csv_path, meta, recent_store)

    META_FILE.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    RECENT_FILE.write_text(json.dumps(recent_store, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()

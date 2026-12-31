import io
import json
import re
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests
from bs4 import BeautifulSoup

DATA_DIR = Path("data")
CSV_PATH = DATA_DIR / "historique_lotto_be.csv"
INIT_DIR = DATA_DIR / "init_lotto_be"
RECENT_FILE = DATA_DIR / "recent_draws.json"
RECENT_LIMIT = 15
MIN_DATE = "2011-10-01"

STATS_PAGE = "https://www.loterie-nationale.be/nos-jeux/lotto/resultats-tirage/statistiques"
RECENT_PAGE = "https://www.tirage-euromillions.net/loteries/belgique/lotto/"
PAYOUTS_PAGE = "https://megalotto.be/lotto/tous-tirages/"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

# Barème officiel Loterie Nationale (rangs 7, 8, 9 fixes ; rangs 1 à 6 théoriques si non récupérés)
FALLBACK_RAPPORTS_BE = {
    "1": 1000000.0,
    "2": 50000.0,
    "3": 1250.0,
    "4": 250.0,
    "5": 25.0,
    "6": 11.70,
    "7": 7.50,
    "8": 4.50,
    "9": 1.50,
}

MONTHS_FR = {
    "janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4,
    "mai": 5, "juin": 6, "juillet": 7, "août": 8, "aout": 8,
    "septembre": 9, "octobre": 10, "novembre": 11, "décembre": 12, "decembre": 12,
}

COLS = [
    "date_iso",
    "boule_1", "boule_2", "boule_3", "boule_4", "boule_5", "boule_6",
    "numero_bonus",
    "rapport_ref",
]
IGNORE_KEYWORDS = ("tirage", "jour", "semaine", "mois", "ann", "rang", "gagnant", "gain", "montant", "jackpot", "joker")


def parse_euro_cell(txt: str) -> float | None:
    """Extrait le montant en euros d'une cellule du type '210 × 299,40 €' ou '1.000.000 €'."""
    m = re.search(r"([\d\.\s]+(?:,\d{1,2})?)\s*€", txt)
    if not m:
        return None
    raw = m.group(1).replace(" ", "").replace("\xa0", "").replace(".", "").replace(",", ".")
    try:
        return round(float(raw), 2)
    except ValueError:
        return None


def parse_excel_or_csv(raw_bytes: bytes, is_excel: bool) -> pd.DataFrame:
    """Extrait les tirages 6/45 + bonus depuis un fichier officiel Loterie Nationale (.xlsx ou .csv)."""
    if is_excel:
        xls = pd.ExcelFile(io.BytesIO(raw_bytes))
        frames = []
        for sheet in xls.sheet_names:
            df_raw = pd.read_excel(xls, sheet_name=sheet, header=None)
            header_idx = None
            for idx, row in df_raw.head(15).iterrows():
                joined = " ".join(str(v).lower() for v in row.values)
                if "date" in joined and ("bonus" in joined or "n°" in joined or "boule" in joined or "num" in joined):
                    header_idx = idx
                    break
            if header_idx is None:
                continue
            df = df_raw.iloc[header_idx + 1:].copy()
            df.columns = [f"{str(c).strip().lower()}_{i}" for i, c in enumerate(df_raw.iloc[header_idx].values)]
            frames.append(df)
        if not frames:
            return pd.DataFrame(columns=COLS)
        df = pd.concat(frames, ignore_index=True)
    else:
        df = pd.read_csv(io.BytesIO(raw_bytes), sep=None, engine="python", encoding="utf-8-sig")
        df.columns = [f"{str(c).strip().lower()}_{i}" for i, c in enumerate(df.columns)]

    date_col = next((c for c in df.columns if "date" in c), df.columns[0])
    preferred_cols = [
        c for c in df.columns
        if c != date_col and any(k in c for k in ("boule", "num", "n°", "bonus", "b1", "b2", "b3", "b4", "b5", "b6"))
    ]
    if len(preferred_cols) >= 7:
        num_cols = preferred_cols
    else:
        num_cols = [
            c for c in df.columns
            if c != date_col and not any(k in c for k in IGNORE_KEYWORDS)
        ]

    rows = []
    for _, r in df.iterrows():
        dt = pd.to_datetime(r[date_col], dayfirst=True, errors="coerce")
        if pd.isna(dt):
            continue
        date_iso = dt.strftime("%Y-%m-%d")
        if date_iso < MIN_DATE:
            continue

        nums = []
        for c in num_cols:
            val = pd.to_numeric(r[c], errors="coerce")
            if pd.notna(val) and float(val).is_integer() and 1 <= int(val) <= 45:
                nums.append(int(val))
            if len(nums) == 7:
                break

        if len(nums) == 7:
            balls = sorted(nums[:6])
            bonus = nums[6]
            if len(set(balls)) == 6 and bonus not in balls:
                rows.append([date_iso, *balls, bonus, pd.NA])

    return pd.DataFrame(rows, columns=COLS)


def fetch_official_xlsx() -> pd.DataFrame:
    """Récupère automatiquement le fichier statistiques-lotto-*.xlsx sur loterie-nationale.be."""
    resp = requests.get(STATS_PAGE, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    m = re.search(r'(/content/dam/[^"\'\s]+statistiques-lotto-[^"\'\s]+\.xlsx)', resp.text, re.I)
    if not m:
        raise RuntimeError("Lien statistiques-lotto-*.xlsx introuvable sur la page officielle.")
    xlsx_url = "https://www.loterie-nationale.be" + m.group(1)
    r_xlsx = requests.get(xlsx_url, headers=HEADERS, timeout=30)
    r_xlsx.raise_for_status()
    return parse_excel_or_csv(r_xlsx.content, is_excel=True)


def fetch_recent_draws() -> pd.DataFrame:
    """Récupère les derniers tirages publiés (Lotto classique + Lotto Extra) sur le tableau le plus récent."""
    resp = requests.get(RECENT_PAGE, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    now = datetime.now()
    rows = []

    for table in soup.select("table"):
        current_year = now.year
        last_month = now.month
        table_rows = []

        for tr in table.select("tr"):
            tds = tr.find_all("td")
            if len(tds) < 2:
                continue
            date_txt = tds[0].get_text(" ", strip=True).lower()
            m_date = re.search(r"(\d{1,2})\s+([a-zéû]+)(?:\s+(\d{4}))?", date_txt)
            if not m_date:
                continue
            day = int(m_date.group(1))
            month_name = m_date.group(2)
            if month_name not in MONTHS_FR:
                continue
            month = MONTHS_FR[month_name]
            if m_date.group(3):
                year = int(m_date.group(3))
                current_year = year
            else:
                if month > last_month:
                    current_year -= 1
                year = current_year
            last_month = month

            tokens = [int(x) for x in re.findall(r"\b([1-9]|[1-3][0-9]|4[0-5])\b", tds[1].get_text(" ", strip=True))]
            if len(tokens) >= 7:
                balls = sorted(tokens[:6])
                bonus = tokens[6]
                date_iso = f"{year:04d}-{month:02d}-{day:02d}"
                if date_iso >= MIN_DATE and len(set(balls)) == 6 and bonus not in balls:
                    table_rows.append([date_iso, *balls, bonus, pd.NA])

        if table_rows:
            rows.extend(table_rows)
            break

    return pd.DataFrame(rows, columns=COLS)


def fetch_recent_payouts_be() -> dict[str, dict]:
    """Tente de récupérer les rapports réels par rang sur les derniers tirages Lotto belge."""
    payouts_by_date = {}
    resp = requests.get(PAYOUTS_PAGE, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    for tr in soup.select("table tr"):
        tds = tr.find_all("td")
        if len(tds) < 11:
            continue
        m_date = re.search(r"(\d{2})/(\d{2})/(\d{4})", tds[0].get_text(" ", strip=True))
        if not m_date:
            continue
        date_iso = f"{m_date.group(3)}-{m_date.group(2)}-{m_date.group(1)}"
        rapports = {}
        for rank in range(1, 10):
            val = parse_euro_cell(tds[1 + rank].get_text(" ", strip=True))
            if val is not None:
                rapports[str(rank)] = val
        if len(rapports) >= 5:
            payouts_by_date[date_iso] = rapports
    return payouts_by_date


def save_recent_be(df_all: pd.DataFrame) -> None:
    payouts_map = {}
    try:
        payouts_map = fetch_recent_payouts_be()
    except Exception as e:
        print(f"[lotto_be] Rapports exacts indisponibles (fallback barème officiel) : {e}")

    recent_rows = df_all.sort_values("date_iso").tail(RECENT_LIMIT)
    draws = []
    for _, row in recent_rows.iterrows():
        date_iso = str(row["date_iso"])
        exact = payouts_map.get(date_iso)
        draws.append({
            "date": date_iso,
            "boules": sorted(int(row[f"boule_{i}"]) for i in range(1, 7)),
            "bonus": [int(row["numero_bonus"])],
            "rapports": exact if exact else dict(FALLBACK_RAPPORTS_BE),
            "estime": exact is None,
        })

    store = {}
    if RECENT_FILE.exists():
        try:
            store = json.loads(RECENT_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            store = {}
    store["lotto_be"] = draws
    RECENT_FILE.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    frames = []

    if CSV_PATH.exists():
        frames.append(pd.read_csv(CSV_PATH))
    else:
        if INIT_DIR.exists():
            for f in sorted(INIT_DIR.glob("*")):
                if f.suffix.lower() in (".xlsx", ".xls"):
                    frames.append(parse_excel_or_csv(f.read_bytes(), is_excel=True))
                elif f.suffix.lower() == ".csv":
                    frames.append(parse_excel_or_csv(f.read_bytes(), is_excel=False))

        if not frames:
            try:
                print("[lotto_be] Initialisation via le fichier officiel Loterie Nationale...")
                frames.append(fetch_official_xlsx())
            except Exception as e:
                print(f"[lotto_be] Avertissement init officielle : {e}")

    try:
        df_recent = fetch_recent_draws()
        if not df_recent.empty:
            frames.append(df_recent)
    except Exception as e:
        print(f"[lotto_be] Avertissement tirages récents : {e}")

    if not frames:
        print("[lotto_be] Aucune donnée récupérée pour l'instant.")
        return

    df_all = pd.concat(frames, ignore_index=True)
    df_all = df_all[df_all["date_iso"] >= MIN_DATE]
    dedup_cols = ["date_iso", "boule_1", "boule_2", "boule_3", "boule_4", "boule_5", "boule_6"]
    df_all = df_all.drop_duplicates(subset=dedup_cols).sort_values("date_iso").reset_index(drop=True)

    old_len = len(pd.read_csv(CSV_PATH)) if CSV_PATH.exists() else 0
    df_all.to_csv(CSV_PATH, index=False)
    save_recent_be(df_all)
    print(f"[lotto_be] {len(df_all)} tirages enregistrés (+{max(0, len(df_all) - old_len)} nouveau(x)).")


if __name__ == "__main__":
    main()

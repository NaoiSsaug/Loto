import io
import re
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests
from bs4 import BeautifulSoup

DATA_DIR = Path("data")
CSV_PATH = DATA_DIR / "historique_lotto_be.csv"
INIT_DIR = DATA_DIR / "init_lotto_be"
MIN_DATE = "2011-10-01"

STATS_PAGE = "https://www.loterie-nationale.be/nos-jeux/lotto/resultats-tirage/statistiques"
RECENT_PAGE = "https://www.tirage-euromillions.net/loteries/belgique/lotto/"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

MONTHS_FR = {
    "janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4,
    "mai": 5, "juin": 6, "juillet": 7, "août": 8, "aout": 8,
    "septembre": 9, "octobre": 10, "novembre": 11, "décembre": 12, "decembre": 12,
}

COLS = ["date_iso", "boule_1", "boule_2", "boule_3", "boule_4", "boule_5", "boule_6", "numero_bonus", "rapport_ref"]


def parse_excel_or_csv(raw_bytes: bytes, is_excel: bool) -> pd.DataFrame:
    """Extrait les tirages 6/45 + bonus depuis un fichier officiel Loterie Nationale (.xlsx ou .csv)."""
    if is_excel:
        xls = pd.ExcelFile(io.BytesIO(raw_bytes))
        frames = []
        for sheet in xls.sheet_names:
            df_raw = pd.read_excel(xls, sheet_name=sheet, header=None)
            # Repère la ligne d'en-tête contenant 'date' et les 6 boules
            header_idx = None
            for idx, row in df_raw.head(15).iterrows():
                joined = " ".join(str(v).lower() for v in row.values)
                if "date" in joined and ("bonus" in joined or "n°1" in joined or "boule" in joined):
                    header_idx = idx
                    break
            if header_idx is None:
                continue
            df = df_raw.iloc[header_idx + 1:].copy()
            df.columns = [str(c).strip().lower() for c in df_raw.iloc[header_idx].values]
            frames.append(df)
        if not frames:
            return pd.DataFrame(columns=COLS)
        df = pd.concat(frames, ignore_index=True)
    else:
        df = pd.read_csv(io.BytesIO(raw_bytes), sep=None, engine="python", encoding="utf-8-sig")
        df.columns = [str(c).strip().lower() for c in df.columns]

    # Identification flexible des colonnes (date + 6 boules + bonus)
    date_col = next((c for c in df.columns if "date" in c), df.columns[0])
    num_cols = [c for c in df.columns if c != date_col]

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
            if pd.notna(val) and 1 <= int(val) <= 45 and float(val).is_integer():
                nums.append(int(val))
            if len(nums) == 7:
                break
        if len(nums) == 7:
            balls = sorted(nums[:6])
            bonus = nums[6]
            rows.append([date_iso, *balls, bonus, pd.NA])

    return pd.DataFrame(rows, columns=COLS)


def fetch_official_xlsx() -> pd.DataFrame:
    """Tente de récupérer automatiquement le fichier statistiques-lotto-*.xlsx sur loterie-nationale.be."""
    resp = requests.get(STATS_PAGE, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    m = re.search(r"(/content/dam/[^\"'\s]+statistiques-lotto-[^\"'\s]+\.xlsx)", resp.text, re.I)
    if not m:
        raise RuntimeError("Lien statistiques-lotto-*.xlsx introuvable sur la page officielle.")
    xlsx_url = "https://www.loterie-nationale.be" + m.group(1)
    r_xlsx = requests.get(xlsx_url, headers=HEADERS, timeout=30)
    r_xlsx.raise_for_status()
    return parse_excel_or_csv(r_xlsx.content, is_excel=True)


def fetch_recent_draws() -> pd.DataFrame:
    """Récupère les derniers tirages publiés pour la mise à jour incrémentale."""
    resp = requests.get(RECENT_PAGE, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    current_year = datetime.now().year
    last_month = datetime.now().month
    rows = []

    for tr in soup.select("table tr"):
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
        else:
            if month > last_month + 1:
                current_year -= 1
            year = current_year
            last_month = month

        # Récupération des 7 numéros (6 boules + 1 bonus) dans la 2e cellule
        tokens = [int(x) for x in re.findall(r"\b([1-9]|[1-3][0-9]|4[0-5])\b", tds[1].get_text(" ", strip=True))]
        if len(tokens) >= 7:
            date_iso = f"{year:04d}-{month:02d}-{day:02d}"
            if date_iso >= MIN_DATE:
                rows.append([date_iso, *sorted(tokens[:6]), tokens[6], pd.NA])

    return pd.DataFrame(rows, columns=COLS)


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    frames = []

    if CSV_PATH.exists():
        frames.append(pd.read_csv(CSV_PATH))
    else:
        # 1. Priorité aux fichiers manuels éventuels dans data/init_lotto_be/
        if INIT_DIR.exists():
            for f in sorted(INIT_DIR.glob("*")):
                if f.suffix.lower() in (".xlsx", ".xls"):
                    frames.append(parse_excel_or_csv(f.read_bytes(), is_excel=True))
                elif f.suffix.lower() == ".csv":
                    frames.append(parse_excel_or_csv(f.read_bytes(), is_excel=False))

        # 2. Sinon téléchargement automatique du Excel officiel Loterie Nationale
        if not frames:
            try:
                print("[lotto_be] Initialisation via le fichier officiel Loterie Nationale...")
                frames.append(fetch_official_xlsx())
            except Exception as e:
                print(f"[lotto_be] Avertissement init officielle : {e}")

    # 3. Ajout incrémental des derniers tirages récents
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
    print(f"[lotto_be] {len(df_all)} tirages enregistrés (+{max(0, len(df_all) - old_len)} nouveau(x)).")


if __name__ == "__main__":
    main()

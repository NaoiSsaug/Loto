import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from scipy.stats import chisquare

DATA_DIR = Path("data")
RECENT_FILE = DATA_DIR / "recent_draws.json"
OUTPUT_JSON = Path("docs/stats.json")
HOT_WINDOW = 50
RECENT_LIMIT = 15

GAMES_CFG = {
    "loto": {
        "label": "Loto",
        "max_ball": 49,
        "max_bonus": 10,
        "ball_cols": ["boule_1", "boule_2", "boule_3", "boule_4", "boule_5"],
        "bonus_cols": ["numero_chance"],
        "bonus_label": "Numéro Chance",
        "same_drum_bonus": False,
        "ticket_price": 2.20,
        "second_draw_price": 0.80,
    },
    "euromillions": {
        "label": "EuroMillions",
        "max_ball": 50,
        "max_bonus": 12,
        "ball_cols": ["boule_1", "boule_2", "boule_3", "boule_4", "boule_5"],
        "bonus_cols": ["etoile_1", "etoile_2"],
        "bonus_label": "Étoiles",
        "same_drum_bonus": False,
        "ticket_price": 2.50,
        "second_draw_price": 0.0,
    },
    "lotto_be": {
        "label": "Lotto Belge",
        "max_ball": 45,
        "max_bonus": 45,
        "ball_cols": ["boule_1", "boule_2", "boule_3", "boule_4", "boule_5", "boule_6"],
        "bonus_cols": ["numero_bonus"],
        "bonus_label": "Numéro Bonus",
        "same_drum_bonus": True,
        "ticket_price": 1.50,
        "second_draw_price": 0.0,
    },
}

JOKERS_CFG = {
    "joker_be": {
        "label": "Joker+ Belge",
        "digits": 6,
        "has_sign": True,
        "has_plus_minus": False,
        "ticket_price": 1.50,
    },
    "joker_fr": {
        "label": "Numéro 7 (ex-Joker+ FR)",
        "digits": 7,
        "has_sign": False,
        "has_plus_minus": True,
        "ticket_price": 1.00,
    },
}


def fallback_recent_draws(df: pd.DataFrame, cfg: dict) -> list[dict]:
    draws = []
    for _, row in df.tail(RECENT_LIMIT).iterrows():
        draws.append({
            "date": str(row["date_iso"]),
            "boules": sorted(int(row[c]) for c in cfg["ball_cols"]),
            "bonus": sorted(int(row[c]) for c in cfg["bonus_cols"]),
            "rapports": {},
            "estime": True,
        })
    return draws


def compute_game_stats(df: pd.DataFrame, cfg: dict, recent_draws: list[dict] | None) -> dict:
    df = df.sort_values("date_iso").reset_index(drop=True)
    n_draws = len(df)
    window = min(HOT_WINDOW, n_draws)
    recent_df = df.tail(window)

    balls_matrix = df[cfg["ball_cols"]].astype(int)
    recent_matrix = recent_df[cfg["ball_cols"]].astype(int)
    has_payout = "rapport_ref" in df.columns and df["rapport_ref"].notna().any()

    ball_stats = []
    observed_counts = []

    for num in range(1, cfg["max_ball"] + 1):
        mask_all = (balls_matrix == num).any(axis=1)
        count_all = int(mask_all.sum())
        count_recent = int((recent_matrix == num).any(axis=1).sum())
        observed_counts.append(count_all)

        indices = mask_all[mask_all].index
        current_gap = int((n_draws - 1) - indices[-1]) if len(indices) > 0 else n_draws

        avg_payout = None
        if has_payout and count_all > 0:
            val = pd.to_numeric(df.loc[mask_all, "rapport_ref"], errors="coerce").mean()
            if pd.notna(val):
                avg_payout = round(float(val), 2)

        ball_stats.append({
            "numero": num,
            "sorties_total": count_all,
            "frequence_pct": round(count_all / n_draws * 100, 2),
            "sorties_recentes": count_recent,
            "ecart_actuel": current_gap,
            "rapport_moyen": avg_payout,
        })

    expected = [n_draws * len(cfg["ball_cols"]) / cfg["max_ball"]] * cfg["max_ball"]
    chi2_stat, p_value = chisquare(observed_counts, f_exp=expected)

    bonus_matrix = df[cfg["bonus_cols"]].astype(int)
    recent_bonus = recent_df[cfg["bonus_cols"]].astype(int)
    bonus_stats = []
    for b in range(1, cfg["max_bonus"] + 1):
        mask_b = (bonus_matrix == b).any(axis=1)
        idx_b = mask_b[mask_b].index
        bonus_stats.append({
            "numero": b,
            "sorties_total": int(mask_b.sum()),
            "sorties_recentes": int((recent_bonus == b).any(axis=1).sum()),
            "ecart_actuel": int((n_draws - 1) - idx_b[-1]) if len(idx_b) > 0 else n_draws,
        })

    last_row = df.iloc[-1]
    draws_list = recent_draws if recent_draws else fallback_recent_draws(df, cfg)
    draws_list = sorted(draws_list, key=lambda d: d["date"], reverse=True)[:RECENT_LIMIT]

    return {
        "label": cfg["label"],
        "bonus_label": cfg["bonus_label"],
        "max_ball": cfg["max_ball"],
        "nb_balls": len(cfg["ball_cols"]),
        "max_bonus": cfg["max_bonus"],
        "nb_bonus": len(cfg["bonus_cols"]),
        "same_drum_bonus": cfg["same_drum_bonus"],
        "ticket_price": cfg["ticket_price"],
        "second_draw_price": cfg["second_draw_price"],
        "nb_tirages": n_draws,
        "date_debut": str(df["date_iso"].iloc[0]),
        "hot_window": window,
        "dernier_tirage": {
            "date": str(last_row["date_iso"]),
            "boules": sorted(int(last_row[c]) for c in cfg["ball_cols"]),
            "bonus": sorted(int(last_row[c]) for c in cfg["bonus_cols"]),
        },
        "recent_draws": draws_list,
        "audit_hasard": {
            "chi2": round(float(chi2_stat), 2),
            "p_value": round(float(p_value), 4),
            "uniforme": bool(p_value > 0.05),
        },
        "chauds": sorted(ball_stats, key=lambda x: (-x["sorties_recentes"], x["ecart_actuel"]))[:5],
        "froids": sorted(ball_stats, key=lambda x: (x["sorties_recentes"], -x["ecart_actuel"]))[:5],
        "ecarts": sorted(ball_stats, key=lambda x: -x["ecart_actuel"])[:5],
        "anti_partage": sorted(
            [b for b in ball_stats if b["rapport_moyen"] is not None],
            key=lambda x: -x["rapport_moyen"],
        )[:5],
        "boules": ball_stats,
        "bonus": bonus_stats,
    }


def build_joker_section(joker_key: str, cfg: dict, recent_store: dict) -> dict | None:
    draws = recent_store.get(joker_key) or []
    csv_path = DATA_DIR / f"historique_{joker_key}.csv"
    n_draws = len(draws)
    if csv_path.exists():
        try:
            df = pd.read_csv(csv_path, dtype={"numero": str})
            n_draws = len(df)
            if not draws and not df.empty:
                for _, r in df.tail(RECENT_LIMIT).iterrows():
                    entry = {"date": str(r["date_iso"]), "numero": str(r["numero"]).zfill(cfg["digits"])}
                    if cfg["has_sign"] and "signe" in df.columns and pd.notna(r["signe"]):
                        entry["signe"] = str(r["signe"])
                    if "jackpot" in df.columns and pd.notna(r["jackpot"]):
                        entry["jackpot"] = float(r["jackpot"])
                    draws.append(entry)
        except Exception:
            pass

    if not draws:
        return None

    draws_sorted = sorted(draws, key=lambda d: d["date"], reverse=True)[:RECENT_LIMIT]
    return {
        "label": cfg["label"],
        "digits": cfg["digits"],
        "has_sign": cfg["has_sign"],
        "has_plus_minus": cfg["has_plus_minus"],
        "ticket_price": cfg["ticket_price"],
        "nb_tirages": n_draws,
        "dernier_tirage": draws_sorted[0],
        "recent_draws": draws_sorted,
    }


def main() -> None:
    recent_store = {}
    if RECENT_FILE.exists():
        try:
            recent_store = json.loads(RECENT_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            recent_store = {}

    payload = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "games": {},
        "jokers": {},
    }

    for game, cfg in GAMES_CFG.items():
        csv_path = DATA_DIR / f"historique_{game}.csv"
        if not csv_path.exists():
            print(f"[{game}] Fichier {csv_path} introuvable, ignoré.")
            continue
        df = pd.read_csv(csv_path)
        if df.empty:
            continue
        payload["games"][game] = compute_game_stats(df, cfg, recent_store.get(game))
        print(f"[{game}] Stats générées ({len(df)} tirages).")

    for jkey, jcfg in JOKERS_CFG.items():
        sec = build_joker_section(jkey, jcfg, recent_store)
        if sec:
            payload["jokers"][jkey] = sec
            print(f"[{jkey}] Tirages exportés ({len(sec['recent_draws'])} récents).")

    OUTPUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Export terminé : {OUTPUT_JSON}")


if __name__ == "__main__":
    main()

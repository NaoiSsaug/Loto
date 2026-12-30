import hashlib
import json
import os
from pathlib import Path

import requests

STATS_FILE = Path("docs/stats.json")
GRIDS_FILE = Path("data/mes_grilles.json")
NOTIFIED_FILE = Path("data/notified_wins.json")
DASHBOARD_URL = "https://naoissaug.github.io/Loto/"

FALLBACK_PAYOUTS = {
    "loto": {
        "1": 2000000.0, "2": 100000.0, "3": 1000.0, "4": 400.0,
        "5": 50.0, "6": 20.0, "7": 10.0, "8": 4.4, "9": 2.2,
    },
    "loto_second": {"1": 100000.0, "2": 1000.0, "3": 50.0, "4": 3.0},
    "euromillions": {
        "1": 17000000.0, "2": 200000.0, "3": 20000.0, "4": 1300.0, "5": 120.0,
        "6": 57.0, "7": 39.0, "8": 14.0, "9": 11.0, "10": 9.0,
        "11": 7.0, "12": 6.0, "13": 4.0, "14": 10.0,
    },
    "lotto_be": {
        "1": 1000000.0, "2": 50000.0, "3": 1250.0, "4": 250.0,
        "5": 25.0, "6": 11.7, "7": 7.5, "8": 4.5, "9": 1.5,
    },
}


def fmt_euro(val: float) -> str:
    return f"{val:,.2f} €".replace(",", " ").replace(".", ",")


def get_rank(game: str, main_hits: int, bonus_hits: int, has_rank14: bool = False):
    if game == "loto":
        if main_hits == 5 and bonus_hits == 1:
            return 1, "5 + Chance (JACKPOT !)"
        if main_hits == 5:
            return 2, "5 bons numéros"
        if main_hits == 4 and bonus_hits == 1:
            return 3, "4 + Chance"
        if main_hits == 4:
            return 4, "4 bons numéros"
        if main_hits == 3 and bonus_hits == 1:
            return 5, "3 + Chance"
        if main_hits == 3:
            return 6, "3 bons numéros"
        if main_hits == 2 and bonus_hits == 1:
            return 7, "2 + Chance"
        if main_hits == 2:
            return 8, "2 bons numéros"
        if bonus_hits == 1:
            return 9, "Numéro Chance"
        return None

    if game == "euromillions":
        table = {
            (5, 2): (1, "5 + 2 ★ (JACKPOT !)"),
            (5, 1): (2, "5 + 1 ★"),
            (5, 0): (3, "5 numéros"),
            (4, 2): (4, "4 + 2 ★"),
            (4, 1): (5, "4 + 1 ★"),
            (3, 2): (6, "3 + 2 ★"),
            (4, 0): (7, "4 numéros"),
            (2, 2): (8, "2 + 2 ★"),
            (3, 1): (9, "3 + 1 ★"),
            (3, 0): (10, "3 numéros"),
            (1, 2): (11, "1 + 2 ★"),
            (2, 1): (12, "2 + 1 ★"),
            (2, 0): (13, "2 numéros"),
        }
        if (main_hits, bonus_hits) in table:
            return table[(main_hits, bonus_hits)]
        if has_rank14 and main_hits == 0 and bonus_hits == 2:
            return 14, "0 + 2 ★"
        return None

    if game == "lotto_be":
        if main_hits == 6:
            return 1, "6 bons numéros (JACKPOT !)"
        if main_hits == 5 and bonus_hits == 1:
            return 2, "5 + Bonus"
        if main_hits == 5:
            return 3, "5 bons numéros"
        if main_hits == 4 and bonus_hits == 1:
            return 4, "4 + Bonus"
        if main_hits == 4:
            return 5, "4 bons numéros"
        if main_hits == 3 and bonus_hits == 1:
            return 6, "3 + Bonus"
        if main_hits == 3:
            return 7, "3 bons numéros"
        if main_hits == 2 and bonus_hits == 1:
            return 8, "2 + Bonus"
        if main_hits == 1 and bonus_hits == 1:
            return 9, "1 + Bonus"
        return None

    return None


def evaluate_grid(game: str, grid: dict, draw: dict) -> dict:
    draw_balls = set(int(x) for x in draw.get("boules", []))
    draw_bonus = set(int(x) for x in draw.get("bonus", []))

    g_balls = sorted(int(x) for x in grid.get("balls", []))
    g_bonus = sorted(int(x) for x in grid.get("bonus", []))

    matched_balls = [n for n in g_balls if n in draw_balls]
    if game == "lotto_be":
        matched_bonus = [n for n in g_balls if n in draw_bonus]
    else:
        matched_bonus = [n for n in g_bonus if n in draw_bonus]

    rapports = draw.get("rapports") or {}
    has_rank14 = "14" in rapports
    rank_info = get_rank(game, len(matched_balls), len(matched_bonus), has_rank14)

    main_gain = 0.0
    main_label = ""
    estimated = bool(draw.get("estime"))

    if rank_info:
        rank_num, rank_label = rank_info
        key = str(rank_num)
        exact = rapports.get(key)
        if isinstance(exact, (int, float)) and exact > 0:
            main_gain = float(exact)
        else:
            main_gain = FALLBACK_PAYOUTS[game].get(key, 0.0)
            if not (game == "lotto_be" and rank_num >= 7) and not (game == "loto" and rank_num == 9):
                estimated = True
        main_label = f"{rank_label} (Rang {rank_num})"

    second_gain = 0.0
    second_label = ""
    if game == "loto" and grid.get("second_draw") and draw.get("second_tirage"):
        sec_draw = draw["second_tirage"]
        sec_balls = set(int(x) for x in sec_draw.get("boules", []))
        sec_hits = [n for n in g_balls if n in sec_balls]
        if len(sec_hits) >= 2:
            sec_rank = str(6 - len(sec_hits))
            sec_rapp = sec_draw.get("rapports") or {}
            exact_sec = sec_rapp.get(sec_rank)
            if isinstance(exact_sec, (int, float)) and exact_sec > 0:
                second_gain = float(exact_sec)
            else:
                second_gain = FALLBACK_PAYOUTS["loto_second"].get(sec_rank, 0.0)
                estimated = True
            second_label = f"2nd tirage : {len(sec_hits)} bons n° (+{fmt_euro(second_gain)})"

    return {
        "total_gain": round(main_gain + second_gain, 2),
        "main_gain": round(main_gain, 2),
        "second_gain": round(second_gain, 2),
        "main_label": main_label,
        "second_label": second_label,
        "matched_balls": matched_balls,
        "matched_bonus": matched_bonus,
        "estimated": estimated,
    }


def make_win_key(game: str, draw_date: str, grid: dict) -> str:
    raw = json.dumps(
        {
            "game": game,
            "date": draw_date,
            "balls": sorted(int(x) for x in grid.get("balls", [])),
            "bonus": sorted(int(x) for x in grid.get("bonus", [])),
            "second_draw": bool(grid.get("second_draw")),
        },
        sort_keys=True,
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def format_balls_html(balls: list[int], hits: set[int]) -> str:
    return " ".join(f"<b>[{n:02d}]</b>" if n in hits else f"{n:02d}" for n in balls)


def build_messages(stats: dict, grids_cfg: dict, notified_set: set[str]) -> tuple[list[str], list[str]]:
    """Retourne (messages_a_envoyer, nouvelles_cles_a_enregistrer). Vide si aucun gain."""
    messages = []
    new_keys = []

    games_stats = stats.get("games") or {}
    for game, game_data in games_stats.items():
        user_grids = grids_cfg.get(game) or []
        if not user_grids:
            continue

        draws = sorted(game_data.get("recent_draws") or [], key=lambda d: d["date"])
        for draw in draws:
            draw_date = draw["date"]
            winners = []
            draw_keys = []

            for idx, grid in enumerate(user_grids, start=1):
                start_date = grid.get("start_date")
                end_date = grid.get("end_date")
                if start_date and draw_date < start_date:
                    continue
                if end_date and draw_date > end_date:
                    continue

                win_key = make_win_key(game, draw_date, grid)
                if win_key in notified_set:
                    continue

                ev = evaluate_grid(game, grid, draw)
                if ev["total_gain"] > 0:
                    winners.append((grid.get("name") or f"Grille {idx}", grid, ev))
                    draw_keys.append(win_key)

            if not winners:
                continue

            total_draw = round(sum(w[2]["total_gain"] for w in winners), 2)
            any_est = any(w[2]["estimated"] for w in winners)
            prefix = "~" if any_est else ""

            draw_balls_str = " ".join(f"{int(n):02d}" for n in draw["boules"])
            draw_bonus_str = " ".join(f"{int(n):02d}" for n in draw.get("bonus", []))

            lines = [
                f"🎉 <b>GAIN {game_data['label'].upper()} — {draw_date}</b>",
                f"Tirage : <code>{draw_balls_str}</code>" + (f" (+ {draw_bonus_str})" if draw_bonus_str else ""),
            ]
            if draw.get("second_tirage"):
                sec_str = " ".join(f"{int(n):02d}" for n in draw["second_tirage"]["boules"])
                lines.append(f"2nd tirage : <code>{sec_str}</code>")
            lines.append("")

            for name, grid, ev in winners:
                g_balls = sorted(int(x) for x in grid.get("balls", []))
                g_bonus = sorted(int(x) for x in grid.get("bonus", []))
                hit_set = set(ev["matched_balls"])
                if game == "lotto_be":
                    hit_set |= set(ev["matched_bonus"])

                balls_fmt = format_balls_html(g_balls, hit_set)
                bonus_fmt = ""
                if g_bonus:
                    bonus_fmt = " (+" + format_balls_html(g_bonus, set(ev["matched_bonus"])) + ")"

                detail_parts = [p for p in (ev["main_label"], ev["second_label"]) if p]
                est_mark = "~" if ev["estimated"] else ""
                lines.append(f"• <b>{name}</b> : {balls_fmt}{bonus_fmt}")
                lines.append(f"  → {' · '.join(detail_parts)} : <b>{est_mark}{fmt_euro(ev['total_gain'])}</b>")

            lines.append("")
            lines.append(f"💰 <b>Total remporté : {prefix}{fmt_euro(total_draw)}</b>")
            lines.append(f"🔗 <a href=\"{DASHBOARD_URL}\">Ouvrir le tableau de bord</a>")

            messages.append("\n".join(lines))
            new_keys.extend(draw_keys)

    return messages, new_keys


def send_telegram(token: str, chat_id: str, html_text: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = requests.post(
        url,
        json={
            "chat_id": chat_id,
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=20,
    )
    resp.raise_for_status()


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[telegram] Secrets TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID absents, étape ignorée.")
        return

    if not STATS_FILE.exists() or not GRIDS_FILE.exists():
        print("[telegram] Fichier stats.json ou data/mes_grilles.json absent, étape ignorée.")
        return

    stats = json.loads(STATS_FILE.read_text(encoding="utf-8"))
    grids_cfg = json.loads(GRIDS_FILE.read_text(encoding="utf-8"))
    notified = []
    if NOTIFIED_FILE.exists():
        try:
            notified = json.loads(NOTIFIED_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            notified = []
    notified_set = set(notified)

    messages, new_keys = build_messages(stats, grids_cfg, notified_set)
    if not messages:
        print("[telegram] Aucun gain détecté : silence radio.")
        return

    for msg in messages:
        send_telegram(token, chat_id, msg)

    notified.extend(new_keys)
    NOTIFIED_FILE.parent.mkdir(parents=True, exist_ok=True)
    NOTIFIED_FILE.write_text(json.dumps(notified[-300:], indent=2), encoding="utf-8")
    print(f"[telegram] {len(messages)} alerte(s) gagnante(s) envoyée(s).")


if __name__ == "__main__":
    main()

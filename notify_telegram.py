import hashlib
import json
import os
import re
import unicodedata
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

JOKER_BE_PAYOUTS = {0: 0.0, 1: 2.0, 2: 5.0, 3: 20.0, 4: 200.0, 5: 2000.0, 6: 20000.0}
JOKER_FR_EXACT = {0: 0.0, 1: 1.0, 2: 5.0, 3: 50.0, 4: 500.0, 5: 2500.0, 6: 25000.0, 7: 250000.0}
JOKER_FR_OPT = {0: 0.0, 1: 1.0, 2: 1.5, 3: 6.0, 4: 60.0, 5: 600.0, 6: 3000.0, 7: 30000.0}


def fmt_euro(val: float) -> str:
    return f"{val:,.2f} €".replace(",", " ").replace(".", ",")


def norm_text(s: str) -> str:
    s = "".join(c for c in unicodedata.normalize("NFD", str(s or "")) if unicodedata.category(c) != "Mn")
    return s.strip().lower()


def clean_digits(val: str, expected_len: int) -> str:
    d = re.sub(r"\D", "", str(val or ""))
    return d.zfill(expected_len) if len(d) <= expected_len and len(d) > 0 else d[:expected_len]


def prefix_suffix_matches(player: str, draw: str) -> tuple[int, int]:
    n = len(draw)
    left = 0
    while left < n and player[left] == draw[left]:
        left += 1
    right = 0
    while right < n and player[n - 1 - right] == draw[n - 1 - right]:
        right += 1
    return left, right


def evaluate_joker_be(ticket: dict, draw: dict) -> dict:
    p_num = clean_digits(ticket.get("numero", ""), 6)
    d_num = clean_digits(draw.get("numero", ""), 6)
    if len(p_num) != 6 or len(d_num) != 6:
        return {"total_gain": 0.0, "label": "", "left": 0, "right": 0, "sign_hit": False, "estimated": False}

    left, right = prefix_suffix_matches(p_num, d_num)
    p_sign = norm_text(ticket.get("signe", ""))
    d_sign = norm_text(draw.get("signe", ""))
    sign_hit = bool(p_sign and d_sign and (p_sign == d_sign or p_sign.rstrip("s") == d_sign.rstrip("s")))

    if left == 6:
        if sign_hit:
            jp = float(draw.get("jackpot") or 200000.0)
            return {
                "total_gain": round(jp, 2),
                "label": "6 chiffres + Signe (JACKPOT !)",
                "left": 6,
                "right": 0,
                "sign_hit": True,
                "estimated": not bool(draw.get("jackpot")),
            }
        return {
            "total_gain": 20000.0,
            "label": "6 chiffres exacts",
            "left": 6,
            "right": 0,
            "sign_hit": False,
            "estimated": False,
        }

    parts = []
    gain = 0.0
    if left > 0:
        g_l = JOKER_BE_PAYOUTS[left]
        gain += g_l
        parts.append(f"{left} premier{'s' if left > 1 else ''} ({fmt_euro(g_l)})")
    if right > 0:
        g_r = JOKER_BE_PAYOUTS[right]
        gain += g_r
        parts.append(f"{right} dernier{'s' if right > 1 else ''} ({fmt_euro(g_r)})")
    if sign_hit:
        gain += 1.50
        parts.append(f"Signe {draw.get('signe', '')} (+1,50 €)")

    return {
        "total_gain": round(gain, 2),
        "label": " + ".join(parts) if parts else "Aucun gain",
        "left": left,
        "right": right,
        "sign_hit": sign_hit,
        "estimated": False,
    }


def evaluate_joker_fr(ticket: dict, draw: dict) -> dict:
    p_num = clean_digits(ticket.get("numero", ""), 7)
    d_num = clean_digits(draw.get("numero", ""), 7)
    if len(p_num) != 7 or len(d_num) != 7:
        return {"total_gain": 0.0, "label": "", "left": 0, "right": 0, "opt_pos": None, "estimated": False}

    mise = 2 if int(ticket.get("mise") or 1) == 2 else 1
    plus_minus = bool(ticket.get("plus_minus"))

    def score_candidate(cand: str, opt_pos: int | None) -> dict:
        left, right = prefix_suffix_matches(cand, d_num)
        if left == 7:
            used_opt = opt_pos is not None
            base = JOKER_FR_OPT[7] if used_opt else JOKER_FR_EXACT[7]
            lbl = "7 chiffres avec +ou-1" if used_opt else "7 chiffres exacts (JACKPOT !)"
            return {"total_gain": round(base * mise, 2), "label": lbl, "left": 7, "right": 0, "opt_pos": opt_pos}

        l_opt = opt_pos is not None and opt_pos < left
        r_opt = opt_pos is not None and opt_pos >= 7 - right
        g_l = (JOKER_FR_OPT[left] if l_opt else JOKER_FR_EXACT[left]) * mise
        g_r = (JOKER_FR_OPT[right] if r_opt else JOKER_FR_EXACT[right]) * mise
        parts = []
        if left > 0:
            parts.append(f"{left} premier{'s' if left > 1 else ''}{' (±1)' if l_opt else ''}")
        if right > 0:
            parts.append(f"{right} dernier{'s' if right > 1 else ''}{' (±1)' if r_opt else ''}")
        return {
            "total_gain": round(g_l + g_r, 2),
            "label": " + ".join(parts) if parts else "Aucun gain",
            "left": left,
            "right": right,
            "opt_pos": opt_pos if (l_opt or r_opt) else None,
        }

    best = score_candidate(p_num, None)
    if plus_minus:
        for pos in range(7):
            orig = int(p_num[pos])
            for delta in (-1, 1):
                cand = p_num[:pos] + str((orig + delta) % 10) + p_num[pos + 1:]
                res = score_candidate(cand, pos)
                if res["total_gain"] > best["total_gain"]:
                    best = res

    best["estimated"] = False
    return best


def format_joker_digits_html(num_str: str, left: int, right: int, opt_pos: int | None = None) -> str:
    n = len(num_str)
    out = []
    for i, ch in enumerate(num_str):
        is_hit = (i < left) or (i >= n - right)
        if opt_pos is not None and i == opt_pos and is_hit:
            out.append(f"<b>({ch}±1)</b>")
        elif is_hit:
            out.append(f"<b>[{ch}]</b>")
        else:
            out.append(ch)
    return " ".join(out)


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


def make_win_key(game: str, draw_date: str, item: dict) -> str:
    payload = {"game": game, "date": draw_date}
    if game in ("joker_be", "joker_fr"):
        payload.update({
            "numero": str(item.get("numero", "")),
            "signe": norm_text(item.get("signe", "")),
            "mise": int(item.get("mise") or 1),
            "plus_minus": bool(item.get("plus_minus")),
        })
    else:
        payload.update({
            "balls": sorted(int(x) for x in item.get("balls", [])),
            "bonus": sorted(int(x) for x in item.get("bonus", [])),
            "second_draw": bool(item.get("second_draw")),
        })
    raw = json.dumps(payload, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def format_balls_html(balls: list[int], hits: set[int]) -> str:
    return " ".join(f"<b>[{n:02d}]</b>" if n in hits else f"{n:02d}" for n in balls)


def build_messages(stats: dict, grids_cfg: dict, notified_set: set[str]) -> tuple[list[str], list[str]]:
    """Retourne (messages_a_envoyer, nouvelles_cles_a_enregistrer). Vide si aucun gain."""
    messages = []
    new_keys = []

    # 1. Jeux classiques (Loto FR, EuroMillions, Lotto Belge)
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

    # 2. Jokers (Joker+ Belge & Numéro 7 / ex-Joker+ FR)
    jokers_stats = stats.get("jokers") or {}
    for jkey, jdata in jokers_stats.items():
        user_tickets = grids_cfg.get(jkey) or []
        if not user_tickets:
            continue

        draws = sorted(jdata.get("recent_draws") or [], key=lambda d: d["date"])
        for draw in draws:
            draw_date = draw["date"]
            winners = []
            draw_keys = []

            for idx, ticket in enumerate(user_tickets, start=1):
                start_date = ticket.get("start_date")
                end_date = ticket.get("end_date")
                if start_date and draw_date < start_date:
                    continue
                if end_date and draw_date > end_date:
                    continue

                win_key = make_win_key(jkey, draw_date, ticket)
                if win_key in notified_set:
                    continue

                ev = evaluate_joker_be(ticket, draw) if jkey == "joker_be" else evaluate_joker_fr(ticket, draw)
                if ev["total_gain"] > 0:
                    winners.append((ticket.get("name") or f"Ticket {idx}", ticket, ev))
                    draw_keys.append(win_key)

            if not winners:
                continue

            total_draw = round(sum(w[2]["total_gain"] for w in winners), 2)
            any_est = any(w[2].get("estimated") for w in winners)
            prefix = "~" if any_est else ""

            d_num_fmt = " ".join(list(str(draw["numero"])))
            d_extra = f" · {draw['signe']}" if draw.get("signe") else ""
            lines = [
                f"🃏 <b>GAIN {jdata['label'].upper()} — {draw_date}</b>",
                f"Tirage : <code>{d_num_fmt}</code>{d_extra}",
                "",
            ]

            for name, ticket, ev in winners:
                expected_len = 6 if jkey == "joker_be" else 7
                p_num = clean_digits(ticket.get("numero", ""), expected_len)
                num_fmt = format_joker_digits_html(p_num, ev["left"], ev["right"], ev.get("opt_pos"))
                extra_t = ""
                if jkey == "joker_be" and ticket.get("signe"):
                    s_txt = f"<b>[{ticket['signe']}]</b>" if ev.get("sign_hit") else ticket["signe"]
                    extra_t = f" · {s_txt}"
                elif jkey == "joker_fr":
                    mise = 2 if int(ticket.get("mise") or 1) == 2 else 1
                    extra_t = f" (mise {mise} €" + (" +ou-1" if ticket.get("plus_minus") else "") + ")"

                lines.append(f"• <b>{name}</b> : {num_fmt}{extra_t}")
                lines.append(f"  → {ev['label']} : <b>{fmt_euro(ev['total_gain'])}</b>")

            lines.append("")
            lines.append(f"💰 <b>Total remporté : {prefix}{fmt_euro(total_draw)}</b>")
            lines.append(f"🔗 <a href=\"{DASHBOARD_URL}\">Ouvrir le tableau de bord</a>")

            messages.append("\n".join(lines))
            new_keys.extend(draw_keys)

    return messages, new_keys


def purge_expired_grids(stats: dict, grids_cfg: dict) -> tuple[dict, int]:
    """Supprime uniquement les grilles/jokers dont la date de fin (end_date) a déjà été tirée et vérifiée."""
    all_sections = {}
    all_sections.update(stats.get("games") or {})
    all_sections.update(stats.get("jokers") or {})

    purged = 0
    cleaned = {}

    for key, user_items in grids_cfg.items():
        if not isinstance(user_items, list):
            cleaned[key] = user_items
            continue

        sec_data = all_sections.get(key) or {}
        draws = sec_data.get("recent_draws") or []
        latest_date = max((d["date"] for d in draws), default="")
        if not latest_date and sec_data.get("dernier_tirage"):
            latest_date = sec_data["dernier_tirage"].get("date", "")

        if not latest_date:
            cleaned[key] = user_items
            continue

        kept = []
        for item in user_items:
            end_date = item.get("end_date")
            if end_date and latest_date >= end_date:
                purged += 1
            else:
                kept.append(item)
        cleaned[key] = kept

    return cleaned, purged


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
    if messages:
        for msg in messages:
            send_telegram(token, chat_id, msg)
        notified.extend(new_keys)
        NOTIFIED_FILE.parent.mkdir(parents=True, exist_ok=True)
        NOTIFIED_FILE.write_text(json.dumps(notified[-300:], indent=2), encoding="utf-8")
        print(f"[telegram] {len(messages)} alerte(s) gagnante(s) envoyée(s).")
    else:
        print("[telegram] Aucun gain détecté : silence radio.")

    cleaned_grids, purged_count = purge_expired_grids(stats, grids_cfg)
    if purged_count > 0:
        GRIDS_FILE.write_text(json.dumps(cleaned_grids, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[telegram] {purged_count} grille(s)/joker(s) expiré(s) purgé(s) de {GRIDS_FILE}.")


if __name__ == "__main__":
    main()

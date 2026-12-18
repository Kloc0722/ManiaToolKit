import asyncio
import datetime
import json
import math
import random
import re
import time
import io
import os
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path
from typing import Callable, Optional

import aiohttp
import discord
from discord import app_commands
import rosu_pp_py as rosu

BASE_DIR = Path(__file__).resolve().parent
TP_FILE = BASE_DIR / "tp_balances.json"
LEGACY_PP_FILE = BASE_DIR / "pp_balances.json"
PROFILE_FILE = BASE_DIR / "mania_profiles.json"
OSU_CACHE_DIR = BASE_DIR / "bridge_temp" / "osu_cache"
OSU_CACHE_DIR.mkdir(parents=True, exist_ok=True)

TZ_TW = datetime.timezone(datetime.timedelta(hours=8))

# ================= 1. 數值與常數定義 =================

DAILY_TP_CAP = 200
HOURLY_PLAY_LIMIT = 10
DAILY_DAN_LIMIT = 10
DAILY_CHECKIN_TP = 50
DAILY_CHECKIN_DAN_BONUS = 2
MAX_STAT_LEVEL = 100

STAT_META: list[tuple[str, str, str]] = [
    ("accuracy", "Accuracy（準度）", "決定 320/300 比例與高 OD / HR / ScoreV2 準度上限"),
    ("speed", "Speed（高速）", "決定高速亂打、Stream / Jumpstream 段落表現"),
    ("stamina", "Stamina（耐力）", "決定長圖與持續高密度段落的抗衰退能力"),
    ("jack_speed", "Jack Speed（疊鍵）", "決定同軌短間隔連打（Chordjack / Minijack）能力"),
    ("coordination", "Coordination（協調）", "決定 LN 鎖指（按住長條同時點按／放鍵）的單手與雙手獨立協調能力"),
    ("release", "Release（放鍵／LN）", "決定長條（LN）尾判準度與斷條機率"),
    ("technical", "Technical（技術）", "決定不規則節拍（1/3、1/6、變速）與混雜鍵型表現"),
    ("consistency", "Consistency（穩定度）", "降低每次遊玩的隨機波動幅度與單點 Miss 機率"),
    ("concentration", "Concentration（專注度）", "降低失誤後的連崩（連 Miss）風險與長圖疲勞"),
]
STAT_KEYS = [k for k, _, _ in STAT_META]
STAT_LABELS = {k: lbl for k, lbl, _ in STAT_META}

# 9 大能力 × 4 階外設圖鑑：(名稱, 花費GP, 戰力加成)
GEAR_CATALOG: dict[str, dict] = {
    "accuracy": {
        "cat": "🎧 音訊延遲",
        "tiers": [
            ("手機附贈耳機", 50, 1.0),
            ("入門電競耳麥", 150, 2.5),
            ("監聽級耳道耳機", 350, 4.5),
            ("專業 DAC＋低延遲監聽", 750, 7.0),
        ],
    },
    "speed": {
        "cat": "🖥️ 螢幕刷新",
        "tiers": [
            ("60Hz 辦公螢幕", 50, 1.0),
            ("144Hz 電競螢幕", 150, 2.5),
            ("240Hz Fast-IPS", 350, 4.5),
            ("360Hz OLED 極速螢幕", 750, 7.0),
        ],
    },
    "stamina": {
        "cat": "🪑 護腕工學",
        "tiers": [
            ("硬木板凳", 50, 1.0),
            ("記憶棉護腕墊", 150, 2.5),
            ("人體工學電競椅", 350, 4.5),
            ("頂級網布旗艦工學椅", 750, 7.0),
        ],
    },
    "jack_speed": {
        "cat": "⌨️ 鍵盤軸體",
        "tiers": [
            ("薄膜鍵盤", 50, 1.0),
            ("機械紅軸", 150, 2.5),
            ("銀軸（短鍵程）", 350, 4.5),
            ("磁軸（Rapid Trigger）", 750, 7.0),
        ],
    },
    "coordination": {
        "cat": "🔲 鍵帽觸感",
        "tiers": [
            ("打油 ABS 鍵帽", 50, 1.0),
            ("PBT 磨砂鍵帽", 150, 2.5),
            ("客製防滑指紋鍵帽", 350, 4.5),
            ("職人微凹定位鍵帽", 750, 7.0),
        ],
    },
    "release": {
        "cat": "🌀 彈簧回彈",
        "tiers": [
            ("生鏽原裝彈簧", 50, 1.0),
            ("輕克數線性彈簧", 150, 2.5),
            ("雙段加長回彈彈簧", 350, 4.5),
            ("0.1mm 精調磁感斷觸", 750, 7.0),
        ],
    },
    "technical": {
        "cat": "🎨 譜面皮膚",
        "tiers": [
            ("預設雜亂 Skin", 50, 1.0),
            ("簡約圓點／條狀 Skin", 150, 2.5),
            ("高對比客製判定線 Skin", 350, 4.5),
            ("頂尖讀譜微調 Skin", 750, 7.0),
        ],
    },
    "consistency": {
        "cat": "📐 桌面固定",
        "tiers": [
            ("光滑桌面", 50, 1.0),
            ("普通布質滑鼠墊", 150, 2.5),
            ("加厚全桌防滑墊", 350, 4.5),
            ("鋁合金重型鍵盤底座", 750, 7.0),
        ],
    },
    "concentration": {
        "cat": "🔇 隔音環境",
        "tiers": [
            ("吵雜客廳", 50, 1.0),
            ("隔音海綿耳塞", 150, 2.5),
            ("主動降噪耳罩", 350, 4.5),
            ("獨立隔音練習室", 750, 7.0),
        ],
    },
}


def get_gear_bonus(prof: dict, stat_key: str) -> float:
    tier = int((prof.get("gear") or {}).get(stat_key, 0))
    if tier <= 0:
        return 0.0
    tiers = GEAR_CATALOG[stat_key]["tiers"]
    return float(tiers[min(tier, len(tiers)) - 1][2])


def roll_gp_drop() -> tuple[int, bool]:
    """回傳 (掉落GP, 是否為稀有大獎)"""
    r = random.random()
    if r < 0.03:
        return random.randint(25, 40), True
    if r < 0.38:
        return random.randint(5, 12), False
    return 0, False

# 常規段位（18 張，門檻 96%，難度階梯嚴格遞增 10 -> 96）
REGULAR_DANS: list[dict] = [
    {"key": "1", "label": "1", "aliases": ["1", "1段", "一段"], "bid": 5031831, "diff": 12.0},
    {"key": "2", "label": "2", "aliases": ["2", "2段", "二段"], "bid": 5319862, "diff": 17.0},
    {"key": "3", "label": "3", "aliases": ["3", "3段", "三段"], "bid": 5319863, "diff": 22.0},
    {"key": "4", "label": "4", "aliases": ["4", "4段", "四段"], "bid": 5319952, "diff": 27.0},
    {"key": "5", "label": "5", "aliases": ["5", "5段", "五段"], "bid": 5031832, "diff": 32.0},
    {"key": "6", "label": "6", "aliases": ["6", "6段", "六段"], "bid": 5031833, "diff": 37.0},
    {"key": "7", "label": "7", "aliases": ["7", "7段", "七段"], "bid": 5785553, "diff": 42.0},
    {"key": "8", "label": "8", "aliases": ["8", "8段", "八段"], "bid": 5785554, "diff": 47.0},
    {"key": "9", "label": "9", "aliases": ["9", "9段", "九段"], "bid": 5785552, "diff": 52.0},
    {"key": "10", "label": "10", "aliases": ["10", "10段", "十段"], "bid": 5785555, "diff": 57.0},
    {"key": "α", "label": "α", "aliases": ["α", "alpha", "a", "11", "11段", "十一段"], "bid": 5640338, "diff": 69.0},
    {"key": "β", "label": "β", "aliases": ["β", "beta", "b", "12", "12段", "十二段"], "bid": 5640339, "diff": 73.0},
    {"key": "γ", "label": "γ", "aliases": ["γ", "gamma", "g", "13", "13段", "十三段"], "bid": 5640340, "diff": 77.0},
    {"key": "δ", "label": "δ", "aliases": ["δ", "delta", "d", "14", "14段", "十四段"], "bid": 5638383, "diff": 81.0},
    {"key": "ε", "label": "ε", "aliases": ["ε", "epsilon", "e", "15", "15段", "十五段"], "bid": 5638382, "diff": 85.0},
    {"key": "ζ", "label": "ζ", "aliases": ["ζ", "zeta", "z", "16", "16段", "十六段"], "bid": 5370092, "diff": 89.0},
    {"key": "η", "label": "η", "aliases": ["η", "eta", "17", "17段", "十七段"], "bid": 5597992, "diff": 92.5},
    {"key": "θ", "label": "θ", "aliases": ["θ", "theta", "18", "18段", "十八段"], "bid": 5680925, "diff": 96.0},
]

# LN 段位（16 張，門檻 97%，強制 ScoreV2，難度階梯嚴格遞增 14 -> 96）
LN_DANS: list[dict] = [
    {"key": "1", "label": "1", "aliases": ["ln1", "ln 1", "ln1段"], "bid": 1862813, "diff": 14.0},
    {"key": "2", "label": "2", "aliases": ["ln2", "ln 2", "ln2段"], "bid": 1862814, "diff": 19.0},
    {"key": "3", "label": "3", "aliases": ["ln3", "ln 3", "ln3段"], "bid": 1862815, "diff": 24.0},
    {"key": "4", "label": "4", "aliases": ["ln4", "ln 4", "ln4段"], "bid": 1862816, "diff": 29.0},
    {"key": "5", "label": "5", "aliases": ["ln5", "ln 5", "ln5段"], "bid": 1862832, "diff": 34.0},
    {"key": "6", "label": "6", "aliases": ["ln6", "ln 6", "ln6段"], "bid": 1862833, "diff": 39.0},
    {"key": "7", "label": "7", "aliases": ["ln7", "ln 7", "ln7段"], "bid": 1862834, "diff": 44.0},
    {"key": "8", "label": "8", "aliases": ["ln8", "ln 8", "ln8段"], "bid": 1862842, "diff": 49.0},
    {"key": "9", "label": "9", "aliases": ["ln9", "ln 9", "ln9段"], "bid": 1862843, "diff": 54.0},
    {"key": "10", "label": "10", "aliases": ["ln10", "ln 10", "ln10段"], "bid": 1862841, "diff": 59.0},
    {"key": "夜明け", "label": "夜明け", "aliases": ["ln11", "ln 11", "夜明け", "夜明"], "bid": 1862874, "diff": 64.0},
    {"key": "夕暮れ", "label": "夕暮れ", "aliases": ["ln12", "ln 12", "夕暮れ", "夕暮"], "bid": 1862875, "diff": 69.0},
    {"key": "夜", "label": "夜", "aliases": ["ln13", "ln 13", "夜"], "bid": 1862876, "diff": 74.0},
    {"key": "闇", "label": "闇", "aliases": ["ln14", "ln 14", "闇", "暗"], "bid": 2332319, "diff": 79.0},
    {"key": "夢", "label": "夢", "aliases": ["ln15", "ln 15", "夢", "梦"], "bid": 2332320, "diff": 84.0},
    {"key": "夜風", "label": "夜風", "aliases": ["ln16", "ln 16", "夜風", "夜风"], "bid": 4767800, "diff": 89.0},
]


def _today_tw_str() -> str:
    return datetime.datetime.now(TZ_TW).strftime("%Y-%m-%d")


def _load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_json(path: Path, data: dict) -> None:
    try:
        with path.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[Training] 儲存 {path.name} 失敗: {e}", flush=True)


# ================= 2. TP 貨幣系統（每日 200 TP 上限，自動承接舊 pp_balances.json） =================

def _normalize_tp_entry(entry: dict, fallback_name: str = "未知玩家") -> dict:
    name = str(entry.get("name") or fallback_name)
    # 相容舊版 pp / total_pp 欄位
    cur_tp = max(0, int(entry.get("tp", entry.get("pp", 0))))
    raw_total = entry.get("total_tp", entry.get("total_pp"))
    total_tp = cur_tp if raw_total is None else max(cur_tp, int(raw_total))
    daily_date = str(entry.get("daily_date") or "")
    daily_earned = max(0, int(entry.get("daily_earned", 0)))
    if daily_date != _today_tw_str():
        daily_date = _today_tw_str()
        daily_earned = 0
    return {
        "name": name,
        "tp": cur_tp,
        "total_tp": total_tp,
        "daily_date": daily_date,
        "daily_earned": daily_earned,
    }


def load_tp_balances() -> dict[str, dict]:
    if not TP_FILE.exists() and LEGACY_PP_FILE.exists():
        legacy = _load_json(LEGACY_PP_FILE)
        migrated = {str(k): _normalize_tp_entry(v) for k, v in legacy.items() if isinstance(v, dict)}
        _save_json(TP_FILE, migrated)
        return migrated
    raw = _load_json(TP_FILE)
    return {str(k): _normalize_tp_entry(v) for k, v in raw.items() if isinstance(v, dict)}


def save_tp_balances(balances: dict[str, dict]) -> None:
    _save_json(TP_FILE, balances)


def add_user_tp(user: discord.abc.User, amount: int, bypass_daily_cap: bool = False) -> tuple[int, int, int]:
    """
    增減玩家 TP：
    - amount > 0：受每日 200 TP 上限限制（除非 bypass_daily_cap=True）
    - amount < 0：消費扣除當前 TP，不影響累積 total_tp
    回傳：(實際增減量, 最新當前TP, 最新累積TP)
    """
    balances = load_tp_balances()
    uid_str = str(user.id)
    entry = _normalize_tp_entry(balances.get(uid_str, {}), fallback_name=user.display_name)
    entry["name"] = user.display_name

    actual_delta = 0
    if amount > 0:
        if bypass_daily_cap:
            grant = amount
        else:
            remain_cap = max(0, DAILY_TP_CAP - entry["daily_earned"])
            grant = min(amount, remain_cap)
            entry["daily_earned"] += grant
        entry["tp"] += grant
        entry["total_tp"] += grant
        actual_delta = grant
    elif amount < 0:
        spend = min(entry["tp"], abs(amount))
        entry["tp"] -= spend
        actual_delta = -spend

    balances[uid_str] = entry
    save_tp_balances(balances)
    return actual_delta, entry["tp"], entry["total_tp"]


def get_user_tp_info(user: discord.abc.User) -> dict:
    balances = load_tp_balances()
    entry = balances.get(str(user.id))
    if not entry:
        return _normalize_tp_entry({}, fallback_name=user.display_name)
    norm = _normalize_tp_entry(entry, fallback_name=user.display_name)
    norm["name"] = user.display_name
    return norm

def claim_daily_checkin(user: discord.abc.User) -> tuple[bool, int, int, int]:
    """
    每日簽到領取 50 TP（不計入每日 200 TP 上限）
    回傳: (是否簽到成功, 本次獲得TP, 最新可用TP, 最新累積TP)
    """
    today = _today_tw_str()
    prof = get_user_profile(user.id, user.display_name)
    if prof.get("last_checkin_date") == today:
        info = get_user_tp_info(user)
        return False, 0, info["tp"], info["total_tp"]

    prof["last_checkin_date"] = today
    prof["dan_bonus_attempts"] = int(prof.get("dan_bonus_attempts", 0)) + DAILY_CHECKIN_DAN_BONUS
    update_user_profile(user.id, prof)
    granted, cur_tp, total_tp = add_user_tp(user, DAILY_CHECKIN_TP, bypass_daily_cap=True)
    return True, granted, cur_tp, total_tp

# ================= 3. 玩家實力面板、段位稱號與 PP 紀錄 =================

def _default_profile(name: str = "未知玩家") -> dict:
    return {
        "name": name,
        "stats": {k: 0 for k in STAT_KEYS},
        "reg_dan_idx": -1,       # -1 表示尚未通過任何常規段位
        "ln_dan_idx": -1,        # -1 表示尚未通過任何 LN 段位
        "gp": 0, "gear": {k: 0 for k in STAT_KEYS},
        "scores": {},            # beatmap_id(str) -> {"pp": float, "acc": float, "mods": str, "title": str}
        "play_timestamps": [],   # 保留相容性
        "play_history": [],      # [{"hour": "YYYY-MM-DD HH", "ts": float}, ...]
        "dan_date": "",          # 台灣日期
        "dan_attempts": 0,       # 今日 !段位 挑戰次數
    }


def load_profiles() -> dict[str, dict]:
    return _load_json(PROFILE_FILE)


def save_profiles(profiles: dict[str, dict]) -> None:
    _save_json(PROFILE_FILE, profiles)


def get_user_profile(user_id: int, display_name: str = "未知玩家") -> dict:
    profiles = load_profiles()
    uid_str = str(user_id)
    prof = profiles.get(uid_str)
    if not isinstance(prof, dict):
        prof = _default_profile(display_name)
    else:
        prof.setdefault("name", display_name)
        prof["name"] = display_name
        stats = prof.setdefault("stats", {})
        for k in STAT_KEYS:
            stats[k] = max(0, min(MAX_STAT_LEVEL, int(stats.get(k, 0))))
        prof.setdefault("reg_dan_idx", -1)
        prof.setdefault("ln_dan_idx", -1)
        prof.setdefault("scores", {})
        prof.setdefault("play_timestamps", [])
        prof.setdefault("play_history", [])
        prof.setdefault("gp", 0)
        gear = prof.setdefault("gear", {})
        for k in STAT_KEYS:
            gear[k] = max(0, min(4, int(gear.get(k, 0))))
        prof.setdefault("dan_bonus_attempts", 0)  # <-- 加這行
        if prof.get("dan_date") != _today_tw_str():
            prof["dan_date"] = _today_tw_str()
            prof["dan_attempts"] = 0
            prof["dan_bonus_attempts"] = 0  # <-- 加這行
    return prof


def update_user_profile(user_id: int, prof: dict) -> None:
    profiles = load_profiles()
    profiles[str(user_id)] = prof
    save_profiles(profiles)


def get_dan_title_tag(prof: dict) -> str:
    reg_idx = int(prof.get("reg_dan_idx", -1))
    ln_idx = int(prof.get("ln_dan_idx", -1))
    reg_str = REGULAR_DANS[reg_idx]["label"] if 0 <= reg_idx < len(REGULAR_DANS) else "-"
    ln_str = LN_DANS[ln_idx]["label"] if 0 <= ln_idx < len(LN_DANS) else "-"
    return f"[{reg_str}/{ln_str}]"


def format_player_name_with_dan(user_id: int, display_name: str) -> str:
    prof = get_user_profile(user_id, display_name)
    return f"{display_name} {get_dan_title_tag(prof)}"


def calc_weighted_pp(scores: dict) -> float:
    if not scores:
        return 0.0
    pp_list = sorted((float(v.get("pp", 0.0)) for v in scores.values()), reverse=True)
    return sum(pp * (0.95 ** i) for i, pp in enumerate(pp_list))


def calc_upgrade_cost(current_level: int) -> int:
    """非線性二次方花費：前期 1 TP 狂升，後期變貴；Lv.0->100 單項約 2,120 TP，9 項全滿約 19,080 TP（約 1 年）"""
    return max(1, int(math.floor(1 + 0.0063 * (current_level ** 2))))


def effective_stat_power(level: int) -> float:
    """非線性戰力曲線（前期成長快、後期邊際遞減）"""
    if level <= 0:
        return 0.0
    return 100.0 * ((level / MAX_STAT_LEVEL) ** 0.80)


def format_tp_leaderboard(top_n: int = 15) -> str:
    balances = load_tp_balances()
    if not balances:
        return "💰 **osu!mania 全服 TP 排行榜**\n目前還沒有任何玩家有 TP 紀錄，快輸入 `!guess` 或 `!猜歌` 賺取 TP 吧！"

    items = [(uid, _normalize_tp_entry(v)) for uid, v in balances.items()]
    items.sort(key=lambda x: x[1]["total_tp"], reverse=True)
    medals = ["🥇", "🥈", "🥉"]
    lines = ["💰 **osu!mania 全服 TP 排行榜（依累積 TP 排序）**"]
    for idx, (uid_str, entry) in enumerate(items[:top_n]):
        prefix = medals[idx] if idx < 3 else f"`#{idx + 1}`"
        shown = format_player_name_with_dan(int(uid_str), entry["name"])
        lines.append(f"{prefix} **{shown}**：累積 `{entry['total_tp']:,}` TP（當前可用 `{entry['tp']:,}` TP）")
    return "\n".join(lines)


def format_sim_pp_leaderboard(top_n: int = 15) -> str:
    profiles = load_profiles()
    rows = []
    for uid_str, prof in profiles.items():
        if not isinstance(prof, dict):
            continue
        w_pp = calc_weighted_pp(prof.get("scores") or {})
        if w_pp > 0:
            rows.append((int(uid_str), prof.get("name", "未知玩家"), w_pp, len(prof.get("scores") or {})))

    if not rows:
        return "🏆 **osu!mania 模擬打圖 PP 排行榜**\n目前還沒有任何 Ranked 4K 成績，快用 `/修練` 升級後輸入 `!遊玩 <譜面連結>` 刷 PP 吧！"

    rows.sort(key=lambda x: x[2], reverse=True)
    medals = ["🥇", "🥈", "🥉"]
    lines = ["🏆 **osu!mania 伺服器模擬 PP 排行榜**"]
    for idx, (uid, name, w_pp, map_cnt) in enumerate(rows[:top_n]):
        prefix = medals[idx] if idx < 3 else f"`#{idx + 1}`"
        shown = format_player_name_with_dan(uid, name)
        lines.append(f"{prefix} **{shown}**：`{w_pp:,.2f}` pp（已打 `{map_cnt}` 張譜面）")
    return "\n".join(lines)


# ================= 4. 4K .osu 譜面解析與鍵型分析 =================

def _try_calc_external_engines(osu_path: Path, clock_rate: float, mods_set: set[str]) -> dict:
    """
    嘗試呼叫本地安裝的 nonebot-plugin-osumania-toolkit (MinaCalc MSD)
    以及 sr_rebirth (SunnyXxy Star-Rating-Rebirth) 計算真實難度
    """
    result = {"msd": None, "sunny_sr": None}

    # 1. 呼叫 SunnyXxy Star-Rating-Rebirth（專治 LN 難度）
    try:
        from sr_rebirth import algorithm as sr_algo
        mod_str = "DT" if "DT" in mods_set else ("HT" if "HT" in mods_set else "")
        sr_val = sr_algo.calculate(str(osu_path), mod_str)
        if isinstance(sr_val, (int, float)) and sr_val > 0:
            result["sunny_sr"] = float(sr_val)
    except Exception:
        pass

    # 2. 呼叫 nonebot-plugin-osumania-toolkit 內建的 MinaCalc (MSD)
    try:
        import importlib
        for mod_name in (
            "nonebot_plugin_osumania_toolkit.algorithm.msd",
            "nonebot_plugin_osumania_toolkit.utils.msd",
            "nonebot_plugin_osumania_toolkit.msd",
        ):
            try:
                m = importlib.import_module(mod_name)
                calc_fn = getattr(m, "calculate_msd", None) or getattr(m, "calc_msd", None) or getattr(m, "get_msd", None)
                if calc_fn:
                    msd_data = calc_fn(str(osu_path), clock_rate)
                    if isinstance(msd_data, dict):
                        result["msd"] = msd_data
                        break
            except Exception:
                continue
    except Exception:
        pass

    return result

def parse_osu_4k_features(osu_bytes: bytes, clock_rate: float = 1.0) -> dict:
    """解析 4K .osu 檔案，提取與 9 項面板對應的譜面特徵（不依賴 osu! SR）"""
    text = osu_bytes.decode("utf-8", errors="ignore")
    od = 8.0
    cs = 4.0
    mode = 3

    m_od = re.search(r"^OverallDifficulty:\s*([0-9.]+)", text, re.MULTILINE)
    if m_od:
        od = float(m_od.group(1))
    m_cs = re.search(r"^CircleSize:\s*([0-9.]+)", text, re.MULTILINE)
    if m_cs:
        cs = float(m_cs.group(1))
    m_mode = re.search(r"^Mode:\s*(\d+)", text, re.MULTILINE)
    if m_mode:
        mode = int(m_mode.group(1))

    hit_section = text.split("[HitObjects]")[-1] if "[HitObjects]" in text else ""
    notes: list[tuple[float, int, bool, float]] = []  # (time_ms, col, is_ln, end_ms)

    for raw_line in hit_section.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("//"):
            continue
        parts = line.split(",")
        if len(parts) < 5:
            continue
        try:
            x = int(float(parts[0]))
            t = float(parts[2]) / clock_rate
            obj_type = int(parts[3])
            col = max(0, min(3, int(x * 4 // 512)))
            is_ln = bool(obj_type & 128)
            end_t = t
            if is_ln and len(parts) >= 6:
                end_t = float(parts[5].split(":")[0]) / clock_rate
            notes.append((t, col, is_ln, max(t, end_t)))
        except Exception:
            continue

    if not notes:
        raise ValueError("譜面內沒有有效的 HitObjects")

    notes.sort(key=lambda n: n[0])
    total_notes = len(notes)
    ln_count = sum(1 for n in notes if n[2])
    ln_ratio = ln_count / total_notes

    # 計算有效時長（Drain Time，排除大於 3 秒的休息段）
    drain_ms = 0.0
    for i in range(1, total_notes):
        dt = notes[i][0] - notes[i - 1][0]
        if 0 < dt <= 3000.0:
            drain_ms += dt
    drain_sec = max(10.0, drain_ms / 1000.0)
    avg_nps = total_notes / drain_sec

    # 滑動視窗計算峰值 NPS（1 秒）
    peak_nps = avg_nps
    left = 0
    for right in range(total_notes):
        while notes[right][0] - notes[left][0] > 1000.0:
            left += 1
        peak_nps = max(peak_nps, right - left + 1)

    # 同軌疊鍵（Jack）統計：間隔 <= 180ms 視為疊鍵
    last_col_time = [-99999.0] * 4
    jack_hits = 0
    jack_intervals = []
    for t, col, _, _ in notes:
        dt = t - last_col_time[col]
        if 15.0 <= dt <= 180.0:
            jack_hits += 1
            jack_intervals.append(dt)
        last_col_time[col] = t
    jack_ratio = jack_hits / total_notes
    jack_speed_nps = (1000.0 / (sum(jack_intervals) / len(jack_intervals))) if jack_intervals else 0.0

    # LN 鎖指協調（Coordination）統計：按住長條期間，其他軌發生按下或放開（同手鎖指權重更高）
    ln_intervals = [(t, end_t, col) for (t, col, is_ln, end_t) in notes if is_ln and (end_t - t) > 30.0]
    coord_score = 0.0
    if ln_intervals:
        # 收集所有按鍵事件（按下與 LN 尾判放開）
        events: list[tuple[float, int]] = []
        for t, col, is_ln, end_t in notes:
            events.append((t, col))
            if is_ln and (end_t - t) > 30.0:
                events.append((end_t, col))
        events.sort(key=lambda e: e[0])

        ln_idx = 0
        active_lns: list[tuple[float, float, int]] = []
        for ev_t, ev_col in events:
            while ln_idx < len(ln_intervals) and ln_intervals[ln_idx][0] < ev_t - 15.0:
                active_lns.append(ln_intervals[ln_idx])
                ln_idx += 1
            active_lns = [ln for ln in active_lns if ln[1] > ev_t + 15.0]
            if not active_lns:
                continue
            same_hand_locked = any((ln[2] != ev_col) and ((ln[2] // 2) == (ev_col // 2)) for ln in active_lns)
            other_hand_locked = any((ln[2] // 2) != (ev_col // 2) for ln in active_lns)
            if same_hand_locked:
                coord_score += 1.5
            elif other_hand_locked:
                coord_score += 0.5
    ln_coord_ratio = min(1.5, coord_score / total_notes)

    # 技術度（Technical）：相鄰音符時間差變化率（反映 1/3、1/6、變速與不規則節拍）
    deltas = [round(notes[k][0] - notes[k - 1][0], 1) for k in range(1, total_notes) if
              15.0 <= (notes[k][0] - notes[k - 1][0]) <= 500.0]
    if len(deltas) >= 10:
        changes = sum(1 for k in range(1, len(deltas)) if abs(deltas[k] - deltas[k - 1]) > 18.0)
        tech_ratio = changes / len(deltas)
    else:
        tech_ratio = 0.2

    # 估算「客觀譜面難度（0~100 量表，對齊面板 Lv.0~100）」
    effective_nps = avg_nps * 0.55 + peak_nps * 0.45
    base_diff = (effective_nps * 2.65) + (jack_ratio * 22.0) + (ln_ratio * 14.0) + (ln_coord_ratio * 12.0) + (
                tech_ratio * 12.0)
    est_diff = max(8.0, min(98.0, base_diff))

    # 各維度權重（決定這張圖最吃哪些面板數值）
    weights = {
        "accuracy": 0.14 + max(0.0, (od - 7.0) * 0.03),
        "speed": 0.18 + min(0.18, effective_nps / 80.0),
        "stamina": 0.10 + min(0.16, drain_sec / 600.0),
        "jack_speed": 0.08 + min(0.26, jack_ratio * 0.9),
        "coordination": 0.04 + min(0.32, ln_coord_ratio * 0.35),
        "release": 0.04 + min(0.34, ln_ratio * 0.60),
        "technical": 0.08 + min(0.18, tech_ratio * 0.35),
    }
    w_sum = sum(weights.values())
    weights = {k: v / w_sum for k, v in weights.items()}

    return {
        "mode": mode,
        "cs": cs,
        "od": od,
        "total_notes": total_notes,
        "ln_count": ln_count,
        "ln_ratio": ln_ratio,
        "drain_sec": drain_sec,
        "avg_nps": avg_nps,
        "peak_nps": peak_nps,
        "jack_ratio": jack_ratio,
        "jack_speed_nps": jack_speed_nps,
        "ln_coord_ratio": ln_coord_ratio,
        "tech_ratio": tech_ratio,
        "est_diff": est_diff,
        "weights": weights,
    }


def simulate_mania_play(
    prof: dict,
    features: dict,
    mods_set: set[str],
    forced_diff: Optional[float] = None,
) -> dict:
    """
    核心模擬引擎：
    - 結合玩家 9 項實力、譜面鍵型權重、Mods (DT/HT/HR/V2) 與隨機波動
    - 回傳 320/300/200/100/50/miss、ScoreV1/V2 Acc、瓶頸診斷
    """
    stats = prof["stats"]
    weights = features["weights"]
    use_hr = "HR" in mods_set
    use_v2 = "V2" in mods_set

    # 1. 先將等級換算成非線性等效戰力（前期成長快、後期變慢）
    eff_stats = {k: effective_stat_power(stats[k]) + get_gear_bonus(prof, k) for k in STAT_KEYS}

    core_keys = ["accuracy", "speed", "stamina", "jack_speed", "coordination", "release", "technical"]
    avg_core = sum(eff_stats[k] for k in core_keys) / len(core_keys)
    spec_power = sum(eff_stats[k] * weights[k] for k in core_keys)
    player_power = avg_core * 0.60 + spec_power * 0.40

    # 2. 譜面目標難度（段位圖使用嚴格遞增基準，一般圖使用解析難度）
    target_diff = forced_diff if forced_diff is not None else features["est_diff"]
    if use_hr:
        target_diff += 4.5  # HR 判定收緊，等效難度提升

    # 3. Consistency（穩定度）決定本次發揮的隨機波動
    cons = eff_stats["consistency"]
    conc = eff_stats["concentration"]
    acc_stat = eff_stats["accuracy"]

    sigma = max(0.35, 3.8 - (cons * 0.032))  # Lv.0 波動 ±3.8，Lv.100 僅 ±0.6
    luck_roll = random.gauss(0.0, sigma)

    # 4. 計算差距 -> 預期準度（實力 == 難度時約 96.5%～97.5%）
    gap = (player_power + luck_roll) - target_diff
    if gap >= 0:
        base_acc = 96.8 + 3.15 * (1.0 - math.exp(-gap / 14.0))
    else:
        base_acc = 96.8 - (abs(gap) ** 1.18) * 0.55

    # HR 額外吃 Accuracy
    if use_hr:
        base_acc -= max(0.0, (70.0 - acc_stat) * 0.025)

    # Concentration（專注度）決定防連崩：低專注度且發揮偏低時有機率出現小崩盤
    choke_note = ""
    choke_prob = max(0.02, 0.25 - conc * 0.0022)
    if gap < 5.0 and random.random() < choke_prob:
        choke_drop = random.uniform(0.4, max(0.6, 2.8 - conc * 0.02))
        base_acc -= choke_drop
        choke_note = "（中途心態小波動）"

    target_acc = max(55.0, min(99.98, base_acc))

    # 5. 將目標準度拆解為 320 / 300 / 200 / 100 / 50 / Miss
    n_heads = features["total_notes"]
    n_tails = features["ln_count"] if use_v2 else 0
    n_total = n_heads + n_tails

    err_rate = max(0.0002, (100.0 - target_acc) / 100.0)
    miss_factor = max(0.06, 0.22 - (cons + conc) * 0.00075)

    # 鍵頭與米粒的失誤分佈
    n_miss = int(round(n_heads * err_rate * miss_factor))
    n_50 = int(round(n_heads * err_rate * 0.14))
    n_100 = int(round(n_heads * err_rate * 0.28))
    n_200 = int(round(n_heads * err_rate * 0.55))

    # ScoreV2 額外 LN 尾判：由 Release 與 Accuracy 決定，Miss 率極低，強 Release 可拉高整體 Acc
    if n_tails > 0:
        rel_stat = eff_stats["release"]
        tail_gap = (rel_stat * 0.7 + acc_stat * 0.3) - target_diff
        tail_err_scale = max(0.25, min(1.25, 0.70 - tail_gap * 0.015))
        tail_err_rate = max(0.0001, err_rate * tail_err_scale)
        n_miss += int(round(n_tails * tail_err_rate * 0.03))
        n_50 += int(round(n_tails * tail_err_rate * 0.08))
        n_100 += int(round(n_tails * tail_err_rate * 0.22))
        n_200 += int(round(n_tails * tail_err_rate * 0.50))

    non_perfect = n_miss + n_50 + n_100 + n_200
    if non_perfect > n_total:
        scale = n_total / non_perfect
        n_miss = int(n_miss * scale)
        n_50 = int(n_50 * scale)
        n_100 = int(n_100 * scale)
        n_200 = int(n_200 * scale)
        non_perfect = n_miss + n_50 + n_100 + n_200

    rem_perfect = max(0, n_total - non_perfect)
    ratio_320 = min(0.96, max(0.35, 0.45 + (acc_stat * 0.0045) + (0.04 if gap > 10 else -0.05)))
    if use_hr:
        ratio_320 = max(0.25, ratio_320 - 0.08)
    n_320 = int(round(rem_perfect * ratio_320))
    n_300 = rem_perfect - n_320

    # 6. 計算真實準度（V1 vs V2）
    if use_v2:
        final_acc = (305 * n_320 + 300 * n_300 + 200 * n_200 + 100 * n_100 + 50 * n_50) / (305 * n_total) * 100.0
    else:
        final_acc = (300 * (n_320 + n_300) + 200 * n_200 + 100 * n_100 + 50 * n_50) / (300 * n_total) * 100.0

    # 7. 瓶頸診斷（找出譜面權重最高前 2 項，以及玩家相對最弱的 1 項）
    top_map_reqs = sorted(weights.items(), key=lambda x: x[1], reverse=True)[:2]
    weakest_key = min(core_keys, key=lambda k: stats[k] - (weights[k] * 40.0))

    return {
        "n_geki": n_320,
        "n300": n_300,
        "n_katu": n_200,
        "n100": n_100,
        "n50": n_50,
        "n_miss": n_miss,
        "acc": final_acc,
        "player_power": player_power,
        "target_diff": target_diff,
        "choke_note": choke_note,
        "top_reqs": [STAT_LABELS[k] for k, _ in top_map_reqs],
        "weakest": f"{STAT_LABELS[weakest_key]}（Lv.{stats[weakest_key]}）",
    }


def calc_rosu_pp(osu_bytes: bytes, sim: dict, mods_set: set[str]) -> tuple[float, float]:
    """使用 rosu-pp-py 計算等價官網 PP 與 Star Rating（HR 額外給予 1.08x 加成）"""
    bmap = rosu.Beatmap(bytes=osu_bytes)
    mod_bits = 0
    if "DT" in mods_set:
        mod_bits |= 64
    elif "HT" in mods_set:
        mod_bits |= 256
    if "HR" in mods_set:
        mod_bits |= 16

    use_lazer = "V2" in mods_set
    perf = rosu.Performance(
        lazer=use_lazer,
        mods=mod_bits,
        n_geki=sim["n_geki"],
        n300=sim["n300"],
        n_katu=sim["n_katu"],
        n100=sim["n100"],
        n50=sim["n50"],
        misses=sim["n_miss"],
    )
    attrs = perf.calculate(bmap)
    pp_val = float(attrs.pp)
    stars = float(attrs.difficulty.stars)
    if "HR" in mods_set:
        pp_val *= 1.08  # 本服特色：HR 給予 8% PP 加成
    return pp_val, stars


# ================= 5. 下載 .osu 與查詢譜面 API =================

async def fetch_osu_file_and_meta(
    beatmap_id: str,
    get_osu_token_fn: Callable,
    require_ranked: bool = True,
) -> tuple[Optional[bytes], Optional[dict], str]:
    async with aiohttp.ClientSession() as session:
        token = await get_osu_token_fn(session)
        headers = {"Authorization": f"Bearer {token}", "x-api-version": "20220705"}
        async with session.get(f"https://osu.ppy.sh/api/v2/beatmaps/{beatmap_id}", headers=headers) as resp:
            if resp.status != 200:
                return None, None, f"❌ 找不到譜面 `b/{beatmap_id}`（HTTP {resp.status}）。"
            meta = await resp.json()

        if meta.get("mode") != "mania" or int(round(float(meta.get("cs", 0)))) != 4:
            return None, None, "⚠️ 目前僅支援 **osu!mania 4K** 譜面喔！"

        status = str(meta.get("status", "")).lower()
        if require_ranked and status not in ("ranked", "approved"):
            return None, None, f"⚠️ `!遊玩` 僅限 **Ranked / Approved** 譜面（此譜面目前狀態為 `{status}`）。"

        cache_path = OSU_CACHE_DIR / f"{beatmap_id}.osu"
        if cache_path.exists():
            osu_bytes = cache_path.read_bytes()
        else:
            async with session.get(f"https://osu.ppy.sh/osu/{beatmap_id}") as resp:
                if resp.status != 200:
                    return None, None, f"❌ 無法下載譜面 `.osu` 檔案（HTTP {resp.status}）。"
                osu_bytes = await resp.read()
                cache_path.write_bytes(osu_bytes)

        return osu_bytes, meta, "ok"


# ================= 6. !遊玩 與 !段位 指令核心 =================

def _parse_mods_from_text(text: str) -> set[str]:
    upper = text.upper()
    mods: set[str] = set()
    if re.search(r"(?:^|\s|\+)DT(?:\s|$|\+)", upper):
        mods.add("DT")
    elif re.search(r"(?:^|\s|\+)HT(?:\s|$|\+)", upper):
        mods.add("HT")
    if re.search(r"(?:^|\s|\+)HR(?:\s|$|\+)", upper):
        mods.add("HR")
    if re.search(r"(?:^|\s|\+)(?:V2|SV2|SCOREV2)(?:\s|$|\+)", upper):
        mods.add("V2")
    return mods


async def handle_play_command(
    channel,
    user: discord.abc.User,
    raw_content: str,
    reply_extracted_url: str,
    get_osu_token_fn: Callable,
) -> None:
    prof = get_user_profile(user.id, user.display_name)
    now = time.time()
    cur_hour_key = datetime.datetime.now(TZ_TW).strftime("%Y-%m-%d %H")

    # 只保留「目前這個台灣整點小時」的紀錄；過了整點自動歸零
    recent_plays = [
        item for item in prof.get("play_history", [])
        if isinstance(item, dict) and item.get("hour") == cur_hour_key
    ]
    prof["play_history"] = recent_plays

    if len(recent_plays) >= HOURLY_PLAY_LIMIT:
        now_tw = datetime.datetime.now(TZ_TW)
        next_hour_tw = (now_tw + datetime.timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        wait_min = max(1, int(math.ceil((next_hour_tw - now_tw).total_seconds() / 60.0)))
        await channel.send(
            f"⏳ {user.mention} 你本小時（`{cur_hour_key}:00` 時段）已遊玩 `{HOURLY_PLAY_LIMIT}/{HOURLY_PLAY_LIMIT}` 次，"
            f"將於 **{next_hour_tw.strftime('%H:%M')}** 整點重置（約 **{wait_min} 分鐘**後）！"
        )
        return

    combined = f"{raw_content} {reply_extracted_url}"
    m_bid = re.search(r"(?:osu\.ppy\.sh/(?:beatmapsets/\d+#\w+/|b/|beatmaps/)|mania-tracker\.com/maps\?map=)(\d+)", combined)
    if not m_bid:
        m_num = re.search(r"\b(\d{5,8})\b", raw_content)
        beatmap_id = m_num.group(1) if m_num else None
    else:
        beatmap_id = m_bid.group(1)

    if not beatmap_id:
        await channel.send("⚠️ 請提供 4K Ranked 譜面連結或 ID，或直接回覆一則含譜面連結的訊息並輸入 `!遊玩 [DT/HT/HR/V2]`！")
        return

    mods_set = _parse_mods_from_text(raw_content)
    clock_rate = 1.5 if "DT" in mods_set else (0.75 if "HT" in mods_set else 1.0)

    status_msg = await channel.send(f"🎮 正在載入譜面 `b/{beatmap_id}` 並進行模擬打圖...")
    osu_bytes, meta, err = await fetch_osu_file_and_meta(beatmap_id, get_osu_token_fn, require_ranked=True)
    if not osu_bytes or not meta:
        await status_msg.edit(content=err)
        return

    try:
        features = await asyncio.to_thread(parse_osu_4k_features, osu_bytes, clock_rate)
        sim = await asyncio.to_thread(simulate_mania_play, prof, features, mods_set, None)
        pp_val, stars = await asyncio.to_thread(calc_rosu_pp, osu_bytes, sim, mods_set)
    except Exception as e:
        await status_msg.edit(content=f"❌ 譜面解析或 PP 計算失敗：`{e}`")
        return

    bset = meta.get("beatmapset") or {}
    title_str = f"{bset.get('artist', '')} - {bset.get('title', '')} [{meta.get('version', '')}]"
    mods_label = "+" + "".join(sorted(mods_set)) if mods_set else "NM"

    # 更新次數與最高 PP 紀錄
    recent_plays.append({"hour": cur_hour_key, "ts": now})
    prof["play_history"] = recent_plays
    prof["play_timestamps"] = [x["ts"] for x in recent_plays if isinstance(x, dict) and "ts" in x]
    prev_best = prof["scores"].get(beatmap_id, {}).get("pp", 0.0)
    is_new_pb = pp_val > prev_best
    if is_new_pb:
        prof["scores"][beatmap_id] = {
            "pp": round(pp_val, 2),
            "acc": round(sim["acc"], 2),
            "mods": mods_label,
            "title": title_str,
        }
    gp_drop, is_jackpot = roll_gp_drop()
    if gp_drop > 0:
        prof["gp"] = int(prof.get("gp", 0)) + gp_drop
    update_user_profile(user.id, prof)
    total_w_pp = calc_weighted_pp(prof["scores"])

    pb_tag = " 🎉 **NEW PB!**" if is_new_pb else ""
    acc_mode = "ScoreV2" if "V2" in mods_set else "ScoreV1"
    shown_name = format_player_name_with_dan(user.id, user.display_name)

    embed = discord.Embed(
        title=f"🎹 {title_str}",
        url=f"https://osu.ppy.sh/b/{beatmap_id}",
        color=discord.Color.green() if is_new_pb else discord.Color.blue(),
    )
    embed.set_author(name=f"{shown_name}｜Mods: {mods_label}｜{stars:.2f}★")
    embed.add_field(
        name=f"模擬成績（{acc_mode}）{pb_tag}",
        value=(
            f"• **PP**：**`{pp_val:.2f} pp`**（總加權 `{total_w_pp:,.2f} pp`）\n"
            f"• **準度**：`{sim['acc']:.2f}%` {sim['choke_note']}\n"
            f"• **判定**：`{sim['n_geki']} / {sim['n300']} / {sim['n_katu']} / {sim['n100']} / {sim['n50']} / {sim['n_miss']} Miss`"
        ),
        inline=False,
    )
    gp_line = (
        f"\n• **裝備點數掉落**：🌟 稀有大獎 **`+{gp_drop} GP`**！（持有 `{prof['gp']:,} GP`）"
        if is_jackpot else (
            f"\n• **裝備點數掉落**：⚙️ 獲得 **`+{gp_drop} GP`**（持有 `{prof['gp']:,} GP`）"
            if gp_drop > 0 else ""
        )
    )
    embed.add_field(
        name="譜面成分與瓶頸診斷",
        value=(
            f"• **核心吃重**：{'、'.join(sim['top_reqs'])}\n"
            f"• **建議補強**：{sim['weakest']}\n"
            f"• **本小時剩餘次數**：`{HOURLY_PLAY_LIMIT - len(recent_plays)} / {HOURLY_PLAY_LIMIT}`{gp_line}"
        ),
        inline=False,
    )
    await status_msg.edit(content=None, embed=embed)


def _resolve_dan_entry(arg: str) -> tuple[Optional[str], Optional[int], Optional[dict]]:
    clean = arg.strip().lower()
    if not clean:
        return None, None, None
    for idx, d in enumerate(LN_DANS):
        if clean in [a.lower() for a in d["aliases"]]:
            return "ln", idx, d
    for idx, d in enumerate(REGULAR_DANS):
        if clean in [a.lower() for a in d["aliases"]]:
            return "reg", idx, d
    return None, None, None


async def handle_dan_command(
    channel,
    user: discord.abc.User,
    raw_content: str,
    get_osu_token_fn: Callable,
) -> None:
    arg = raw_content.split(" ", 1)[1].strip() if " " in raw_content else ""
    dan_type, dan_idx, dan_entry = _resolve_dan_entry(arg)
    if not dan_entry or dan_idx is None or dan_type is None:
        await channel.send(
            "📜 **段位挑戰指令用法**：`!段位 <段位名稱>`（每日限 10 次）\n"
            "• **常規段位（96% 通過）**：`1段`～`10段`、`α`、`β`、`γ`、`δ`、`ε`、`ζ`、`η`、`θ`\n"
            "• **LN 段位（97% 通過，強制 ScoreV2）**：`LN1`～`LN10`、`夜明け`、`夕暮れ`、`夜`、`闇`、`夢`、`夜風`\n"
            "• 範例：`!段位 8段`、`!段位 α`、`!段位 LN10`、`!段位 夢`"
        )
        return

    prof = get_user_profile(user.id, user.display_name)
    today_dan_limit = DAILY_DAN_LIMIT + int(prof.get("dan_bonus_attempts", 0))
    if prof["dan_attempts"] >= today_dan_limit:
        await channel.send(
            f"⏳ {user.mention} 你今日的段位挑戰次數已用完（`{today_dan_limit}/{today_dan_limit}`），請明天 00:00 後再來！")
        return

    is_ln = (dan_type == "ln")
    pass_acc = 97.0 if is_ln else 96.0
    mods_set = {"V2"} if is_ln else _parse_mods_from_text(raw_content)
    dan_name = f"LN {dan_entry['label']}" if is_ln else f"常規 {dan_entry['label']} 段"

    status_msg = await channel.send(f"🏯 正在挑戰 **{dan_name}**（門檻 `{pass_acc:.0f}%`{'・強制 ScoreV2' if is_ln else ''}）...")
    osu_bytes, meta, err = await fetch_osu_file_and_meta(str(dan_entry["bid"]), get_osu_token_fn, require_ranked=False)
    if not osu_bytes or not meta:
        await status_msg.edit(content=err)
        return

    try:
        features = await asyncio.to_thread(parse_osu_4k_features, osu_bytes, 1.0)
        sim = await asyncio.to_thread(simulate_mania_play, prof, features, mods_set, None)
    except Exception as e:
        await status_msg.edit(content=f"❌ 段位模擬失敗：`{e}`")
        return

    prof["dan_attempts"] += 1
    passed = sim["acc"] >= pass_acc
    unlocked_new = False

    if passed:
        if is_ln and dan_idx > prof["ln_dan_idx"]:
            prof["ln_dan_idx"] = dan_idx
            unlocked_new = True
        elif not is_ln and dan_idx > prof["reg_dan_idx"]:
            prof["reg_dan_idx"] = dan_idx
            unlocked_new = True

    update_user_profile(user.id, prof)
    new_tag = get_dan_title_tag(prof)

    result_icon = "✅ **PASS！挑戰成功！**" if passed else "❌ **FAIL！挑戰失敗**"
    embed = discord.Embed(
        title=f"🏯 段位挑戰｜{dan_name} — {result_icon}",
        url=f"https://osu.ppy.sh/b/{dan_entry['bid']}",
        color=discord.Color.gold() if passed else discord.Color.red(),
    )
    embed.add_field(
        name="挑戰結果",
        value=(
            f"• **準度**：`{sim['acc']:.2f}%`（門檻 `{pass_acc:.0f}%`）{sim['choke_note']}\n"
            f"• **判定**：`{sim['n_geki']} / {sim['n300']} / {sim['n_katu']} / {sim['n100']} / {sim['n50']} / {sim['n_miss']} Miss`\n"
            f"• **目前稱號**：`{new_tag}`｜**今日剩餘次數**：`{today_dan_limit - prof['dan_attempts']} / {today_dan_limit}`"
        ),
        inline=False,
    )
    embed.add_field(
        name="瓶頸診斷",
        value=f"• **建議補強**：{sim['weakest']}",
        inline=False,
    )
    await status_msg.edit(content=None, embed=embed)

    if unlocked_new:
        await channel.send(
            f"🎊🎖️ **恭喜 {user.mention} 成功通過 {dan_name}（`{sim['acc']:.2f}%`），稱號正式更新為 `{new_tag}`！**"
        )


# ================= 7. /修練 Slash 互動介面（下拉選單 + 升級按鈕） =================

def _build_training_embed(user: discord.abc.User, selected_key: str) -> discord.Embed:
    prof = get_user_profile(user.id, user.display_name)
    tp_info = get_user_tp_info(user)
    stats = prof["stats"]
    w_pp = calc_weighted_pp(prof["scores"])

    embed = discord.Embed(
        title=f"🏋️ {user.display_name} {get_dan_title_tag(prof)} 的修練面板",
        description=(
            f"💰 **可用 TP**：`{tp_info['tp']:,}` TP（今日已獲 `{tp_info['daily_earned']}/{DAILY_TP_CAP}` TP）\n"
            f"🏆 **模擬總 PP**：`{w_pp:,.2f}` pp"
        ),
        color=discord.Color.teal(),
    )

    lines = []
    for k, label, _ in STAT_META:
        lv = stats[k]
        cost = calc_upgrade_cost(lv) if lv < MAX_STAT_LEVEL else 0
        mark = "👉 " if k == selected_key else ""
        cost_txt = f"下級 `{cost}` TP" if lv < MAX_STAT_LEVEL else "`MAX`"
        lines.append(f"{mark}**{label}**：`Lv.{lv}` / {MAX_STAT_LEVEL}（{cost_txt}）")

    embed.add_field(name="九大實力指標", value="\n".join(lines), inline=False)
    sel_desc = next((desc for k, _, desc in STAT_META if k == selected_key), "")
    embed.set_footer(text=f"目前選中：{STAT_LABELS[selected_key]} — {sel_desc}")
    return embed


class TrainingView(discord.ui.View):
    def __init__(self, user: discord.abc.User, selected_key: str = "accuracy"):
        super().__init__(timeout=180.0)
        self.user = user
        self.selected_key = selected_key

        options = [
            discord.SelectOption(label=label, value=k, description=desc[:80], default=(k == selected_key))
            for k, label, desc in STAT_META
        ]
        self.select_menu = discord.ui.Select(placeholder="選擇要修練的能力指標...", options=options)
        self.select_menu.callback = self._on_select
        self.add_item(self.select_menu)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("⚠️ 這是別人的修練面板，請自己輸入 `/修練` 開啟喔！", ephemeral=True)
            return False
        return True

    async def _on_select(self, interaction: discord.Interaction):
        self.selected_key = self.select_menu.values[0]
        for opt in self.select_menu.options:
            opt.default = (opt.value == self.selected_key)
        await interaction.response.edit_message(embed=_build_training_embed(self.user, self.selected_key), view=self)

    async def _do_upgrade(self, interaction: discord.Interaction, times: int):
        prof = get_user_profile(self.user.id, self.user.display_name)
        tp_info = get_user_tp_info(self.user)
        cur_lv = prof["stats"][self.selected_key]

        if cur_lv >= MAX_STAT_LEVEL:
            await interaction.response.send_message("✅ 這項能力已經滿級（Lv.100）囉！", ephemeral=True)
            return

        actual_ups = 0
        total_cost = 0
        avail_tp = tp_info["tp"]
        sim_lv = cur_lv
        for _ in range(times):
            if sim_lv >= MAX_STAT_LEVEL:
                break
            c = calc_upgrade_cost(sim_lv)
            if avail_tp < c:
                break
            avail_tp -= c
            total_cost += c
            sim_lv += 1
            actual_ups += 1

        if actual_ups == 0:
            need = calc_upgrade_cost(cur_lv)
            await interaction.response.send_message(f"⚠️ TP 不足！升下一級需要 `{need}` TP，你目前只有 `{tp_info['tp']}` TP。", ephemeral=True)
            return

        add_user_tp(self.user, -total_cost)
        prof["stats"][self.selected_key] = sim_lv
        update_user_profile(self.user.id, prof)
        await interaction.response.edit_message(embed=_build_training_embed(self.user, self.selected_key), view=self)

    @discord.ui.button(label="⬆️ 升級 +1 級", style=discord.ButtonStyle.primary, row=1)
    async def btn_up_1(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._do_upgrade(interaction, 1)

    @discord.ui.button(label="⏫ 連升 +5 級", style=discord.ButtonStyle.success, row=1)
    async def btn_up_5(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._do_upgrade(interaction, 5)


def register_training_slash_commands(tree: app_commands.CommandTree) -> None:
    @tree.command(name="簽到", description="每日簽到領取 50 TP（不計入每日 200 TP 上限）")
    async def slash_checkin(interaction: discord.Interaction):
        ok, granted, cur_tp, total_tp = claim_daily_checkin(interaction.user)
        shown = format_player_name_with_dan(interaction.user.id, interaction.user.display_name)
        if not ok:
            await interaction.response.send_message(
                f"⏳ **{shown}** 你今天已經簽到過囉！請明天 `00:00` 後再來領取。",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            f"📅✅ **{shown}** 簽到成功！獲得 **`+{granted} TP`**（不計入每日 `200 TP` 上限）與 **`+{DAILY_CHECKIN_DAN_BONUS}` 次今日段位挑戰次數**\n"
            f"• **當前可用 TP**：`{cur_tp:,}` TP｜**累積 TP**：`{total_tp:,}` TP"
        )
    @tree.command(name="修練", description="開啟 osu!mania 實力修練面板（消耗 TP 升級九大能力）")
    async def slash_train(interaction: discord.Interaction):
        view = TrainingView(interaction.user, selected_key="accuracy")
        await interaction.response.send_message(embed=_build_training_embed(interaction.user, "accuracy"), view=view)

    @tree.command(name="tp", description="查詢自己或指定玩家的 TP 餘額與今日上限")
    @app_commands.describe(user="要查詢的玩家（選填，留空則查詢自己）")
    async def slash_tp(interaction: discord.Interaction, user: Optional[discord.User] = None):
        target = user or interaction.user
        info = get_user_tp_info(target)
        shown = format_player_name_with_dan(target.id, target.display_name)
        await interaction.response.send_message(
            f"💰 **{shown}**\n"
            f"• **當前可用 TP**：`{info['tp']:,}` TP\n"
            f"• **累積獲得 TP**：`{info['total_tp']:,}` TP\n"
            f"• **今日已獲 TP**：`{info['daily_earned']} / {DAILY_TP_CAP}` TP"
        )

    @tree.command(name="tp排行", description="查看全服玩家累積 TP 排行榜")
    async def slash_tp_rank(interaction: discord.Interaction):
        await interaction.response.send_message(format_tp_leaderboard())

    @tree.command(name="商店", description="開啟外設裝備商店（消耗 GP 永久強化九大能力）")
    async def slash_shop(interaction: discord.Interaction):
        view = GearShopView(interaction.user, selected_key="jack_speed")
        await interaction.response.send_message(embed=_build_shop_embed(interaction.user, "jack_speed"), view=view)

    @tree.command(name="名片", description="生成專屬的九維能力雷達個人名片")
    @app_commands.describe(user="要查詢的玩家（選填，留空則生成自己的名片）")
    async def slash_card(interaction: discord.Interaction, user: Optional[discord.User] = None):
        await interaction.response.defer()
        target = user or interaction.user
        prof = get_user_profile(target.id, target.display_name)
        tp_info = get_user_tp_info(target)
        avatar_bytes = None
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(target.display_avatar.with_format("png").with_size(256).url) as resp:
                    if resp.status == 200:
                        avatar_bytes = await resp.read()
        except Exception:
            pass
        png_bytes = await asyncio.to_thread(generate_profile_card_sync, target.display_name, prof, tp_info,
                                            avatar_bytes)
        await interaction.followup.send(file=discord.File(fp=io.BytesIO(png_bytes), filename="mania_profile.png"))

    @tree.command(name="狀態", description="查看自己或指定玩家的遊玩次數、段位次數、TP/GP 與今日 TP 上限進度")
    @app_commands.describe(user="要查詢的玩家（選填，留空則查詢自己）")
    async def slash_status(interaction: discord.Interaction, user: Optional[discord.User] = None):
        target = user or interaction.user
        await interaction.response.send_message(embed=build_status_embed(target))

def _build_progress_bar(current: int, maximum: int, length: int = 10) -> str:
    if maximum <= 0:
        return "░" * length
    ratio = max(0.0, min(1.0, current / maximum))
    filled = round(ratio * length)
    return "█" * filled + "░" * (length - filled)


def build_status_embed(user: discord.abc.User) -> discord.Embed:
    prof = get_user_profile(user.id, user.display_name)
    tp_info = get_user_tp_info(user)

    now_tw = datetime.datetime.now(TZ_TW)
    cur_hour_key = now_tw.strftime("%Y-%m-%d %H")
    recent_plays = [
        item for item in prof.get("play_history", [])
        if isinstance(item, dict) and item.get("hour") == cur_hour_key
    ]
    used_plays = len(recent_plays)
    rem_plays = max(0, HOURLY_PLAY_LIMIT - used_plays)
    next_hour_tw = (now_tw + datetime.timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    wait_min = max(1, int(math.ceil((next_hour_tw - now_tw).total_seconds() / 60.0)))

    today_dan_limit = DAILY_DAN_LIMIT + int(prof.get("dan_bonus_attempts", 0))
    used_dan = int(prof.get("dan_attempts", 0))
    rem_dan = max(0, today_dan_limit - used_dan)

    gp = int(prof.get("gp", 0))
    w_pp = calc_weighted_pp(prof.get("scores") or {})
    shown_name = format_player_name_with_dan(user.id, user.display_name)

    daily_earned = int(tp_info.get("daily_earned", 0))
    tp_bar = _build_progress_bar(daily_earned, DAILY_TP_CAP)
    play_bar = _build_progress_bar(rem_plays, HOURLY_PLAY_LIMIT)
    dan_bar = _build_progress_bar(rem_dan, today_dan_limit)

    embed = discord.Embed(
        title=f"📋 {shown_name} 的修練狀態面板",
        description=f"🏆 **模擬總加權 PP**：`{w_pp:,.2f} pp`（已打 `{len(prof.get('scores') or {})}` 張 Ranked 4K 圖）",
        color=discord.Color.from_rgb(72, 219, 251),
    )
    embed.add_field(
        name="⏱️ 遊玩與段位次數",
        value=(
            f"• **本小時剩餘遊玩**：`{rem_plays} / {HOURLY_PLAY_LIMIT}` 次 `{play_bar}`（`{next_hour_tw.strftime('%H:%M')}` 重置，約 `{wait_min}` 分）\n"
            f"• **今日剩餘段位挑戰**：`{rem_dan} / {today_dan_limit}` 次 `{dan_bar}`（含簽到加成 `+{int(prof.get('dan_bonus_attempts', 0))}`）"
        ),
        inline=False,
    )
    embed.add_field(
        name="💰 點數與今日 TP 上限進度",
        value=(
            f"• **剩餘可用 TP**：`{tp_info['tp']:,}` TP（累積 `{tp_info['total_tp']:,}` TP）\n"
            f"• **今日 TP 上限進度**：`{daily_earned} / {DAILY_TP_CAP}` TP `{tp_bar}`（`{min(100.0, daily_earned / DAILY_TP_CAP * 100):.0f}%`）\n"
            f"• **剩餘可用 GP**：`{gp:,}` GP"
        ),
        inline=False,
    )
    embed.set_footer(text="每日簽到可領 +50 TP（不計入上限）與 +2 次段位挑戰｜00:00 重置")
    return embed


async def handle_status_command(channel, target: discord.abc.User) -> None:
    await channel.send(embed=build_status_embed(target))



# ================= 8. !bp Top 100 成績榜（支援翻頁） =================

def _build_bp_embed(target_user_id: int, target_name: str, page_idx: int, per_page: int = 6) -> discord.Embed:
    prof = get_user_profile(target_user_id, target_name)
    scores_dict = prof.get("scores")
    if not isinstance(scores_dict, dict):
        scores_dict = {}

    sorted_scores = sorted(
        scores_dict.items(),
        key=lambda kv: float(kv[1].get("pp", 0.0)) if isinstance(kv[1], dict) else 0.0,
        reverse=True,
    )[:100]

    total_items = len(sorted_scores)
    total_pages = max(1, math.ceil(total_items / per_page))
    page_idx = max(0, min(total_pages - 1, page_idx))

    w_pp = calc_weighted_pp(scores_dict)
    shown_name = format_player_name_with_dan(target_user_id, target_name)[:40]

    embed = discord.Embed(
        title=f"🏅 {shown_name} 的 BP 榜（前 {total_items} 名）",
        description=f"🏆 **模擬總加權 PP**：`{w_pp:,.2f} pp`（共計 `{len(scores_dict)}` 張 Ranked 4K 紀錄）",
        color=discord.Color.gold(),
    )

    if not sorted_scores:
        embed.add_field(
            name="尚無成績紀錄",
            value="快用 `!遊玩 <4K Ranked 連結或ID> [DT/HT/HR/V2]` 打下你的第一筆紀錄吧！",
            inline=False,
        )
    else:
        start = page_idx * per_page
        end = start + per_page
        lines = []
        for rank_i, (bid, info) in enumerate(sorted_scores[start:end], start=start + 1):
            if not isinstance(info, dict):
                continue
            pp_val = float(info.get("pp", 0.0))
            acc_val = float(info.get("acc", 0.0))
            mods_str = str(info.get("mods", "NM"))[:12]
            title_str = str(info.get("title", f"Beatmap {bid}"))
            if len(title_str) > 36:
                title_str = title_str[:35] + "…"
            weight_pct = (0.95 ** (rank_i - 1)) * 100.0
            lines.append(
                f"`#{rank_i}` **[{title_str}](https://osu.ppy.sh/b/{bid})**\n"
                f"  **`{pp_val:.2f} pp`**（權重 `{weight_pct:.0f}%`）｜`{acc_val:.2f}%`｜`{mods_str}`"
            )
        field_val = "\n".join(lines)[:1020] if lines else "尚無有效成績"
        embed.add_field(name=f"成績列表（第 {start + 1}～{min(end, total_items)} 名）", value=field_val, inline=False)

    embed.set_footer(text=f"第 {page_idx + 1} / {total_pages} 頁（每頁 {per_page} 筆，最高顯示前 100 筆）")
    return embed


class BPPaginatorView(discord.ui.View):
    def __init__(self, author_id: int, target_id: int, target_name: str, total_items: int, per_page: int = 6):
        super().__init__(timeout=180.0)
        self.author_id = author_id
        self.target_id = target_id
        self.target_name = target_name
        self.per_page = per_page
        self.total_pages = max(1, math.ceil(total_items / per_page))
        self.page_idx = 0
        self._sync_buttons()

    def _sync_buttons(self):
        self.prev_btn.disabled = (self.page_idx <= 0)
        self.next_btn.disabled = (self.page_idx >= self.total_pages - 1)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("⚠️ 只有查詢指令的發起者才能翻頁喔！", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="◀ 上一頁", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page_idx = max(0, self.page_idx - 1)
        self._sync_buttons()
        embed = _build_bp_embed(self.target_id, self.target_name, self.page_idx, self.per_page)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="下一頁 ▶", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page_idx = min(self.total_pages - 1, self.page_idx + 1)
        self._sync_buttons()
        embed = _build_bp_embed(self.target_id, self.target_name, self.page_idx, self.per_page)
        await interaction.response.edit_message(embed=embed, view=self)


async def handle_bp_command(channel, author: discord.abc.User, target: discord.abc.User) -> None:
    try:
        prof = get_user_profile(target.id, target.display_name)
        scores_dict = prof.get("scores") if isinstance(prof.get("scores"), dict) else {}
        total_items = min(100, len(scores_dict))
        embed = _build_bp_embed(target.id, target.display_name, page_idx=0, per_page=5)
        view = BPPaginatorView(author.id, target.id, target.display_name, total_items, per_page=5)
        await channel.send(embed=embed, view=view)
    except Exception as e:
        print(f"[Training] !bp 執行失敗: {type(e).__name__}: {e}", flush=True)
        await channel.send(f"❌ `!bp` 發生錯誤：`{type(e).__name__}: {e}`")

# ================= 9. !topplay 全服單次最高 PP Top 100（支援翻頁） =================

def _collect_all_server_plays() -> list[dict]:
    """收集所有玩家的單次最高譜面紀錄並依 PP 由高到低排序（取前 100 筆）"""
    data = load_profiles()
    all_plays: list[dict] = []

    for uid_str, prof in data.items():
        if not isinstance(prof, dict):
            continue
        uid = int(uid_str) if str(uid_str).isdigit() else 0
        raw_name = prof.get("name", f"User {uid_str}")
        shown_name = format_player_name_with_dan(uid, raw_name) if uid else raw_name
        scores_dict = prof.get("scores") or {}

        for bid, info in scores_dict.items():
            if not isinstance(info, dict):
                continue
            pp_val = float(info.get("pp", 0.0))
            if pp_val <= 0:
                continue
            all_plays.append({
                "uid": uid,
                "player": shown_name,
                "bid": str(bid),
                "title": info.get("title", f"Beatmap {bid}"),
                "pp": pp_val,
                "acc": float(info.get("acc", 0.0)),
                "mods": info.get("mods", "NM"),
            })

    all_plays.sort(key=lambda x: x["pp"], reverse=True)
    return all_plays[:100]


def _build_topplay_embed(plays: list[dict], page_idx: int, per_page: int = 6) -> discord.Embed:
    total_items = len(plays)
    total_pages = max(1, math.ceil(total_items / per_page))
    page_idx = max(0, min(total_pages - 1, page_idx))

    embed = discord.Embed(
        title=f"🌍 全服單次最高 PP 排行榜（Top {total_items} Plays）",
        description="統計目前所有玩家中，PP 最高的 100 筆單次模擬成績。",
        color=discord.Color.orange(),
    )

    if not plays:
        embed.add_field(
            name="尚無成績紀錄",
            value="目前還沒有任何玩家留下模擬打圖紀錄，快用 `!遊玩` 搶下第一名吧！",
            inline=False,
        )
    else:
        start = page_idx * per_page
        end = start + per_page
        lines = []
        for rank_i, p in enumerate(plays[start:end], start=start + 1):
            player_str = str(p["player"])[:20]
            title_str = str(p["title"])
            if len(title_str) > 32:
                title_str = title_str[:31] + "…"
            lines.append(
                f"`#{rank_i}` **{player_str}** — **`{p['pp']:.2f} pp`**（`{p['acc']:.2f}%`・`{p['mods']}`）\n"
                f"  [{title_str}](https://osu.ppy.sh/b/{p['bid']})"
            )
        embed.add_field(
            name=f"成績列表（第 {start + 1}～{min(end, total_items)} 名）",
            value="\n".join(lines)[:1020],
            inline=False,
        )

    embed.set_footer(text=f"第 {page_idx + 1} / {total_pages} 頁（每頁 {per_page} 筆，最高顯示前 100 筆）")
    return embed


class TopPlayPaginatorView(discord.ui.View):
    def __init__(self, author_id: int, plays: list[dict], per_page: int = 6):
        super().__init__(timeout=180.0)
        self.author_id = author_id
        self.plays = plays
        self.per_page = per_page
        self.total_pages = max(1, math.ceil(len(plays) / per_page))
        self.page_idx = 0
        self._sync_buttons()

    def _sync_buttons(self):
        self.prev_btn.disabled = (self.page_idx <= 0)
        self.next_btn.disabled = (self.page_idx >= self.total_pages - 1)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("⚠️ 只有查詢指令的發起者才能翻頁喔！", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="◀ 上一頁", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page_idx = max(0, self.page_idx - 1)
        self._sync_buttons()
        embed = _build_topplay_embed(self.plays, self.page_idx, self.per_page)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="下一頁 ▶", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page_idx = min(self.total_pages - 1, self.page_idx + 1)
        self._sync_buttons()
        embed = _build_topplay_embed(self.plays, self.page_idx, self.per_page)
        await interaction.response.edit_message(embed=embed, view=self)


async def handle_topplay_command(channel, author: discord.abc.User) -> None:
    try:
        plays = _collect_all_server_plays()
        embed = _build_topplay_embed(plays, page_idx=0, per_page=5)
        view = TopPlayPaginatorView(author.id, plays, per_page=5)
        await channel.send(embed=embed, view=view)
    except Exception as e:
        print(f"[Training] !topplay 執行失敗: {type(e).__name__}: {e}", flush=True)
        await channel.send(f"❌ `!topplay` 發生錯誤：`{type(e).__name__}: {e}`")

# ================= 10. 外設商店（消耗 GP 升級裝備） =================

def _build_shop_embed(user: discord.abc.User, selected_key: str) -> discord.Embed:
    prof = get_user_profile(user.id, user.display_name)
    gp = int(prof.get("gp", 0))
    gear = prof.get("gear") or {}

    embed = discord.Embed(
        title=f"🛒 {user.display_name} 的外設裝備商店",
        description=f"⚙️ **持有 GP（裝備點數）**：`{gp:,} GP`\n*遊玩 `!遊玩` 隨機掉落 GP，每項能力皆有 4 階專屬外設可永久強化戰力。*",
        color=discord.Color.purple(),
    )

    lines = []
    for k in STAT_KEYS:
        cat = GEAR_CATALOG[k]["cat"]
        tiers = GEAR_CATALOG[k]["tiers"]
        lv = int(gear.get(k, 0))
        cur_name = tiers[lv - 1][0] if lv > 0 else "無裝備"
        stars = "★" * lv + "☆" * (4 - lv)
        mark = "👉 " if k == selected_key else ""
        next_txt = f"下階 `{tiers[lv][1]} GP`" if lv < 4 else "`MAX`"
        lines.append(f"{mark}**{cat}** `{stars}`：{cur_name}（{next_txt}）")

    embed.add_field(name="九大外設清單", value="\n".join(lines), inline=False)

    sel_lv = int(gear.get(selected_key, 0))
    sel_tiers = GEAR_CATALOG[selected_key]["tiers"]
    if sel_lv < 4:
        n_name, n_cost, n_bonus = sel_tiers[sel_lv]
        embed.set_footer(text=f"下一階：{n_name}｜花費 {n_cost} GP｜對應能力戰力 +{n_bonus}")
    else:
        embed.set_footer(text=f"{GEAR_CATALOG[selected_key]['cat']} 已達頂級 4 階（MAX）！")
    return embed


class GearShopView(discord.ui.View):
    def __init__(self, user: discord.abc.User, selected_key: str = "jack_speed"):
        super().__init__(timeout=180.0)
        self.user = user
        self.selected_key = selected_key

        options = [
            discord.SelectOption(
                label=f"{GEAR_CATALOG[k]['cat']}（{STAT_LABELS[k].split('（')[0]}）",
                value=k,
                default=(k == selected_key),
            )
            for k in STAT_KEYS
        ]
        self.select_menu = discord.ui.Select(placeholder="選擇要升級的外設分類...", options=options)
        self.select_menu.callback = self._on_select
        self.add_item(self.select_menu)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("⚠️ 請自己輸入 `/商店` 或 `!商店` 開啟專屬商店喔！", ephemeral=True)
            return False
        return True

    async def _on_select(self, interaction: discord.Interaction):
        self.selected_key = self.select_menu.values[0]
        for opt in self.select_menu.options:
            opt.default = (opt.value == self.selected_key)
        await interaction.response.edit_message(embed=_build_shop_embed(self.user, self.selected_key), view=self)

    @discord.ui.button(label="⚙️ 購買／升級下一階裝備", style=discord.ButtonStyle.success, row=1)
    async def btn_buy(self, interaction: discord.Interaction, button: discord.ui.Button):
        prof = get_user_profile(self.user.id, self.user.display_name)
        lv = int(prof["gear"].get(self.selected_key, 0))
        if lv >= 4:
            await interaction.response.send_message("✅ 這個分類的外設已經是頂級 4 階囉！", ephemeral=True)
            return
        name, cost, bonus = GEAR_CATALOG[self.selected_key]["tiers"][lv]
        if int(prof.get("gp", 0)) < cost:
            await interaction.response.send_message(
                f"⚠️ GP 不足！購買 **{name}** 需要 `{cost} GP`，你目前只有 `{prof.get('gp', 0)} GP`。",
                ephemeral=True,
            )
            return
        prof["gp"] = int(prof.get("gp", 0)) - cost
        prof["gear"][self.selected_key] = lv + 1
        update_user_profile(self.user.id, prof)
        await interaction.response.edit_message(embed=_build_shop_embed(self.user, self.selected_key), view=self)


# ================= 11. 酷炫九維雷達個人名片（!名片 / /名片） =================

def _load_card_font(size: int):
    for fp in ("C:/Windows/Fonts/msjhbd.ttc", "C:/Windows/Fonts/msjh.ttc", "C:/Windows/Fonts/arial.ttf"):
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _detect_playstyle_tag(stats: dict) -> str:
    vals = list(stats.values())
    if max(vals) < 10:
        return "【音遊萌新】"
    if max(vals) - min(vals) <= 8:
        return "【全能六邊形戰士】"
    top_k = max(STAT_KEYS, key=lambda k: stats[k])
    tags = {
        "accuracy": "【準度機器】",
        "speed": "【極速流派】",
        "stamina": "【鐵人耐力】",
        "jack_speed": "【純血疊鍵怪】",
        "coordination": "【鎖指協調師】",
        "release": "【LN 魔人】",
        "technical": "【技術讀譜師】",
        "consistency": "【穩定度怪物】",
        "concentration": "【心態大宗師】",
    }
    return tags.get(top_k, "【Mania 玩家】")


def generate_profile_card_sync(
    display_name: str,
    prof: dict,
    tp_info: dict,
    avatar_bytes: Optional[bytes] = None,
) -> bytes:
    W, H = 920, 520
    img = Image.new("RGBA", (W, H), (14, 17, 26, 255))
    draw = ImageDraw.Draw(img)

    # 背景漸層與霓虹邊框
    for y in range(H):
        r = int(14 + (y / H) * 14)
        g = int(17 + (y / H) * 18)
        b = int(28 + (y / H) * 32)
        draw.line([(0, y), (W, y)], fill=(r, g, b, 255))
    draw.rounded_rectangle([12, 12, W - 12, H - 12], radius=22, outline=(72, 219, 251, 180), width=2)
    draw.rounded_rectangle([18, 18, W - 18, H - 18], radius=18, outline=(162, 155, 254, 70), width=1)

    f_name = _load_card_font(28)
    f_sub = _load_card_font(17)
    f_stat = _load_card_font(15)
    f_small = _load_card_font(13)

    # 頭像（圓形裁切 + 發光外圈）
    av_x, av_y, av_s = 42, 42, 108
    draw.ellipse([av_x - 4, av_y - 4, av_x + av_s + 4, av_y + av_s + 4], outline=(72, 219, 251, 230), width=3)
    if avatar_bytes:
        try:
            av = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA").resize((av_s, av_s))
            mask = Image.new("L", (av_s, av_s), 0)
            ImageDraw.Draw(mask).ellipse([0, 0, av_s, av_s], fill=255)
            img.paste(av, (av_x, av_y), mask)
        except Exception:
            pass

    # 左側玩家資訊卡
    dan_tag = get_dan_title_tag(prof)
    style_tag = _detect_playstyle_tag(prof["stats"])
    w_pp = calc_weighted_pp(prof.get("scores") or {})
    gp = int(prof.get("gp", 0))
    gear_sum = sum(int(v) for v in (prof.get("gear") or {}).values())

    draw.text((170, 44), display_name[:16], fill=(245, 248, 255), font=f_name)
    draw.text((170, 84), f"段位 {dan_tag}  ｜  {style_tag}", fill=(255, 215, 100), font=f_sub)
    draw.text((170, 114), f"★ 模擬總 PP：{w_pp:,.2f} pp", fill=(116, 235, 213), font=f_sub)

    # 資訊面板方塊
    draw.rounded_rectangle([40, 175, 430, 325], radius=14, fill=(24, 29, 44, 220), outline=(65, 78, 110, 180), width=1)
    draw.text((58, 192), f"◆ 可用 TP：{tp_info['tp']:,}（累積 {tp_info['total_tp']:,}）", fill=(230, 235, 245),
              font=f_stat)
    draw.text((58, 224), f"◆ 裝備點數：{gp:,} GP", fill=(180, 225, 255), font=f_stat)
    draw.text((58, 256), f"◆ 外設總階數：{gear_sum} / 36 階", fill=(215, 190, 255), font=f_stat)
    draw.text((58, 288), f"◆ 已通關 Ranked 譜面：{len(prof.get('scores') or {})} 張", fill=(195, 205, 220), font=f_stat)

    # 最高 BP 紀錄框
    draw.rounded_rectangle([40, 345, 430, 475], radius=14, fill=(24, 29, 44, 220), outline=(65, 78, 110, 180), width=1)
    draw.text((58, 360), "★ 最高單次成績 (Top Play)", fill=(255, 215, 100), font=f_stat)
    scores_dict = prof.get("scores") or {}
    if scores_dict:
        best = max(scores_dict.values(), key=lambda x: float(x.get("pp", 0.0)))
        b_title = str(best.get("title", "Unknown"))
        if len(b_title) > 28:
            b_title = b_title[:27] + "…"
        draw.text((58, 392), b_title, fill=(240, 244, 252), font=f_stat)
        draw.text(
            (58, 424),
            f"{float(best.get('pp', 0)):.2f} pp  ｜  {float(best.get('acc', 0)):.2f}%  ｜  {best.get('mods', 'NM')}",
            fill=(116, 235, 213),
            font=f_stat,
        )
    else:
        draw.text((58, 402), "尚無模擬打圖成績，快用 !遊玩 刷圖吧！", fill=(150, 160, 180), font=f_small)

    # 右側：九維能力雷達圖
    cx, cy, radius = 685, 265, 155
    n_axes = len(STAT_KEYS)
    short_names = ["ACC", "SPD", "STA", "JACK", "CRD", "REL", "TECH", "CON", "FOC"]

    # 畫 4 層同心九邊形網格
    for ring in range(1, 5):
        r_ring = radius * (ring / 4.0)
        pts = [
            (cx + r_ring * math.cos(2 * math.pi * i / n_axes - math.pi / 2),
             cy + r_ring * math.sin(2 * math.pi * i / n_axes - math.pi / 2))
            for i in range(n_axes)
        ]
        draw.polygon(pts, outline=(70, 82, 115, 160))

    # 畫軸線與標籤
    stat_pts = []
    for i, k in enumerate(STAT_KEYS):
        ang = 2 * math.pi * i / n_axes - math.pi / 2
        ex = cx + radius * math.cos(ang)
        ey = cy + radius * math.sin(ang)
        draw.line([(cx, cy), (ex, ey)], fill=(65, 76, 105, 150), width=1)

        lv = int(prof["stats"].get(k, 0))
        g_lv = int((prof.get("gear") or {}).get(k, 0))
        ratio = max(0.08, min(1.0, (lv + g_lv * 2.5) / 110.0))
        stat_pts.append((cx + radius * ratio * math.cos(ang), cy + radius * ratio * math.sin(ang)))

        lx = cx + (radius + 32) * math.cos(ang) - 24
        ly = cy + (radius + 26) * math.sin(ang) - 12
        draw.text((lx, ly), f"{short_names[i]} {lv}", fill=(220, 232, 250), font=f_small)
        if g_lv > 0:
            draw.text((lx, ly + 15), "★" * g_lv, fill=(255, 210, 90), font=f_small)

    # 半透明霓虹能力多邊形
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    o_draw = ImageDraw.Draw(overlay)
    o_draw.polygon(stat_pts, fill=(72, 219, 251, 95), outline=(72, 219, 251, 240))
    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)
    for px, py in stat_pts:
        draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=(255, 255, 255), outline=(72, 219, 251))

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


async def handle_profile_card_command(channel, target: discord.abc.User) -> None:
    prof = get_user_profile(target.id, target.display_name)
    tp_info = get_user_tp_info(target)
    avatar_bytes = None
    try:
        avatar_url = target.display_avatar.with_format("png").with_size(256).url
        async with aiohttp.ClientSession() as session:
            async with session.get(avatar_url) as resp:
                if resp.status == 200:
                    avatar_bytes = await resp.read()
    except Exception:
        pass
    png_bytes = await asyncio.to_thread(generate_profile_card_sync, target.display_name, prof, tp_info, avatar_bytes)
    await channel.send(file=discord.File(fp=io.BytesIO(png_bytes), filename="mania_profile.png"))
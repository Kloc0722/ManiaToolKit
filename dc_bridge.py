import asyncio
import base64
import io
import json
import os
import random
import re
import time
import urllib.parse
import aiohttp
import discord
import websockets
import difflib
import html
import requests
from typing import Optional
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from discord import app_commands
from opencc import OpenCC
from google import genai
from google.genai import types
import sys
import shutil
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from vsrg_analyzer import main as vsrg_main
from vsrg_analyzer.base import AnalyzerSettings
import training_system as ts
import guide_system as gs



# 初始化簡體轉台灣繁體（含慣用詞轉換，例如 文件->檔案、信息->資訊）
cc = OpenCC('s2twp')
# 初始化簡體轉台灣繁體（輸出給 Discord 用）
cc = OpenCC('s2twp')
# 初始化繁體轉簡體（轉發指令給後端用）
cc_to_sim = OpenCC('t2s')

CUSTOM_ALIASES = {
    "!排列": "!pattern",
}

def normalize_incoming_cmd(text: str) -> str:
    if text.startswith("!"):
        parts = text.split(" ", 1)
        cmd = parts[0]
        if cmd in CUSTOM_ALIASES:
            cmd = CUSTOM_ALIASES[cmd]
        parts[0] = cc_to_sim.convert(cmd)
        return " ".join(parts)
    return text

def extract_beatmap_from_raw(raw_msg: dict) -> str:
    """直接將整包 Discord 原始訊息 JSON 轉字串掃描，精準抓出譜面 ID"""
    raw_str = json.dumps(raw_msg, ensure_ascii=False)

    # 1. 比對 osu! 官方譜面網址
    osu_match = re.search(r'osu\.ppy\.sh/(?:beatmapsets/\d+#\w+/|b/|beatmaps/)(\d+)', raw_str)
    if osu_match:
        return f"https://osu.ppy.sh/beatmapsets/1#mania/{osu_match.group(1)}"

    # 2. 比對 mania-tracker 網址（例如 mania-tracker.com/maps?map=5426619）
    tracker_match = re.search(r'mania-tracker\.com/maps\?map=(\d+)', raw_str)
    if tracker_match:
        return f"https://osu.ppy.sh/beatmapsets/1#mania/{tracker_match.group(1)}"

    return raw_msg.get("content", "").strip()

def format_bot_reply(text: str) -> str:
    # 只要 / 前面不是 : 或 /（保護 https:// 網址），且後面接著英文字母或中文字，就替換成 !
    text = re.sub(r'(?<![:/])/(?=[a-zA-Z\u4e00-\u9fff])', '!', text)
    # 簡體中文轉繁體中文
    return cc.convert(text)

# ================= 設定區 =================
DISCORD_TOKEN = ""
ONEBOT_WS_URL = "ws://127.0.0.1:8080/onebot/v11/ws"
TEMP_DIR = os.path.abspath("bridge_temp")
os.makedirs(TEMP_DIR, exist_ok=True)
async def cleanup_temp_osr_loop(max_age_sec: int = 3600, interval_sec: int = 1800):
    """定期清理 bridge_temp 中超過 max_age_sec 秒的舊 .osr 暫存檔"""
    while True:
        await asyncio.sleep(interval_sec)
        now = time.time()
        deleted = 0
        try:
            for fname in os.listdir(TEMP_DIR):
                if not fname.lower().endswith(".osr"):
                    continue
                fpath = os.path.join(TEMP_DIR, fname)
                if os.path.isfile(fpath) and (now - os.path.getmtime(fpath)) > max_age_sec:
                    os.remove(fpath)
                    deleted += 1
            if deleted > 0:
                print(f"[Bridge] 已自動清理 {deleted} 個過期 .osr 暫存檔", flush=True)
        except Exception as e:
            print(f"[Bridge] 清理暫存檔發生錯誤: {e}", flush=True)

OSU_CLIENT_ID = "76650"
OSU_CLIENT_SECRET = ""
GEMINI_API_KEY = ""
# ==========================================

gemini_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
JUDGE_COOLDOWN_SEC = 10
_last_judge_time = 0.0

# 80% 機率：胡說八道指控開掛的角度與結論
MEME_ANGLES = [
    "從『鍵盤軸體改造、電競椅人體工學、螢幕刷新率或RGB光害』的角度切入指控",
    "從『生化改造人、神經元超頻、義體手速或咖啡因/能量飲料劑量超標』的醫學報告角度切入",
    "從『量子力學、時間膨脹、平行宇宙借手代打或外星訊號干擾』的科幻角度切入",
    "從『動漫/生物萌度超標導致判定線主動磁吸 Note、音符自己跑去撞手指』的玄學角度切入",
    "從『風水學、鍵盤擺放方位、手指關節潤滑度或滑鼠墊摩擦力異常』的民俗/物理角度切入",
    "從『微表情心理學、眼神殺氣、嘴角挑釁弧度或坐姿過度鬆弛』的犯罪側寫角度切入",
]

MEME_VERDICTS = [
    "高度懷疑為人形/生物外掛（建議直接封鎖）",
    "確診為生化改造代打機（已通報 osu! 賽事組委會）",
    "涉嫌使用精神念力改寫判定線（物理層級作弊）",
    "偵測到超人類神經反應（建議現場拔鍵盤檢查）",
    "嚴重違反人類生理極限（判定為純血外掛生物）",
]

# 20% 機率：胡說八道判定清白並瘋狂吹捧的角度與結論
PRAISE_ANGLES = [
    "從『純血人類天賦天花板、十年苦練出的神級肌耐力與純淨按壓波形』的熱血紀錄片角度瘋狂吹捧",
    "從『佛系禪定心態、呼吸與節拍器完美同步、古井無波的宗師級抗壓性』的武俠宗師角度瘋狂吹捧",
    "從『普通薄膜鍵盤也能打出世界第一水準、硬體簡陋卻靠純實力輾壓全場』的傳奇勵志角度瘋狂吹捧",
    "從『畫面氣場過於正派善良、連反作弊系統都被其純真靈魂感動而自動放行』的玄學/面相學角度瘋狂吹捧",
    "從『科學界百年難得一見的黃金比例指法、每一毫秒的誤差都散發著藝術品般的工匠精神』的藝術評論角度瘋狂吹捧",
]

PRAISE_VERDICTS = [
    "100% 純血人類天賦怪（反作弊系統已起立鼓掌）",
    "完全清白！這是人類手指進化的終極型態（建議供奉起來）",
    "零作弊嫌疑！純粹靠苦練與神級天賦達成的藝術級表現",
    "鑑定為堂堂正正的音遊大宗師（建議官方頒發榮譽勳章）",
    "絕對清白！連誤差波動都完美得像維也納愛樂交響曲",
]

def build_judge_prompt() -> str:
    # 20% 機率判定沒作弊並瘋狂吹捧；80% 機率判定開掛並一本正經胡說八道
    is_innocent_praise = random.random() < 0.05

    if is_innocent_praise:
        angle = random.choice(PRAISE_ANGLES)
        verdict = random.choice(PRAISE_VERDICTS)
        situation_a_instruction = f"""【情況 A：若圖片「不是」數據圖表（例如人物照片、動漫頭像、動物、梗圖、風景等）】
請切換為「極度一本正經的瘋狂吹捧模式」，用最嚴肅、充滿敬意與崇拜的官方審查報告語氣，證明畫面主角**完全沒開掛**，並用各種荒謬但正經的理由把他吹捧成神級純血玩家！
本次指定吹捧角度：**{angle}**。
要求：
1. 必須緊扣圖片中實際出現的具體物件、顏色、表情、動物或動作來自由發揮，嚴禁使用千篇一律的套話。
2. 連同小標題也要根據本次吹捧角度自己現場發揮（不要寫死固定小標題），列出 3 點一本正經的「清白神人證據」。
請按以下格式輸出：
**鑑定結論**：{verdict}
**多維度分析**：
- **（自訂專業吹捧維度一）**：（結合畫面細節瘋狂吹捧）
- **（自訂專業吹捧維度二）**：（結合畫面細節瘋狂吹捧）
- **（自訂專業吹捧維度三）**：（結合畫面細節瘋狂吹捧）"""
    else:
        angle = random.choice(MEME_ANGLES)
        verdict = random.choice(MEME_VERDICTS)
        situation_a_instruction = f"""【情況 A：若圖片「不是」數據圖表（例如人物照片、動漫頭像、動物、梗圖、風景等）】
請切換為「極度一本正經的胡說八道模式」，用最嚴肅、一本正經的官方審查報告語氣判定畫面主角開掛！
本次指定切入角度：**{angle}**。
要求：
1. 必須緊扣圖片中實際出現的具體物件、顏色、表情、動物或動作來自由發揮，嚴禁使用千篇一律的套話。
2. 連同小標題也要根據本次切入角度自己現場發揮（不要寫死固定小標題），列出 3 點一本正經的荒謬作弊證據。
請按以下格式輸出：
**鑑定結論**：{verdict}
**多維度分析**：
- **（自訂專業維度一）**：（結合畫面細節發揮）
- **（自訂專業維度二）**：（結合畫面細節發揮）
- **（自訂專業維度三）**：（結合畫面細節發揮）"""

    return f"""你是一位精通 osu!mania 反作弊、統計學與鍵盤硬體採樣原理的資深審查員。請先判斷這張圖片是否為「osu!mania 回放數據分析圖表（包含座標軸、按壓分佈、頻譜或判定偏差圖）」。嚴格禁止使用任何 LaTeX 語法（不要用 $ 符號包裹數字），用繁體中文輸出（280 字以內）：

{situation_a_instruction}

【情況 B：若圖片「是」osu!mania 分析圖表】
嚴格只根據圖中實際存在的數據進行多維度交叉分析，絕對不可捏造不存在的子圖：
1. 樣本量與背景（優先檢查）：
  - 加總判定數（320+300+200+100+50+0）或觀察 Y 軸 count。若總物件數小於 200（或 count 峰值小於 10），直方圖會因樣本過少呈離散尖刺，必須註明「樣本數過少，參考價值低」，切勿誤判為外掛。留意 Key 數、Mods（DT 時間軸壓縮 1.5 倍）及 RI 指數。
  - 【多餘誤觸鍵辨識】：若圖例顯示為 5K（如 4K 譜面多出 key 5）或 8K，但多出來的那條線整條幾乎貼在 Y=0 底線上（僅極少數幾次觸發），這是玩家打 4K 時不小心誤觸到 5K/7K 設定按鍵留下的正常 Bitmask 紀錄，屬正常誤觸現象，直接忽略該線且不可判為異常。
2. 按壓時長分佈（Duration Distribution）：
  - 【正常人類】：寬廣自然鐘形分布（通常 45~110ms，LN 圖偏長），波谷連續不貼零。
  - 【低輪詢率鍵盤（非外掛）】：寬廣鐘形，但被切割成「波谷貼近 Y=0、間距精準固定為 8ms（125Hz）或 15.6ms（64Hz）」的等距柵欄。
  - 【高度懷疑外掛/連點器】：樣本充足下，超過 70% 按壓死鎖在 15~32ms 形成 1~2 根巨幅尖刺且多指高度重疊。
3. 脈衝頻譜（Pulse Spectrum，僅圖中有此圖時分析）：125Hz/250Hz 諧波為鍵盤輪詢特徵；10~40Hz 孤立高能量尖峰為固定頻率連點器。
4. 判定偏差與散點（Delta t & Scatter，僅圖中有此圖時分析）：檢查 Mean、Std（UR 約為 Std×10）與 Unique。正常人類呈鐘形且有自然漂移；平頂方波（假隨機）、硬性截斷或零漂移為 Replay Bot / Timewarp。

請嚴格按以下格式輸出：
**鑑定結論**：（正常人類表現 / 樣本數過少（統計參考價值低） / 疑為低輪詢率鍵盤現象 / 高度懷疑外掛或連點器）
**多維度分析**：
- **樣本與背景**：（簡述總物件數是否充足、Key 數與 Mods 影響）
- **按壓與頻譜**：（簡述按壓波形對稱性、輪詢率特徵或頻譜是否乾淨）
- **判定與軌跡**：（簡述 Delta t 分布型態、Std/UR 合理性與時間漂移；若為單張按壓圖則改寫「綜合異常點評估」）"""

async def analyze_replay_image(image_bytes: bytes, mime_type: str = "image/png") -> str:
    if not gemini_client:
        return "尚未在 `dc_bridge.py` 設定 `GEMINI_API_KEY`。"

    candidate_models = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    last_err = ""
    dynamic_prompt = build_judge_prompt()

    for model_name in candidate_models:
        try:
            print(f"[Bridge] 正在呼叫 {model_name} 進行鑑定...", flush=True)
            response = await asyncio.wait_for(
                asyncio.to_thread(
                    gemini_client.models.generate_content,
                    model=model_name,
                    contents=[
                        types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
                        dynamic_prompt,
                    ],
                    config=types.GenerateContentConfig(
                        temperature=1.1,
                    ),
                ),
                timeout=15.0,
            )
            if response and response.text:
                return response.text.strip()
        except asyncio.TimeoutError:
            last_err = f"{model_name} 請求超時（超過 15 秒）"
            print(f"[Bridge] {last_err}，自動嘗試下一個模型...", flush=True)
            continue
        except Exception as e:
            last_err = str(e)
            print(f"[Bridge] {model_name} 失敗: {last_err}", flush=True)
            if any(code in last_err for code in ("503", "UNAVAILABLE", "404", "NOT_FOUND", "429")):
                await asyncio.sleep(1)
                continue
            break

    return f"AI 鑑定請求失敗（目前伺服器壅塞，請稍後再試）：{last_err[:200]}"

_osu_token_cache = {"token": "", "expires_at": 0}

async def get_osu_token(session: aiohttp.ClientSession) -> str:
    """向 osu! API v2 取得或續期 OAuth Token"""
    if _osu_token_cache["token"] and time.time() < _osu_token_cache["expires_at"] - 60:
        return _osu_token_cache["token"]

    async with session.post(
        "https://osu.ppy.sh/oauth/token",
        json={
            "client_id": int(OSU_CLIENT_ID),
            "client_secret": OSU_CLIENT_SECRET,
            "grant_type": "client_credentials",
            "scope": "public",
        },
    ) as resp:
        data = await resp.json()
        _osu_token_cache["token"] = data["access_token"]
        _osu_token_cache["expires_at"] = time.time() + data.get("expires_in", 86400)
        return _osu_token_cache["token"]

def extract_card_info(raw_msg: dict):
    """從 maniabot 卡片提取 (beatmap_id, username, score)，完整支援 Discord Components V2"""
    full_str = json.dumps(raw_msg, ensure_ascii=False)

    # 1. 提取第一個出現的 beatmap_id（如 https://osu.ppy.sh/b/5536219 或 5534169）
    m_bid = re.search(r'osu\.ppy\.sh/(?:beatmapsets/\d+#mania/|beatmaps/|b/)(\d+)', full_str)
    beatmap_id = m_bid.group(1) if m_bid else None

    # 2. 提取玩家名稱（優先找按鈕 label 且排除 "Map"，再找 /users/ 網址）
    username = None
    for m_btn in re.finditer(r'"label"\s*:\s*"([^"]+)"', full_str):
        lbl = m_btn.group(1).strip()
        if lbl and lbl.lower() != "map":
            username = lbl
            break

    # 3. 提取第一個成績分數（6~7 位數，排除連擊數如 7,803x 後面的 'x'）
    target_score = None
    for m_sc in re.finditer(r'\b(\d{1,3},\d{3}(?:,\d{3})?)\b(?!x)', full_str):
        val = int(m_sc.group(1).replace(",", ""))
        if val >= 10000:  # 過濾掉小數字，確保抓到 972,995 或 973,241 這類分數
            target_score = val
            break

    print(f"[Bridge] 解析卡片結果 -> bid={beatmap_id}, user={username}, score={target_score}", flush=True)
    return beatmap_id, username, target_score

async def download_osr_from_card(beatmap_id: str, username: str, target_score: int | None = None) -> tuple[str | None, str]:
    """透過 osu! API v2 搜尋玩家在該譜面的成績並下載 .osr"""
    if not OSU_CLIENT_ID or not OSU_CLIENT_SECRET:
        return None, "尚未在 `dc_bridge.py` 設定 `OSU_CLIENT_ID` 與 `OSU_CLIENT_SECRET`。"

    async with aiohttp.ClientSession() as session:
        try:
            token = await get_osu_token(session)
        except Exception as e:
            return None, f"osu! API 認證失敗：{e}"

        headers = {"Authorization": f"Bearer {token}", "x-api-version": "20220705"}

        # 1. 取得 user_id
        async with session.get(f"https://osu.ppy.sh/api/v2/users/{username}/mania", headers=headers) as resp:
            if resp.status != 200:
                return None, f"找不到 osu! 玩家 `{username}`（HTTP {resp.status}）。"
            user_data = await resp.json()
            user_id = user_data.get("id")

        # 2. 取得該玩家在此譜面的所有成績
        async with session.get(f"https://osu.ppy.sh/api/v2/beatmaps/{beatmap_id}/scores/users/{user_id}/all?mode=mania", headers=headers) as resp:
            if resp.status != 200:
                return None, f"無法查詢該譜面成績（HTTP {resp.status}）。"
            scores = (await resp.json()).get("scores") or []

        if not scores:
            return None, f"在譜面 `b{beatmap_id}` 找不到 `{username}` 的成績紀錄。"

        # 3. 優先比對卡片上的分數，否則取最高分
        chosen = None
        if target_score is not None:
            for s in scores:
                if s.get("total_score") == target_score or s.get("score") == target_score:
                    chosen = s
                    break
        if not chosen:
            chosen = scores[0]

        if not chosen.get("has_replay"):
            return None, f"`{username}` 的這筆成績沒有在 osu! 官網留存線上回放檔。"

        score_id = chosen.get("id")
        legacy_id = chosen.get("legacy_score_id")
        candidate_urls = [
            f"https://osu.ppy.sh/api/v2/scores/{score_id}/download",
            f"https://osu.ppy.sh/api/v2/scores/mania/{score_id}/download",
        ]
        if legacy_id:
            candidate_urls.append(f"https://osu.ppy.sh/api/v2/scores/mania/{legacy_id}/download")

        osr_bytes = None
        for dl_url in candidate_urls:
            async with session.get(dl_url, headers=headers) as resp:
                if resp.status == 200:
                    osr_bytes = await resp.read()
                    break

        if not osr_bytes:
            return None, f"下載 `{username}` 的回放檔失敗。"

        safe_user = re.sub(r'[\\/:*?"<>|]', '_', username)
        save_path = os.path.join(TEMP_DIR, f"auto_{safe_user}_{beatmap_id}_{score_id}.osr")
        with open(save_path, "wb") as f:
            f.write(osr_bytes)

        return save_path, "ok"
async def download_osr_from_score_id(score_id: str) -> tuple[str | None, str | None, str]:
    """直接透過官網 score_id 下載 .osr 並查詢對應的 beatmap_id，回傳 (本機檔案路徑, beatmap_id, 狀態訊息)"""
    if not OSU_CLIENT_ID or not OSU_CLIENT_SECRET:
        return None, None, "尚未在 `dc_bridge.py` 設定 `OSU_CLIENT_ID` 與 `OSU_CLIENT_SECRET`。"

    try:
        async with aiohttp.ClientSession() as session:
            token = await get_osu_token(session)
            headers = {"Authorization": f"Bearer {token}", "x-api-version": "20220705"}

            # 1. 查詢該筆 score 的詳細資訊
            score_data = None
            last_info_status = 0
            for info_url in (
                f"https://osu.ppy.sh/api/v2/scores/{score_id}",
                f"https://osu.ppy.sh/api/v2/scores/mania/{score_id}",
            ):
                async with session.get(info_url, headers=headers) as resp:
                    last_info_status = resp.status
                    if resp.status == 200:
                        score_data = await resp.json()
                        break

            if not score_data:
                return None, None, f"在 osu! 官網找不到成績紀錄 `scores/{score_id}`（HTTP {last_info_status}）。"

            bm_obj = score_data.get("beatmap") or {}
            user_obj = score_data.get("user") or {}
            beatmap_id = str(score_data.get("beatmap_id") or bm_obj.get("id") or "")
            username = user_obj.get("username") or "player"
            legacy_id = score_data.get("legacy_score_id")

            # 2. 嘗試所有可用端點下載 .osr
            candidate_urls = [
                f"https://osu.ppy.sh/api/v2/scores/{score_id}/download",
                f"https://osu.ppy.sh/api/v2/scores/mania/{score_id}/download",
            ]
            if legacy_id:
                candidate_urls.append(f"https://osu.ppy.sh/api/v2/scores/mania/{legacy_id}/download")

            osr_bytes = None
            last_dl_status = 0
            for dl_url in candidate_urls:
                async with session.get(dl_url, headers=headers) as resp:
                    last_dl_status = resp.status
                    if resp.status == 200:
                        osr_bytes = await resp.read()
                        break

            if not osr_bytes:
                return None, None, f"該筆成績（`scores/{score_id}`）無法下載回放檔（HTTP {last_dl_status}，可能官方未留存該筆回放）。"

            safe_user = re.sub(r'[\\/:*?"<>|]', '_', username)
            save_path = os.path.join(TEMP_DIR, f"auto_{safe_user}_{beatmap_id}_{score_id}.osr")
            with open(save_path, "wb") as f:
                f.write(osr_bytes)

            print(f"[Bridge] 成功下載回放 -> {save_path} (bid={beatmap_id})", flush=True)
            return save_path, (beatmap_id or None), "ok"
    except Exception as e:
        print(f"[Bridge] download_osr_from_score_id 異常: {e}", flush=True)
        return None, None, f"下載回放時發生程式異常：`{e}`"
def extract_replay_target(text: str) -> tuple[str | None, str | None]:
    """回傳 (source_type, target_id)，支援 osu! 官網 scoreId、Mania Tracker scoreId 與 Hashi importId"""
    # 1. osu! 官網成績網址
    m_osu = re.search(r'osu\.ppy\.sh/scores/(?:mania/)?(\d+)', text)
    if m_osu:
        return "osu_score", m_osu.group(1)

    # 2. Mania Tracker Hashi 匯入回放網址：?importId=Alf5pJ4g69hsS_GoGi9wcA
    m_import = re.search(r'mania-tracker\.com/replay\?[^"\s]*\bimportId=([A-Za-z0-9_-]+)', text)
    if m_import:
        return "mt_import", m_import.group(1)

    # 3. Mania Tracker 官網同步成績網址：?scoreId=604437522
    m_mt_score = re.search(r'mania-tracker\.com/replay\?[^"\s]*\bscoreId=(\d+)', text)
    if m_mt_score:
        return "mt_score", m_mt_score.group(1)

    return None, None

def extract_md5_from_osr(osr_bytes: bytes) -> str | None:
    """從標準 .osr 二進位檔頭解析 32 字元譜面 MD5 雜湊值"""
    try:
        # .osr 檔頭結構：mode(1 byte) + version(4 bytes) + beatmap_md5(ULEB128字串)
        idx = 5
        if idx >= len(osr_bytes) or osr_bytes[idx] != 0x0B:
            return None
        idx += 1
        # 讀取 ULEB128 字串長度（標準 MD5 長度固定為 32，即 0x20）
        str_len = 0
        shift = 0
        while idx < len(osr_bytes):
            b = osr_bytes[idx]
            idx += 1
            str_len |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        if str_len == 32 and idx + 32 <= len(osr_bytes):
            return osr_bytes[idx:idx + 32].decode("ascii")
    except Exception:
        pass
    return None


async def lookup_beatmap_id_by_md5(session: aiohttp.ClientSession, md5_hash: str) -> str | None:
    """透過 osu! API v2 以譜面 MD5 查詢對應的 beatmap_id"""
    if not md5_hash or not OSU_CLIENT_ID or not OSU_CLIENT_SECRET:
        return None
    try:
        token = await get_osu_token(session)
        headers = {"Authorization": f"Bearer {token}", "x-api-version": "20220705"}
        async with session.get(f"https://osu.ppy.sh/api/v2/beatmaps/lookup?checksum={md5_hash}", headers=headers) as resp:
            if resp.status == 200:
                data = await resp.json()
                bid = data.get("id")
                if bid:
                    return str(bid)
    except Exception as e:
        print(f"[Bridge] MD5 查詢譜面 ID 失敗: {e}", flush=True)
    return None

async def auto_append_bid_from_local_osr(osr_path: str, raw_cmd: str) -> str:
    """若指令尚未指定 b<譜面ID>，讀取本機 .osr 檔頭 MD5 向 osu! API 查詢並自動補上 b<ID>"""
    if not osr_path or not os.path.exists(osr_path) or " " in raw_cmd.strip():
        return raw_cmd
    try:
        with open(osr_path, "rb") as f:
            head_bytes = f.read(128)
        md5_hash = extract_md5_from_osr(head_bytes)
        if not md5_hash:
            return raw_cmd
        async with aiohttp.ClientSession() as session:
            bid = await lookup_beatmap_id_by_md5(session, md5_hash)
            if bid:
                print(f"[Bridge] 本機 .osr 自動識別譜面 -> md5={md5_hash}, bid={bid}", flush=True)
                return f"{raw_cmd.strip()} b{bid}"
    except Exception as e:
        print(f"[Bridge] 本機 .osr 自動識別譜面失敗: {e}", flush=True)
    return raw_cmd

async def download_osr_from_mania_tracker(param_key: str, target_id: str) -> tuple[str | None, str | None, str]:
    """從 api.mania-tracker.com 下載 Hashi/Companella 匯入回放 (importId) 並自動透過 MD5 反查 beatmap_id"""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": f"https://mania-tracker.com/replay?{param_key}={target_id}",
        "Origin": "https://mania-tracker.com",
    }
    try:
        async with aiohttp.ClientSession(headers=headers) as session:
            if param_key == "importId":
                candidate_urls = [
                    f"https://api.mania-tracker.com/api/integrations/companella/public/replays/{target_id}",
                ]
            else:
                candidate_urls = [
                    f"https://api.mania-tracker.com/api/replays/{target_id}",
                    f"https://api.mania-tracker.com/api/scores/{target_id}/replay",
                ]

            osr_bytes = None
            last_status = 0
            for dl_url in candidate_urls:
                async with session.get(dl_url) as resp:
                    last_status = resp.status
                    if resp.status == 200:
                        raw = await resp.read()
                        if len(raw) > 50 and raw[0] == 3:
                            osr_bytes = raw
                            break

            if not osr_bytes:
                return None, None, f"無法從 Mania Tracker 下載該回放（HTTP {last_status}，可能連結已失效或非 mania 模式回放）。"

            # 直接從 .osr 檔頭讀取 MD5 並向 osu! API 反查 beatmap_id
            beatmap_md5 = extract_md5_from_osr(osr_bytes)
            beatmap_id = await lookup_beatmap_id_by_md5(session, beatmap_md5) if beatmap_md5 else None

            save_path = os.path.join(TEMP_DIR, f"mt_{param_key}_{target_id}.osr")
            with open(save_path, "wb") as f:
                f.write(osr_bytes)

            print(f"[Bridge] 成功從 Mania Tracker 下載回放 -> {save_path} (md5={beatmap_md5}, bid={beatmap_id})", flush=True)
            return save_path, beatmap_id, "ok"
    except Exception as e:
        print(f"[Bridge] download_osr_from_mania_tracker 異常: {e}", flush=True)
        return None, None, f"下載 Mania Tracker 回放時發生異常：`{e}`"


def generate_vsrg_charts_sync(osr_path: str, job_dir: str) -> list[str]:
    """同步執行 VSRG_Total_Analyzer 全模式 (0~6)，分資料夾避免檔名覆蓋並加上中文前綴，回傳全部 9 張 PNG 路徑"""
    os.makedirs(job_dir, exist_ok=True)
    bot_settings = AnalyzerSettings(dpi=150)

    mode_labels = {
        0: "01_按壓時間分布",
        1: "02_放開間隔分布",
        2: "03_即時按壓時長",
        3: "04_即時放開間隔",
        4: "05_滾動KPS",
        5: "06_零間隔幀檢測",
        6: "07_平滑按壓分布",
    }

    collected_files = []
    for mode_id in range(7):
        sub_dir = os.path.join(job_dir, f"m{mode_id}")
        os.makedirs(sub_dir, exist_ok=True)
        vsrg_main.presssaver(
            osr_path,
            mode_1=mode_id,
            output_dir=sub_dir,
            realtime_style="both",
            kps_style="both",
            settings=bot_settings,
        )
        for p in sorted(Path(sub_dir).glob("*.png")):
            new_name = f"{mode_labels[mode_id]}_{p.name}"
            dest_path = os.path.join(job_dir, new_name)
            p.replace(dest_path)
            collected_files.append(dest_path)

    return collected_files


async def run_and_send_vsrg_charts(channel: discord.abc.Messageable, osr_path: str):
    """非同步執行 VSRG 圖表生成並將圖表分批發送至 Discord 頻道，最後附上 10 張圖的簡短說明"""
    job_dir = os.path.join(TEMP_DIR, f"vsrg_out_{int(time.time() * 1000)}")
    try:
        png_paths = await asyncio.to_thread(generate_vsrg_charts_sync, osr_path, job_dir)
        if not png_paths:
            await channel.send("⚠️ `VSRG Total Analyzer` 未能從該回放偵測到有效的按鍵軌跡。")
            return

        # Discord 單則訊息最多 10 個附件，每 5 張分為一則訊息傳送
        chunk_size = 5
        for i in range(0, len(png_paths), chunk_size):
            batch = png_paths[i:i + chunk_size]
            files = [discord.File(p, filename=os.path.basename(p)) for p in batch]
            header = f"📊 **VSRG Total Analyzer 深度圖表**（共 {len(png_paths)} 張）：" if i == 0 else None
            await channel.send(content=header, files=files)

        guide_text = (
            "📖 **圖表順序說明（第 1～10 張）**：\n"
            "**【第一批：1～5 張】**\n"
            "1. **按壓時間分布**：各軌按住鍵帽的毫秒數直方圖（觀察正常鐘形或固定週期尖刺）\n"
            "2. **放開間隔分布**：各軌鬆開按鍵到下次按下的間隔分布（反映連打/交互節奏）\n"
            "3. **即時按壓時長（折線）**：整首歌時間軸上各軌按壓時長變化\n"
            "4. **即時按壓時長（散佈）**：分軌散點圖，方便檢視各軌按壓穩定度與時間漂移\n"
            "5. **即時放開間隔（折線）**：整首歌時間軸上各軌放開間隔變化\n"
            "**【第二批：6～10 張】**\n"
            "6. **即時放開間隔（散佈）**：分軌散點圖，檢視各段譜面的放開間隔是否異常規律\n"
            "7. **滾動 KPS（折線）**：時間軸上各軌每秒按鍵數（KPS）疊加曲線\n"
            "8. **滾動 KPS（分軌＋總計）**：各軌獨立 KPS 與最下方總 KPS 曲線（對應譜面高潮段）\n"
            "9. **零間隔幀檢測**：統計 `time_delta = 0` 的採樣幀分布與每分鐘發生率\n"
            "10. **平滑按壓分布**：濾除鍵盤輪詢率週期鋸齒後的平滑化按壓曲線"
        )
        await channel.send(guide_text)
    except Exception as e:
        print(f"[Bridge] VSRG 分析失敗: {e}", flush=True)
        await channel.send(f"❌ `VSRG Total Analyzer` 執行失敗：`{e}`")
    finally:
        # 傳送完畢後自動清理該次暫存圖表資料夾
        try:
            for p in Path(job_dir).glob("*"):
                if p.is_dir():
                    for sub_p in p.glob("*"):
                        sub_p.unlink(missing_ok=True)
                    p.rmdir()
                else:
                    p.unlink(missing_ok=True)
            os.rmdir(job_dir)
        except Exception:
            pass

intents = discord.Intents.default()
intents.message_content = True
dc_client = discord.Client(intents=intents)

tree = app_commands.CommandTree(
    dc_client,
    allowed_contexts=app_commands.AppCommandContext(guild=True, dm_channel=True, private_channel=True),
    allowed_installs=app_commands.AppInstallationType(guild=True, user=True),
)

ts.register_training_slash_commands(tree)
gs.register_guide_slash_commands(tree)

class SlashChannelProxy:
    """讓所有 channel.send(...) 呼叫自動改用 interaction.followup.send(...)，突破外部伺服器發話權限限制"""
    def __init__(self, interaction: discord.Interaction):
        self.id = interaction.channel_id or interaction.id
        self._interaction = interaction

    async def send(self, content: Optional[str] = None, **kwargs):
        return await self._interaction.followup.send(content=content, **kwargs)


class SlashMessageProxy:
    """將 Discord Interaction 包裝成相容於既有訊息處理流程的模擬 Message 物件"""
    def __init__(self, interaction: discord.Interaction, content: str, attachments: list[discord.Attachment]):
        self.author = interaction.user
        self.channel = SlashChannelProxy(interaction)
        self.guild = interaction.guild
        self.content = content
        self.attachments = attachments
        self.id = interaction.id
        self.reference = None
        self._interaction = interaction


async def bridge_slash_to_bot(
    interaction: discord.Interaction,
    raw_command: str,
    attachments: Optional[list[discord.Attachment]] = None,
):
    await interaction.response.defer()
    try:
        valid_atts = [a for a in (attachments or []) if a is not None]
        proxy_msg = SlashMessageProxy(interaction, raw_command, valid_atts)
        await process_discord_command(proxy_msg)
    except Exception as e:
        print(f"[Bridge] 斜線指令執行失敗: {e}", flush=True)
        await interaction.followup.send(f"❌ 指令執行發生錯誤：`{type(e).__name__}: {e}`")


# ================= 核心分析與譜面工具斜線指令 =================

@tree.command(name="分析", description="分析 .osr 回放檔或譜面基礎數據")
@app_commands.describe(osr_file="請上傳 .osr 回放檔案（選填）", args="額外參數、譜面 ID 或官網/MT 連結（選填）")
async def slash_analyze(interaction: discord.Interaction, osr_file: Optional[discord.Attachment] = None, args: str = ""):
    cmd = f"!分析 {args}".strip()
    await bridge_slash_to_bot(interaction, cmd, [osr_file] if osr_file else None)


@tree.command(name="深度分析", description="生成 VSRG Total Analyzer 全套 10 張深度分析圖表")
@app_commands.describe(osr_file="請上傳 .osr 回放檔案（選填）", url="或貼上官網 scores/ 或 mania-tracker 回放連結（選填）")
async def slash_vsrg(interaction: discord.Interaction, osr_file: Optional[discord.Attachment] = None, url: str = ""):
    cmd = f"!深度分析 {url}".strip()
    await bridge_slash_to_bot(interaction, cmd, [osr_file] if osr_file else None)


@tree.command(name="鑑定", description="AI 視覺鑑定圖表是否異常，或對圖片/頭像進行審查")
@app_commands.describe(image="請上傳圖片或分析圖表（若不傳則自動鑑定你自己的頭像）")
async def slash_appraise(interaction: discord.Interaction, image: Optional[discord.Attachment] = None):
    await bridge_slash_to_bot(interaction, "!鑑定", [image] if image else None)


@tree.command(name="msd", description="計算或查詢 4K/7K 譜面 MSD 難度數值")
@app_commands.describe(args="譜面 ID、連結或 Rate 倍率（如 1.1x）", osu_file="或直接上傳 .osu 譜面檔（選填）")
async def slash_msd(interaction: discord.Interaction, args: str = "", osu_file: Optional[discord.Attachment] = None):
    cmd = f"!msd {args}".strip()
    await bridge_slash_to_bot(interaction, cmd, [osu_file] if osu_file else None)


@tree.command(name="排列", description="分析譜面按鍵排列與鍵型分佈")
@app_commands.describe(args="譜面 ID、連結或參數（選填）", osu_file="或直接上傳 .osu 譜面檔（選填）")
async def slash_pattern(interaction: discord.Interaction, args: str = "", osu_file: Optional[discord.Attachment] = None):
    cmd = f"!排列 {args}".strip()
    await bridge_slash_to_bot(interaction, cmd, [osu_file] if osu_file else None)

# ================= osu! 背景猜圖遊戲模組（支援局部裁切 & 4階段漸進模糊、雙計分與連續3次超時結束） =================

GUESS_ACTIVE_CHANNELS: set[int] = set()
GUESS_SCORE_FILE = BASE_DIR / "guess_scores.json"
SONG_SCORE_FILE = BASE_DIR / "song_scores.json"
FILL_BLANK_SCORE_FILE = BASE_DIR / "fill_blank_scores.json"
PP_FILE = BASE_DIR / "pp_balances.json"

GUESS_POOLS = {
    "ranked_loved": "mania_4k_maps ranked+loved.txt",
    "ranked": "mania_4k_mapsranked.txt",
}


def _get_score_file(category: str = "image") -> Path:
    if category == "song":
        return SONG_SCORE_FILE
    if category == "fill_blank":
        return FILL_BLANK_SCORE_FILE
    return GUESS_SCORE_FILE


def load_guess_total_scores(category: str = "image") -> dict[str, dict]:
    """讀取跨輪次永久累計總分 JSON（image=猜圖, song=猜歌）"""
    score_file = _get_score_file(category)
    if not score_file.exists():
        return {}
    try:
        with score_file.open("r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception as e:
        print(f"[Bridge] 讀取總分檔案 ({score_file.name}) 失敗: {e}", flush=True)
        return {}


def save_guess_total_scores(scores: dict[str, dict], category: str = "image") -> None:
    """儲存跨輪次永久累計總分 JSON（image=猜圖, song=猜歌）"""
    score_file = _get_score_file(category)
    try:
        with score_file.open("w", encoding="utf-8") as f:
            json.dump(scores, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[Bridge] 儲存總分檔案 ({score_file.name}) 失敗: {e}", flush=True)


PP_DAN_NAMES = {
    1: "一段",
    2: "二段",
    3: "三段",
    4: "四段",
    5: "五段",
    6: "六段",
    7: "七段",
    8: "八段",
    9: "九段",
    10: "十段",
}

PP_TITLE_TIERS: list[tuple[int, str]] = [
    (10000, "θ"),
    (5000, "η"),
    (3000, "ζ"),
    (1500, "ε"),
    (1000, "δ"),
    (700, "γ"),
    (400, "β"),
    (200, "α"),
    (100, "十段"),
    (90, "九段"),
    (80, "八段"),
    (70, "七段"),
    (60, "六段"),
    (50, "五段"),
    (40, "四段"),
    (30, "三段"),
    (20, "二段"),
    (10, "一段"),
]


def get_pp_title(total_pp: int) -> Optional[str]:
    """根據累積 pp 回傳對應稱號字串（不含中括號），未達 10 pp 則回傳 None"""
    for threshold, title in PP_TITLE_TIERS:
        if total_pp >= threshold:
            return title
    return None


def format_pp_display_name(display_name: str, total_pp: int) -> str:
    """在顯示名稱右邊加上累積 pp 對應稱號（例如：玩家名 [三段]）"""
    title = get_pp_title(total_pp)
    return f"{display_name} [{title}]" if title else display_name


def _normalize_pp_entry(entry: dict, fallback_name: str = "未知玩家") -> dict:
    """相容舊版 pp 結構並補齊 total_pp / title，不跳恭喜訊息"""
    name = str(entry.get("name") or fallback_name)
    current_pp = max(0, int(entry.get("pp", 0)))
    raw_total = entry.get("total_pp")
    if raw_total is None:
        total_pp = current_pp
    else:
        total_pp = max(current_pp, int(raw_total))
    title = get_pp_title(total_pp)
    return {
        "name": name,
        "pp": current_pp,
        "total_pp": total_pp,
        "title": title,
    }


def load_pp_balances() -> dict[str, dict]:
    """讀取全服玩家 pp 錢包餘額 JSON，並自動為既有已達標玩家補上稱號"""
    if not PP_FILE.exists():
        return {}
    try:
        with PP_FILE.open("r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, dict):
                return {}
        normalized: dict[str, dict] = {}
        changed = False
        for uid_str, raw_entry in data.items():
            if not isinstance(raw_entry, dict):
                changed = True
                continue
            norm = _normalize_pp_entry(raw_entry)
            if (
                raw_entry.get("total_pp") != norm["total_pp"]
                or raw_entry.get("title") != norm["title"]
            ):
                changed = True
            normalized[str(uid_str)] = norm
        if changed:
            save_pp_balances(normalized)
        return normalized
    except Exception as e:
        print(f"[Bridge] 讀取 pp 檔案失敗: {e}", flush=True)
        return {}


def save_pp_balances(balances: dict[str, dict]) -> None:
    """儲存全服玩家 pp 錢包餘額 JSON"""
    try:
        with PP_FILE.open("w", encoding="utf-8") as f:
            json.dump(balances, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[Bridge] 儲存 pp 檔案失敗: {e}", flush=True)


def add_user_pp(user: discord.abc.User, amount: int) -> tuple[int, int, Optional[str]]:
    """
    增減指定玩家的 pp：
    - amount > 0：增加當前 pp 與累積 total_pp，並檢查是否解鎖新稱號
    - amount < 0：僅扣除當前 pp（消費），累積 total_pp 與稱號維持不變
    回傳: (當前pp, 累積pp, 新解鎖稱號或None)
    """
    balances = load_pp_balances()
    uid_str = str(user.id)
    display_name = user.display_name

    entry = _normalize_pp_entry(balances.get(uid_str, {}), fallback_name=display_name)
    old_title = entry.get("title")
    entry["name"] = display_name

    if amount > 0:
        entry["pp"] = max(0, entry["pp"] + amount)
        entry["total_pp"] = max(entry["total_pp"], entry["total_pp"] + amount)
    elif amount < 0:
        entry["pp"] = max(0, entry["pp"] + amount)

    new_title = get_pp_title(entry["total_pp"])
    entry["title"] = new_title
    balances[uid_str] = entry
    save_pp_balances(balances)

    unlocked_title: Optional[str] = None
    if amount > 0 and new_title and new_title != old_title:
        # 確認是真正往更高階稱號突破（避免降級或同階重複恭喜）
        tier_rank = {t: idx for idx, (_, t) in enumerate(reversed(PP_TITLE_TIERS), start=1)}
        old_rank = tier_rank.get(old_title, 0) if old_title else 0
        new_rank = tier_rank.get(new_title, 0)
        if new_rank > old_rank:
            unlocked_title = new_title

    return entry["pp"], entry["total_pp"], unlocked_title


def get_user_pp_info(user: discord.abc.User) -> dict:
    """查詢指定玩家的當前 pp、累積 pp 與稱號"""
    balances = load_pp_balances()
    entry = balances.get(str(user.id))
    if not entry:
        return {"name": user.display_name, "pp": 0, "total_pp": 0, "title": None}
    norm = _normalize_pp_entry(entry, fallback_name=user.display_name)
    norm["name"] = user.display_name
    return norm


def format_pp_leaderboard(top_n: int = 15) -> str:
    """格式化輸出全服累積 pp 排行榜（依 total_pp 排序，名字右側帶稱號）"""
    balances = load_pp_balances()
    if not balances:
        return "💰 **osu!mania 全服 pp 排行榜**\n目前還沒有任何玩家有 pp 紀錄，快輸入 `!guess` 或 `!猜歌` 答題賺取 pp 吧！"

    normalized_list = [_normalize_pp_entry(raw_entry) for raw_entry in balances.values()]
    sorted_players = sorted(normalized_list, key=lambda x: x.get("total_pp", 0), reverse=True)
    medals = ["🥇", "🥈", "🥉"]
    lines = ["💰 **osu!mania 全服 pp 排行榜（依累積 pp 排序）**"]
    for idx, entry in enumerate(sorted_players[:top_n]):
        prefix = medals[idx] if idx < 3 else f"`#{idx + 1}`"
        shown_name = format_pp_display_name(entry["name"], entry["total_pp"])
        lines.append(
            f"{prefix} **{shown_name}**：累積 `{entry['total_pp']:,}` pp（當前可用 `{entry['pp']:,}` pp）"
        )
    return "\n".join(lines)


def add_guess_point(
    user: discord.abc.User,
    session_scores: dict[int, dict],
    points: int = 1,
    category: str = "image",
    grant_pp: bool = True,
) -> Optional[str]:
    """同時增加單場遊玩分數、對應類別跨輪次總積分；若 grant_pp=True 則同步發放 pp 並回傳新解鎖稱號"""
    uid = user.id
    display_name = user.display_name

    if uid not in session_scores:
        session_scores[uid] = {"name": display_name, "score": 0}
    session_scores[uid]["name"] = display_name
    session_scores[uid]["score"] += points

    total_scores = load_guess_total_scores(category=category)
    uid_str = str(uid)
    if uid_str not in total_scores:
        total_scores[uid_str] = {"name": display_name, "score": 0}
    total_scores[uid_str]["name"] = display_name
    total_scores[uid_str]["score"] += points
    save_guess_total_scores(total_scores, category=category)

    if grant_pp and points > 0:
        ts.add_user_tp(user, points)
    return None

async def notify_pp_title_unlocked(
    channel: discord.abc.Messageable,
    user: discord.abc.User,
    unlocked_title: Optional[str],
) -> None:
    """當玩家累積 pp 達到新稱號門檻時發送恭喜訊息"""
    if not unlocked_title:
        return
    info = get_user_pp_info(user)
    await channel.send(
        f"🎖️✨ **恭喜 {user.mention} 累積 pp 達到 `{info['total_pp']:,}` pp，成功解鎖稱號 `[{unlocked_title}]`！**\n"
        f"現在你的稱號顯示為：**{format_pp_display_name(user.display_name, info['total_pp'])}**"
    )

def format_session_leaderboard(session_scores: dict[int, dict], is_final: bool = False) -> str:
    """格式化輸出本場單次遊玩當前排名"""
    title = "🏆 **本場猜圖最終結算排名**" if is_final else "📊 **本場當前得分排名**"
    if not session_scores:
        return f"{title}\n（本場尚無人得分）"

    sorted_players = sorted(session_scores.values(), key=lambda x: x["score"], reverse=True)
    medals = ["🥇", "🥈", "🥉"]
    lines = [title]
    for idx, entry in enumerate(sorted_players):
        prefix = medals[idx] if idx < 3 else f"`#{idx + 1}`"
        lines.append(f"{prefix} **{entry['name']}**：`{entry['score']}` 分")
    return "\n".join(lines)

def format_total_leaderboard(category: str = "image", top_n: int = 15) -> str:
    """格式化輸出跨輪次總計分排行榜（image=猜圖, song=猜歌, fill_blank=複製文填空）"""
    if category == "song":
        label = "猜歌"
        start_cmd = "!猜歌"
    elif category == "fill_blank":
        label = "複製文填空"
        start_cmd = "!填空"
    else:
        label = "猜圖"
        start_cmd = "!guess"

    total_scores = load_guess_total_scores(category=category)
    if not total_scores:
        return f"🏆 **osu!mania {label}總積分排行榜**\n目前還沒有任何玩家有得分紀錄，快輸入 `{start_cmd}` 開始遊戲吧！"

    sorted_players = sorted(total_scores.values(), key=lambda x: x.get("score", 0), reverse=True)
    medals = ["🥇", "🥈", "🥉"]
    lines = [f"🏆 **osu!mania {label}總積分排行榜（全輪次累計）**"]
    for idx, entry in enumerate(sorted_players[:top_n]):
        prefix = medals[idx] if idx < 3 else f"`#{idx + 1}`"
        lines.append(f"{prefix} **{entry.get('name', '未知玩家')}**：`{entry.get('score', 0)}` 分")
    return "\n".join(lines)


def load_guess_beatmap_urls(pool_key: str = "ranked_loved") -> list[str]:
    filename = GUESS_POOLS.get(pool_key, "mania_4k_maps ranked+loved.txt")
    path = BASE_DIR / filename
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as f:
        return list(dict.fromkeys(line.strip() for line in f if line.strip()))


def extract_guess_beatmapset_id(url: str) -> Optional[str]:
    match = re.search(r"/beatmapsets/(\d+)", url)
    return match.group(1) if match else None


def normalize_guess_text(text: str) -> str:
    return re.sub(r"[^\w]|_", "", text).lower()


def _get_guess_beatmap_info_sync(beatmapset_id: str) -> dict[str, str]:
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    url = f"https://osu.ppy.sh/beatmapsets/{beatmapset_id}"
    response = requests.get(url, headers=headers, timeout=10)
    response.raise_for_status()

    json_match = re.search(
        r'<script id="json-beatmapset" type="application/json">\s*({.*?})\s*</script>',
        response.text,
        re.DOTALL,
    )
    if json_match:
        try:
            data = json.loads(json_match.group(1))
            artist = html.unescape(data.get("artist", "").strip())
            artist_unicode = html.unescape(data.get("artist_unicode", "").strip()) or artist
            title = html.unescape(data.get("title", "").strip())
            title_unicode = html.unescape(data.get("title_unicode", "").strip()) or title
            creator = html.unescape(data.get("creator", "").strip())
            bpm = str(data.get("bpm", "")).strip()

            display_title = f"{artist} - {title}"
            if title_unicode != title or artist_unicode != artist:
                display_title += f" ({artist_unicode} - {title_unicode})"

            return {
                "display_title": display_title,
                "artist": artist,
                "artist_unicode": artist_unicode,
                "title": title,
                "title_unicode": title_unicode,
                "creator": creator,
                "bpm": bpm,
            }
        except Exception:
            pass

    match = re.search(r'<meta property="og:title" content="([^"]+)"', response.text)
    if match:
        raw_title = html.unescape(match.group(1))
        clean_title = re.sub(r"\s*·\s*beatmap.*$", "", raw_title, flags=re.IGNORECASE).strip()
        if " - " in clean_title:
            artist, title = [p.strip() for p in clean_title.split(" - ", 1)]
        else:
            artist, title = "", clean_title
        return {
            "display_title": clean_title,
            "artist": artist,
            "artist_unicode": artist,
            "title": title,
            "title_unicode": title,
            "creator": "",
            "bpm": "",
        }

    raise ValueError(f"無法解析圖譜 {beatmapset_id} 的歌曲資訊")


def _mask_title_for_hint(title: str) -> str:
    """將歌名保留首字、空格與標點，其餘字元大部分遮罩為 _（隨機揭露約 20% 字母）"""
    if not title:
        return ""
    chars = list(title)
    masked = []
    alnum_indices = [i for i, ch in enumerate(chars) if ch.isalnum()]
    revealed = {alnum_indices[0]} if alnum_indices else set()
    if len(alnum_indices) > 4:
        extra_count = max(1, (len(alnum_indices) - 1) // 5)
        revealed.update(random.sample(alnum_indices[1:], extra_count))

    for i, ch in enumerate(chars):
        if i in revealed or not ch.isalnum():
            masked.append(ch)
        else:
            masked.append("＿")
    return " ".join(masked)


def build_guess_hint_text(info: dict[str, str], hint_level: int) -> str:
    """產生第 1 階段或第 2 階段提示文字"""
    artist_disp = info.get("artist", "未知")
    if info.get("artist_unicode") and info["artist_unicode"] != artist_disp:
        artist_disp += f" ({info['artist_unicode']})"

    creator = info.get("creator") or "未知"
    bpm = info.get("bpm") or "未知"
    title = info.get("title", "")
    title_uni = info.get("title_unicode", "")
    clean_len = len(re.sub(r"\s+", "", title))

    if hint_level == 1:
        return (
            "💡 **【提示 1/2｜曲師與譜面資訊】**\n"
            f"• **曲師（Artist）**：`{artist_disp}`\n"
            f"• **譜師（Mapper）**：`{creator}`｜**BPM**：`{bpm}`\n"
            f"• **歌名長度**：約 `{clean_len}` 個字元（再輸入一次 `hint` / `提示` 可解鎖字首遮罩提示）"
        )

    masked_en = _mask_title_for_hint(title)
    extra_uni = ""
    if title_uni and title_uni != title:
        extra_uni = f"\n• **原語言遮罩**：`{_mask_title_for_hint(title_uni)}`"
    return (
        "💡 **【提示 2/2｜歌名字首與字母遮罩】**\n"
        f"• **歌名線索**：`{masked_en}`{extra_uni}"
    )


def _download_guess_image_sync(beatmapset_id: str) -> bytes:
    candidate_urls = [
        f"https://assets.ppy.sh/beatmaps/{beatmapset_id}/covers/raw.jpg",
        f"https://assets.ppy.sh/beatmaps/{beatmapset_id}/covers/cover@2x.jpg",
        f"https://assets.ppy.sh/beatmaps/{beatmapset_id}/covers/cover.jpg",
        f"https://assets.ppy.sh/beatmaps/{beatmapset_id}/covers/card@2x.jpg",
    ]
    for url in candidate_urls:
        try:
            res = requests.get(url, timeout=10)
            if res.status_code == 200:
                return res.content
        except requests.RequestException:
            continue
    raise RuntimeError(f"無法取得圖譜 {beatmapset_id} 的背景圖片")


def _crop_guess_image_sync(img_bytes: bytes, crop_size: tuple = (500, 500), mode: str = "normal") -> io.BytesIO:
    image = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    width, height = image.size
    crop_w, crop_h = min(crop_size[0], width), min(crop_size[1], height)
    max_x, max_y = width - crop_w, height - crop_h

    if mode == "extreme" and max_x > 0 and max_y > 0:
        for _ in range(100):
            start_x = random.randint(0, max_x)
            start_y = random.randint(0, max_y)
            center_x = start_x + crop_w / 2
            center_y = start_y + crop_h / 2
            if not ((width * 0.25 <= center_x <= width * 0.75) and (height * 0.25 <= center_y <= height * 0.75)):
                break
    else:
        start_x = random.randint(0, max_x) if max_x > 0 else 0
        start_y = random.randint(0, max_y) if max_y > 0 else 0

    cropped = image.crop((start_x, start_y, start_x + crop_w, start_y + crop_h))
    arr = io.BytesIO()
    cropped.save(arr, format="JPEG")
    arr.seek(0)
    return arr


BLUR_DIFFICULTY_RADII = {
    "normal": [28, 16, 8, 2],
    "hard": [45, 28, 14, 4],
    "extreme": [70, 45, 24, 7],
}


def _generate_blur_stages_sync(
    img_bytes: bytes,
    diff_val: str = "normal",
    crop_first: bool = False,
) -> list[bytes]:
    """預先生成 4 階段漸進清晰圖片；crop_first=True 時先依難度裁切局部再套用模糊（地獄模式）"""
    image = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    width, height = image.size

    if crop_first:
        crop_size = (250, 250) if diff_val == "hard" else ((200, 200) if diff_val == "extreme" else (500, 500))
        crop_w, crop_h = min(crop_size[0], width), min(crop_size[1], height)
        max_x, max_y = width - crop_w, height - crop_h
        if diff_val == "extreme" and max_x > 0 and max_y > 0:
            for _ in range(100):
                start_x = random.randint(0, max_x)
                start_y = random.randint(0, max_y)
                cx, cy = start_x + crop_w / 2, start_y + crop_h / 2
                if not ((width * 0.25 <= cx <= width * 0.75) and (height * 0.25 <= cy <= height * 0.75)):
                    break
        else:
            start_x = random.randint(0, max_x) if max_x > 0 else 0
            start_y = random.randint(0, max_y) if max_y > 0 else 0
        base_img = image.crop((start_x, start_y, start_x + crop_w, start_y + crop_h))
    else:
        base_img = image

    radii = BLUR_DIFFICULTY_RADII.get(diff_val, BLUR_DIFFICULTY_RADII["normal"])
    stage_bytes_list: list[bytes] = []
    for r in radii:
        blurred = base_img.filter(ImageFilter.GaussianBlur(radius=r))
        buf = io.BytesIO()
        blurred.save(buf, format="JPEG", quality=88)
        stage_bytes_list.append(buf.getvalue())
    return stage_bytes_list


# 禁止單獨拿來矇猜的常見 osu! 曲名版本後綴（正規化後的小寫無符號字串）
BANNED_VERSION_GUESSES = {
    "tvsize", "tvver", "tvversion",
    "cut", "cutver", "cutversion",
    "short", "shortver", "shortversion",
    "long", "longver", "longversion",
    "full", "fullver", "fullversion",
    "gamever", "gameversion", "gamesize",
    "radioversion", "radioedit", "edit", "ver", "version", "size",
}

# 用於從曲名與玩家輸入中剝離括號內或尾端的版本後綴（例如 "(TV Size)", "[Cut Ver.]", "- Short Ver -"）
_VERSION_SUFFIX_PATTERN = re.compile(
    r"[\(\[\{「『~\-]*\b(?:"
    r"tv\s*size|tv\s*ver(?:sion)?|"
    r"cut\s*ver(?:sion)?|cut|"
    r"short\s*ver(?:sion)?|short|"
    r"long\s*ver(?:sion)?|full\s*ver(?:sion)?|"
    r"game\s*(?:ver(?:sion)?|size)|"
    r"radio\s*(?:ver(?:sion)?|edit)"
    r")\.?[\)\]\}」』~\-]*",
    flags=re.IGNORECASE,
)


def _strip_version_tags(text: str) -> str:
    """移除曲名或輸入字串中的 TV Size / Cut Ver / Short Ver 等版本後綴"""
    return _VERSION_SUFFIX_PATTERN.sub("", text).strip()


def _check_guess_target(guess_norm: str, target_norm: str) -> bool:
    if not target_norm:
        return False
    if guess_norm == target_norm:
        return True
    if guess_norm in target_norm and (len(guess_norm) / len(target_norm) >= 0.30):
        return True
    if difflib.SequenceMatcher(None, guess_norm, target_norm).ratio() >= 0.75:
        return True
    return False


def is_valid_guess_answer(user_guess: str, info: dict) -> bool:
    # 1. 先擋掉純粹只猜 "tv size" / "cut ver" / "short ver" 等版本標籤的投機作答
    raw_guess_norm = normalize_guess_text(user_guess)
    if len(raw_guess_norm) < 2 or raw_guess_norm in BANNED_VERSION_GUESSES:
        return False

    # 2. 若玩家輸入「歌名 + TV Size」（例如 "Idol TV Size"），先剝掉版本詞再檢查剩餘歌名本體
    stripped_guess = _strip_version_tags(user_guess)
    guess_norm = normalize_guess_text(stripped_guess)
    if len(guess_norm) < 2 or guess_norm in BANNED_VERSION_GUESSES:
        return False

    # 3. 避免單獨猜曲師（Artist）就得分
    artist_norms = {normalize_guess_text(info["artist"]), normalize_guess_text(info["artist_unicode"])}
    if guess_norm in artist_norms and guess_norm != "":
        return False

    # 4. 與移除版本標籤後的乾淨歌名進行比對
    for target in (info["title"], info["title_unicode"]):
        clean_target = _strip_version_tags(target)
        title_norm = normalize_guess_text(clean_target)
        if not title_norm:
            continue
        if _check_guess_target(guess_norm, title_norm):
            return True

        # 額外比對括號前的主標題（例如副標題或合作曲師標註）
        core_title = re.sub(r"[\(\[\{「『\"'].*?[\)\]\}」』\"']", "", clean_target).strip()
        core_norm = normalize_guess_text(core_title)
        if core_norm and core_norm != title_norm and _check_guess_target(guess_norm, core_norm):
            return True
    return False


async def start_guess_game_session(
    channel,
    diff_val: str = "normal",
    pool_key: str = "ranked_loved",
    game_mode: str = "crop",
):
    channel_id = getattr(channel, "id", None)
    if not channel_id or (isinstance(channel, SlashChannelProxy) and not getattr(channel._interaction, "channel", None)):
        await channel.send("⚠️ 猜圖遊戲需要即時讀取頻道聊天訊息，請在**已邀請本機器人的伺服器頻道**或**機器人私訊**中遊玩。")
        return

    real_channel = channel._interaction.channel if isinstance(channel, SlashChannelProxy) else channel
    if real_channel is None:
        await channel.send("⚠️ 無法讀取目前頻道的聊天訊息，請在機器人所在的伺服器頻道啟動 `/guess`。")
        return

    if channel_id in GUESS_ACTIVE_CHANNELS:
        await channel.send("⚠️ 這個頻道已經有一場猜圖遊戲正在進行中！")
        return

    urls = load_guess_beatmap_urls(pool_key)
    if not urls:
        await channel.send(f"❌ 找不到題庫檔案 `{GUESS_POOLS.get(pool_key)}` 或題庫為空！")
        return

    if diff_val == "hard":
        crop_size, crop_mode, diff_name = (250, 250), "normal", "困難"
    elif diff_val == "extreme":
        crop_size, crop_mode, diff_name = (200, 200), "extreme", "極難"
    else:
        crop_size, crop_mode, diff_name = (500, 500), "normal", "普通"

    is_blur_mode = game_mode in ("blur", "blur_crop")
    is_blur_crop = (game_mode == "blur_crop")
    mode_label = (
        "🔥 地獄模式（局部裁切＋4階段漸進模糊）"
        if is_blur_crop
        else ("4階段漸進模糊（整張背景）" if is_blur_mode else "局部裁切")
    )
    pool_label = "Ranked + Loved" if pool_key == "ranked_loved" else "僅 Ranked"
    GUESS_ACTIVE_CHANNELS.add(channel_id)

    session_scores: dict[int, dict] = {}
    consecutive_timeouts = 0
    consecutive_skips = 0
    MAX_CONSECUTIVE_TIMEOUTS = 3

    try:
        if is_blur_mode:
            s1_pts_label = "+5 分" if is_blur_crop else "+2 分"
            await channel.send(
                f"**【osu!mania 猜圖遊戲開始｜模式：{mode_label}｜難度：{diff_name}｜題庫：{pool_label}】**\n"
                "• 每題分為 **4 個清晰度階段**（每階段 **30 秒**），超時或輸入 `next` 進入下一階段。\n"
                f"• **第 1 階段答對獲得 {s1_pts_label}**，第 2～4 階段答對獲得 **+1 分**（同步累計至 `!猜圖排名`）。\n"
                "• 輸入 `skip` 跳過本題；輸入 `hint` 獲得提示；輸入 `stop` 結束遊戲；**連續 3 題無人作答自動結束**！"
            )
        else:
            await channel.send(
                f"**【osu!mania 猜圖遊戲開始｜模式：{mode_label}｜難度：{diff_name}｜題庫：{pool_label}】**\n"
                "• 答對獲得 **+1 分**，每題公布答案後會顯示本場當前排名（總分同步累計至 `!猜圖排名`）。\n"
                "• 輸入 `skip` 跳過本題；輸入 `hint` 獲得提示；輸入 `stop` 手動結束遊戲；**連續 3 題無人作答將自動結束遊戲**！"
            )

        while True:
            available_urls = urls.copy()
            target_url, set_id, info = None, None, None
            raw_img_bytes = None
            cropped_stream = None
            blur_stages: list[bytes] = []

            while available_urls:
                target_url = random.choice(available_urls)
                set_id = extract_guess_beatmapset_id(target_url)
                if not set_id:
                    available_urls.remove(target_url)
                    continue
                try:
                    info = await asyncio.to_thread(_get_guess_beatmap_info_sync, set_id)
                    raw_img_bytes = await asyncio.to_thread(_download_guess_image_sync, set_id)
                    if is_blur_mode:
                        blur_stages = await asyncio.to_thread(
                            _generate_blur_stages_sync, raw_img_bytes, diff_val, is_blur_crop
                        )
                    else:
                        cropped_stream = await asyncio.to_thread(
                            _crop_guess_image_sync, raw_img_bytes, crop_size=crop_size, mode=crop_mode
                        )
                    break
                except Exception:
                    available_urls.remove(target_url)

            if not info or not raw_img_bytes or (not is_blur_mode and not cropped_stream) or (is_blur_mode and not blur_stages):
                await real_channel.send("❌ 題目庫中的網址皆無法正常讀取背景圖片，遊戲結束！")
                break

            def check(msg: discord.Message):
                return msg.channel.id == real_channel.id and not msg.author.bot

            continue_next_round = False
            hint_stage = 0

            # ==================== 分支 A：4 階段漸進模糊模式（含整張 & 地獄局部模糊） ====================
            if is_blur_mode:
                total_stages = len(blur_stages)
                round_resolved = False
                stage_mode_tag = "地獄局部模糊" if is_blur_crop else "模糊模式"

                for stage_idx, stage_bytes in enumerate(blur_stages):
                    stage_num = stage_idx + 1
                    s1_pts = 5 if is_blur_crop else 2
                    bonus_hint = f"（本階段答對 **+{s1_pts} 分**！）" if stage_num == 1 else "（本階段答對 +1 分）"
                    await real_channel.send(
                        f"**[{diff_name}・{stage_mode_tag}｜第 {stage_num}/{total_stages} 階段] 猜猜這是哪一張圖譜／歌曲？{bonus_hint}**\n"
                        "*限時 30 秒，直接輸入歌名猜題，輸入 `next` 進入下一階段，`skip` 跳過本題，`stop` 結束遊戲*",
                        file=discord.File(fp=io.BytesIO(stage_bytes), filename=f"blur_stage_{stage_num}.jpg"),
                    )

                    stage_end_time = asyncio.get_running_loop().time() + 30.0
                    advance_to_next_stage = False

                    while True:
                        remaining = stage_end_time - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            advance_to_next_stage = True
                            break

                        try:
                            msg = await dc_client.wait_for("message", check=check, timeout=remaining)
                            user_guess = msg.content.strip()
                            user_guess_lower = user_guess.lower()

                            if user_guess_lower in ("!stop", "stop"):
                                await real_channel.send(
                                    f"🛑 {msg.author.mention} **手動結束了遊戲！**\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n"
                                    f"{format_session_leaderboard(session_scores, is_final=True)}",
                                    file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                                )
                                round_resolved = True
                                continue_next_round = False
                                break

                            if user_guess_lower in ("!skip", "skip"):
                                consecutive_timeouts = 0
                                consecutive_skips = 0
                                await real_channel.send(
                                    f"⏭️ {msg.author.mention} **選擇了跳過！**\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n"
                                    f"{format_session_leaderboard(session_scores, is_final=False)}",
                                    file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                                )
                                round_resolved = True
                                continue_next_round = True
                                break
                            if user_guess_lower in ("!hint", "hint", "!提示", "提示"):
                                if hint_stage >= 2:
                                    await real_channel.send("💡 本題的 2 階段提示都已經全部公開囉！")
                                else:
                                    hint_stage += 1
                                    await real_channel.send(build_guess_hint_text(info, hint_stage))
                                continue

                            if user_guess_lower == "next":
                                advance_to_next_stage = True
                                break

                            if is_valid_guess_answer(user_guess, info):
                                consecutive_timeouts = 0
                                consecutive_skips = 0
                                s1_pts = 5 if is_blur_crop else 2
                                earned_pts = s1_pts if stage_num == 1 else 1
                                unlocked_title = add_guess_point(msg.author, session_scores, points=earned_pts)
                                bonus_text = f"🔥 神眼！第 1 階段直接猜中（**+{s1_pts} 分**）！" if stage_num == 1 else f"在第 {stage_num} 階段答對了！（**+1 分**）"
                                await real_channel.send(
                                    f"🎉 恭喜 {msg.author.mention} **{bonus_text}**\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n"
                                    f"{format_session_leaderboard(session_scores, is_final=False)}",
                                    file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                                )
                                await notify_pp_title_unlocked(real_channel, msg.author, unlocked_title)
                                round_resolved = True
                                continue_next_round = True
                                break

                        except asyncio.TimeoutError:
                            advance_to_next_stage = True
                            break

                    if round_resolved:
                        break
                    if advance_to_next_stage and stage_num < total_stages:
                        continue

                if not round_resolved:
                    consecutive_timeouts += 1
                    consecutive_skips = 0
                    if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                        await real_channel.send(
                            f"**⏰ 4 個階段皆無人答對！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，遊戲自動結束。**\n"
                            f"**正確答案：** {info['display_title']}\n"
                            f"**網址：** {target_url}\n\n"
                            f"{format_session_leaderboard(session_scores, is_final=True)}",
                            file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                        )
                        continue_next_round = False
                    else:
                        await real_channel.send(
                            f"**⏰ 4 個階段皆無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                            f"**正確答案：** {info['display_title']}\n"
                            f"**網址：** {target_url}\n\n"
                            f"{format_session_leaderboard(session_scores, is_final=False)}",
                            file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                        )
                        continue_next_round = True

            # ==================== 分支 B：局部裁切模式（限時 90 秒） ====================
            else:
                await real_channel.send(
                    f"**[{diff_name}難度] 猜猜這張局部背景屬於哪一張譜面／歌曲？**\n"
                    "*直接輸入歌名猜題（支援英文與原語言），輸入 `skip` 跳過，輸入 `stop` 結束，輸入 `hint` 獲得提示*",
                    file=discord.File(fp=cropped_stream, filename="crop.jpg"),
                )

                end_time = asyncio.get_running_loop().time() + 90.0

                while True:
                    remaining_time = end_time - asyncio.get_running_loop().time()
                    if remaining_time <= 0:
                        consecutive_timeouts += 1
                        consecutive_skips = 0
                        if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                            await real_channel.send(
                                f"**⏰ 時間到！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，遊戲自動結束。**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=True)}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = False
                        else:
                            await real_channel.send(
                                f"**⏰ 時間到！無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=False)}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = True
                        break

                    try:
                        msg = await dc_client.wait_for("message", check=check, timeout=remaining_time)
                        user_guess = msg.content.strip()
                        user_guess_lower = user_guess.lower()

                        if user_guess_lower in ("!stop", "stop"):
                            await real_channel.send(
                                f"🛑 {msg.author.mention} **手動結束了遊戲！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=True)}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = False
                            break

                        if user_guess_lower in ("!skip", "skip"):
                            consecutive_timeouts = 0
                            consecutive_skips = 0
                            await real_channel.send(
                                f"⏭️ {msg.author.mention} **選擇了跳過！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=False)}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = True
                            break
                        if user_guess_lower in ("!hint", "hint", "!提示", "提示"):
                            if hint_stage >= 2:
                                await real_channel.send("💡 本題的 2 階段提示都已經全部公開囉！")
                            else:
                                hint_stage += 1
                                await real_channel.send(build_guess_hint_text(info, hint_stage))
                            continue

                        if is_valid_guess_answer(user_guess, info):
                            consecutive_timeouts = 0
                            consecutive_skips = 0
                            unlocked_title = add_guess_point(msg.author, session_scores, points=1)
                            await real_channel.send(
                                f"🎉 恭喜 {msg.author.mention} **答對了！（+1 分）**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=False)}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            await notify_pp_title_unlocked(real_channel, msg.author, unlocked_title)
                            continue_next_round = True
                            break

                    except asyncio.TimeoutError:
                        consecutive_timeouts += 1
                        consecutive_skips = 0
                        if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                            await real_channel.send(
                                f"**⏰ 時間到！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，遊戲自動結束。**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=True)}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = False
                        else:
                            await real_channel.send(
                                f"**⏰ 時間到！無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=False)}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = True
                        break

            if not continue_next_round:
                break
            await asyncio.sleep(2)
    finally:
        GUESS_ACTIVE_CHANNELS.discard(channel_id)

def calc_duel_damage(base_dmg: int, streak: int) -> tuple[int, float]:
    """計算連勝加成後的實際扣血量（每連續答對一次多 x1.2 倍）"""
    multiplier = 1.2 ** max(0, streak - 1)
    final_dmg = max(1, round(base_dmg * multiplier))
    return final_dmg, multiplier


def format_duel_hp_status(
    p1: discord.abc.User,
    p1_hp: int,
    p1_streak: int,
    p2: discord.abc.User,
    p2_hp: int,
    p2_streak: int,
    max_hp: int = 100,
) -> str:
    """格式化輸出雙人單挑當前剩餘血量與連勝狀態"""
    def _hp_bar(hp: int) -> str:
        clamped = max(0, min(max_hp, hp))
        filled = round((clamped / max_hp) * 10) if max_hp > 0 else 0
        return "🟥" * filled + "⬛" * (10 - filled)

    s1_tag = f"（🔥 {p1_streak} 連勝｜下題 x{1.2 ** p1_streak:.2f}）" if p1_streak > 0 else ""
    s2_tag = f"（🔥 {p2_streak} 連勝｜下題 x{1.2 ** p2_streak:.2f}）" if p2_streak > 0 else ""
    return (
        "⚔️ **當前雙方剩餘血量**：\n"
        f"• **{p1.display_name}**：`{max(0, p1_hp)} / {max_hp} HP` {_hp_bar(p1_hp)} {s1_tag}\n"
        f"• **{p2.display_name}**：`{max(0, p2_hp)} / {max_hp} HP` {_hp_bar(p2_hp)} {s2_tag}"
    )


async def start_guess_duel_session(
    channel,
    challenger: discord.abc.User,
    opponent: discord.abc.User,
    diff_val: str = "normal",
    pool_key: str = "ranked_loved",
    game_mode: str = "crop",
    initial_hp: int = 100,
    skip_confirm: bool = False,
):
    """1v1 血量制猜圖單挑模式（含挑戰確認 yes/y、雙人 skip 與雙人 next）"""
    channel_id = getattr(channel, "id", None)
    if not channel_id or (isinstance(channel, SlashChannelProxy) and not getattr(channel._interaction, "channel", None)):
        await channel.send("⚠️ 單挑猜圖需要即時讀取頻道訊息，請在**已邀請本機器人的伺服器頻道**中開啟。")
        return

    real_channel = channel._interaction.channel if isinstance(channel, SlashChannelProxy) else channel
    if real_channel is None:
        await channel.send("⚠️ 無法讀取目前頻道的聊天訊息，請在伺服器頻道啟動單挑。")
        return

    if challenger.id == opponent.id or opponent.bot:
        await channel.send("⚠️ 請 `@` 一位真實玩家作為你的單挑對手（不能指定自己或機器人）！")
        return

    if channel_id in GUESS_ACTIVE_CHANNELS:
        await channel.send("⚠️ 這個頻道已經有一場猜圖遊戲正在進行中！")
        return

    urls = load_guess_beatmap_urls(pool_key)
    if not urls:
        await channel.send(f"❌ 找不到題庫檔案 `{GUESS_POOLS.get(pool_key)}` 或題庫為空！")
        return

    if diff_val == "hard":
        crop_size, crop_mode, diff_name = (250, 250), "normal", "困難"
    elif diff_val == "extreme":
        crop_size, crop_mode, diff_name = (200, 200), "extreme", "極難"
    else:
        crop_size, crop_mode, diff_name = (500, 500), "normal", "普通"

    is_blur_mode = game_mode in ("blur", "blur_crop")
    is_blur_crop = (game_mode == "blur_crop")
    mode_label = (
        "🔥 地獄模式（局部裁切＋4階段漸進模糊）"
        if is_blur_crop
        else ("4階段漸進模糊（整張背景）" if is_blur_mode else "局部裁切")
    )
    pool_label = "Ranked + Loved" if pool_key == "ranked_loved" else "僅 Ranked"
    initial_hp = max(1, min(10000, int(initial_hp)))

    GUESS_ACTIVE_CHANNELS.add(channel_id)
    hp_map = {challenger.id: initial_hp, opponent.id: initial_hp}
    aborted_by_id: Optional[int] = None
    try:
        if not skip_confirm:
            # ==================== 階段 0：等待對手輸入 yes / y 接受挑戰 ====================
            await channel.send(
                f"⚔️ **【1v1 猜圖單挑戰帖】**\n"
                f"{challenger.mention} 向 {opponent.mention} 發起了猜圖單挑挑戰！\n"
                f"📌 **模式**：{mode_label}｜**難度**：{diff_name}｜**起始血量**：`{initial_hp} HP`｜**題庫**：{pool_label}\n"
                f"👉 請 {opponent.mention} 在 **60 秒內**輸入 `yes` 或 `y` 接受挑戰（輸入 `no` 或 `n` 拒絕）！"
            )

            def accept_check(msg: discord.Message):
                return (
                        msg.channel.id == real_channel.id
                        and msg.author.id == opponent.id
                        and msg.content.strip().lower() in ("yes", "y", "no", "n")
                )

            try:
                reply_msg = await dc_client.wait_for("message", check=accept_check, timeout=60.0)
                if reply_msg.content.strip().lower() in ("no", "n"):
                    await real_channel.send(f"❌ {opponent.mention} 拒絕了 {challenger.mention} 的單挑挑戰。")
                    return None
            except asyncio.TimeoutError:
                await real_channel.send(f"⏰ {opponent.mention} 超過 60 秒未回應，單挑挑戰已自動取消。")
                return None

        # ==================== 正式開始單挑對戰 ====================
        duel_ids = {challenger.id, opponent.id}
        hp_map = {challenger.id: initial_hp, opponent.id: initial_hp}
        streak_map = {challenger.id: 0, opponent.id: 0}
        user_map = {challenger.id: challenger, opponent.id: opponent}
        consecutive_timeouts = 0
        consecutive_skips = 0
        MAX_CONSECUTIVE_TIMEOUTS = 3

        dmg_rule_text = (
            "• **扣血規則（模糊模式）**：第 1 階段答對扣對手 **10 HP**，第 2～4 階段依序扣 **7 / 4 / 1 HP**。"
            if is_blur_mode
            else "• **扣血規則（局部裁切）**：5 秒內答對扣對手 **10 HP**，之後每過 5 秒少扣 **2 HP**（最低 **1 HP**）。"
        )
        await real_channel.send(
            f"🔥 **挑戰成立！osu!mania 1v1 猜圖單挑正式開始！**\n"
            f"👤 **{challenger.display_name}** VS **{opponent.display_name}**（雙方各 **{initial_hp} HP**）\n"
            f"{dmg_rule_text}\n"
            "• **連勝加成**：每連續答對一題，傷害額外乘以 **x1.2 倍**（換人答對、跳過或超時則連勝重置）。\n"
            "• 遊戲中僅單挑雙方可答題：`skip`" + (" 與 `next`" if is_blur_mode else "") + " 需雙方同意才執行，`stop` 可隨時結束，連續 3 題無人作答自動結束。"
        )

        while True:
            available_urls = urls.copy()
            target_url, set_id, info = None, None, None
            raw_img_bytes = None
            cropped_stream = None
            blur_stages: list[bytes] = []

            while available_urls:
                target_url = random.choice(available_urls)
                set_id = extract_guess_beatmapset_id(target_url)
                if not set_id:
                    available_urls.remove(target_url)
                    continue
                try:
                    info = await asyncio.to_thread(_get_guess_beatmap_info_sync, set_id)
                    raw_img_bytes = await asyncio.to_thread(_download_guess_image_sync, set_id)
                    if is_blur_mode:
                        blur_stages = await asyncio.to_thread(
                            _generate_blur_stages_sync, raw_img_bytes, diff_val, is_blur_crop
                        )
                    else:
                        cropped_stream = await asyncio.to_thread(
                            _crop_guess_image_sync, raw_img_bytes, crop_size=crop_size, mode=crop_mode
                        )
                    break
                except Exception:
                    available_urls.remove(target_url)

            if not info or not raw_img_bytes or (not is_blur_mode and not cropped_stream) or (is_blur_mode and not blur_stages):
                await real_channel.send("❌ 題目庫中的網址皆無法正常讀取背景圖片，單挑強制結束！")
                break

            def duel_check(msg: discord.Message):
                return msg.channel.id == real_channel.id and not msg.author.bot and msg.author.id in duel_ids

            # 每張新圖都會重新清空 skip 投票（模糊模式中也可跨階段累計本題的 skip 投票）
            skip_votes: set[int] = set()
            hint_votes: set[int] = set()
            hint_stage = 0
            continue_next_round = False

            # ==================== 單挑分支 A：4 階段漸進模糊模式 ====================
            if is_blur_mode:
                total_stages = len(blur_stages)
                stage_base_dmgs = [10, 7, 4, 1]
                round_resolved = False
                stage_mode_tag = "地獄局部模糊" if is_blur_crop else "模糊模式"

                for stage_idx, stage_bytes in enumerate(blur_stages):
                    stage_num = stage_idx + 1
                    base_dmg = stage_base_dmgs[stage_idx]
                    # 每一階段都重新刷新 next 雙人投票
                    next_votes: set[int] = set()

                    await real_channel.send(
                        f"**⚔️ [{diff_name}・{stage_mode_tag}｜第 {stage_num}/{total_stages} 階段]（基礎傷害 {base_dmg} HP｜限時 30 秒）**\n"
                        "*僅單挑雙方可答題，輸入 `next`（需雙方同意）進入下一階段，`skip`（需雙方同意）跳過，`stop` 結束對戰*",
                        file=discord.File(fp=io.BytesIO(stage_bytes), filename=f"duel_blur_{stage_num}.jpg"),
                    )

                    stage_end_time = asyncio.get_running_loop().time() + 30.0
                    advance_to_next_stage = False

                    while True:
                        remaining = stage_end_time - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            advance_to_next_stage = True
                            break

                        try:
                            msg = await dc_client.wait_for("message", check=duel_check, timeout=remaining)
                            user_guess = msg.content.strip()
                            user_guess_lower = user_guess.lower()

                            if user_guess_lower in ("!stop", "stop"):
                                hp_status = format_duel_hp_status(
                                    challenger, hp_map[challenger.id], streak_map[challenger.id],
                                    opponent, hp_map[opponent.id], streak_map[opponent.id],
                                    max_hp=initial_hp,
                                )
                                await real_channel.send(
                                    f"🛑 {msg.author.mention} **手動結束了單挑對戰！**\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n{hp_status}",
                                    file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                                )
                                round_resolved = True
                                aborted_by_id = msg.author.id
                                continue_next_round = False
                                break

                            if user_guess_lower in ("!skip", "skip"):
                                skip_votes.add(msg.author.id)
                                if len(skip_votes) < 2:
                                    await real_channel.send(
                                        f"⏭️ {msg.author.mention} **請求跳過本題（1/2）**，請對手也輸入 `skip` 以確認跳過！"
                                    )
                                    continue
                                consecutive_timeouts = 0
                                consecutive_skips += 1
                                streak_map[challenger.id] = 0
                                streak_map[opponent.id] = 0

                                skip_penalty_msg = ""
                                if consecutive_skips >= 2:
                                    deducted_users: list[str] = []
                                    if hp_map[challenger.id] > 1:
                                        hp_map[challenger.id] -= 1
                                        deducted_users.append(challenger.display_name)
                                    if hp_map[opponent.id] > 1:
                                        hp_map[opponent.id] -= 1
                                        deducted_users.append(opponent.display_name)

                                    if deducted_users:
                                        skip_penalty_msg = (
                                            f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：{'、'.join(deducted_users)} 各扣除 `1 HP`（最低保留 `1 HP`，不會同歸於盡）！**"
                                        )
                                    else:
                                        skip_penalty_msg = (
                                            f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：雙方皆已達 `1 HP` 保底，不再扣血！**"
                                        )

                                hp_status = format_duel_hp_status(
                                    challenger, hp_map[challenger.id], streak_map[challenger.id],
                                    opponent, hp_map[opponent.id], streak_map[opponent.id],
                                    max_hp=initial_hp,
                                )

                                ko_msg = ""
                                both_alive = (hp_map[challenger.id] > 0 and hp_map[opponent.id] > 0)
                                if not both_alive:
                                    if hp_map[challenger.id] <= 0 and hp_map[opponent.id] <= 0:
                                        ko_msg = "\n\n💀 **雙方同時因跳過懲罰血量歸零，對戰結束！**"
                                    elif hp_map[challenger.id] <= 0:
                                        ko_msg = f"\n\n🏆 **K.O.！{challenger.display_name} 因跳過懲罰血量歸零，{opponent.mention} 獲勝！**"
                                    else:
                                        ko_msg = f"\n\n🏆 **K.O.！{opponent.display_name} 因跳過懲罰血量歸零，{challenger.mention} 獲勝！**"

                                await real_channel.send(
                                    f"⏭️ **雙方皆同意跳過本題（2/2，雙方連勝已重置）！**{skip_penalty_msg}\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n{hp_status}{ko_msg}",
                                    file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                                )
                                round_resolved = True
                                continue_next_round = both_alive
                                break
                            if user_guess_lower in ("!hint", "hint", "!提示", "提示"):
                                if hint_stage >= 2:
                                    await real_channel.send("💡 本題的 2 階段提示都已經全部公開囉！")
                                    continue
                                hint_votes.add(msg.author.id)
                                if len(hint_votes) < 2:
                                    await real_channel.send(
                                        f"💡 {msg.author.mention} **請求公開第 {hint_stage + 1} 階段提示（1/2）**，請對手也輸入 `hint` 或 `提示` 以確認！"
                                    )
                                    continue
                                hint_votes.clear()
                                hint_stage += 1
                                await real_channel.send(build_guess_hint_text(info, hint_stage))
                                continue

                            if user_guess_lower in ("!next", "next"):
                                next_votes.add(msg.author.id)
                                if len(next_votes) < 2:
                                    await real_channel.send(
                                        f"⏩ {msg.author.mention} **請求進入下一階段（1/2）**，請對手也輸入 `next` 以確認！"
                                    )
                                    continue
                                advance_to_next_stage = True
                                break

                            if is_valid_guess_answer(user_guess, info):
                                consecutive_timeouts = 0
                                consecutive_skips = 0
                                attacker_id = msg.author.id
                                defender_id = opponent.id if attacker_id == challenger.id else challenger.id

                                streak_map[attacker_id] += 1
                                streak_map[defender_id] = 0
                                dmg, mult = calc_duel_damage(base_dmg, streak_map[attacker_id])
                                hp_map[defender_id] -= dmg
                                unlocked_title = add_guess_point(msg.author, {}, points=1)

                                mult_str = f"（🔥 {streak_map[attacker_id]} 連勝 x{mult:.2f}）" if streak_map[attacker_id] > 1 else ""
                                hp_status = format_duel_hp_status(
                                    challenger, hp_map[challenger.id], streak_map[challenger.id],
                                    opponent, hp_map[opponent.id], streak_map[opponent.id],
                                    max_hp=initial_hp,
                                )
                                ko_banner = f"\n\n🏆 **K.O.！{user_map[defender_id].display_name} 血量歸零，恭喜 {msg.author.mention} 贏得單挑勝利！**" if hp_map[defender_id] <= 0 else ""

                                await real_channel.send(
                                    f"💥 {msg.author.mention} **在第 {stage_num} 階段搶答成功！對 {user_map[defender_id].display_name} 造成 `{dmg}` 點傷害{mult_str}！**\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n{hp_status}{ko_banner}",
                                    file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                                )
                                await notify_pp_title_unlocked(real_channel, msg.author, unlocked_title)
                                round_resolved = True
                                continue_next_round = (hp_map[defender_id] > 0)
                                break

                        except asyncio.TimeoutError:
                            advance_to_next_stage = True
                            break

                    if round_resolved:
                        break
                    if advance_to_next_stage and stage_num < total_stages:
                        continue

                if not round_resolved:
                    consecutive_timeouts += 1
                    consecutive_skips = 0
                    streak_map[challenger.id] = 0
                    streak_map[opponent.id] = 0
                    hp_status = format_duel_hp_status(
                        challenger, hp_map[challenger.id], streak_map[challenger.id],
                        opponent, hp_map[opponent.id], streak_map[opponent.id],
                        max_hp=initial_hp,
                    )
                    if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                        await real_channel.send(
                            f"**⏰ 4 個階段皆無人答對！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，單挑自動結束。**\n"
                            f"**正確答案：** {info['display_title']}\n"
                            f"**網址：** {target_url}\n\n{hp_status}",
                            file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                        )
                        continue_next_round = False
                    else:
                        await real_channel.send(
                            f"**⏰ 4 個階段皆無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                            f"**正確答案：** {info['display_title']}\n"
                            f"**網址：** {target_url}\n\n{hp_status}",
                            file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                        )
                        continue_next_round = True

            # ==================== 單挑分支 B：一般局部裁切模式 ====================
            else:
                await real_channel.send(
                    f"**⚔️ [{diff_name}難度｜1v1 局部猜圖] 搶答開始！（5 秒內 10 HP，每過 5 秒 -2 HP，最低 1 HP）**\n"
                    "*僅單挑雙方可答題，輸入 `skip`（需雙方同意）跳過，輸入 `stop` 結束對戰，輸入 `hint` 獲得提示*",
                    file=discord.File(fp=cropped_stream, filename="duel_crop.jpg"),
                )

                round_start_time = asyncio.get_running_loop().time()
                end_time = round_start_time + 90.0

                while True:
                    remaining_time = end_time - asyncio.get_running_loop().time()
                    if remaining_time <= 0:
                        consecutive_timeouts += 1
                        consecutive_skips = 0
                        streak_map[challenger.id] = 0
                        streak_map[opponent.id] = 0
                        hp_status = format_duel_hp_status(
                            challenger, hp_map[challenger.id], streak_map[challenger.id],
                            opponent, hp_map[opponent.id], streak_map[opponent.id],
                            max_hp=initial_hp,
                        )
                        if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                            await real_channel.send(
                                f"**⏰ 時間到！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，單挑自動結束。**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = False
                        else:
                            await real_channel.send(
                                f"**⏰ 時間到！無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = True
                        break

                    try:
                        msg = await dc_client.wait_for("message", check=duel_check, timeout=remaining_time)
                        user_guess = msg.content.strip()
                        user_guess_lower = user_guess.lower()

                        if user_guess_lower in ("!stop", "stop"):
                            hp_status = format_duel_hp_status(
                                challenger, hp_map[challenger.id], streak_map[challenger.id],
                                opponent, hp_map[opponent.id], streak_map[opponent.id],
                                max_hp=initial_hp,
                            )
                            await real_channel.send(
                                f"🛑 {msg.author.mention} **手動結束了單挑對戰！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            aborted_by_id = msg.author.id
                            continue_next_round = False
                            break

                        if user_guess_lower in ("!skip", "skip"):
                            skip_votes.add(msg.author.id)
                            if len(skip_votes) < 2:
                                await real_channel.send(
                                    f"⏭️ {msg.author.mention} **請求跳過本題（1/2）**，請對手也輸入 `skip` 以確認跳過！"
                                )
                                continue
                            consecutive_timeouts = 0
                            consecutive_skips += 1
                            streak_map[challenger.id] = 0
                            streak_map[opponent.id] = 0

                            skip_penalty_msg = ""
                            if consecutive_skips >= 2:
                                deducted_users: list[str] = []
                                if hp_map[challenger.id] > 1:
                                    hp_map[challenger.id] -= 1
                                    deducted_users.append(challenger.display_name)
                                if hp_map[opponent.id] > 1:
                                    hp_map[opponent.id] -= 1
                                    deducted_users.append(opponent.display_name)

                                if deducted_users:
                                    skip_penalty_msg = (
                                        f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：{'、'.join(deducted_users)} 各扣除 `1 HP`（最低保留 `1 HP`，不會同歸於盡）！**"
                                    )
                                else:
                                    skip_penalty_msg = (
                                        f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：雙方皆已達 `1 HP` 保底，不再扣血！**"
                                    )

                            hp_status = format_duel_hp_status(
                                challenger, hp_map[challenger.id], streak_map[challenger.id],
                                opponent, hp_map[opponent.id], streak_map[opponent.id],
                                max_hp=initial_hp,
                            )

                            ko_msg = ""
                            both_alive = (hp_map[challenger.id] > 0 and hp_map[opponent.id] > 0)
                            if not both_alive:
                                if hp_map[challenger.id] <= 0 and hp_map[opponent.id] <= 0:
                                    ko_msg = "\n\n💀 **雙方同時因跳過懲罰血量歸零，對戰結束！**"
                                elif hp_map[challenger.id] <= 0:
                                    ko_msg = f"\n\n🏆 **K.O.！{challenger.display_name} 因跳過懲罰血量歸零，{opponent.mention} 獲勝！**"
                                else:
                                    ko_msg = f"\n\n🏆 **K.O.！{opponent.display_name} 因跳過懲罰血量歸零，{challenger.mention} 獲勝！**"

                            await real_channel.send(
                                f"⏭️ **雙方皆同意跳過本題（2/2，雙方連勝已重置）！**{skip_penalty_msg}\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}{ko_msg}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = both_alive
                            break
                        if user_guess_lower in ("!hint", "hint", "!提示", "提示"):
                            if hint_stage >= 2:
                                await real_channel.send("💡 本題的 2 階段提示都已經全部公開囉！")
                                continue
                            hint_votes.add(msg.author.id)
                            if len(hint_votes) < 2:
                                await real_channel.send(
                                    f"💡 {msg.author.mention} **請求公開第 {hint_stage + 1} 階段提示（1/2）**，請對手也輸入 `hint` 或 `提示` 以確認！"
                                )
                                continue
                            hint_votes.clear()
                            hint_stage += 1
                            await real_channel.send(build_guess_hint_text(info, hint_stage))
                            continue

                        if is_valid_guess_answer(user_guess, info):
                            consecutive_timeouts = 0
                            consecutive_skips = 0
                            elapsed = max(0.0, asyncio.get_running_loop().time() - round_start_time)
                            base_dmg = max(1, 10 - int(elapsed // 5) * 2)

                            attacker_id = msg.author.id
                            defender_id = opponent.id if attacker_id == challenger.id else challenger.id

                            streak_map[attacker_id] += 1
                            streak_map[defender_id] = 0
                            dmg, mult = calc_duel_damage(base_dmg, streak_map[attacker_id])
                            hp_map[defender_id] -= dmg
                            unlocked_title = add_guess_point(msg.author, {}, points=1)

                            mult_str = f"（🔥 {streak_map[attacker_id]} 連勝 x{mult:.2f}）" if streak_map[attacker_id] > 1 else ""
                            hp_status = format_duel_hp_status(
                                challenger, hp_map[challenger.id], streak_map[challenger.id],
                                opponent, hp_map[opponent.id], streak_map[opponent.id],
                                max_hp=initial_hp,
                            )
                            ko_banner = f"\n\n🏆 **K.O.！{user_map[defender_id].display_name} 血量歸零，恭喜 {msg.author.mention} 贏得單挑勝利！**" if hp_map[defender_id] <= 0 else ""

                            await real_channel.send(
                                f"💥 {msg.author.mention} **耗時 `{elapsed:.1f}s` 搶答成功！對 {user_map[defender_id].display_name} 造成 `{dmg}` 點傷害（基礎 {base_dmg} HP）{mult_str}！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}{ko_banner}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = (hp_map[defender_id] > 0)
                            break

                    except asyncio.TimeoutError:
                        consecutive_timeouts += 1
                        consecutive_skips = 0
                        streak_map[challenger.id] = 0
                        streak_map[opponent.id] = 0
                        hp_status = format_duel_hp_status(
                            challenger, hp_map[challenger.id], streak_map[challenger.id],
                            opponent, hp_map[opponent.id], streak_map[opponent.id],
                            max_hp=initial_hp,
                        )
                        if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                            await real_channel.send(
                                f"**⏰ 時間到！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，單挑自動結束。**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = False
                        else:
                            await real_channel.send(
                                f"**⏰ 時間到！無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}",
                                file=discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"),
                            )
                            continue_next_round = True
                        break

            if not continue_next_round:
                break
            await asyncio.sleep(2)
    finally:
        GUESS_ACTIVE_CHANNELS.discard(channel_id)

    if aborted_by_id == challenger.id:
        return opponent
    if aborted_by_id == opponent.id:
        return challenger
    if hp_map[challenger.id] > hp_map[opponent.id]:
        return challenger
    if hp_map[opponent.id] > hp_map[challenger.id]:
        return opponent
    return random.choice([challenger, opponent])

@tree.command(name="guess", description="開始 osu!mania 背景猜圖遊戲（支援多人模式與 1v1 血量單挑）")
@app_commands.describe(
    difficulty="選擇難度（預設普通）",
    mode="選擇玩法模式（預設局部裁切）",
    pool="選擇題庫範圍（預設 Ranked + Loved）",
    opponent="指定單挑對手（選填，選擇後開啟 1v1 血量單挑對戰）",
    hp="單挑起始血量（選填，預設 100 HP，範圍 1~10000）",
)
@app_commands.choices(
    difficulty=[
        app_commands.Choice(name="普通", value="normal"),
        app_commands.Choice(name="困難", value="hard"),
        app_commands.Choice(name="極難", value="extreme"),
    ],
    mode=[
        app_commands.Choice(name="局部裁切模式", value="crop"),
        app_commands.Choice(name="4階段漸進模糊（整張背景）", value="blur"),
        app_commands.Choice(name="🔥 地獄模式（局部裁切＋4階段模糊）", value="blur_crop"),
    ],
    pool=[
        app_commands.Choice(name="Ranked + Loved 全曲庫", value="ranked_loved"),
        app_commands.Choice(name="僅 Ranked 曲庫", value="ranked"),
    ],
)
async def slash_guess_game(
    interaction: discord.Interaction,
    difficulty: Optional[app_commands.Choice[str]] = None,
    mode: Optional[app_commands.Choice[str]] = None,
    pool: Optional[app_commands.Choice[str]] = None,
    opponent: Optional[discord.User] = None,
    hp: Optional[app_commands.Range[int, 1, 10000]] = None,
):
    await interaction.response.defer()
    diff_val = difficulty.value if difficulty else "normal"
    mode_val = mode.value if mode else "crop"
    pool_val = pool.value if pool else "ranked_loved"
    init_hp = hp if hp is not None else 100
    proxy_channel = SlashChannelProxy(interaction)
    if opponent is not None:
        await start_guess_duel_session(
            proxy_channel, challenger=interaction.user, opponent=opponent,
            diff_val=diff_val, pool_key=pool_val, game_mode=mode_val, initial_hp=init_hp
        )
    else:
        await start_guess_game_session(
            proxy_channel, diff_val=diff_val, pool_key=pool_val, game_mode=mode_val
        )


@tree.command(name="猜圖排名", description="查看 osu!mania 猜圖遊戲跨輪次總積分排行榜")
async def slash_guess_leaderboard(interaction: discord.Interaction):
    await interaction.response.defer()
    await interaction.followup.send(format_total_leaderboard())


@tree.command(name="pp", description="查詢自己或指定玩家的模擬打圖總 PP 與段位稱號")
@app_commands.describe(user="要查詢的玩家（選填，留空則查詢自己）")
async def slash_check_pp(interaction: discord.Interaction, user: Optional[discord.User] = None):
    target = user or interaction.user
    prof = ts.get_user_profile(target.id, target.display_name)
    w_pp = ts.calc_weighted_pp(prof["scores"])
    shown = ts.format_player_name_with_dan(target.id, target.display_name)
    await interaction.response.send_message(
        f"🏆 **{shown}**\n• **模擬總 PP（加權）**：`{w_pp:,.2f}` pp（已打 `{len(prof['scores'])}` 張 Ranked 4K 圖）"
    )

@tree.command(name="pp排行", description="查看全服模擬打圖 PP 排行榜")
async def slash_pp_leaderboard(interaction: discord.Interaction):
    await interaction.response.send_message(ts.format_sim_pp_leaderboard())

@tree.command(name="填空", description="隨機抽出一則經典複製文並挖空詞彙讓大家猜（純娛樂不計分）")
async def slash_copy_fill_blank(interaction: discord.Interaction):
    await interaction.response.defer()
    proxy_channel = SlashChannelProxy(interaction)
    await start_copy_fill_blank_session(proxy_channel)

@tree.command(name="填空排名", description="查看經典複製文填空跨輪次總積分排行榜")
async def slash_fill_blank_leaderboard(interaction: discord.Interaction):
    await interaction.response.defer()
    await interaction.followup.send(format_total_leaderboard(category="fill_blank"))

# ================= osu! 聽預覽猜歌遊戲模組（支援一般 & 進階4階段、多人搶答 & 1v1 血量單挑） =================

def _resolve_ffmpeg_bin() -> str:
    """自動尋找系統 ffmpeg 或 imageio_ffmpeg 內建執行檔"""
    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return sys_ffmpeg
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def _download_guess_audio_sync(beatmapset_id: str) -> bytes:
    """從 osu! 官方伺服器下載 10 秒高潮預覽 MP3"""
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    url = f"https://b.ppy.sh/preview/{beatmapset_id}.mp3"
    res = requests.get(url, headers=headers, timeout=10)
    if res.status_code == 200 and len(res.content) > 1000:
        return res.content
    raise RuntimeError(f"無法取得圖譜 {beatmapset_id} 的預覽音訊（HTTP {res.status_code}）")

def _build_song_answer_files(raw_img_bytes: Optional[bytes], audio_bytes: Optional[bytes]) -> list[discord.File]:
    """建立猜歌公布答案時的附件清單（原速音檔 + 背景圖片）"""
    files: list[discord.File] = []
    if audio_bytes:
        files.append(discord.File(fp=io.BytesIO(audio_bytes), filename="answer_original.mp3"))
    if raw_img_bytes:
        files.append(discord.File(fp=io.BytesIO(raw_img_bytes), filename="full.jpg"))
    return files

def _generate_song_stages_sync(audio_bytes: bytes, song_mode: str = "advanced") -> list[tuple[str, bytes]]:
    """
    生成猜歌 4 階段音訊：
    - song_mode == "advanced"（進階模式）：原速倒放 -> 2.0x高音調 -> 0.75x低音調 -> 1.0x原速
    - song_mode == "timed"（限時片段模式）：0.5秒 -> 1.0秒 -> 5.0秒 -> 全部(10秒原速)
    - song_mode == "hell"（地獄混搭模式）：0.5秒倒放 -> 1.0秒 2.0x高音調 -> 5.0秒 0.75x低音調 -> 全部 1.0x原速
    """
    ffmpeg_bin = _resolve_ffmpeg_bin()
    job_tag = f"song_{song_mode}_{int(time.time() * 1000)}_{random.randint(1000, 9999)}"
    src_path = os.path.join(TEMP_DIR, f"{job_tag}_src.mp3")

    temp_files = [src_path]
    try:
        with open(src_path, "wb") as f:
            f.write(audio_bytes)

        stages: list[tuple[str, bytes]] = []

        if song_mode == "hell":
            hell_specs = [
                ("第 1 階段｜💀 0.5秒 原速倒放", 0.5, "areverse", f"{job_tag}_h1_05rev.mp3"),
                ("第 2 階段｜💀 1.0秒 2.0x高音調", 1.0, "asetrate=44100*2.0,aresample=44100", f"{job_tag}_h2_10_2x.mp3"),
                ("第 3 階段｜💀 5.0秒 0.75x低音調", 5.0, "asetrate=44100*0.75,aresample=44100", f"{job_tag}_h3_50_075x.mp3"),
            ]
            for label, duration, afilter, out_name in hell_specs:
                out_path = os.path.join(TEMP_DIR, out_name)
                temp_files.append(out_path)
                cmd = [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", src_path,
                    "-t", str(duration),
                    "-af", afilter,
                    "-ar", "44100",
                    "-b:a", "128k",
                    out_path,
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
                if proc.returncode != 0 or not os.path.exists(out_path):
                    raise RuntimeError(f"ffmpeg 轉檔失敗 ({label}): {proc.stderr[:200]}")
                with open(out_path, "rb") as f:
                    stages.append((label, f.read()))

            stages.append(("第 4 階段｜完整原速預覽（全部）", audio_bytes))
            return stages

        if song_mode == "timed":
            timed_specs = [
                ("第 1 階段｜極限 0.5 秒片段", 0.5, f"{job_tag}_t1_05s.mp3"),
                ("第 2 階段｜短促 1.0 秒片段", 1.0, f"{job_tag}_t2_10s.mp3"),
                ("第 3 階段｜精華 5.0 秒片段", 5.0, f"{job_tag}_t3_50s.mp3"),
            ]
            for label, duration, out_name in timed_specs:
                out_path = os.path.join(TEMP_DIR, out_name)
                temp_files.append(out_path)
                cmd = [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", src_path,
                    "-t", str(duration),
                    "-ar", "44100",
                    "-b:a", "128k",
                    out_path,
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
                if proc.returncode != 0 or not os.path.exists(out_path):
                    raise RuntimeError(f"ffmpeg 裁切失敗 ({label}): {proc.stderr[:200]}")
                with open(out_path, "rb") as f:
                    stages.append((label, f.read()))

            stages.append(("第 4 階段｜完整原速預覽（全部）", audio_bytes))
            return stages

        # 預設：advanced 進階變速倒放模式
        stage_specs = [
            ("第 1 階段｜原速倒放", "areverse", f"{job_tag}_s1_rev.mp3"),
            ("第 2 階段｜2.0x 倍速（高音調）", "asetrate=44100*2.0,aresample=44100", f"{job_tag}_s2_2x.mp3"),
            ("第 3 階段｜0.75x 慢速（低音調）", "asetrate=44100*0.75,aresample=44100", f"{job_tag}_s3_075x.mp3"),
        ]
        for label, afilter, out_name in stage_specs:
            out_path = os.path.join(TEMP_DIR, out_name)
            temp_files.append(out_path)
            cmd = [
                ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                "-i", src_path,
                "-af", afilter,
                "-ar", "44100",
                "-b:a", "128k",
                out_path,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
            if proc.returncode != 0 or not os.path.exists(out_path):
                raise RuntimeError(f"ffmpeg 轉檔失敗 ({label}): {proc.stderr[:200]}")
            with open(out_path, "rb") as f:
                stages.append((label, f.read()))

        stages.append(("第 4 階段｜1.0x 原速", audio_bytes))
        return stages
    finally:
        for p in temp_files:
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


async def start_song_guess_session(
    channel,
    pool_key: str = "ranked_loved",
    song_mode: str = "normal",
):
    """多人自由聽預覽猜歌模式（支援標準、進階變速倒放、限時片段 4 階段）"""
    channel_id = getattr(channel, "id", None)
    if not channel_id or (isinstance(channel, SlashChannelProxy) and not getattr(channel._interaction, "channel", None)):
        await channel.send("⚠️ 猜歌遊戲需要即時讀取頻道聊天訊息，請在**已邀請本機器人的伺服器頻道**或**機器人私訊**中遊玩。")
        return

    real_channel = channel._interaction.channel if isinstance(channel, SlashChannelProxy) else channel
    if real_channel is None:
        await channel.send("⚠️ 無法讀取目前頻道的聊天訊息，請在伺服器頻道啟動 `/猜歌`。")
        return

    if channel_id in GUESS_ACTIVE_CHANNELS:
        await channel.send("⚠️ 這個頻道已經有一場猜圖或猜歌遊戲正在進行中！")
        return

    urls = load_guess_beatmap_urls(pool_key)
    if not urls:
        await channel.send(f"❌ 找不到題庫檔案 `{GUESS_POOLS.get(pool_key)}` 或題庫為空！")
        return

    is_staged_mode = song_mode in ("advanced", "timed", "hell")
    pool_label = "Ranked + Loved" if pool_key == "ranked_loved" else "僅 Ranked"
    if song_mode == "hell":
        mode_label = "💀 地獄混搭 4 階段（0.5s倒放 → 1s 2x高音 → 5s 0.75x低音 → 全部原速）"
    elif song_mode == "timed":
        mode_label = "⏱️ 限時片段 4 階段（0.5秒 → 1秒 → 5秒 → 全部）"
    elif song_mode == "advanced":
        mode_label = "🔥 進階 4 階段（倒放 → 2x高音調 → 0.75x低音調 → 原速）"
    else:
        mode_label = "標準預覽"
    GUESS_ACTIVE_CHANNELS.add(channel_id)

    session_scores: dict[int, dict] = {}
    consecutive_timeouts = 0
    MAX_CONSECUTIVE_TIMEOUTS = 3

    try:
        if is_staged_mode:
            s1_pts_label = "+5 分" if song_mode == "hell" else "+2 分"
            if song_mode == "hell":
                stage_desc = "`0.5s 倒放` → `1.0s 2x高音` → `5.0s 0.75x低音` → `完整原速`"
            elif song_mode == "timed":
                stage_desc = "`0.5 秒` → `1.0 秒` → `5.0 秒` → `完整全部`"
            else:
                stage_desc = "`倒放` → `2.0x 高音調` → `0.75x 低音調` → `1.0x 原速`"
            await channel.send(
                f"🎵 **【osu!mania 聽預覽猜歌開始｜模式：{mode_label}｜題庫：{pool_label}】**\n"
                f"• 每題分為 **4 個音訊階段**（每階段 **30 秒**）：{stage_desc}，超時或輸入 `next` 進入下一階段。\n"
                f"• **第 1 階段答對獲得 {s1_pts_label}**，第 2～4 階段答對獲得 **+1 分**（總分同步累計至 `!猜歌排名`）。\n"
                "• 輸入 `hint` 獲得提示、`skip` 跳過本題、`stop` 結束遊戲；**連續 3 題無人作答自動結束**！"
            )
        else:
            await channel.send(
                f"🎵 **【osu!mania 聽預覽猜歌遊戲開始｜題庫：{pool_label}】**\n"
                "• 每題播放 **10 秒高潮試聽片段**，限時 **60 秒**，答對獲得 **+1 分**（總分同步累計至 `!猜歌排名`）。\n"
                "• 輸入 `hint` 獲得提示、`skip` 跳過本題、`stop` 手動結束遊戲；**連續 3 題無人作答將自動結束遊戲**！"
            )

        while True:
            available_urls = urls.copy()
            target_url, set_id, info = None, None, None
            audio_bytes = None
            raw_img_bytes = None
            song_stages: list[tuple[str, bytes]] = []

            while available_urls:
                target_url = random.choice(available_urls)
                set_id = extract_guess_beatmapset_id(target_url)
                if not set_id:
                    available_urls.remove(target_url)
                    continue
                try:
                    info = await asyncio.to_thread(_get_guess_beatmap_info_sync, set_id)
                    audio_bytes = await asyncio.to_thread(_download_guess_audio_sync, set_id)
                    if is_staged_mode:
                        song_stages = await asyncio.to_thread(_generate_song_stages_sync, audio_bytes, song_mode)
                    try:
                        raw_img_bytes = await asyncio.to_thread(_download_guess_image_sync, set_id)
                    except Exception:
                        raw_img_bytes = None
                    break
                except Exception as e:
                    print(f"[Bridge] 猜歌題目載入失敗 ({set_id}): {e}", flush=True)
                    available_urls.remove(target_url)

            if not info or not audio_bytes or (is_staged_mode and not song_stages):
                await real_channel.send("❌ 題目庫中的網址或音訊處理失敗，遊戲結束！（若使用進階或限時模式請確認已安裝 `ffmpeg` 或 `imageio-ffmpeg`）")
                break

            def check(msg: discord.Message):
                return msg.channel.id == real_channel.id and not msg.author.bot

            continue_next_round = False
            hint_stage = 0

            # ==================== 分支 A：4 階段猜歌模式（進階變速倒放 / 限時片段） ====================
            if is_staged_mode:
                total_stages = len(song_stages)
                round_resolved = False

                for stage_idx, (stage_label, stage_audio) in enumerate(song_stages):
                    stage_num = stage_idx + 1
                    s1_pts = 5 if song_mode == "hell" else 2
                    bonus_hint = f"（本階段答對 **+{s1_pts} 分**！）" if stage_num == 1 else "（本階段答對 +1 分）"
                    await real_channel.send(
                        f"🎧 **[{stage_label}（{stage_num}/{total_stages}）] 猜猜這是哪一首歌？{bonus_hint}**\n"
                        "*限時 30 秒，直接輸入歌名猜題，輸入 `next` 進入下一階段，`hint` 獲得提示，`skip` 跳過，`stop` 結束*",
                        file=discord.File(fp=io.BytesIO(stage_audio), filename=f"song_stage_{stage_num}.mp3"),
                    )

                    stage_end_time = asyncio.get_running_loop().time() + 30.0
                    advance_to_next_stage = False

                    while True:
                        remaining = stage_end_time - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            advance_to_next_stage = True
                            break

                        try:
                            msg = await dc_client.wait_for("message", check=check, timeout=remaining)
                            user_guess = msg.content.strip()
                            user_guess_lower = user_guess.lower()

                            if user_guess_lower in ("!stop", "stop"):
                                await real_channel.send(
                                    f"🛑 {msg.author.mention} **手動結束了猜歌遊戲！**\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n"
                                    f"{format_session_leaderboard(session_scores, is_final=True)}",
                                    files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                                )
                                round_resolved = True
                                continue_next_round = False
                                break

                            if user_guess_lower in ("!skip", "skip"):
                                consecutive_timeouts = 0
                                await real_channel.send(
                                    f"⏭️ {msg.author.mention} **選擇了跳過！**\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n"
                                    f"{format_session_leaderboard(session_scores, is_final=False)}",
                                    files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                                )
                                round_resolved = True
                                continue_next_round = True
                                break

                            if user_guess_lower in ("!hint", "hint", "!提示", "提示"):
                                if hint_stage >= 2:
                                    await real_channel.send("💡 本題的 2 階段提示都已經全部公開囉！")
                                else:
                                    hint_stage += 1
                                    await real_channel.send(build_guess_hint_text(info, hint_stage))
                                continue

                            if user_guess_lower in ("!next", "next"):
                                advance_to_next_stage = True
                                break

                            if is_valid_guess_answer(user_guess, info):
                                consecutive_timeouts = 0
                                s1_pts = 5 if song_mode == "hell" else 2
                                earned_pts = s1_pts if stage_num == 1 else 1
                                unlocked_title = add_guess_point(msg.author, session_scores, points=earned_pts, category="song")
                                bonus_text = f"🔥 神耳！第 1 階段（{stage_label}）直接猜中（**+{s1_pts} 分**）！" if stage_num == 1 else f"在「{stage_label}」答對了！（**+1 分**）"
                                await real_channel.send(
                                    f"🎉 恭喜 {msg.author.mention} **{bonus_text}**\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n"
                                    f"{format_session_leaderboard(session_scores, is_final=False)}",
                                    files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                                )
                                await notify_pp_title_unlocked(real_channel, msg.author, unlocked_title)
                                round_resolved = True
                                continue_next_round = True
                                break

                        except asyncio.TimeoutError:
                            advance_to_next_stage = True
                            break

                    if round_resolved:
                        break
                    if advance_to_next_stage and stage_num < total_stages:
                        continue

                if not round_resolved:
                    consecutive_timeouts += 1
                    if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                        await real_channel.send(
                            f"**⏰ 4 個階段皆無人答對！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，遊戲自動結束。**\n"
                            f"**正確答案：** {info['display_title']}\n"
                            f"**網址：** {target_url}\n\n"
                            f"{format_session_leaderboard(session_scores, is_final=True)}",
                            files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                        )
                        continue_next_round = False
                    else:
                        await real_channel.send(
                            f"**⏰ 4 個階段皆無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                            f"**正確答案：** {info['display_title']}\n"
                            f"**網址：** {target_url}\n\n"
                            f"{format_session_leaderboard(session_scores, is_final=False)}",
                            files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                        )
                        continue_next_round = True

            # ==================== 分支 B：一般預覽猜歌模式（限時 60 秒） ====================
            else:
                await real_channel.send(
                    "🎧 **點擊下方播放器聆聽前奏／副歌，猜猜這是哪一首歌？（限時 60 秒）**\n"
                    "*直接輸入歌名猜題（支援英文與原語言），輸入 `hint` 獲得提示，輸入 `skip` 跳過，輸入 `stop` 結束*",
                    file=discord.File(fp=io.BytesIO(audio_bytes), filename="preview.mp3"),
                )

                end_time = asyncio.get_running_loop().time() + 60.0

                while True:
                    remaining_time = end_time - asyncio.get_running_loop().time()
                    if remaining_time <= 0:
                        consecutive_timeouts += 1
                        if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                            await real_channel.send(
                                f"**⏰ 時間到！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，遊戲自動結束。**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=True)}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            continue_next_round = False
                        else:
                            await real_channel.send(
                                f"**⏰ 時間到！無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=False)}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            continue_next_round = True
                        break

                    try:
                        msg = await dc_client.wait_for("message", check=check, timeout=remaining_time)
                        user_guess = msg.content.strip()
                        user_guess_lower = user_guess.lower()

                        if user_guess_lower in ("!stop", "stop"):
                            await real_channel.send(
                                f"🛑 {msg.author.mention} **手動結束了猜歌遊戲！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=True)}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            continue_next_round = False
                            break

                        if user_guess_lower in ("!skip", "skip"):
                            consecutive_timeouts = 0
                            await real_channel.send(
                                f"⏭️ {msg.author.mention} **選擇了跳過！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=False)}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            continue_next_round = True
                            break

                        if user_guess_lower in ("!hint", "hint", "!提示", "提示"):
                            if hint_stage >= 2:
                                await real_channel.send("💡 本題的 2 階段提示都已經全部公開囉！")
                            else:
                                hint_stage += 1
                                await real_channel.send(build_guess_hint_text(info, hint_stage))
                            continue

                        if is_valid_guess_answer(user_guess, info):
                            consecutive_timeouts = 0
                            unlocked_title = add_guess_point(msg.author, session_scores, points=1, category="song")
                            await real_channel.send(
                                f"🎉 恭喜 {msg.author.mention} **聽出歌名答對了！（+1 分）**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=False)}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            await notify_pp_title_unlocked(real_channel, msg.author, unlocked_title)
                            continue_next_round = True
                            break

                    except asyncio.TimeoutError:
                        consecutive_timeouts += 1
                        if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                            await real_channel.send(
                                f"**⏰ 時間到！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，遊戲自動結束。**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=True)}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            continue_next_round = False
                        else:
                            await real_channel.send(
                                f"**⏰ 時間到！無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n"
                                f"{format_session_leaderboard(session_scores, is_final=False)}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            continue_next_round = True
                        break

            if not continue_next_round:
                break
            await asyncio.sleep(2)
    finally:
        GUESS_ACTIVE_CHANNELS.discard(channel_id)


async def start_song_duel_session(
    channel,
    challenger: discord.abc.User,
    opponent: discord.abc.User,
    pool_key: str = "ranked_loved",
    initial_hp: int = 100,
    song_mode: str = "normal",
    skip_confirm: bool = False,
):
    """1v1 血量制聽預覽猜歌單挑模式（支援標準、進階變速倒放、限時片段 4 階段 10/7/4/1 HP 扣血）"""
    channel_id = getattr(channel, "id", None)
    if not channel_id or (isinstance(channel, SlashChannelProxy) and not getattr(channel._interaction, "channel", None)):
        await channel.send("⚠️ 單挑猜歌需要即時讀取頻道訊息，請在**已邀請本機器人的伺服器頻道**中開啟。")
        return

    real_channel = channel._interaction.channel if isinstance(channel, SlashChannelProxy) else channel
    if real_channel is None:
        await channel.send("⚠️ 無法讀取目前頻道的聊天訊息，請在伺服器頻道啟動單挑。")
        return

    if challenger.id == opponent.id or opponent.bot:
        await channel.send("⚠️ 請 `@` 一位真實玩家作為你的單挑對手（不能指定自己或機器人）！")
        return

    if channel_id in GUESS_ACTIVE_CHANNELS:
        await channel.send("⚠️ 這個頻道已經有一場猜圖或猜歌遊戲正在進行中！")
        return

    urls = load_guess_beatmap_urls(pool_key)
    if not urls:
        await channel.send(f"❌ 找不到題庫檔案 `{GUESS_POOLS.get(pool_key)}` 或題庫為空！")
        return

    is_staged_mode = song_mode in ("advanced", "timed", "hell")
    pool_label = "Ranked + Loved" if pool_key == "ranked_loved" else "僅 Ranked"
    if song_mode == "hell":
        mode_label = "💀 地獄混搭 4 階段（0.5s倒放 → 1s 2x高音 → 5s 0.75x低音 → 全部原速）"
    elif song_mode == "timed":
        mode_label = "⏱️ 限時片段 4 階段（0.5秒 → 1秒 → 5秒 → 全部）"
    elif song_mode == "advanced":
        mode_label = "🔥 進階 4 階段（倒放 → 2x高音調 → 0.75x低音調 → 原速）"
    else:
        mode_label = "標準預覽"
    initial_hp = max(1, min(10000, int(initial_hp)))

    GUESS_ACTIVE_CHANNELS.add(channel_id)
    hp_map = {challenger.id: initial_hp, opponent.id: initial_hp}
    aborted_by_id: Optional[int] = None
    try:
        if not skip_confirm:
            await channel.send(
                f"🎵⚔️ **【1v1 聽預覽猜歌單挑戰帖】**\n"
                f"{challenger.mention} 向 {opponent.mention} 發起了猜歌單挑挑戰！\n"
                f"📌 **模式**：{mode_label}｜**起始血量**：`{initial_hp} HP`｜**題庫**：{pool_label}\n"
                f"👉 請 {opponent.mention} 在 **60 秒內**輸入 `yes` 或 `y` 接受挑戰（輸入 `no` 或 `n` 拒絕）！"
            )

            def accept_check(msg: discord.Message):
                return (
                    msg.channel.id == real_channel.id
                    and msg.author.id == opponent.id
                    and msg.content.strip().lower() in ("yes", "y", "no", "n")
                )

            try:
                reply_msg = await dc_client.wait_for("message", check=accept_check, timeout=60.0)
                if reply_msg.content.strip().lower() in ("no", "n"):
                    await real_channel.send(f"❌ {opponent.mention} 拒絕了 {challenger.mention} 的猜歌單挑挑戰。")
                    return None
            except asyncio.TimeoutError:
                await real_channel.send(f"⏰ {opponent.mention} 超過 60 秒未回應，猜歌單挑挑戰已自動取消。")
                return None

        duel_ids = {challenger.id, opponent.id}
        hp_map = {challenger.id: initial_hp, opponent.id: initial_hp}
        streak_map = {challenger.id: 0, opponent.id: 0}
        user_map = {challenger.id: challenger, opponent.id: opponent}
        consecutive_timeouts = 0
        consecutive_skips = 0
        MAX_CONSECUTIVE_TIMEOUTS = 3

        dmg_rule_text = (
            "• **扣血規則（4 階段模式，參照模糊猜圖）**：第 1 階段答對扣對手 **10 HP**，第 2～4 階段依序扣 **7 / 4 / 1 HP**。"
            if is_staged_mode
            else "• **扣血規則（標準預覽）**：前 **6 秒內**答對扣對手 **10 HP**，之後每過 5 秒少扣 **2 HP**（最低 **1 HP**）。"
        )
        await real_channel.send(
            f"🔥 **挑戰成立！osu!mania 1v1 聽預覽猜歌單挑正式開始！**\n"
            f"👤 **{challenger.display_name}** VS **{opponent.display_name}**（雙方各 **{initial_hp} HP**）\n"
            f"{dmg_rule_text}\n"
            "• **連勝加成**：每連續答對一題，傷害額外乘以 **x1.2 倍**（換人答對、跳過或超時則連勝重置）；連續跳過第 2 次起雙方各扣 `1 HP`。\n"
            "• 遊戲中僅單挑雙方可答題：`hint`、`skip`" + (" 與 `next`" if is_staged_mode else "") + " 需雙方同意才執行，`stop` 可隨時結束，連續 3 題無人作答自動結束。"
        )

        while True:
            available_urls = urls.copy()
            target_url, set_id, info = None, None, None
            audio_bytes = None
            raw_img_bytes = None
            song_stages: list[tuple[str, bytes]] = []

            while available_urls:
                target_url = random.choice(available_urls)
                set_id = extract_guess_beatmapset_id(target_url)
                if not set_id:
                    available_urls.remove(target_url)
                    continue
                try:
                    info = await asyncio.to_thread(_get_guess_beatmap_info_sync, set_id)
                    audio_bytes = await asyncio.to_thread(_download_guess_audio_sync, set_id)
                    if is_staged_mode:
                        song_stages = await asyncio.to_thread(_generate_song_stages_sync, audio_bytes, song_mode)
                    try:
                        raw_img_bytes = await asyncio.to_thread(_download_guess_image_sync, set_id)
                    except Exception:
                        raw_img_bytes = None
                    break
                except Exception as e:
                    print(f"[Bridge] 單挑猜歌載入失敗 ({set_id}): {e}", flush=True)
                    available_urls.remove(target_url)

            if not info or not audio_bytes or (is_staged_mode and not song_stages):
                await real_channel.send("❌ 題目庫中的網址或音訊處理失敗，單挑強制結束！")
                break

            def duel_check(msg: discord.Message):
                return msg.channel.id == real_channel.id and not msg.author.bot and msg.author.id in duel_ids

            skip_votes: set[int] = set()
            hint_votes: set[int] = set()
            hint_stage = 0
            continue_next_round = False

            # ==================== 單挑分支 A：4 階段猜歌（10 / 7 / 4 / 1 HP） ====================
            if is_staged_mode:
                total_stages = len(song_stages)
                stage_base_dmgs = [10, 7, 4, 1]
                round_resolved = False

                for stage_idx, (stage_label, stage_audio) in enumerate(song_stages):
                    stage_num = stage_idx + 1
                    base_dmg = stage_base_dmgs[stage_idx]
                    next_votes: set[int] = set()

                    await real_channel.send(
                        f"🎧 **⚔️ [{stage_label}（{stage_num}/{total_stages}）]（基礎傷害 {base_dmg} HP｜限時 30 秒）**\n"
                        "*僅單挑雙方可答題，輸入 `next`（需雙方同意）進下一階段，`hint` 提示，`skip` 跳過，`stop` 結束*",
                        file=discord.File(fp=io.BytesIO(stage_audio), filename=f"duel_song_s{stage_num}.mp3"),
                    )

                    stage_end_time = asyncio.get_running_loop().time() + 30.0
                    advance_to_next_stage = False

                    while True:
                        remaining = stage_end_time - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            advance_to_next_stage = True
                            break

                        try:
                            msg = await dc_client.wait_for("message", check=duel_check, timeout=remaining)
                            user_guess = msg.content.strip()
                            user_guess_lower = user_guess.lower()

                            if user_guess_lower in ("!stop", "stop"):
                                hp_status = format_duel_hp_status(
                                    challenger, hp_map[challenger.id], streak_map[challenger.id],
                                    opponent, hp_map[opponent.id], streak_map[opponent.id],
                                    max_hp=initial_hp,
                                )
                                await real_channel.send(
                                    f"🛑 {msg.author.mention} **手動結束了猜歌單挑對戰！**\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n{hp_status}",
                                    files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                                )
                                round_resolved = True
                                aborted_by_id = msg.author.id
                                continue_next_round = False
                                break

                            if user_guess_lower in ("!skip", "skip"):
                                skip_votes.add(msg.author.id)
                                if len(skip_votes) < 2:
                                    await real_channel.send(
                                        f"⏭️ {msg.author.mention} **請求跳過本題（1/2）**，請對手也輸入 `skip` 以確認跳過！"
                                    )
                                    continue
                                consecutive_timeouts = 0
                                consecutive_skips += 1
                                streak_map[challenger.id] = 0
                                streak_map[opponent.id] = 0

                                skip_penalty_msg = ""
                                if consecutive_skips >= 2:
                                    deducted_users: list[str] = []
                                    if hp_map[challenger.id] > 1:
                                        hp_map[challenger.id] -= 1
                                        deducted_users.append(challenger.display_name)
                                    if hp_map[opponent.id] > 1:
                                        hp_map[opponent.id] -= 1
                                        deducted_users.append(opponent.display_name)

                                    if deducted_users:
                                        skip_penalty_msg = (
                                            f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：{'、'.join(deducted_users)} 各扣除 `1 HP`（最低保留 `1 HP`，不會同歸於盡）！**"
                                        )
                                    else:
                                        skip_penalty_msg = (
                                            f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：雙方皆已達 `1 HP` 保底，不再扣血！**"
                                        )

                                hp_status = format_duel_hp_status(
                                    challenger, hp_map[challenger.id], streak_map[challenger.id],
                                    opponent, hp_map[opponent.id], streak_map[opponent.id],
                                    max_hp=initial_hp,
                                )

                                ko_msg = ""
                                both_alive = (hp_map[challenger.id] > 0 and hp_map[opponent.id] > 0)
                                if not both_alive:
                                    if hp_map[challenger.id] <= 0 and hp_map[opponent.id] <= 0:
                                        ko_msg = "\n\n💀 **雙方同時因跳過懲罰血量歸零，對戰結束！**"
                                    elif hp_map[challenger.id] <= 0:
                                        ko_msg = f"\n\n🏆 **K.O.！{challenger.display_name} 因跳過懲罰血量歸零，{opponent.mention} 獲勝！**"
                                    else:
                                        ko_msg = f"\n\n🏆 **K.O.！{opponent.display_name} 因跳過懲罰血量歸零，{challenger.mention} 獲勝！**"

                                await real_channel.send(
                                    f"⏭️ **雙方皆同意跳過本題（2/2，雙方連勝已重置）！**{skip_penalty_msg}\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n{hp_status}{ko_msg}",
                                    files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                                )
                                round_resolved = True
                                continue_next_round = both_alive
                                break

                            if user_guess_lower in ("!hint", "hint", "!提示", "提示"):
                                if hint_stage >= 2:
                                    await real_channel.send("💡 本題的 2 階段提示都已經全部公開囉！")
                                    continue
                                hint_votes.add(msg.author.id)
                                if len(hint_votes) < 2:
                                    await real_channel.send(
                                        f"💡 {msg.author.mention} **請求公開第 {hint_stage + 1} 階段提示（1/2）**，請對手也輸入 `hint` 或 `提示` 以確認！"
                                    )
                                    continue
                                hint_votes.clear()
                                hint_stage += 1
                                await real_channel.send(build_guess_hint_text(info, hint_stage))
                                continue

                            if user_guess_lower in ("!next", "next"):
                                next_votes.add(msg.author.id)
                                if len(next_votes) < 2:
                                    await real_channel.send(
                                        f"⏩ {msg.author.mention} **請求進入下一階段（1/2）**，請對手也輸入 `next` 以確認！"
                                    )
                                    continue
                                advance_to_next_stage = True
                                break

                            if is_valid_guess_answer(user_guess, info):
                                consecutive_timeouts = 0
                                consecutive_skips = 0
                                attacker_id = msg.author.id
                                defender_id = opponent.id if attacker_id == challenger.id else challenger.id

                                streak_map[attacker_id] += 1
                                streak_map[defender_id] = 0
                                dmg, mult = calc_duel_damage(base_dmg, streak_map[attacker_id])
                                hp_map[defender_id] -= dmg
                                unlocked_title = add_guess_point(msg.author, {}, points=1, category="song")

                                mult_str = f"（🔥 {streak_map[attacker_id]} 連勝 x{mult:.2f}）" if streak_map[attacker_id] > 1 else ""
                                hp_status = format_duel_hp_status(
                                    challenger, hp_map[challenger.id], streak_map[challenger.id],
                                    opponent, hp_map[opponent.id], streak_map[opponent.id],
                                    max_hp=initial_hp,
                                )
                                ko_banner = f"\n\n🏆 **K.O.！{user_map[defender_id].display_name} 血量歸零，恭喜 {msg.author.mention} 贏得單挑勝利！**" if hp_map[defender_id] <= 0 else ""

                                await real_channel.send(
                                    f"💥 {msg.author.mention} **在「{stage_label}」搶答成功！對 {user_map[defender_id].display_name} 造成 `{dmg}` 點傷害（基礎 {base_dmg} HP）{mult_str}！**\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n{hp_status}{ko_banner}",
                                    files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                                )
                                await notify_pp_title_unlocked(real_channel, msg.author, unlocked_title)
                                round_resolved = True
                                continue_next_round = (hp_map[defender_id] > 0)
                                break

                        except asyncio.TimeoutError:
                            advance_to_next_stage = True
                            break

                    if round_resolved:
                        break
                    if advance_to_next_stage and stage_num < total_stages:
                        continue

                if not round_resolved:
                    consecutive_timeouts += 1
                    consecutive_skips = 0
                    streak_map[challenger.id] = 0
                    streak_map[opponent.id] = 0
                    hp_status = format_duel_hp_status(
                        challenger, hp_map[challenger.id], streak_map[challenger.id],
                        opponent, hp_map[opponent.id], streak_map[opponent.id],
                        max_hp=initial_hp,
                    )
                    if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                        await real_channel.send(
                            f"**⏰ 4 個階段皆無人答對！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，單挑自動結束。**\n"
                            f"**正確答案：** {info['display_title']}\n"
                            f"**網址：** {target_url}\n\n{hp_status}",
                            files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                        )
                        continue_next_round = False
                    else:
                        await real_channel.send(
                            f"**⏰ 4 個階段皆無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                            f"**正確答案：** {info['display_title']}\n"
                            f"**網址：** {target_url}\n\n{hp_status}",
                            files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                        )
                        continue_next_round = True

            # ==================== 單挑分支 B：一般預覽猜歌模式 ====================
            else:
                await real_channel.send(
                    "🎧 **⚔️ [1v1 聽預覽猜歌] 搶答開始！（6 秒內 10 HP，每過 5 秒 -2 HP，最低 1 HP）**\n"
                    "*僅單挑雙方可答題，輸入 `skip`（需雙方同意）跳過，輸入 `stop` 結束對戰，輸入 `hint` 獲得提示*",
                    file=discord.File(fp=io.BytesIO(audio_bytes), filename="duel_preview.mp3"),
                )

                round_start_time = asyncio.get_running_loop().time()
                end_time = round_start_time + 60.0

                while True:
                    remaining_time = end_time - asyncio.get_running_loop().time()
                    if remaining_time <= 0:
                        consecutive_timeouts += 1
                        consecutive_skips = 0
                        streak_map[challenger.id] = 0
                        streak_map[opponent.id] = 0
                        hp_status = format_duel_hp_status(
                            challenger, hp_map[challenger.id], streak_map[challenger.id],
                            opponent, hp_map[opponent.id], streak_map[opponent.id],
                            max_hp=initial_hp,
                        )
                        if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                            await real_channel.send(
                                f"**⏰ 時間到！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，單挑自動結束。**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            continue_next_round = False
                        else:
                            await real_channel.send(
                                f"**⏰ 時間到！無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            continue_next_round = True
                        break

                    try:
                        msg = await dc_client.wait_for("message", check=duel_check, timeout=remaining_time)
                        user_guess = msg.content.strip()
                        user_guess_lower = user_guess.lower()

                        if user_guess_lower in ("!stop", "stop"):
                            hp_status = format_duel_hp_status(
                                challenger, hp_map[challenger.id], streak_map[challenger.id],
                                opponent, hp_map[opponent.id], streak_map[opponent.id],
                                max_hp=initial_hp,
                            )
                            await real_channel.send(
                                f"🛑 {msg.author.mention} **手動結束了猜歌單挑對戰！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            aborted_by_id = msg.author.id
                            continue_next_round = False
                            break

                        if user_guess_lower in ("!skip", "skip"):
                            skip_votes.add(msg.author.id)
                            if len(skip_votes) < 2:
                                await real_channel.send(
                                    f"⏭️ {msg.author.mention} **請求跳過本題（1/2）**，請對手也輸入 `skip` 以確認跳過！"
                                )
                                continue
                            consecutive_timeouts = 0
                            consecutive_skips += 1
                            streak_map[challenger.id] = 0
                            streak_map[opponent.id] = 0

                            skip_penalty_msg = ""
                            if consecutive_skips >= 2:
                                deducted_users: list[str] = []
                                if hp_map[challenger.id] > 1:
                                    hp_map[challenger.id] -= 1
                                    deducted_users.append(challenger.display_name)
                                if hp_map[opponent.id] > 1:
                                    hp_map[opponent.id] -= 1
                                    deducted_users.append(opponent.display_name)

                                if deducted_users:
                                    skip_penalty_msg = (
                                        f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：{'、'.join(deducted_users)} 各扣除 `1 HP`（最低保留 `1 HP`，不會同歸於盡）！**"
                                    )
                                else:
                                    skip_penalty_msg = (
                                        f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：雙方皆已達 `1 HP` 保底，不再扣血！**"
                                    )

                            hp_status = format_duel_hp_status(
                                challenger, hp_map[challenger.id], streak_map[challenger.id],
                                opponent, hp_map[opponent.id], streak_map[opponent.id],
                                max_hp=initial_hp,
                            )

                            ko_msg = ""
                            both_alive = (hp_map[challenger.id] > 0 and hp_map[opponent.id] > 0)
                            if not both_alive:
                                if hp_map[challenger.id] <= 0 and hp_map[opponent.id] <= 0:
                                    ko_msg = "\n\n💀 **雙方同時因跳過懲罰血量歸零，對戰結束！**"
                                elif hp_map[challenger.id] <= 0:
                                    ko_msg = f"\n\n🏆 **K.O.！{challenger.display_name} 因跳過懲罰血量歸零，{opponent.mention} 獲勝！**"
                                else:
                                    ko_msg = f"\n\n🏆 **K.O.！{opponent.display_name} 因跳過懲罰血量歸零，{challenger.mention} 獲勝！**"

                            await real_channel.send(
                                f"⏭️ **雙方皆同意跳過本題（2/2，雙方連勝已重置）！**{skip_penalty_msg}\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}{ko_msg}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            continue_next_round = both_alive
                            break

                        if user_guess_lower in ("!hint", "hint", "!提示", "提示"):
                            if hint_stage >= 2:
                                await real_channel.send("💡 本題的 2 階段提示都已經全部公開囉！")
                                continue
                            hint_votes.add(msg.author.id)
                            if len(hint_votes) < 2:
                                await real_channel.send(
                                    f"💡 {msg.author.mention} **請求公開第 {hint_stage + 1} 階段提示（1/2）**，請對手也輸入 `hint` 或 `提示` 以確認！"
                                )
                                continue
                            hint_votes.clear()
                            hint_stage += 1
                            await real_channel.send(build_guess_hint_text(info, hint_stage))
                            continue

                        if is_valid_guess_answer(user_guess, info):
                            consecutive_timeouts = 0
                            consecutive_skips = 0
                            elapsed = max(0.0, asyncio.get_running_loop().time() - round_start_time)
                            base_dmg = max(1, 10 - int(max(0.0, elapsed - 1.0) // 5) * 2)

                            attacker_id = msg.author.id
                            defender_id = opponent.id if attacker_id == challenger.id else challenger.id

                            streak_map[attacker_id] += 1
                            streak_map[defender_id] = 0
                            dmg, mult = calc_duel_damage(base_dmg, streak_map[attacker_id])
                            hp_map[defender_id] -= dmg
                            unlocked_title = add_guess_point(msg.author, {}, points=1, category="song")

                            mult_str = f"（🔥 {streak_map[attacker_id]} 連勝 x{mult:.2f}）" if streak_map[attacker_id] > 1 else ""
                            hp_status = format_duel_hp_status(
                                challenger, hp_map[challenger.id], streak_map[challenger.id],
                                opponent, hp_map[opponent.id], streak_map[opponent.id],
                                max_hp=initial_hp,
                            )
                            ko_banner = f"\n\n🏆 **K.O.！{user_map[defender_id].display_name} 血量歸零，恭喜 {msg.author.mention} 贏得單挑勝利！**" if hp_map[defender_id] <= 0 else ""

                            await real_channel.send(
                                f"💥 {msg.author.mention} **耗時 `{elapsed:.1f}s` 聽出歌名！對 {user_map[defender_id].display_name} 造成 `{dmg}` 點傷害（基礎 {base_dmg} HP）{mult_str}！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}{ko_banner}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            await notify_pp_title_unlocked(real_channel, msg.author, unlocked_title)
                            continue_next_round = (hp_map[defender_id] > 0)
                            break

                    except asyncio.TimeoutError:
                        consecutive_timeouts += 1
                        consecutive_skips = 0
                        streak_map[challenger.id] = 0
                        streak_map[opponent.id] = 0
                        hp_status = format_duel_hp_status(
                            challenger, hp_map[challenger.id], streak_map[challenger.id],
                            opponent, hp_map[opponent.id], streak_map[opponent.id],
                            max_hp=initial_hp,
                        )
                        if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                            await real_channel.send(
                                f"**⏰ 時間到！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，單挑自動結束。**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            continue_next_round = False
                        else:
                            await real_channel.send(
                                f"**⏰ 時間到！無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes),
                            )
                            continue_next_round = True
                        break

            if not continue_next_round:
                break
            await asyncio.sleep(2)
    finally:
        GUESS_ACTIVE_CHANNELS.discard(channel_id)

    if aborted_by_id == challenger.id:
        return opponent
    if aborted_by_id == opponent.id:
        return challenger
    if hp_map[challenger.id] > hp_map[opponent.id]:
        return challenger
    if hp_map[opponent.id] > hp_map[challenger.id]:
        return opponent
    return random.choice([challenger, opponent])


@tree.command(name="猜歌", description="開始 osu!mania 聽預覽猜歌遊戲（支援標準/進階/限時4階段、多人搶答與 1v1 單挑）")
@app_commands.describe(
    mode="選擇玩法模式（預設標準預覽）",
    pool="選擇題庫範圍（預設 Ranked + Loved）",
    opponent="指定單挑對手（選填，選擇後開啟 1v1 血量單挑對戰）",
    hp="單挑起始血量（選填，預設 100 HP，範圍 1~10000）",
)
@app_commands.choices(
    mode=[
        app_commands.Choice(name="標準預覽模式", value="normal"),
        app_commands.Choice(name="🔥 進階 4 階段（倒放→2x高音→0.75x低音→原速）", value="advanced"),
        app_commands.Choice(name="⏱️ 限時 4 階段（0.5秒→1秒→5秒→全部）", value="timed"),
        app_commands.Choice(name="💀 地獄混搭 4 階段（0.5s倒放→1s 2x高音→5s 0.75x低音→全部）", value="hell"),
    ],
    pool=[
        app_commands.Choice(name="Ranked + Loved 全曲庫", value="ranked_loved"),
        app_commands.Choice(name="僅 Ranked 曲庫", value="ranked"),
    ],
)
async def slash_song_guess_game(
    interaction: discord.Interaction,
    mode: Optional[app_commands.Choice[str]] = None,
    pool: Optional[app_commands.Choice[str]] = None,
    opponent: Optional[discord.User] = None,
    hp: Optional[app_commands.Range[int, 1, 10000]] = None,
):
    await interaction.response.defer()
    s_mode = mode.value if mode else "normal"
    pool_val = pool.value if pool else "ranked_loved"
    init_hp = hp if hp is not None else 100
    proxy_channel = SlashChannelProxy(interaction)
    if opponent is not None:
        await start_song_duel_session(
            proxy_channel, challenger=interaction.user, opponent=opponent,
            pool_key=pool_val, initial_hp=init_hp, song_mode=s_mode
        )
    else:
        await start_song_guess_session(proxy_channel, pool_key=pool_val, song_mode=s_mode)


# ================= osu! 團體血量對戰模組（支援猜圖 & 猜歌／進階／限時4階段） =================

def _format_team_hp_status(
    t1_name: str, t1_members: list[discord.abc.User], t1_hp: int, t1_streak: int,
    t2_name: str, t2_members: list[discord.abc.User], t2_hp: int, t2_streak: int,
    max_hp: int = 50,
) -> str:
    """格式化輸出兩支隊伍的當前剩餘共享血量與連勝狀態"""
    def _hp_bar(hp: int) -> str:
        clamped = max(0, min(max_hp, hp))
        filled = round((clamped / max_hp) * 10) if max_hp > 0 else 0
        return "🟥" * filled + "⬛" * (10 - filled)

    m1_str = "、".join(u.display_name for u in t1_members)
    m2_str = "、".join(u.display_name for u in t2_members)
    s1_tag = f"（🔥 {t1_streak} 連勝｜下題 x{1.2 ** t1_streak:.2f}）" if t1_streak > 0 else ""
    s2_tag = f"（🔥 {t2_streak} 連勝｜下題 x{1.2 ** t2_streak:.2f}）" if t2_streak > 0 else ""
    return (
        "🛡️ **當前雙方隊伍剩餘血量**：\n"
        f"• **【{t1_name}】**（{m1_str}）：`{max(0, t1_hp)} / {max_hp} HP` {_hp_bar(t1_hp)} {s1_tag}\n"
        f"• **【{t2_name}】**（{m2_str}）：`{max(0, t2_hp)} / {max_hp} HP` {_hp_bar(t2_hp)} {s2_tag}"
    )


async def start_team_duel_session(
    channel,
    team1_name: str,
    team1_members: list[discord.abc.User],
    team2_name: str,
    team2_members: list[discord.abc.User],
    category: str = "image",
    diff_val: str = "normal",
    pool_key: str = "ranked_loved",
    game_mode: str = "crop",
    song_mode: str = "normal",
    initial_hp: int = 50,
) -> int:
    """團體血量制對決，回傳獲勝隊伍編號 (1 或 2)"""
    channel_id = getattr(channel, "id", None)
    real_channel = channel._interaction.channel if isinstance(channel, SlashChannelProxy) else channel
    if real_channel is None:
        return 1

    urls = load_guess_beatmap_urls(pool_key)
    if not urls:
        await real_channel.send(f"❌ 找不到題庫檔案 `{GUESS_POOLS.get(pool_key)}` 或題庫為空！")
        return 1

    is_song = (category == "song")
    score_cat = "song" if is_song else "image"

    if not is_song:
        if diff_val == "hard":
            crop_size, crop_mode, diff_name = (250, 250), "normal", "困難"
        elif diff_val == "extreme":
            crop_size, crop_mode, diff_name = (200, 200), "extreme", "極難"
        else:
            crop_size, crop_mode, diff_name = (500, 500), "normal", "普通"
        is_blur_mode = game_mode in ("blur", "blur_crop")
        is_blur_crop = (game_mode == "blur_crop")
    else:
        crop_size, crop_mode, diff_name = (500, 500), "normal", "普通"
        is_blur_mode = False
        is_blur_crop = False

    is_staged = ((song_mode in ("advanced", "timed", "hell")) if is_song else is_blur_mode)
    initial_hp = max(1, min(10000, int(initial_hp)))

    t1_ids = {u.id for u in team1_members}
    t2_ids = {u.id for u in team2_members}
    all_player_ids = t1_ids | t2_ids

    hp_map = {1: initial_hp, 2: initial_hp}
    streak_map = {1: 0, 2: 0}
    team_names = {1: team1_name, 2: team2_name}
    forfeited_team: Optional[int] = None

    consecutive_timeouts = 0
    consecutive_skips = 0
    MAX_CONSECUTIVE_TIMEOUTS = 3

    GUESS_ACTIVE_CHANNELS.add(channel_id)
    try:
        t1_mentions = " ".join(u.mention for u in team1_members)
        t2_mentions = " ".join(u.mention for u in team2_members)
        await real_channel.send(
            f"⚔️ **【團體對決開始！】** 🛡️\n"
            f"🔵 **【{team1_name}】**：{t1_mentions}\n"
            f"🔴 **【{team2_name}】**：{t2_mentions}\n"
            f"• 雙方隊伍各擁有 **`{initial_hp} HP` 團隊共享血量**，兩隊成員皆可隨時搶答！\n"
            "• 每連續答對一題，全隊傷害乘以 **x1.2 倍**；連續跳過第 2 次起雙方各扣 `1 HP`；`hint` / `skip` / `next` 需**兩隊各 1 名代表同意**即執行。"
        )

        while True:
            available_urls = urls.copy()
            target_url, set_id, info = None, None, None
            raw_img_bytes = None
            cropped_stream = None
            blur_stages: list[bytes] = []
            audio_bytes = None
            song_stages: list[tuple[str, bytes]] = []

            while available_urls:
                target_url = random.choice(available_urls)
                set_id = extract_guess_beatmapset_id(target_url)
                if not set_id:
                    available_urls.remove(target_url)
                    continue
                try:
                    info = await asyncio.to_thread(_get_guess_beatmap_info_sync, set_id)
                    if is_song:
                        audio_bytes = await asyncio.to_thread(_download_guess_audio_sync, set_id)
                        if song_mode in ("advanced", "timed", "hell"):
                            song_stages = await asyncio.to_thread(_generate_song_stages_sync, audio_bytes, song_mode)
                        try:
                            raw_img_bytes = await asyncio.to_thread(_download_guess_image_sync, set_id)
                        except Exception:
                            raw_img_bytes = None
                    else:
                        raw_img_bytes = await asyncio.to_thread(_download_guess_image_sync, set_id)
                        if is_blur_mode:
                            blur_stages = await asyncio.to_thread(
                                _generate_blur_stages_sync, raw_img_bytes, diff_val, is_blur_crop
                            )
                        else:
                            cropped_stream = await asyncio.to_thread(
                                _crop_guess_image_sync, raw_img_bytes, crop_size=crop_size, mode=crop_mode
                            )
                    break
                except Exception:
                    available_urls.remove(target_url)

            if not info or (is_song and not audio_bytes) or (not is_song and not raw_img_bytes):
                await real_channel.send("❌ 題庫讀取失敗，本場團戰提前結束！")
                break

            def team_check(msg: discord.Message):
                return msg.channel.id == real_channel.id and not msg.author.bot and msg.author.id in all_player_ids

            def _get_player_team(uid: int) -> int:
                return 1 if uid in t1_ids else 2

            skip_team_votes: set[int] = set()
            hint_team_votes: set[int] = set()
            hint_stage = 0
            continue_next_round = False

            # ==================== 分支 A：4 階段模式（進階/限時猜歌 或 模糊猜圖） ====================
            if is_staged:
                total_stages = len(song_stages) if is_song else len(blur_stages)
                stage_base_dmgs = [10, 7, 4, 1]
                round_resolved = False

                for stage_idx in range(total_stages):
                    stage_num = stage_idx + 1
                    base_dmg = stage_base_dmgs[stage_idx]
                    next_team_votes: set[int] = set()

                    if is_song:
                        st_label, st_audio = song_stages[stage_idx]
                        await real_channel.send(
                            f"🎧 **⚔️ [團戰｜{st_label}（{stage_num}/{total_stages}）]（基礎傷害 {base_dmg} HP｜限時 30 秒）**\n"
                            "*兩隊成員皆可搶答，輸入 `next` / `hint` / `skip`（需兩隊各1人同意），`stop` 投降*",
                            file=discord.File(fp=io.BytesIO(st_audio), filename=f"team_song_s{stage_num}.mp3"),
                        )
                    else:
                        st_bytes = blur_stages[stage_idx]
                        st_tag = "地獄局部模糊" if is_blur_crop else "模糊模式"
                        await real_channel.send(
                            f"**⚔️ [團戰｜{diff_name}・{st_tag}｜第 {stage_num}/{total_stages} 階段]（基礎傷害 {base_dmg} HP｜限時 30 秒）**\n"
                            "*兩隊成員皆可搶答，輸入 `next` / `hint` / `skip`（需兩隊各1人同意），`stop` 投降*",
                            file=discord.File(fp=io.BytesIO(st_bytes), filename=f"team_blur_s{stage_num}.jpg"),
                        )

                    stage_end_time = asyncio.get_running_loop().time() + 30.0
                    advance_to_next_stage = False

                    while True:
                        remaining = stage_end_time - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            advance_to_next_stage = True
                            break

                        try:
                            msg = await dc_client.wait_for("message", check=team_check, timeout=remaining)
                            user_guess = msg.content.strip()
                            user_guess_lower = user_guess.lower()
                            sender_team = _get_player_team(msg.author.id)

                            if user_guess_lower in ("!stop", "stop"):
                                forfeited_team = sender_team
                                await real_channel.send(
                                    f"🏳️ {msg.author.mention}（**【{team_names[sender_team]}】**）選擇了投降棄權！\n"
                                    f"**正確答案：** {info['display_title']}\n**網址：** {target_url}",
                                    files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                                )
                                round_resolved = True
                                continue_next_round = False
                                break

                            if user_guess_lower in ("!skip", "skip"):
                                skip_team_votes.add(sender_team)
                                if len(skip_team_votes) < 2:
                                    await real_channel.send(
                                        f"⏭️ **【{team_names[sender_team]}】**（{msg.author.display_name}）請求跳過本題（1/2隊），請另一隊任一成員輸入 `skip` 確認！"
                                    )
                                    continue
                                consecutive_timeouts = 0
                                consecutive_skips += 1
                                streak_map[1] = 0
                                streak_map[2] = 0

                                skip_penalty_msg = ""
                                if consecutive_skips >= 2:
                                    deducted_teams: list[str] = []
                                    if hp_map[1] > 1:
                                        hp_map[1] -= 1
                                        deducted_teams.append(f"【{team1_name}】")
                                    if hp_map[2] > 1:
                                        hp_map[2] -= 1
                                        deducted_teams.append(f"【{team2_name}】")

                                    if deducted_teams:
                                        skip_penalty_msg = (
                                            f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：{'、'.join(deducted_teams)} 各扣除 `1 HP`（最低保留 `1 HP`，不會同歸於盡）！**"
                                        )
                                    else:
                                        skip_penalty_msg = (
                                            f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：雙方隊伍皆已達 `1 HP` 保底，不再扣血！**"
                                        )

                                hp_status = _format_team_hp_status(
                                    team1_name, team1_members, hp_map[1], streak_map[1],
                                    team2_name, team2_members, hp_map[2], streak_map[2],
                                    max_hp=initial_hp,
                                )

                                ko_msg = ""
                                both_alive = (hp_map[1] > 0 and hp_map[2] > 0)
                                if not both_alive:
                                    if hp_map[1] <= 0 and hp_map[2] <= 0:
                                        ko_msg = "\n\n💀 **雙方隊伍同時因跳過懲罰血量歸零，本場團戰結束！**"
                                    elif hp_map[1] <= 0:
                                        ko_msg = f"\n\n🏆 **K.O.！【{team1_name}】因跳過懲罰血量歸零，恭喜【{team2_name}】獲勝！**"
                                    else:
                                        ko_msg = f"\n\n🏆 **K.O.！【{team2_name}】因跳過懲罰血量歸零，恭喜【{team1_name}】獲勝！**"

                                await real_channel.send(
                                    f"⏭️ **兩隊皆同意跳過本題（2/2隊，雙方連勝已重置）！**{skip_penalty_msg}\n"
                                    f"**正確答案：** {info['display_title']}\n"
                                    f"**網址：** {target_url}\n\n{hp_status}{ko_msg}",
                                    files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                                )
                                round_resolved = True
                                continue_next_round = both_alive
                                break

                            if user_guess_lower in ("!hint", "hint", "!提示", "提示"):
                                if hint_stage >= 2:
                                    await real_channel.send("💡 本題的 2 階段提示都已經全部公開囉！")
                                    continue
                                hint_team_votes.add(sender_team)
                                if len(hint_team_votes) < 2:
                                    await real_channel.send(
                                        f"💡 **【{team_names[sender_team]}】**請求公開第 {hint_stage + 1} 階段提示（1/2隊），請另一隊任一成員輸入 `hint` 確認！"
                                    )
                                    continue
                                hint_team_votes.clear()
                                hint_stage += 1
                                await real_channel.send(build_guess_hint_text(info, hint_stage))
                                continue

                            if user_guess_lower in ("!next", "next"):
                                next_team_votes.add(sender_team)
                                if len(next_team_votes) < 2:
                                    await real_channel.send(
                                        f"⏩ **【{team_names[sender_team]}】**請求進入下一階段（1/2隊），請另一隊任一成員輸入 `next` 確認！"
                                    )
                                    continue
                                advance_to_next_stage = True
                                break

                            if is_valid_guess_answer(user_guess, info):
                                consecutive_timeouts = 0
                                consecutive_skips = 0
                                atk_team = sender_team
                                def_team = 2 if atk_team == 1 else 1

                                streak_map[atk_team] += 1
                                streak_map[def_team] = 0
                                dmg, mult = calc_duel_damage(base_dmg, streak_map[atk_team])
                                hp_map[def_team] -= dmg
                                unlocked_title = add_guess_point(msg.author, {}, points=1, category=score_cat)

                                mult_str = f"（🔥 {streak_map[atk_team]} 連勝 x{mult:.2f}）" if streak_map[atk_team] > 1 else ""
                                hp_status = _format_team_hp_status(
                                    team1_name, team1_members, hp_map[1], streak_map[1],
                                    team2_name, team2_members, hp_map[2], streak_map[2],
                                    max_hp=initial_hp,
                                )
                                ko_banner = f"\n\n🏆 **K.O.！【{team_names[def_team]}】血量歸零，恭喜【{team_names[atk_team]}】贏得團戰勝利！**" if hp_map[def_team] <= 0 else ""

                                await real_channel.send(
                                    f"💥 **【{team_names[atk_team]}】** 的 {msg.author.mention} 在第 {stage_num} 階段搶答成功！對 **【{team_names[def_team]}】** 造成 `{dmg}` 點傷害{mult_str}！\n"
                                    f"**正確答案：** {info['display_title']}\n**網址：** {target_url}\n\n{hp_status}{ko_banner}",
                                    files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                                )
                                await notify_pp_title_unlocked(real_channel, msg.author, unlocked_title)
                                round_resolved = True
                                continue_next_round = (hp_map[def_team] > 0)
                                break

                        except asyncio.TimeoutError:
                            advance_to_next_stage = True
                            break

                    if round_resolved:
                        break
                    if advance_to_next_stage and stage_num < total_stages:
                        continue

                if not round_resolved:
                    consecutive_timeouts += 1
                    consecutive_skips = 0
                    streak_map[1] = 0
                    streak_map[2] = 0
                    hp_status = _format_team_hp_status(
                        team1_name, team1_members, hp_map[1], streak_map[1],
                        team2_name, team2_members, hp_map[2], streak_map[2],
                        max_hp=initial_hp,
                    )
                    if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                        await real_channel.send(
                            f"**⏰ 已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，本場團戰自動結束。**\n"
                            f"**正確答案：** {info['display_title']}\n**網址：** {target_url}\n\n{hp_status}",
                            files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                        )
                        continue_next_round = False
                    else:
                        await real_channel.send(
                            f"**⏰ 4 個階段皆無人答對（{consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS}），進入下一題！**\n"
                            f"**正確答案：** {info['display_title']}\n**網址：** {target_url}\n\n{hp_status}",
                            files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                        )
                        continue_next_round = True

            # ==================== 分支 B：一般計時模式（局部猜圖 或 標準猜歌） ====================
            else:
                if is_song:
                    await real_channel.send(
                        "🎧 **⚔️ [團戰｜聽預覽猜歌] 搶答開始！（6 秒內 10 HP，每過 5 秒 -2 HP，最低 1 HP）**\n"
                        "*兩隊成員皆可搶答，輸入 `hint` / `skip`（需兩隊各1人同意），`stop` 投降*",
                        file=discord.File(fp=io.BytesIO(audio_bytes), filename="team_preview.mp3"),
                    )
                    timeout_sec = 60.0
                    grace_sec = 1.0
                else:
                    await real_channel.send(
                        f"**⚔️ [團戰｜{diff_name}難度局部猜圖] 搶答開始！（5 秒內 10 HP，每過 5 秒 -2 HP，最低 1 HP）**\n"
                        "*兩隊成員皆可搶答，輸入 `hint` / `skip`（需兩隊各1人同意），`stop` 投降*",
                        file=discord.File(fp=cropped_stream, filename="team_crop.jpg"),
                    )
                    timeout_sec = 90.0
                    grace_sec = 0.0

                round_start_time = asyncio.get_running_loop().time()
                end_time = round_start_time + timeout_sec

                while True:
                    remaining_time = end_time - asyncio.get_running_loop().time()
                    if remaining_time <= 0:
                        consecutive_timeouts += 1
                        consecutive_skips = 0
                        streak_map[1] = 0
                        streak_map[2] = 0
                        hp_status = _format_team_hp_status(
                            team1_name, team1_members, hp_map[1], streak_map[1],
                            team2_name, team2_members, hp_map[2], streak_map[2],
                            max_hp=initial_hp,
                        )
                        if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                            await real_channel.send(
                                f"**⏰ 已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，本場團戰自動結束。**\n"
                                f"**正確答案：** {info['display_title']}\n**網址：** {target_url}\n\n{hp_status}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                            )
                            continue_next_round = False
                        else:
                            await real_channel.send(
                                f"**⏰ 時間到！無人答對（{consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS}），進入下一題！**\n"
                                f"**正確答案：** {info['display_title']}\n**網址：** {target_url}\n\n{hp_status}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                            )
                            continue_next_round = True
                        break

                    try:
                        msg = await dc_client.wait_for("message", check=team_check, timeout=remaining_time)
                        user_guess = msg.content.strip()
                        user_guess_lower = user_guess.lower()
                        sender_team = _get_player_team(msg.author.id)

                        if user_guess_lower in ("!stop", "stop"):
                            forfeited_team = sender_team
                            await real_channel.send(
                                f"🏳️ {msg.author.mention}（**【{team_names[sender_team]}】**）選擇了投降棄權！\n"
                                f"**正確答案：** {info['display_title']}\n**網址：** {target_url}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                            )
                            continue_next_round = False
                            break

                        if user_guess_lower in ("!skip", "skip"):
                            skip_team_votes.add(sender_team)
                            if len(skip_team_votes) < 2:
                                await real_channel.send(
                                    f"⏭️ **【{team_names[sender_team]}】**請求跳過本題（1/2隊），請另一隊任一成員輸入 `skip` 確認！"
                                )
                                continue
                            consecutive_timeouts = 0
                            consecutive_skips += 1
                            streak_map[1] = 0
                            streak_map[2] = 0

                            skip_penalty_msg = ""
                            if consecutive_skips >= 2:
                                deducted_teams: list[str] = []
                                if hp_map[1] > 1:
                                    hp_map[1] -= 1
                                    deducted_teams.append(f"【{team1_name}】")
                                if hp_map[2] > 1:
                                    hp_map[2] -= 1
                                    deducted_teams.append(f"【{team2_name}】")

                                if deducted_teams:
                                    skip_penalty_msg = (
                                        f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：{'、'.join(deducted_teams)} 各扣除 `1 HP`（最低保留 `1 HP`，不會同歸於盡）！**"
                                    )
                                else:
                                    skip_penalty_msg = (
                                        f"\n⚠️ **連續第 {consecutive_skips} 次跳過懲罰：雙方隊伍皆已達 `1 HP` 保底，不再扣血！**"
                                    )

                            hp_status = _format_team_hp_status(
                                team1_name, team1_members, hp_map[1], streak_map[1],
                                team2_name, team2_members, hp_map[2], streak_map[2],
                                max_hp=initial_hp,
                            )

                            ko_msg = ""
                            both_alive = (hp_map[1] > 0 and hp_map[2] > 0)
                            if not both_alive:
                                if hp_map[1] <= 0 and hp_map[2] <= 0:
                                    ko_msg = "\n\n💀 **雙方隊伍同時因跳過懲罰血量歸零，本場團戰結束！**"
                                elif hp_map[1] <= 0:
                                    ko_msg = f"\n\n🏆 **K.O.！【{team1_name}】因跳過懲罰血量歸零，恭喜【{team2_name}】獲勝！**"
                                else:
                                    ko_msg = f"\n\n🏆 **K.O.！【{team2_name}】因跳過懲罰血量歸零，恭喜【{team1_name}】獲勝！**"

                            await real_channel.send(
                                f"⏭️ **兩隊皆同意跳過本題（2/2隊，雙方連勝已重置）！**{skip_penalty_msg}\n"
                                f"**正確答案：** {info['display_title']}\n"
                                f"**網址：** {target_url}\n\n{hp_status}{ko_msg}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                            )
                            continue_next_round = both_alive
                            break

                        if user_guess_lower in ("!hint", "hint", "!提示", "提示"):
                            if hint_stage >= 2:
                                await real_channel.send("💡 本題的 2 階段提示都已經全部公開囉！")
                                continue
                            hint_team_votes.add(sender_team)
                            if len(hint_team_votes) < 2:
                                await real_channel.send(
                                    f"💡 **【{team_names[sender_team]}】**請求公開第 {hint_stage + 1} 階段提示（1/2隊），請另一隊任一成員輸入 `hint` 確認！"
                                )
                                continue
                            hint_team_votes.clear()
                            hint_stage += 1
                            await real_channel.send(build_guess_hint_text(info, hint_stage))
                            continue

                        if is_valid_guess_answer(user_guess, info):
                            consecutive_timeouts = 0
                            consecutive_skips = 0
                            elapsed = max(0.0, asyncio.get_running_loop().time() - round_start_time)
                            base_dmg = max(1, 10 - int(max(0.0, elapsed - grace_sec) // 5) * 2)

                            atk_team = sender_team
                            def_team = 2 if atk_team == 1 else 1

                            streak_map[atk_team] += 1
                            streak_map[def_team] = 0
                            dmg, mult = calc_duel_damage(base_dmg, streak_map[atk_team])
                            hp_map[def_team] -= dmg
                            unlocked_title = add_guess_point(msg.author, {}, points=1, category=score_cat)

                            mult_str = f"（🔥 {streak_map[atk_team]} 連勝 x{mult:.2f}）" if streak_map[atk_team] > 1 else ""
                            hp_status = _format_team_hp_status(
                                team1_name, team1_members, hp_map[1], streak_map[1],
                                team2_name, team2_members, hp_map[2], streak_map[2],
                                max_hp=initial_hp,
                            )
                            ko_banner = f"\n\n🏆 **K.O.！【{team_names[def_team]}】血量歸零，恭喜【{team_names[atk_team]}】贏得團戰勝利！**" if hp_map[def_team] <= 0 else ""

                            await real_channel.send(
                                f"💥 **【{team_names[atk_team]}】** 的 {msg.author.mention} 耗時 `{elapsed:.1f}s` 搶答成功！對 **【{team_names[def_team]}】** 造成 `{dmg}` 點傷害（基礎 {base_dmg} HP）{mult_str}！\n"
                                f"**正確答案：** {info['display_title']}\n**網址：** {target_url}\n\n{hp_status}{ko_banner}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                            )
                            await notify_pp_title_unlocked(real_channel, msg.author, unlocked_title)
                            continue_next_round = (hp_map[def_team] > 0)
                            break

                    except asyncio.TimeoutError:
                        consecutive_timeouts += 1
                        consecutive_skips = 0
                        streak_map[1] = 0
                        streak_map[2] = 0
                        hp_status = _format_team_hp_status(
                            team1_name, team1_members, hp_map[1], streak_map[1],
                            team2_name, team2_members, hp_map[2], streak_map[2],
                            max_hp=initial_hp,
                        )
                        if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                            await real_channel.send(
                                f"**⏰ 已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，本場團戰自動結束。**\n"
                                f"**正確答案：** {info['display_title']}\n**網址：** {target_url}\n\n{hp_status}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                            )
                            continue_next_round = False
                        else:
                            await real_channel.send(
                                f"**⏰ 時間到！無人答對（{consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS}），進入下一題！**\n"
                                f"**正確答案：** {info['display_title']}\n**網址：** {target_url}\n\n{hp_status}",
                                files=_build_song_answer_files(raw_img_bytes, audio_bytes if is_song else None),
                            )
                            continue_next_round = True
                        break

            if not continue_next_round:
                break
            await asyncio.sleep(2)
    finally:
        GUESS_ACTIVE_CHANNELS.discard(channel_id)

    if forfeited_team == 1:
        return 2
    if forfeited_team == 2:
        return 1
    if hp_map[1] > hp_map[2]:
        return 1
    if hp_map[2] > hp_map[1]:
        return 2
    return random.choice([1, 2])


# ================= osu! 單敗淘汰錦標賽模組（支援猜圖 & 猜歌） =================

TOURNAMENT_STATES: dict[int, dict] = {}


def _load_bracket_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """自動載入支援繁中/日文/英文的系統字型（Windows 微軟正黑體優先）"""
    font_candidates = [
        "C:/Windows/Fonts/msjhbd.ttc",
        "C:/Windows/Fonts/msjh.ttc",
        "C:/Windows/Fonts/mingliu.ttc",
        "C:/Windows/Fonts/arial.ttf",
    ]
    for fp in font_candidates:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _render_bracket_image_sync(state: dict) -> bytes:
    """使用 Pillow 繪製單敗淘汰賽程樹狀圖並回傳 PNG bytes"""
    rounds_data: list[list[dict]] = state.get("rounds", [])
    title_text: str = state.get("title", "osu!mania 單敗淘汰錦標賽")
    subtitle_text: str = state.get("subtitle", "")
    champion_name: Optional[str] = state.get("champion")

    num_rounds = max(1, len(rounds_data))
    first_round_slots = max(1, len(rounds_data[0])) if rounds_data else 1

    box_w = 230
    box_h = 64
    col_gap = 85
    row_unit_h = 92
    margin_x = 50
    margin_top = 115
    margin_bottom = 50

    total_cols = num_rounds + (1 if champion_name else 0)
    canvas_w = max(720, margin_x * 2 + total_cols * box_w + (total_cols - 1) * col_gap)
    canvas_h = max(420, margin_top + first_round_slots * row_unit_h + margin_bottom)

    img = Image.new("RGB", (canvas_w, canvas_h), color=(24, 26, 33))
    draw = ImageDraw.Draw(img)

    font_title = _load_bracket_font(26)
    font_sub = _load_bracket_font(15)
    font_round = _load_bracket_font(16)
    font_player = _load_bracket_font(16)
    font_tag = _load_bracket_font(12)

    draw.text((margin_x, 26), title_text, fill=(255, 215, 100), font=font_title)
    if subtitle_text:
        draw.text((margin_x, 62), subtitle_text, fill=(175, 182, 196), font=font_sub)

    def _fit_name(name: str, max_px: int = 165) -> str:
        if draw.textlength(name, font=font_player) <= max_px:
            return name
        while len(name) > 1 and draw.textlength(name + "…", font=font_player) > max_px:
            name = name[:-1]
        return name + "…"

    prev_centers: list[tuple[int, int]] = []

    for r_idx, matches in enumerate(rounds_data):
        col_x = margin_x + r_idx * (box_w + col_gap)
        if r_idx == num_rounds - 1:
            r_label = "總決賽 (Finals)"
        elif r_idx == num_rounds - 2 and num_rounds >= 3:
            r_label = "準決賽 (Semifinals)"
        else:
            r_label = f"第 {r_idx + 1} 輪 (Round {r_idx + 1})"
        draw.text((col_x, margin_top - 32), r_label, fill=(130, 195, 255), font=font_round)

        curr_centers: list[tuple[int, int]] = []
        step_h = row_unit_h * (2 ** r_idx)

        for m_idx, m in enumerate(matches):
            center_y = int(margin_top + m_idx * step_h + step_h / 2)
            top_y = center_y - box_h // 2
            bot_y = top_y + box_h
            mid_y = top_y + box_h // 2

            status = m.get("status", "pending")
            p1_name = m.get("p1", "待定 (TBD)")
            p2_name = m.get("p2", "待定 (TBD)")
            winner_name = m.get("winner")

            if status == "live":
                border_col = (255, 95, 95)
                bg_col = (48, 34, 40)
            elif status == "done":
                border_col = (88, 196, 118)
                bg_col = (34, 42, 42)
            elif status == "bye":
                border_col = (110, 145, 195)
                bg_col = (34, 38, 50)
            else:
                border_col = (72, 78, 94)
                bg_col = (34, 37, 46)

            draw.rounded_rectangle(
                [col_x, top_y, col_x + box_w, bot_y],
                radius=8,
                fill=bg_col,
                outline=border_col,
                width=2,
            )
            draw.line([(col_x + 8, mid_y), (col_x + box_w - 8, mid_y)], fill=(60, 65, 80), width=1)

            for slot_i, pname in enumerate((p1_name, p2_name)):
                row_y = top_y + 6 + slot_i * (box_h // 2)
                if status == "bye" and slot_i == 1:
                    txt_col = (125, 132, 148)
                    disp = "（輪空 Bye）"
                elif winner_name and pname == winner_name:
                    txt_col = (120, 245, 155)
                    disp = f"✔ {_fit_name(pname)}"
                elif winner_name and pname != "待定 (TBD)":
                    txt_col = (125, 130, 142)
                    disp = _fit_name(pname)
                elif status == "live":
                    txt_col = (255, 220, 130)
                    disp = _fit_name(pname)
                else:
                    txt_col = (230, 234, 242)
                    disp = _fit_name(pname)

                draw.text((col_x + 12, row_y), disp, fill=txt_col, font=font_player)

            if status == "live":
                draw.text((col_x + box_w - 46, top_y - 16), "LIVE", fill=(255, 100, 100), font=font_tag)

            if r_idx > 0 and len(prev_centers) >= (m_idx * 2 + 2):
                x1, y1 = prev_centers[m_idx * 2]
                x2, y2 = prev_centers[m_idx * 2 + 1]
                mid_x = (x1 + col_x) // 2
                line_col = (100, 110, 132)
                draw.line([(x1, y1), (mid_x, y1), (mid_x, y2), (x2, y2)], fill=line_col, width=2)
                draw.line([(mid_x, center_y), (col_x, center_y)], fill=line_col, width=2)

            curr_centers.append((col_x + box_w, center_y))

        prev_centers = curr_centers

    if champion_name and prev_centers:
        champ_x = margin_x + num_rounds * (box_w + col_gap)
        prev_x, champ_y = prev_centers[0]
        draw.line([(prev_x, champ_y), (champ_x, champ_y)], fill=(255, 215, 90), width=3)
        draw.text((champ_x, margin_top - 32), "👑 總冠軍 (Champion)", fill=(255, 215, 90), font=font_round)
        draw.rounded_rectangle(
            [champ_x, champ_y - 26, champ_x + box_w, champ_y + 26],
            radius=10,
            fill=(56, 48, 28),
            outline=(255, 215, 90),
            width=3,
        )
        draw.text(
            (champ_x + 14, champ_y - 11),
            f"🏆 {_fit_name(champion_name, 180)}",
            fill=(255, 235, 130),
            font=font_player,
        )

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _format_bracket_round(round_num: int, total_rounds: int, pairs: list[tuple], bye_players: list[discord.abc.User]) -> str:
    """格式化輸出當輪對戰賽程表"""
    if total_rounds - round_num == 0:
        round_title = "🏆 總決賽（Finals）"
    elif total_rounds - round_num == 1:
        round_title = "🔥 準決賽（Semifinals）"
    else:
        round_title = f"⚔️ 第 {round_num} 輪淘汰賽（Round {round_num}）"

    lines = [f"**【{round_title} 賽程表】**"]
    for idx, (p1, p2) in enumerate(pairs, start=1):
        lines.append(f"• **第 {idx} 場**：`{p1.display_name}` 🆚 `{p2.display_name}`")
    for bp in bye_players:
        lines.append(f"• **輪空晉級（Bye）**：`{bp.display_name}` 直接晉級下一輪")
    return "\n".join(lines)


async def start_tournament_session(
    channel,
    host: discord.abc.User,
    category: str = "image",
    diff_val: str = "normal",
    pool_key: str = "ranked_loved",
    game_mode: str = "crop",
    song_mode: str = "normal",
    initial_hp: int = 30,
):
    """開啟單敗淘汰制猜圖／猜歌錦標賽"""
    channel_id = getattr(channel, "id", None)
    if not channel_id or (isinstance(channel, SlashChannelProxy) and not getattr(channel._interaction, "channel", None)):
        await channel.send("⚠️ 錦標賽需要即時讀取頻道訊息，請在**已邀請本機器人的伺服器頻道**中開啟。")
        return

    real_channel = channel._interaction.channel if isinstance(channel, SlashChannelProxy) else channel
    if real_channel is None:
        await channel.send("⚠️ 無法讀取目前頻道的聊天訊息，請在伺服器頻道啟動錦標賽。")
        return

    if channel_id in GUESS_ACTIVE_CHANNELS:
        await channel.send("⚠️ 這個頻道已經有一場猜圖、猜歌或錦標賽正在進行中！")
        return

    initial_hp = max(1, min(10000, int(initial_hp)))
    is_song = (category == "song")
    score_cat = "song" if is_song else "image"
    pool_label = "Ranked + Loved" if pool_key == "ranked_loved" else "僅 Ranked"

    if is_song:
        if song_mode == "hell":
            mode_desc = "聽預覽猜歌（💀 地獄 0.5s倒放→1s 2x→5s 0.75x→全部）"
        elif song_mode == "timed":
            mode_desc = "聽預覽猜歌（⏱️ 限時 0.5s→1s→5s→全部）"
        elif song_mode == "advanced":
            mode_desc = "聽預覽猜歌（🔥 進階 4 階段）"
        else:
            mode_desc = "聽預覽猜歌（標準預覽）"
    else:
        diff_zh = {"normal": "普通", "hard": "困難", "extreme": "極難"}.get(diff_val, "普通")
        mode_zh = {"crop": "局部裁切", "blur": "4階段模糊", "blur_crop": "地獄局部模糊"}.get(game_mode, "局部裁切")
        mode_desc = f"背景猜圖（{diff_zh}・{mode_zh}）"

    GUESS_ACTIVE_CHANNELS.add(channel_id)
    participants: dict[int, discord.abc.User] = {host.id: host}
    lobby_cancelled = False

    try:
        await channel.send(
            f"🏆 **【osu!mania 單敗淘汰錦標賽開放報名！】**\n"
            f"👑 **主辦人**：{host.mention}\n"
            f"📌 **項目**：{mode_desc}｜**每場血量**：`{initial_hp} HP`｜**題庫**：{pool_label}\n"
            f"⏳ **報名時間 45 秒**（上限 16 人）：\n"
            "• 輸入 `join` 或 `報名` 參加比賽（輸入 `leave` / `退出` 取消報名）\n"
            f"• 主辦人 {host.mention} 可輸入 `start` 提前結束報名直接開賽，或 `cancel` 取消比賽\n"
            f"👥 **目前已報名（1 人）**：`{host.display_name}`"
        )

        lobby_end = asyncio.get_running_loop().time() + 45.0
        while True:
            remaining = lobby_end - asyncio.get_running_loop().time()
            if remaining <= 0:
                break

            try:
                msg = await dc_client.wait_for(
                    "message",
                    check=lambda m: m.channel.id == real_channel.id and not m.author.bot,
                    timeout=remaining,
                )
                txt = msg.content.strip().lower()

                if txt in ("join", "!join", "報名", "!報名"):
                    if msg.author.id in participants:
                        continue
                    if len(participants) >= 16:
                        await real_channel.send("⚠️ 本屆錦標賽已達 16 人上限！")
                        continue
                    participants[msg.author.id] = msg.author
                    names = "、".join(f"`{u.display_name}`" for u in participants.values())
                    await real_channel.send(
                        f"✅ {msg.author.mention} 加入錦標賽！（目前 **{len(participants)}** 人：{names}）"
                    )

                elif txt in ("leave", "!leave", "退出", "!退出"):
                    if msg.author.id == host.id:
                        await real_channel.send("⚠️ 主辦人無法直接退出，若要取消比賽請輸入 `cancel`。")
                        continue
                    if msg.author.id in participants:
                        del participants[msg.author.id]
                        await real_channel.send(f"👋 {msg.author.mention} 已退出報名（目前剩餘 **{len(participants)}** 人）。")

                elif txt in ("start", "!start", "開賽", "!開賽") and msg.author.id == host.id:
                    await real_channel.send("📣 主辦人宣布提前截止報名，準備生成賽程表！")
                    break

                elif txt in ("cancel", "!cancel", "取消", "!取消") and msg.author.id == host.id:
                    await real_channel.send("🛑 主辦人已取消本屆錦標賽。")
                    lobby_cancelled = True
                    return

            except asyncio.TimeoutError:
                break

        if lobby_cancelled:
            return

        if len(participants) < 2:
            await real_channel.send("❌ 報名人數不足 2 人，錦標賽自動取消！")
            return

        active_players = list(participants.values())
        random.shuffle(active_players)
        total_rounds = (len(active_players) - 1).bit_length()
        round_num = 1

        bracket_rounds: list[list[dict]] = []
        sim_count = len(active_players)
        for _ in range(total_rounds):
            t_next = 1 << ((sim_count - 1).bit_length() - 1)
            n_matches = sim_count - t_next
            n_byes = sim_count - (n_matches * 2)
            r_slots = []
            for _ in range(n_byes):
                r_slots.append({"p1": "待定 (TBD)", "p2": "", "status": "bye", "winner": None})
            for _ in range(n_matches):
                r_slots.append({"p1": "待定 (TBD)", "p2": "待定 (TBD)", "status": "pending", "winner": None})
            bracket_rounds.append(r_slots)
            sim_count = n_byes + n_matches

        TOURNAMENT_STATES[channel_id] = {
            "title": f"🏆 osu!mania 單敗淘汰錦標賽（共 {len(active_players)} 人）",
            "subtitle": f"項目：{mode_desc}｜每場血量：{initial_hp} HP｜題庫：{pool_label}",
            "rounds": bracket_rounds,
            "champion": None,
        }

        while len(active_players) > 1:
            target_next_size = 1 << ((len(active_players) - 1).bit_length() - 1)
            num_matches = len(active_players) - target_next_size
            num_byes = len(active_players) - (num_matches * 2)

            bye_players = active_players[:num_byes]
            match_pool = active_players[num_byes:]
            pairs = [(match_pool[i], match_pool[i + 1]) for i in range(0, len(match_pool), 2)]

            curr_round_slots = bracket_rounds[round_num - 1]
            slot_cursor = 0
            for bp in bye_players:
                curr_round_slots[slot_cursor] = {
                    "p1": bp.display_name,
                    "p2": "",
                    "status": "bye",
                    "winner": bp.display_name,
                }
                slot_cursor += 1
            for p1, p2 in pairs:
                curr_round_slots[slot_cursor] = {
                    "p1": p1.display_name,
                    "p2": p2.display_name,
                    "status": "pending",
                    "winner": None,
                }
                slot_cursor += 1

            bracket_msg = _format_bracket_round(round_num, total_rounds, pairs, bye_players)
            img_bytes = await asyncio.to_thread(_render_bracket_image_sync, TOURNAMENT_STATES[channel_id])
            await real_channel.send(
                f"{bracket_msg}\n*（比賽期間隨時輸入 `!賽程表` 可查看即時對戰樹狀圖）*\n\n⏳ 3 秒後開始本輪第一場對決！",
                file=discord.File(fp=io.BytesIO(img_bytes), filename=f"bracket_round_{round_num}.png"),
            )
            await asyncio.sleep(3)

            next_round_players: list[discord.abc.User] = list(bye_players)

            for match_idx, (p1, p2) in enumerate(pairs, start=1):
                match_slot = curr_round_slots[num_byes + match_idx - 1]
                match_slot["status"] = "live"

                await real_channel.send(
                    f"🔔 **【第 {round_num} 輪・第 {match_idx}/{len(pairs)} 場】** {p1.mention} 🆚 {p2.mention} 準備上場！"
                )
                GUESS_ACTIVE_CHANNELS.discard(channel_id)
                if is_song:
                    winner = await start_song_duel_session(
                        real_channel,
                        challenger=p1,
                        opponent=p2,
                        pool_key=pool_key,
                        initial_hp=initial_hp,
                        song_mode=song_mode,
                        skip_confirm=True,
                    )
                else:
                    winner = await start_guess_duel_session(
                        real_channel,
                        challenger=p1,
                        opponent=p2,
                        diff_val=diff_val,
                        pool_key=pool_key,
                        game_mode=game_mode,
                        initial_hp=initial_hp,
                        skip_confirm=True,
                    )
                GUESS_ACTIVE_CHANNELS.add(channel_id)

                if winner is None:
                    winner = random.choice([p1, p2])
                match_slot["status"] = "done"
                match_slot["winner"] = winner.display_name
                next_round_players.append(winner)

                if match_idx < len(pairs):
                    await real_channel.send(f"🎉 **{winner.display_name}** 晉級下一輪！3 秒後進行本輪下一場比賽...")
                    await asyncio.sleep(3)

            active_players = next_round_players
            round_num += 1

        total_participants = len(active_players)
        champion = active_players[0]
        TOURNAMENT_STATES[channel_id]["champion"] = champion.display_name
        final_bracket_bytes = await asyncio.to_thread(_render_bracket_image_sync, TOURNAMENT_STATES[channel_id])

        # 獎勵門檻：至少 4 人參賽且每場血量 >= 30 HP
        MIN_TOURNEY_PLAYERS = 4
        MIN_TOURNEY_HP = 30
        qualifies_reward = (total_participants >= MIN_TOURNEY_PLAYERS and initial_hp >= MIN_TOURNEY_HP)

        rank_cmd = "!猜歌排名" if is_song else "!猜圖排名"
        if qualifies_reward:
            unlocked_title = add_guess_point(champion, {}, points=5, category=score_cat)
            reward_text = f"🎁 冠軍額外獲得 **+5 分**總積分獎勵（已同步寫入 `{rank_cmd}`）！"
        else:
            unlocked_title = None
            reward_text = (
                f"ℹ️ 本屆參賽人數為 `{total_participants}` 人、每場血量 `{initial_hp} HP` "
                f"（未達發獎門檻：`>= {MIN_TOURNEY_PLAYERS} 人` 且 `>= {MIN_TOURNEY_HP} HP`），故不另行發放額外 `+5 分` 獎勵。"
            )

        await real_channel.send(
            f"👑🎊 **【osu!mania 錦標賽圓滿落幕！】** 🎊👑\n"
            f"🏆 恭喜本屆總冠軍：{champion.mention}（**{champion.display_name}**）！\n"
            f"{reward_text}",
            file=discord.File(fp=io.BytesIO(final_bracket_bytes), filename="bracket_final.png"),
        )

    finally:
        GUESS_ACTIVE_CHANNELS.discard(channel_id)


async def start_team_tournament_session(
    channel,
    host: discord.abc.User,
    category: str = "image",
    diff_val: str = "normal",
    pool_key: str = "ranked_loved",
    game_mode: str = "crop",
    song_mode: str = "normal",
    initial_hp: int = 50,
):
    """開啟團隊單敗淘汰錦標賽"""
    channel_id = getattr(channel, "id", None)
    if not channel_id or (isinstance(channel, SlashChannelProxy) and not getattr(channel._interaction, "channel", None)):
        await channel.send("⚠️ 團體錦標賽需要即時讀取頻道訊息，請在**已邀請本機器人的伺服器頻道**中開啟。")
        return

    real_channel = channel._interaction.channel if isinstance(channel, SlashChannelProxy) else channel
    if real_channel is None:
        await channel.send("⚠️ 無法讀取目前頻道的聊天訊息，請在伺服器頻道啟動團體錦標賽。")
        return

    if channel_id in GUESS_ACTIVE_CHANNELS:
        await channel.send("⚠️ 這個頻道已經有一場猜圖、猜歌或錦標賽正在進行中！")
        return

    initial_hp = max(1, min(10000, int(initial_hp)))
    is_song = (category == "song")
    score_cat = "song" if is_song else "image"
    pool_label = "Ranked + Loved" if pool_key == "ranked_loved" else "僅 Ranked"

    if is_song:
        if song_mode == "hell":
            mode_desc = "聽預覽猜歌（💀 地獄 0.5s倒放→1s 2x→5s 0.75x→全部）"
        elif song_mode == "timed":
            mode_desc = "聽預覽猜歌（⏱️ 限時 0.5s→1s→5s→全部）"
        elif song_mode == "advanced":
            mode_desc = "聽預覽猜歌（🔥 進階 4 階段）"
        else:
            mode_desc = "聽預覽猜歌（標準預覽）"
    else:
        diff_zh = {"normal": "普通", "hard": "困難", "extreme": "極難"}.get(diff_val, "普通")
        mode_zh = {"crop": "局部裁切", "blur": "4階段模糊", "blur_crop": "地獄局部模糊"}.get(game_mode, "局部裁切")
        mode_desc = f"背景猜圖（{diff_zh}・{mode_zh}）"

    GUESS_ACTIVE_CHANNELS.add(channel_id)
    default_host_team = f"{host.display_name}隊"
    teams: dict[str, list[discord.abc.User]] = {default_host_team: [host]}
    player_team_map: dict[int, str] = {host.id: default_host_team}
    lobby_cancelled = False

    def _format_lobby_teams() -> str:
        if not teams:
            return "（尚無隊伍）"
        lines = []
        for idx, (tname, members) in enumerate(teams.items(), start=1):
            m_str = "、".join(f"`{u.display_name}`" for u in members)
            lines.append(f"`{idx}.` **【{tname}】**（{len(members)} 人）：{m_str}")
        return "\n".join(lines)

    try:
        await channel.send(
            f"🏆🛡️ **【osu!mania 團體單敗淘汰錦標賽開放組隊報名！】**\n"
            f"👑 **主辦人**：{host.mention}\n"
            f"📌 **項目**：{mode_desc}｜**每場團隊血量**：`{initial_hp} HP`｜**題庫**：{pool_label}\n"
            f"⏳ **組隊報名時間 60 秒**（上限 16 隊）：\n"
            "• `create 隊名`：創立新隊伍並自動加入（或直接打 `join` 自動幫你建隊／加入）\n"
            "• `join 隊名` 或 `join @隊員`：加入指定隊伍（輸入 `leave` 退出隊伍）\n"
            f"• 主辦人 {host.mention} 可輸入 `auto 2`（將所有人隨機分成 2 人一隊，可改 `auto 3`）、`start` 提前開賽、`cancel` 取消\n\n"
            f"📋 **當前報名隊伍**：\n{_format_lobby_teams()}"
        )

        lobby_end = asyncio.get_running_loop().time() + 60.0
        while True:
            remaining = lobby_end - asyncio.get_running_loop().time()
            if remaining <= 0:
                break

            try:
                msg = await dc_client.wait_for(
                    "message",
                    check=lambda m: m.channel.id == real_channel.id and not m.author.bot,
                    timeout=remaining,
                )
                raw_txt = msg.content.strip()
                low_txt = raw_txt.lower()

                if low_txt.startswith(("create ", "!create ", "建隊 ", "!建隊 ")):
                    new_tname = raw_txt.split(" ", 1)[1].strip()[:20]
                    if not new_tname:
                        continue
                    if new_tname in teams:
                        await real_channel.send(f"⚠️ 隊名 **【{new_tname}】** 已經被使用了，請換一個隊名或直接輸入 `join {new_tname}` 加入！")
                        continue
                    if len(teams) >= 16 and msg.author.id not in player_team_map:
                        await real_channel.send("⚠️ 本屆團體賽已達 16 隊上限！")
                        continue

                    old_t = player_team_map.get(msg.author.id)
                    if old_t and old_t in teams:
                        teams[old_t] = [u for u in teams[old_t] if u.id != msg.author.id]
                        if not teams[old_t]:
                            del teams[old_t]

                    teams[new_tname] = [msg.author]
                    player_team_map[msg.author.id] = new_tname
                    await real_channel.send(f"🚩 {msg.author.mention} 創立了隊伍 **【{new_tname}】**！\n{_format_lobby_teams()}")

                elif low_txt in ("join", "!join", "報名", "!報名") or low_txt.startswith(("join ", "!join ", "報名 ", "!報名 ")):
                    arg = raw_txt.split(" ", 1)[1].strip() if " " in raw_txt else ""
                    target_team: Optional[str] = None

                    if msg.mentions:
                        target_user = msg.mentions[0]
                        target_team = player_team_map.get(target_user.id)
                    elif arg:
                        if arg.isdigit() and 1 <= int(arg) <= len(teams):
                            target_team = list(teams.keys())[int(arg) - 1]
                        else:
                            for tname in teams:
                                if tname.lower() == arg.lower():
                                    target_team = tname
                                    break

                    if not target_team:
                        target_team = arg[:20] if arg else f"{msg.author.display_name}隊"
                        if target_team not in teams:
                            if len(teams) >= 16:
                                await real_channel.send("⚠️ 已達 16 隊上限，請輸入 `join 隊名` 加入現有隊伍！")
                                continue
                            teams[target_team] = []

                    old_t = player_team_map.get(msg.author.id)
                    if old_t == target_team:
                        continue
                    if old_t and old_t in teams:
                        teams[old_t] = [u for u in teams[old_t] if u.id != msg.author.id]
                        if not teams[old_t]:
                            del teams[old_t]

                    teams[target_team].append(msg.author)
                    player_team_map[msg.author.id] = target_team
                    await real_channel.send(
                        f"✅ {msg.author.mention} 加入了 **【{target_team}】**！\n{_format_lobby_teams()}"
                    )

                elif low_txt in ("leave", "!leave", "退出", "!退出"):
                    old_t = player_team_map.pop(msg.author.id, None)
                    if old_t and old_t in teams:
                        teams[old_t] = [u for u in teams[old_t] if u.id != msg.author.id]
                        if not teams[old_t]:
                            del teams[old_t]
                        await real_channel.send(f"👋 {msg.author.mention} 已退出團體賽。\n{_format_lobby_teams()}")

                elif low_txt.startswith(("auto", "!auto", "隨機分隊")) and msg.author.id == host.id:
                    m_sz = re.search(r"(\d+)", low_txt)
                    team_size = max(2, min(8, int(m_sz.group(1)))) if m_sz else 2
                    all_users = [u for members in teams.values() for u in members]
                    if len(all_users) < 2:
                        await real_channel.send("⚠️ 報名人數至少需要 2 人才能隨機分隊！")
                        continue
                    random.shuffle(all_users)
                    teams.clear()
                    player_team_map.clear()
                    for idx in range(0, len(all_users), team_size):
                        chunk = all_users[idx:idx + team_size]
                        auto_name = f"第{idx // team_size + 1}小隊"
                        teams[auto_name] = chunk
                        for u in chunk:
                            player_team_map[u.id] = auto_name
                    await real_channel.send(f"🎲 主辦人已將所有玩家隨機分成每隊 `{team_size}` 人！\n{_format_lobby_teams()}")

                elif low_txt in ("start", "!start", "開賽", "!開賽") and msg.author.id == host.id:
                    await real_channel.send("📣 主辦人宣布截止組隊，準備生成團體賽程表！")
                    break

                elif low_txt in ("cancel", "!cancel", "取消", "!取消") and msg.author.id == host.id:
                    await real_channel.send("🛑 主辦人已取消本屆團體錦標賽。")
                    lobby_cancelled = True
                    return

            except asyncio.TimeoutError:
                break

        if lobby_cancelled:
            return

        active_teams: list[tuple[str, list[discord.abc.User]]] = [
            (tname, members) for tname, members in teams.items() if members
        ]
        if len(active_teams) < 2:
            await real_channel.send("❌ 報名隊伍不足 2 隊，團體錦標賽自動取消！")
            return

        random.shuffle(active_teams)
        total_rounds = (len(active_teams) - 1).bit_length()
        round_num = 1

        def _team_label(t_tuple: tuple[str, list[discord.abc.User]]) -> str:
            tname, members = t_tuple
            return f"{tname} ({','.join(u.display_name for u in members)})"

        bracket_rounds: list[list[dict]] = []
        sim_count = len(active_teams)
        for _ in range(total_rounds):
            t_next = 1 << ((sim_count - 1).bit_length() - 1)
            n_matches = sim_count - t_next
            n_byes = sim_count - (n_matches * 2)
            r_slots = []
            for _ in range(n_byes):
                r_slots.append({"p1": "待定 (TBD)", "p2": "", "status": "bye", "winner": None})
            for _ in range(n_matches):
                r_slots.append({"p1": "待定 (TBD)", "p2": "待定 (TBD)", "status": "pending", "winner": None})
            bracket_rounds.append(r_slots)
            sim_count = n_byes + n_matches

        TOURNAMENT_STATES[channel_id] = {
            "title": f"🏆 osu!mania 團體單敗淘汰錦標賽（共 {len(active_teams)} 隊）",
            "subtitle": f"項目：{mode_desc}｜每場團隊血量：{initial_hp} HP｜題庫：{pool_label}",
            "rounds": bracket_rounds,
            "champion": None,
        }

        total_team_players = sum(len(members) for _, members in active_teams)
        while len(active_teams) > 1:
            target_next_size = 1 << ((len(active_teams) - 1).bit_length() - 1)
            num_matches = len(active_teams) - target_next_size
            num_byes = len(active_teams) - (num_matches * 2)

            bye_teams = active_teams[:num_byes]
            match_pool = active_teams[num_byes:]
            pairs = [(match_pool[i], match_pool[i + 1]) for i in range(0, len(match_pool), 2)]

            curr_round_slots = bracket_rounds[round_num - 1]
            slot_cursor = 0
            for bt in bye_teams:
                lbl = _team_label(bt)
                curr_round_slots[slot_cursor] = {"p1": lbl, "p2": "", "status": "bye", "winner": lbl}
                slot_cursor += 1
            for t1, t2 in pairs:
                curr_round_slots[slot_cursor] = {
                    "p1": _team_label(t1),
                    "p2": _team_label(t2),
                    "status": "pending",
                    "winner": None,
                }
                slot_cursor += 1

            round_title = "🏆 總決賽" if (total_rounds - round_num == 0) else (
                "🔥 準決賽" if (total_rounds - round_num == 1) else f"⚔️ 第 {round_num} 輪淘汰賽"
            )
            lines = [f"**【{round_title} 團體賽程表】**"]
            for idx, (t1, t2) in enumerate(pairs, start=1):
                lines.append(f"• **第 {idx} 場**：`{_team_label(t1)}` 🆚 `{_team_label(t2)}`")
            for bt in bye_teams:
                lines.append(f"• **輪空晉級（Bye）**：`{_team_label(bt)}` 直接晉級")

            img_bytes = await asyncio.to_thread(_render_bracket_image_sync, TOURNAMENT_STATES[channel_id])
            await real_channel.send(
                "\n".join(lines) + "\n*（比賽期間隨時輸入 `!賽程表` 可查看即時對戰樹狀圖）*\n\n⏳ 3 秒後開始本輪第一場團戰！",
                file=discord.File(fp=io.BytesIO(img_bytes), filename=f"team_bracket_r{round_num}.png"),
            )
            await asyncio.sleep(3)

            next_round_teams: list[tuple[str, list[discord.abc.User]]] = list(bye_teams)

            for match_idx, (t1, t2) in enumerate(pairs, start=1):
                match_slot = curr_round_slots[num_byes + match_idx - 1]
                match_slot["status"] = "live"

                t1_name, t1_members = t1
                t2_name, t2_members = t2
                await real_channel.send(
                    f"🔔 **【第 {round_num} 輪・第 {match_idx}/{len(pairs)} 場】** **【{t1_name}】** 🆚 **【{t2_name}】** 準備上場！"
                )

                GUESS_ACTIVE_CHANNELS.discard(channel_id)
                win_side = await start_team_duel_session(
                    real_channel,
                    team1_name=t1_name,
                    team1_members=t1_members,
                    team2_name=t2_name,
                    team2_members=t2_members,
                    category=category,
                    diff_val=diff_val,
                    pool_key=pool_key,
                    game_mode=game_mode,
                    song_mode=song_mode,
                    initial_hp=initial_hp,
                )
                GUESS_ACTIVE_CHANNELS.add(channel_id)

                win_team = t1 if win_side == 1 else t2
                match_slot["status"] = "done"
                match_slot["winner"] = _team_label(win_team)
                next_round_teams.append(win_team)

                if match_idx < len(pairs):
                    await real_channel.send(f"🎉 **【{win_team[0]}】** 晉級下一輪！3 秒後進行本輪下一場比賽...")
                    await asyncio.sleep(3)

            active_teams = next_round_teams
            round_num += 1

        champ_name, champ_members = active_teams[0]
        TOURNAMENT_STATES[channel_id]["champion"] = _team_label(active_teams[0])
        final_bracket_bytes = await asyncio.to_thread(_render_bracket_image_sync, TOURNAMENT_STATES[channel_id])

        # 獎勵門檻：至少 4 名參賽玩家且每場團隊血量 >= 50 HP
        MIN_TEAM_PLAYERS = 4
        MIN_TEAM_HP = 50
        qualifies_reward = (total_team_players >= MIN_TEAM_PLAYERS and initial_hp >= MIN_TEAM_HP)

        champ_unlocked_list: list[tuple[discord.abc.User, str]] = []
        champ_mentions = " ".join(u.mention for u in champ_members)
        rank_cmd = "!猜歌排名" if is_song else "!猜圖排名"

        if qualifies_reward:
            for member in champ_members:
                u_title = add_guess_point(member, {}, points=5, category=score_cat)
                if u_title:
                    champ_unlocked_list.append((member, u_title))
            reward_text = f"🎁 冠軍隊伍每位成員皆額外獲得 **+5 分**總積分獎勵（已同步寫入 `{rank_cmd}`）！"
        else:
            reward_text = (
                f"ℹ️ 本屆總參賽人數為 `{total_team_players}` 人、每場團隊血量 `{initial_hp} HP` "
                f"（未達發獎門檻：`>= {MIN_TEAM_PLAYERS} 人` 且 `>= {MIN_TEAM_HP} HP`），故不另行發放額外 `+5 分` 獎勵。"
            )

        await real_channel.send(
            f"👑🎊 **【osu!mania 團體錦標賽圓滿落幕！】** 🎊👑\n"
            f"🏆 恭喜本屆總冠軍隊伍：**【{champ_name}】**（{champ_mentions}）！\n"
            f"{reward_text}",
            file=discord.File(fp=io.BytesIO(final_bracket_bytes), filename="team_bracket_final.png"),
        )
        for member, u_title in champ_unlocked_list:
            await notify_pp_title_unlocked(real_channel, member, u_title)

    finally:
        GUESS_ACTIVE_CHANNELS.discard(channel_id)

# ================= 20 題字元猜歌小遊戲模組（賺取 TP） =================

WORDLE20_ACTIVE_CHANNELS: set[int] = set()
WORDLE20_SCORE_FILE = BASE_DIR / "wordle20_scores.json"


def _load_wordle20_scores() -> dict[str, dict]:
    if not WORDLE20_SCORE_FILE.exists():
        return {}
    try:
        with WORDLE20_SCORE_FILE.open("r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_wordle20_scores(data: dict[str, dict]) -> None:
    try:
        with WORDLE20_SCORE_FILE.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[Bridge] 儲存 wordle20_scores.json 失敗: {e}", flush=True)


def _add_wordle20_point(user: discord.abc.User, session_pts: dict[int, int], pts: int) -> int:
    if pts <= 0:
        return 0
    actual_tp, _, _ = ts.add_user_tp(user, pts)
    session_pts[user.id] = session_pts.get(user.id, 0) + max(0, actual_tp)

    scores = _load_wordle20_scores()
    uid_str = str(user.id)
    entry = scores.get(uid_str) if isinstance(scores.get(uid_str), dict) else {"name": user.display_name, "score": 0}
    entry["name"] = user.display_name
    entry["score"] = int(entry.get("score", 0)) + max(0, actual_tp)
    scores[uid_str] = entry
    _save_wordle20_scores(scores)
    return actual_tp


def _collect_wordle20_candidates() -> list[tuple[str, str]]:
    """收集本地圖庫候選 (url, status_hint)，優先整合 ranked+loved 與 ranked 清單"""
    pool: list[tuple[str, str]] = []
    seen_ids: set[str] = set()

    for fname, status_hint in [
        ("mania_4k_maps ranked+loved.txt", "unknown"),
        ("mania_4k_mapsranked.txt", "ranked"),
    ]:
        fpath = BASE_DIR / fname
        if not fpath.exists():
            continue
        try:
            with fpath.open("r", encoding="utf-8") as f:
                for line in f:
                    u = line.strip()
                    if not u:
                        continue
                    sid = extract_guess_beatmapset_id(u)
                    key = sid or u
                    if key in seen_ids:
                        continue
                    seen_ids.add(key)
                    pool.append((u, status_hint))
        except Exception:
            continue

    random.shuffle(pool)
    return pool


def _fetch_wordle20_item_sync(url: str, fallback_status: str) -> Optional[dict]:
    """抓取單一譜面資訊；若歌名長度 > 20 字元則略過（回傳 None）"""
    set_id = extract_guess_beatmapset_id(url)
    if not set_id:
        return None

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    page_url = f"https://osu.ppy.sh/beatmapsets/{set_id}"
    resp = requests.get(page_url, headers=headers, timeout=10)
    resp.raise_for_status()

    json_match = re.search(
        r'<script id="json-beatmapset" type="application/json">\s*({.*?})\s*</script>',
        resp.text,
        re.DOTALL,
    )
    if not json_match:
        return None

    data = json.loads(json_match.group(1))
    title = html.unescape(str(data.get("title") or "")).strip()
    title_uni = html.unescape(str(data.get("title_unicode") or "")).strip()
    chosen_title = title or title_uni

    # 限制抓取歌曲時不抓字數超過 20 字的歌
    if not chosen_title or len(chosen_title) > 20:
        return None

    raw_status = str(data.get("status") or fallback_status).lower()
    if "loved" in raw_status:
        map_status = "loved"
    elif "ranked" in raw_status or "approved" in raw_status:
        map_status = "ranked"
    else:
        map_status = "loved" if fallback_status == "loved" else "ranked"

    # 判斷 4K / 7K（從 beatmaps 清單或版本名稱推估）
    key_type = "4k"
    beatmaps = data.get("beatmaps") or []
    if isinstance(beatmaps, list) and beatmaps:
        mania_cs_list = [
            int(round(float(bm.get("cs", 4))))
            for bm in beatmaps
            if isinstance(bm, dict) and str(bm.get("mode", "mania")).lower() in ("mania", "3")
        ]
        if mania_cs_list:
            # 若包含 7K 則標記 7k，否則 4k
            key_type = "7k" if any(cs >= 6 for cs in mania_cs_list) else "4k"
    else:
        if re.search(r"\b7k\b", json_match.group(1), re.IGNORECASE):
            key_type = "7k"

    return {
        "set_id": set_id,
        "url": url,
        "title": chosen_title,
        "key_type": key_type,
        "status": map_status,
        "solved": False,
        "solved_by": "",
    }


def _render_single_masked_title(title: str, revealed_chars: set[str], solved: bool) -> str:
    """將歌名渲染為遮罩字串：空白保留，未猜中時以 * 取代未翻開字元"""
    if solved:
        return title
    out: list[str] = []
    for ch in title:
        if ch.isspace():
            out.append(" ")
        elif ch.lower() in revealed_chars:
            out.append(ch)
        else:
            out.append("*")
    return "".join(out)


def _count_remaining_stars(title: str, revealed_chars: set[str], solved: bool) -> int:
    """計算該歌名目前還有多少個 * 沒被翻開"""
    if solved:
        return 0
    return sum(1 for ch in title if (not ch.isspace()) and (ch.lower() not in revealed_chars))


def _build_wordle20_board_text(
    items: list[dict],
    revealed_chars: list[str],
    status_banner: str = "",
    session_pts: Optional[dict[int, int]] = None,
) -> str:
    guessed_disp = ", ".join(revealed_chars) if revealed_chars else "無"
    solved_cnt = sum(1 for it in items if it["solved"])

    lines: list[str] = []
    if status_banner:
        lines.append(status_banner)
    lines.append(f"**guessed:** `{guessed_disp}`  ｜  已解開：`{solved_cnt} / {len(items)}`")
    lines.append("```text")
    for idx, it in enumerate(items, start=1):
        masked = _render_single_masked_title(it["title"], set(revealed_chars), it["solved"])
        suffix = f"  ✔ ({it['solved_by']})" if it["solved"] else ""
        lines.append(f"{idx:>2}. {masked}{suffix}")
    lines.append("```")

    if session_pts:
        rank_sorted = sorted(session_pts.items(), key=lambda x: x[1], reverse=True)[:5]
        pts_txt = "、".join(f"<@{uid}> `{p} TP`" for uid, p in rank_sorted)
        lines.append(f"🏅 **本局得分**：{pts_txt}")

    lines.append(
        "• **猜歌名**：輸入 `<題號> <歌名>`（例：`12 vend`）→ 猜中得 **剩餘 `*` 數量點 TP** 並公布該題答案\n"
        "• **翻字母**：輸入 `翻開 <字元>` 或 `reveal <字元>`（例：`翻開 h`）→ 翻開所有該字元並重繪表格\n"
        "• **結束**：輸入 `stop` 或 `結束` 可提前結束本局"
    )
    return "\n".join(lines)[:1990]


async def start_wordle20_game_session(channel):
    channel_id = getattr(channel, "id", None)
    if not channel_id or (isinstance(channel, SlashChannelProxy) and not getattr(channel._interaction, "channel", None)):
        await channel.send("⚠️ 此小遊戲需要即時讀取頻道聊天訊息，請在伺服器頻道中遊玩。")
        return

    real_channel = channel._interaction.channel if isinstance(channel, SlashChannelProxy) else channel
    if real_channel is None:
        await channel.send("⚠️ 無法讀取目前頻道的聊天訊息。")
        return

    if channel_id in WORDLE20_ACTIVE_CHANNELS:
        await channel.send("⚠️ 這個頻道已經有一場「20 題字元猜歌」正在進行中！")
        return

    candidates = _collect_wordle20_candidates()
    if not candidates:
        await channel.send("❌ 找不到可用的 mania 圖庫檔案！")
        return

    WORDLE20_ACTIVE_CHANNELS.add(channel_id)
    loading_msg = await channel.send("🎲 正在從 mania 圖庫隨機抽取 **20 張**（字數 ≤ 20 字）並統計譜面資訊，請稍候...")

    try:
        items: list[dict] = []
        for url, status_hint in candidates:
            if len(items) >= 20:
                break
            try:
                fetched = await asyncio.to_thread(_fetch_wordle20_item_sync, url, status_hint)
                if fetched:
                    items.append(fetched)
            except Exception:
                continue

        if len(items) < 20:
            await loading_msg.edit(
                content=f"⚠️ 符合條件（歌名 ≤ 20 字且可解析）的曲目僅抓到 `{len(items)}` 張，無法湊滿 20 題，已取消開局。"
            )
            return

        c4k = sum(1 for it in items if it["key_type"] == "4k")
        c7k = sum(1 for it in items if it["key_type"] == "7k")
        c_ranked = sum(1 for it in items if it["status"] == "ranked")
        c_loved = sum(1 for it in items if it["status"] == "loved")

        summary_text = (
            f"📊 **本局 20 張圖庫統計**：\n"
            f"• **鍵制分佈**：`4K` × **{c4k}** 張 ｜ `7K` × **{c7k}** 張\n"
            f"• **狀態分佈**：`Ranked` × **{c_ranked}** 張 ｜ `Loved` × **{c_loved}** 張\n"
            f"• **規則**：歌名皆 ≤ 20 字；猜中時每剩 `1` 個 `*` 額外多給 `1 TP`！"
        )

        revealed_chars: list[str] = []
        session_pts: dict[int, int] = {}
        board_text = _build_wordle20_board_text(items, revealed_chars, status_banner=summary_text, session_pts=session_pts)
        board_msg = await loading_msg.edit(content=board_text)

        def check(msg: discord.Message):
            return msg.channel.id == real_channel.id and not msg.author.bot

        idle_timeouts = 0
        while True:
            if all(it["solved"] for it in items):
                final_txt = _build_wordle20_board_text(
                    items,
                    revealed_chars,
                    status_banner="🎊 **恭喜！全部 20 首歌曲皆已猜中，本局圓滿結束！**",
                    session_pts=session_pts,
                )
                await real_channel.send(final_txt)
                break

            try:
                msg = await dc_client.wait_for("message", check=check, timeout=180.0)
            except asyncio.TimeoutError:
                idle_timeouts += 1
                if idle_timeouts >= 2:
                    await real_channel.send("⏰ 連續閒置過久，20 題字元猜歌已自動結束。")
                    break
                continue

            raw_txt = msg.content.strip()
            low_txt = raw_txt.lower()

            if low_txt in ("!stop", "stop", "結束", "!結束"):
                await real_channel.send(
                    _build_wordle20_board_text(
                        items,
                        revealed_chars,
                        status_banner=f"🛑 {msg.author.mention} 結束了本局 20 題字元猜歌！",
                        session_pts=session_pts,
                    )
                )
                break

            # 情況 2：翻開指定字元（例如：翻開 h / 翻開a / reveal h）
            m_rev = re.match(r"^(?:!)?(?:翻開|reveal)\s*(.+)$", raw_txt, flags=re.IGNORECASE)
            if m_rev:
                target_ch = m_rev.group(1).strip().lower()
                if len(target_ch) != 1 or target_ch.isspace():
                    await real_channel.send("⚠️ 請輸入單一字元，例如：`翻開 h` 或 `翻開 a`。")
                    continue
                idle_timeouts = 0
                if target_ch in revealed_chars:
                    await real_channel.send(f"ℹ️ 字元 `{target_ch}` 已經在 `guessed` 裡翻開過囉！")
                    continue
                revealed_chars.append(target_ch)
                hit_count = sum(
                    1
                    for it in items
                    if not it["solved"]
                    for ch in it["title"]
                    if ch.lower() == target_ch
                )
                banner = f"🔍 {msg.author.mention} 翻開了字元 **`{target_ch}`**（本輪未解開題目中共出現 `{hit_count}` 次）"
                board_msg = await real_channel.send(
                    _build_wordle20_board_text(items, revealed_chars, status_banner=banner, session_pts=session_pts)
                )
                continue

            # 情況 1：猜特定題號歌名（例如：12 vend）
            m_guess = re.match(r"^(\d{1,2})\s+(.+)$", raw_txt)
            if m_guess:
                q_num = int(m_guess.group(1))
                guess_str = m_guess.group(2).strip()
                if not (1 <= q_num <= len(items)):
                    await real_channel.send(f"⚠️ 題號請輸入 `1` 到 `{len(items)}` 之間的數字。")
                    continue

                target_item = items[q_num - 1]
                if target_item["solved"]:
                    await real_channel.send(f"ℹ️ 第 `{q_num}` 題已經被猜中囉！答案是 **`{target_item['title']}`**。")
                    continue

                idle_timeouts = 0
                g_raw = re.sub(r"\s+", "", guess_str).lower()
                t_raw = re.sub(r"\s+", "", target_item["title"]).lower()
                g_norm = normalize_guess_text(guess_str)
                t_norm = normalize_guess_text(target_item["title"])

                is_hit = False
                if g_raw and g_raw == t_raw:
                    is_hit = True
                elif g_norm and t_norm:
                    if g_norm == t_norm:
                        is_hit = True
                    elif len(t_norm) >= 4 and len(g_norm) >= max(3, int(len(t_norm) * 0.6)) and g_norm in t_norm:
                        is_hit = True
                    elif difflib.SequenceMatcher(None, g_norm, t_norm).ratio() >= 0.82:
                        is_hit = True

                if not is_hit:
                    await real_channel.send(f"❌ {msg.author.mention} 猜第 `{q_num}` 題為 `{guess_str}` — **猜錯囉！**")
                    continue

                rem_stars = _count_remaining_stars(target_item["title"], set(revealed_chars), solved=False)
                reward_pts = max(1, rem_stars)
                target_item["solved"] = True
                target_item["solved_by"] = msg.author.display_name
                granted = _add_wordle20_point(msg.author, session_pts, reward_pts)

                banner = (
                    f"🎉 {msg.author.mention} 猜中第 **`{q_num}`** 題！答案是：**`{target_item['title']}`**\n"
                    f"✨ 該題剩餘 `{rem_stars}` 個 `*` → 獲得 **`+{granted} TP`**！"
                )
                board_msg = await real_channel.send(
                    _build_wordle20_board_text(items, revealed_chars, status_banner=banner, session_pts=session_pts)
                )
                continue

    finally:
        WORDLE20_ACTIVE_CHANNELS.discard(channel_id)

# ================= 複製文填空小遊戲模組（純娛樂，不計入積分與 pp） =================

FILL_BLANK_ACTIVE_CHANNELS: set[int] = set()


def _create_copy_blank_puzzle() -> tuple[str, str, str]:
    """
    從 Copy_REPLIES 隨機抽取一則複製文並挖掉其中一個詞彙。
    回傳: (挖空後的題目文字, 正確答案詞彙, 完整原文)
    """
    valid_texts = [t.strip() for t in Copy_REPLIES if len(t.strip()) >= 15]
    full_text = random.choice(valid_texts)

    # 過濾掉網址後，抓取長度 2~6 字的連續中文詞塊或英文單字作為候選挖空詞
    text_no_urls = re.sub(r"https?://\S+", "", full_text)
    candidates: list[str] = []

    # 1. 抓取英文詞彙 (2~12字元)
    for m in re.finditer(r"[A-Za-z0-9]{2,12}", text_no_urls):
        candidates.append(m.group(0))

    # 2. 從連續中文字串中切出 2~4 個字的片段作為候選詞
    for m in re.finditer(r"[\u4e00-\u9fff]{2,}", text_no_urls):
        chunk = m.group(0)
        if len(chunk) <= 4:
            candidates.append(chunk)
        else:
            # 隨機取幾個 2~4 字的子片段
            for _ in range(min(4, len(chunk) - 1)):
                seg_len = random.randint(2, min(4, len(chunk)))
                start = random.randint(0, len(chunk) - seg_len)
                candidates.append(chunk[start:start + seg_len])

    # 排除太常見的無意義虛詞
    stop_words = {"我們", "你們", "他們", "這個", "那個", "什麼", "怎麼", "因為", "所以", "但是", "不過", "如果", "就是", "可以", "真的", "覺得", "知道", "現在", "這樣", "那樣"}
    filtered = [c for c in set(candidates) if c not in stop_words and c in full_text]

    if not filtered:
        # 保底方案：直接從原文中段截取 3 個非空白字元
        mid = len(full_text) // 2
        answer = re.sub(r"\s+", "", full_text[mid:mid + 6])[:3] or full_text[:2]
    else:
        answer = random.choice(filtered)

    # 只替換第一個出現的位置為挖空框
    masked_text = full_text.replace(answer, " **【 ？？？ 】** ", 1)
    # 若複製文過長，只截取挖空處前後各約 160 字顯示，避免洗版或超過 Discord 2000 字上限
    blank_pos = masked_text.find("**【 ？？？ 】**")
    if len(masked_text) > 450 and blank_pos != -1:
        start_idx = max(0, blank_pos - 160)
        end_idx = min(len(masked_text), blank_pos + 180)
        prefix = "……" if start_idx > 0 else ""
        suffix = "……" if end_idx < len(masked_text) else ""
        masked_text = f"{prefix}{masked_text[start_idx:end_idx]}{suffix}"

    return masked_text, answer, full_text


async def start_copy_fill_blank_session(channel):
    """啟動連續複製文填空挑戰（自動進行下一題、計入填空積分榜、不發放 pp）"""
    channel_id = getattr(channel, "id", None)
    if not channel_id or (isinstance(channel, SlashChannelProxy) and not getattr(channel._interaction, "channel", None)):
        await channel.send("⚠️ 複製文填空需要即時讀取頻道聊天訊息，請在**已邀請本機器人的伺服器頻道**中遊玩。")
        return

    real_channel = channel._interaction.channel if isinstance(channel, SlashChannelProxy) else channel
    if real_channel is None:
        await channel.send("⚠️ 無法讀取目前頻道的聊天訊息，請在伺服器頻道啟動 `/填空`。")
        return

    if channel_id in FILL_BLANK_ACTIVE_CHANNELS:
        await channel.send("⚠️ 這個頻道目前已經有一場複製文填空正在進行中囉！")
        return

    FILL_BLANK_ACTIVE_CHANNELS.add(channel_id)
    session_scores: dict[int, dict] = {}
    consecutive_timeouts = 0
    MAX_CONSECUTIVE_TIMEOUTS = 3
    round_num = 1

    try:
        await channel.send(
            "📝 **【經典複製文填空連續挑戰開始！】**（每題限時 **60 秒**｜計入 `!填空排名`，不發放 pp）\n"
            "• 答對獲得 **+1 分**並自動進入下一題！\n"
            "• 輸入 `hint`（或 `提示`）可看首字提示；輸入 `skip` 跳過本題；輸入 `stop` 手動結束遊戲；**連續 3 題無人作答將自動結束**！"
        )

        def check(msg: discord.Message):
            return msg.channel.id == real_channel.id and not msg.author.bot

        while True:
            masked_text, answer, full_text = _create_copy_blank_puzzle()

            await real_channel.send(
                f"📝 **【第 {round_num} 題｜複製文填空】**（限時 **60 秒**｜被挖掉 `{len(answer)}` 個字）：\n\n"
                f">>> {masked_text}\n\n"
                "*直接輸入答案搶答；輸入 `hint` 看首字提示；輸入 `skip` 跳過本題；輸入 `stop` 結束遊戲*"
            )

            end_time = asyncio.get_running_loop().time() + 60.0
            hint_used = False
            continue_next_round = False

            while True:
                remaining = end_time - asyncio.get_running_loop().time()
                if remaining <= 0:
                    consecutive_timeouts += 1
                    if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                        await real_channel.send(
                            f"⏰ **時間到！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，複製文填空自動結束。**\n"
                            f"🔑 **本題正確答案**：`{answer}`\n\n"
                            f"{format_session_leaderboard(session_scores, is_final=True)}"
                        )
                        continue_next_round = False
                    else:
                        await real_channel.send(
                            f"⏰ **時間到！無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                            f"🔑 **正確答案**：`{answer}`\n\n"
                            f"{format_session_leaderboard(session_scores, is_final=False)}"
                        )
                        continue_next_round = True
                    break

                try:
                    msg = await dc_client.wait_for("message", check=check, timeout=remaining)
                    guess_raw = msg.content.strip()
                    guess_low = guess_raw.lower()

                    if guess_low in ("!stop", "stop"):
                        await real_channel.send(
                            f"🛑 {msg.author.mention} **手動結束了複製文填空遊戲！**\n"
                            f"🔑 **本題正確答案**：`{answer}`\n\n"
                            f"{format_session_leaderboard(session_scores, is_final=True)}"
                        )
                        continue_next_round = False
                        break

                    if guess_low in ("!skip", "skip"):
                        consecutive_timeouts = 0
                        await real_channel.send(
                            f"⏭️ {msg.author.mention} **選擇了跳過！自動進入下一題！**\n"
                            f"🔑 **正確答案**：`{answer}`\n\n"
                            f"{format_session_leaderboard(session_scores, is_final=False)}"
                        )
                        continue_next_round = True
                        break

                    if guess_low in ("!hint", "hint", "!提示", "提示"):
                        if hint_used:
                            await real_channel.send(f"💡 已經提示過囉！總共 `{len(answer)}` 個字，第一個字是 **`{answer[0]}`**。")
                        else:
                            hint_used = True
                            await real_channel.send(f"💡 **提示**：總共 `{len(answer)}` 個字，第一個字是 **`{answer[0]}`**！")
                        continue

                    guess_norm = normalize_guess_text(cc.convert(guess_raw))
                    target_norm = normalize_guess_text(cc.convert(answer))
                    if guess_norm == target_norm or (len(target_norm) >= 3 and difflib.SequenceMatcher(None, guess_norm, target_norm).ratio() >= 0.8):
                        consecutive_timeouts = 0
                        add_guess_point(msg.author, session_scores, points=1, category="fill_blank", grant_pp=False)
                        await real_channel.send(
                            f"🎉 恭喜 {msg.author.mention} **聖經熟讀大師！答對了！（+1 分，不計入 pp）**\n"
                            f"🔑 **完整答案**：`{answer}`\n\n"
                            f"{format_session_leaderboard(session_scores, is_final=False)}"
                        )
                        continue_next_round = True
                        break

                except asyncio.TimeoutError:
                    consecutive_timeouts += 1
                    if consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                        await real_channel.send(
                            f"⏰ **時間到！已連續 {MAX_CONSECUTIVE_TIMEOUTS} 題無人作答，複製文填空自動結束。**\n"
                            f"🔑 **本題正確答案**：`{answer}`\n\n"
                            f"{format_session_leaderboard(session_scores, is_final=True)}"
                        )
                        continue_next_round = False
                    else:
                        await real_channel.send(
                            f"⏰ **時間到！無人答對（連續無人作答 {consecutive_timeouts}/{MAX_CONSECUTIVE_TIMEOUTS} 次），自動進入下一題！**\n"
                            f"🔑 **正確答案**：`{answer}`\n\n"
                            f"{format_session_leaderboard(session_scores, is_final=False)}"
                        )
                        continue_next_round = True
                    break

            if not continue_next_round:
                break
            round_num += 1
            await asyncio.sleep(2)
    finally:
        FILL_BLANK_ACTIVE_CHANNELS.discard(channel_id)

# ================= 更新日誌模組（僅限 Slash 指令 /更新日誌，每次更新各占一頁） =================


CHANGELOG_PAGES: list[dict[str, str]] = [
{
        "title": "📌 v2.6｜新增 !修練 快捷指令與 !狀態 / !status 狀態面板",
        "body": (
            "• **新增 `!修練`（`!train`）**：直接開啟修練面板，操作體驗與 `/修練` 一致\n"
            "• **新增 `!狀態` / `!status`（`/狀態`）**：一覽本小時剩餘遊玩次數（含整點重置倒數）、今日剩餘段位挑戰次數、TP/GP 剩餘點數與今日 TP 上限進度\n"
            "• **說明同步更新**：修正 `!指令` 中段位每日次數的舊文案並補充狀態面板說明"
        ),
    },
{
        "title": "📌 v2.5｜新增外設商店（GP）、九維雷達名片與模擬引擎升級",
        "body": (
            "• **新增外設裝備商店（`!商店` / `/商店`）**：遊玩 `!遊玩` 隨機掉落裝備點數 **`GP`**，可購買 9 大能力專屬 4 階外設永久強化戰力\n"
            "• **新增個人雷達名片（`!名片` / `/名片`）**：自動繪製九維能力雷達圖，顯示段位、流派稱號、總 PP、最高 BP 與外設進度\n"
            "• **簽到獎勵升級**：`!簽到` / `/簽到` 除 `50 TP` 外，額外加贈 **`+2` 次**今日段位挑戰次數\n"
            "• **模擬引擎與判定修復**：修正 `rosu-pp-py` 預設 Lazer 模式導致低準度 LN 圖異常給分的問題；將 `Coordination` 升級為真正的 LN 鎖指偵測，並優化 ScoreV2 尾判計算與 LN 段位難度階梯"
        ),
    },
{
        "title": "📌 v2.4｜新增每日簽到獎勵、段位次數調升與符號歌名修復",
        "body": (
            "• **新增 `!簽到` / `/簽到`**：每日簽到可領取 **`50 TP`**（**不計入**每日 `200 TP` 上限），每天 `00:00` 重置\n"
            "• **段位挑戰次數調升**：`!段位` 每日挑戰上限由 `3` 次提高為 **`10` 次**\n"
            "• **修復字元猜歌判定**：修正 `!字元猜歌` 遇到純符號歌名（如 `-+`）時被過濾為空字串而無法猜中的問題"
        ),
    },
{
        "title": "📌 v2.3｜新增「20 題字元猜歌」小遊戲與排行榜每頁 5 筆排版",
        "body": (
            "• **新增 `!字元猜歌` / `!20猜歌`**：隨機抽取 20 張歌名 ≤ 20 字的 mania 圖庫曲目並統計 4K/7K 與 Ranked/Loved 數量\n"
            "• **猜歌與翻字元玩法**：支援 `<題號> <歌名>`（如 `12 vend`）猜歌名與 `翻開 <字元>`（如 `翻開 h`）翻開全表字元，猜中依剩餘 `*` 數發放 `TP`\n"
            "• **榜單版面優化**：`!bp` 與 `!topplay` 每頁上限統一調整為 `5` 筆，翻頁閱讀更清爽"
        ),
    },
{
        "title": "📌 v2.2｜新增 !bp / !topplay 排行榜、非線性成長與段位別名",
        "body": (
            "• **新增 `!bp [@玩家]`**：可翻頁查看自己或指定玩家模擬打圖 PP 排名前 **100** 的 BP 清單（每頁 10 筆，含權重、準度與 Mods）\n"
            "• **新增 `!topplay`**：可翻頁查看目前全服所有玩家中，PP 最高的 **100** 筆單次模擬成績\n"
        ),
    },
{
        "title": "📌 v2.1｜整點重置遊玩次數、/說明 分類指南與賽事獎勵門檻",
        "body": (
            "• **整點重置次數**：`!遊玩` 每小時 10 次上限改為每逢台灣整點重置，並提示下次重置時間\n"
            "• **新增 `/說明` 指令**：整合各系統分類詳細用法與下拉選單切換，方便快速查閱操作規則\n"
            "• **賽事獎勵門檻**：個人錦標賽（需 `>= 4` 人且血量 `>= 30 HP`）與團體賽（需 `>= 4` 人且血量 `>= 50 HP`）達標才發放額外 `+5 分` 獎勵"
        ),
    },
{
        "title": "📌 v2.0｜修練系統、模擬打圖與段位稱號大改版",
        "body": (
            "• **TP 系統**：原貨幣更名為 `TP`（每日上限 `200 TP`），新增 `/tp`、`/tp排行`（`!tp`、`!tp排行`），舊餘額已自動轉移\n"
            "• **修練面板**：新增 `/修練` 下拉選單介面，消耗 `TP` 升級九大實力指標（Lv.0～100）\n"
            "• **模擬打圖**：新增 `!遊玩 <連結/ID> [DT/HT/HR/V2]`（每小時限 10 次，限 4K Ranked），並計算獲得的 PP（HR 享 1.08x 加成），`/pp` 與 `/pp排行` 改為官網加權 PP 榜\n"
            "• **段位稱號**：移除舊 TP 稱號，改為 `!段位 <段位>`（每日限 3 次；常規 1～θ 門檻 96%、LN 1～夜風門檻 97% 且強制 ScoreV2），稱號顯示為 `[常規/LN]`"
        ),
    },
{
     "title": "📌 v1.8｜pp 拆分累積/當前餘額與稱號系統",
     "body": (
         "• 拆分 `pp`（當前可用貨幣）與 `total_pp`（累積 pp），花費當前 pp 不影響稱號\n"
         "• 累積 pp 每 10 pp 升一段（`[一段]`～`[十段]`），後續達 `200/400/700/1000/1500/3000/5000/10000` pp 解鎖 `[α]`～`[θ]`\n"
         "• 既有玩家已自動補齊稱號，新達標玩家解鎖時會跳出恭喜訊息"
     ),
 },
    {
        "title": "📌 v1.7｜對戰連續跳過扣血 1 HP 保底",
        "body": (
            "• 調整單挑與團體賽的連續跳過扣血規則：血量高於 `1 HP` 時才扣除 `1 HP`，最低保留 `1 HP`，避免雙方同時扣到歸零同歸於盡"
        ),
    },
    {
        "title": "📌 v1.6｜地獄第 1 階段 5 分、填空積分與填空排行",
        "body": (
            "• 猜圖「局部模糊（`blur_crop`）」與猜歌「地獄混搭（`hell`）」第 1 階段答對得分提升至 **`+5 分`**\n"
            "• `!填空` 改為累計獨立積分（`fill_blank_scores.json`），答對 `+1 分` 但**不發放 pp**\n"
            "• 新增 `!填空排名`、`!填空排行` 與 `/填空排名` 查看填空總積分排行榜"
        ),
    },
    {
        "title": "📌 v1.5｜猜歌「地獄混搭」模式與填空自動連題",
        "body": (
            "• 新增 `!猜歌 進階 限時` / `!猜歌 地獄` 混搭模式（`0.5s倒放` → `1s 2x高音` → `5s 0.75x低音` → `全部原速`）\n"
            "• `!填空` 改為與猜圖相同的連續出題迴圈，答對或跳過自動進入下一題，連續 3 題無人作答自動結束"
        ),
    },
    {
        "title": "📌 v1.4｜猜歌「限時」4 階段模式",
        "body": (
            "• 新增 `!猜歌 限時` 與 `/猜歌` 限時選項，分為 `0.5 秒` → `1 秒` → `5 秒` → `全部` 四階段\n"
            "• 限時片段改為從預覽開頭 `0.0s` 依秒數裁切，維持第 1 階段高分與單挑 `10/7/4/1 HP` 扣血"
        ),
    },
    {
        "title": "📌 v1.3｜猜歌附原速音檔、連跳扣血與複製文填空",
        "body": (
            "• 猜歌公布答案時透過 `_build_song_answer_files` 同步附上原速音檔\n"
            "• 1v1 單挑與團體賽中，連續第 2 次跳過起雙方各扣 `1 HP` 並判定血量歸零 K.O.\n"
            "• 新增複製文填空小遊戲（`!填空` / `/填空`），隨機挖空詞彙搶答"
        ),
    },
    {
        "title": "📌 v1.2｜pp 貨幣系統與排行榜",
        "body": (
            "• 新增 `pp_balances.json` 錢包儲存，玩家答題獲得積分時同步發放等量 `pp`\n"
            "• 新增 `!pp [@玩家]`、`/pp` 查詢餘額，以及 `!pp排行`、`/pp排行` 查看全服排行"
        ),
    },
    {
        "title": "📌 v1.1｜防投機猜詞過濾（屏蔽版本後綴）",
        "body": (
            "• 在 `is_valid_guess_answer` 屏蔽單獨輸入 `tv size`、`cut ver`、`short ver` 等版本詞彙\n"
            "• 歌名與作答比對前先剝離括號或尾端版本標籤，避免短歌名被子字串比例誤判得分"
        ),
    },
    {
        "title": "📌 v1.0｜團體賽指令路由與函式清理",
        "body": (
            "• 補齊 `!猜歌` 與 `!猜圖` 中 `團體賽`（`team`）的指令路由，正確啟動團體單敗淘汰大廳\n"
            "• 清理重複貼上的團體對戰函式，避免維護時改到舊版本"
        ),
    },
]



def _build_changelog_embed(page_index: int) -> discord.Embed:
    total = len(CHANGELOG_PAGES)
    idx = max(0, min(total - 1, page_index))
    page = CHANGELOG_PAGES[idx]
    embed = discord.Embed(
        title=f"📖 ManiaToolkit 更新日誌 — {page['title']}",
        description=page["body"],
        color=discord.Color.blurple(),
    )
    embed.set_footer(text=f"第 {idx + 1} / {total} 頁（每次更新獨立一頁）")
    return embed


class ChangelogPaginatorView(discord.ui.View):
    def __init__(self, author_id: int, page_index: int = 0, timeout: float = 180.0):
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.page_index = page_index
        self._sync_buttons()

    def _sync_buttons(self):
        self.prev_btn.disabled = (self.page_index <= 0)
        self.next_btn.disabled = (self.page_index >= len(CHANGELOG_PAGES) - 1)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("⚠️ 只有執行 `/更新日誌` 的指令發起者才能翻頁喔！", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="◀ 上一頁", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page_index = max(0, self.page_index - 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=_build_changelog_embed(self.page_index), view=self)

    @discord.ui.button(label="下一頁 ▶", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page_index = min(len(CHANGELOG_PAGES) - 1, self.page_index + 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=_build_changelog_embed(self.page_index), view=self)


@tree.command(name="更新日誌", description="查看機器人歷次更新日誌（每次更新各占一頁，可翻頁）")
@app_commands.describe(page="指定要直接開啟的頁碼（選填，預設第 1 頁）")
async def slash_changelog(interaction: discord.Interaction, page: Optional[app_commands.Range[int, 1, 99]] = None):
    start_idx = (page - 1) if page is not None else 0
    clamped_idx = max(0, min(len(CHANGELOG_PAGES) - 1, start_idx))
    view = ChangelogPaginatorView(author_id=interaction.user.id, page_index=clamped_idx)
    await interaction.response.send_message(embed=_build_changelog_embed(clamped_idx), view=view)

# ================= 娛樂與群組功能斜線指令（批次註冊） =================

FUN_SLASH_COMMANDS = {
    "b": ("隨機輸出一句 b 哥經典語錄 (!b)", True),
    "c": ("隨機輸出一句 c 哥經典語錄 (!c)", True),
    "複製文": ("隨機抽出一則經典複製文 (!複製文)", True),
    "聖經": ("輸出 c 哥傳世聖經 (!聖經)", False),
    "敲擊": ("測試機器人反應 (!敲擊)", False),
    "機器人教學": ("輸出機器人操作教學影片 (!機器人教學)", False),
}

def _register_fun_slash_command(cmd_name: str, cmd_desc: str, has_keyword: bool):
    if has_keyword:
        @tree.command(name=cmd_name, description=cmd_desc)
        @app_commands.describe(keyword="搜尋包含特定關鍵字的語錄（選填，留空則完全隨機）")
        async def _slash_fun_search(interaction: discord.Interaction, keyword: str = ""):
            raw_cmd = f"!{cmd_name} {keyword}".strip()
            await bridge_slash_to_bot(interaction, raw_cmd)
    else:
        @tree.command(name=cmd_name, description=cmd_desc)
        async def _slash_fun_plain(interaction: discord.Interaction):
            await bridge_slash_to_bot(interaction, f"!{cmd_name}")

for _name, (_desc, _has_kw) in FUN_SLASH_COMMANDS.items():
    _register_fun_slash_command(_name, _desc, _has_kw)


ob_ws = None
channel_map: dict[int, discord.abc.Messageable] = {}
file_registry: dict[str, str] = {}
msg_attachment_map: dict[int, list[dict]] = {}

def channel_to_group_id(channel_id: int) -> int:
    return int(channel_id % 900000000) + 100000000

async def onebot_loop():
    global ob_ws
    headers = {"X-Self-ID": "10000", "X-Client-Role": "Universal"}
    while True:
        try:
            async with websockets.connect(ONEBOT_WS_URL, additional_headers=headers) as ws:
                ob_ws = ws
                print("[Bridge] 已成功連接至本地 NoneBot2 OneBot V11 後端！")
                while True:
                    raw = await ws.recv()
                    data = json.loads(raw)
                    action = data.get("action")
                    params = data.get("params", {})
                    echo = data.get("echo")

                    if action in ("send_group_msg", "send_msg"):
                        group_id = int(params.get("group_id", 0))
                        target_channel = channel_map.get(group_id)
                        if target_channel:
                            await forward_to_discord(target_channel, params.get("message", []))

                    elif action == "send_group_forward_msg":
                        group_id = int(params.get("group_id", 0))
                        target_channel = channel_map.get(group_id)
                        if target_channel:
                            for node in params.get("messages", []):
                                content = node.get("data", {}).get("content", "")
                                await forward_to_discord(target_channel, content)

                    elif action == "upload_group_file":
                        group_id = int(params.get("group_id", 0))
                        target_channel = channel_map.get(group_id)
                        file_path = params.get("file", "")
                        file_name = params.get("name") or os.path.basename(file_path)
                        if target_channel and os.path.exists(file_path):
                            await target_channel.send(
                                content=f"已處理完成：`{file_name}`",
                                file=discord.File(file_path, filename=file_name)
                            )

                    elif action in ("get_group_file_url", "get_file"):
                        fid = params.get("file_id") or params.get("file", "")
                        local_path = file_registry.get(fid, "")
                        file_uri = f"file:///{local_path.replace(os.sep, '/')}" if local_path else ""
                        if echo:
                            await ws.send(json.dumps({
                                "status": "ok",
                                "retcode": 0,
                                "data": {"url": file_uri, "file": local_path},
                                "echo": echo
                            }))
                        continue

                    elif action == "get_msg":
                        req_msg_id = int(params.get("message_id", 0))
                        atts = msg_attachment_map.get(req_msg_id, [])
                        msg_segs = []
                        for a in atts:
                            msg_segs.append({
                                "type": "file",
                                "data": {
                                    "file": a["name"],
                                    "file_id": a["fid"],
                                    "file_size": str(a["size"]),
                                    "url": a["url"]
                                }
                            })
                        if echo:
                            await ws.send(json.dumps({
                                "status": "ok",
                                "retcode": 0,
                                "data": {
                                    "message_type": "group",
                                    "message_id": req_msg_id,
                                    "real_id": req_msg_id,
                                    "sender": {"user_id": 123456, "nickname": "Kloc"},
                                    "time": int(time.time()),
                                    "message": msg_segs,
                                    "raw_message": ""
                                },
                                "echo": echo
                            }))
                        continue

                    if echo:
                        await ws.send(json.dumps({
                            "status": "ok",
                            "retcode": 0,
                            "data": {"message_id": int(time.time() * 1000) % 1000000},
                            "echo": echo
                        }))
        except Exception as e:
            ob_ws = None
            print(f"[Bridge] 與本地 NoneBot2 連線中斷 ({e})，3 秒後自動重連...")
            await asyncio.sleep(3)

async def forward_to_discord(channel, message):
    if isinstance(message, str):
        if message.strip():
            await channel.send(format_bot_reply(message)[:2000])
        return

    text_parts = []
    files = []
    for idx, seg in enumerate(message):
        seg_type = seg.get("type")
        seg_data = seg.get("data", {})
        if seg_type == "text":
            text_parts.append(seg_data.get("text", ""))
        elif seg_type == "image":
            file_str = seg_data.get("file", "") or seg_data.get("url", "")
            if file_str.startswith("base64://"):
                img_bytes = base64.b64decode(file_str[9:])
                files.append(discord.File(io.BytesIO(img_bytes), filename=f"result_{idx}.png"))
            else:
                clean_path = file_str
                if clean_path.startswith("file:///"):
                    clean_path = clean_path[8:]
                elif clean_path.startswith("file://"):
                    clean_path = clean_path[7:]
                clean_path = os.path.normpath(clean_path)
                if os.path.exists(clean_path):
                    files.append(discord.File(clean_path, filename=os.path.basename(clean_path)))

    text_out = format_bot_reply("".join(text_parts)).strip()
    if text_out or files:
        await channel.send(content=text_out[:2000] if text_out else None, files=files)


async def process_discord_command(message):
    """統一處理來自一般頻道訊息與跨伺服器斜線指令的核心管線"""
    BRACKET_CMDS = ("!賽程表", "賽程表", "!對戰表", "對戰表", "!bracket", "bracket")
    content = message.content.strip()
    is_reply = message.reference is not None
    if not content and not message.attachments:
        return

    # 娛樂與說明指令無須依賴 OneBot2 連線即可直接回應
    if content == "!指令" or content.startswith("!指令 "):
        view = gs.GuideView(author_id=message.author.id, current_key="replay")
        await message.channel.send(embed=gs.build_guide_embed("replay"), view=view)
        return

    if content == "!敲擊" or content.startswith("!敲擊 "):
        await message.channel.send("敲你媽")
        return
    if content == "!機器人教學" or content.startswith("!機器人教學 "):
        video_path = BASE_DIR / "robot_tuto.mp4"
        if not video_path.exists():
            await message.channel.send("⚠️ 找不到影片檔案（`robot_tuto.mp4`）。")
            return
        await message.channel.send(
            file=discord.File(str(video_path), filename="robot_tuto.mp4"),
        )
        return
    if content.lower() == "!c" or content.lower().startswith("!c "):
        keyword = content[2:].strip()
        if keyword:
            matches = [q for q in C_REPLIES if keyword.lower() in q.lower()]
            if not matches:
                await message.channel.send(f"找不到包含 `{keyword}` 的 c 哥語錄。")
                return
            await message.channel.send(random.choice(matches))
        else:
            await message.channel.send(random.choice(C_REPLIES))
        return
    if content.lower() == "!b" or content.lower().startswith("!b "):
        keyword = content[2:].strip()
        if keyword:
            matches = [q for q in B_REPLIES if keyword.lower() in q.lower()]
            if not matches:
                await message.channel.send(f"找不到包含 `{keyword}` 的 b 哥語錄。")
                return
            await message.channel.send(random.choice(matches))
        else:
            await message.channel.send(random.choice(B_REPLIES))
        return

    if content.lower() == "!複製文" or content.lower().startswith("!複製文 "):
        keyword = content[4:].strip()
        if keyword:
            matches = [q for q in Copy_REPLIES if keyword.lower() in q.lower()]
            if not matches:
                await message.channel.send(f"找不到包含 `{keyword}` 的複製文。")
                return
            await message.channel.send(random.choice(matches))
        else:
            await message.channel.send(random.choice(Copy_REPLIES))
        return
    if content.lower() in ("!填空", "!複製文填空") or content.lower().startswith(("!填空 ", "!複製文填空 ")):
        dc_client.loop.create_task(start_copy_fill_blank_session(message.channel))
        return
    if content == "!聖經" or content.startswith("!聖經 "):
        await message.channel.send("""#單純的心得分享


我是台灣 VIBRO MANIP 玩家

jkcoco123 (cococola)


好吧 基本上已經把這遊戲玩壞了

接下來我還要玩什麼東西


老實說 我對mania已經失去興趣了

現在只是為了刷而刷

為了爭一口氣罷了


對這遊戲top的未來 只有一個想法

VIBRO TO WIN


目前成績嗎


E 段 雙子 NC HP PASS

D 段 耐力 日記 1.95x  HP PASS

D 段 火山 PINE NUIT  NC 都  HP PASS了


E 段 雙子 NC  66KPS

D 段 火山 NC  60KPS

而且都是 OD 9 HP 8.5


不用說  60KPS

光那個  66KPS

連sujak抖到啊黑顏都不太能穩


我其實一直在想

何謂天賦 何謂努力 何謂TOP 何謂 VIBRO


SILLY 是世界 # 3

他到現在 雙子1.0x 還有可能打到 FAIL

馬主更不用說了 OD 5.5 都很難 S


但 世界 #1 #2

早就 PASS E段多久了


難道 SILLY 不夠努力

難道 SILLY 付出的不夠多

難道 SILLY 沒有認真對待這遊戲


那這差距 到底為何存在呢?

我怎麼想 都是因為


天賦不夠罷了""")
        return
    if content.lower() in BRACKET_CMDS:
        t_state = TOURNAMENT_STATES.get(message.channel.id)
        if not t_state:
            await message.channel.send(
                "⚠️ 目前這個頻道還沒有進行中或剛結束的錦標賽紀錄喔！輸入 `!猜圖 錦標賽` 或 `!猜歌 錦標賽` 即可開賽。")
            return
        img_bytes = await asyncio.to_thread(_render_bracket_image_sync, t_state)
        await message.channel.send(
            content="📊 **當前錦標賽即時對戰賽程表**：",
            file=discord.File(fp=io.BytesIO(img_bytes), filename="bracket_live.png"),
        )
        return
    if content.lower() in ("!tp排行", "!tp排名", "!tprank") or content.lower().startswith(("!tp排行 ", "!tp排名 ")):
        await message.channel.send(ts.format_tp_leaderboard())
        return

    if content.lower() == "!tp" or content.lower().startswith("!tp "):
        target_user = message.mentions[0] if getattr(message, "mentions", None) else message.author
        info = ts.get_user_tp_info(target_user)
        shown = ts.format_player_name_with_dan(target_user.id, target_user.display_name)
        await message.channel.send(
            f"💰 **{shown}**\n"
            f"• **當前可用 TP**：`{info['tp']:,}` TP\n"
            f"• **累積獲得 TP**：`{info['total_tp']:,}` TP\n"
            f"• **今日已獲 TP**：`{info['daily_earned']} / {ts.DAILY_TP_CAP}` TP"
        )
        return

    if content.lower() in ("!pp排行", "!pp排名", "!pprank", "!ppleaderboard") or content.lower().startswith(
            ("!pp排行 ", "!pp排名 ")):
        await message.channel.send(ts.format_sim_pp_leaderboard())
        return

    if content.lower() == "!pp" or content.lower().startswith("!pp "):
        target_user = message.mentions[0] if getattr(message, "mentions", None) else message.author
        prof = ts.get_user_profile(target_user.id, target_user.display_name)
        w_pp = ts.calc_weighted_pp(prof["scores"])
        shown = ts.format_player_name_with_dan(target_user.id, target_user.display_name)
        await message.channel.send(
            f"🏆 **{shown}**\n• **模擬總 PP（加權）**：`{w_pp:,.2f}` pp（已打 `{len(prof['scores'])}` 張 Ranked 4K 圖）"
        )
        return
    if content.lower() in ("!bp", "!bplist", "!bps") or content.lower().startswith(("!bp ", "!bplist ", "!bps ")):
        target_user = message.mentions[0] if getattr(message, "mentions", None) else message.author
        await ts.handle_bp_command(message.channel, message.author, target_user)
        return

    if content.lower() in ("!topplay", "!topplays", "!全服top") or content.lower().startswith(
            ("!topplay ", "!topplays ")):
        await ts.handle_topplay_command(message.channel, message.author)
        return

    if content.lower() in ("!遊玩", "!play") or content.lower().startswith(("!遊玩 ", "!play ")):
        reply_url = ""
        if is_reply and message.reference.message_id:
            try:
                raw_ref = await dc_client.http.get_message(message.channel.id, message.reference.message_id)
                reply_url = extract_beatmap_from_raw(raw_ref)
            except Exception:
                pass
        dc_client.loop.create_task(
            ts.handle_play_command(message.channel, message.author, content, reply_url, get_osu_token)
        )
        return

    if content.lower() in ("!段位", "!dan") or content.lower().startswith(("!段位 ", "!dan ")):
        dc_client.loop.create_task(
            ts.handle_dan_command(message.channel, message.author, content, get_osu_token)
        )
        return
    if content.lower() in ("!簽到", "!daily", "!checkin") or content.lower().startswith(("!簽到 ", "!daily ")):
        ok, granted, cur_tp, total_tp = ts.claim_daily_checkin(message.author)
        shown = ts.format_player_name_with_dan(message.author.id, message.author.display_name)
        if not ok:
            await message.channel.send(f"⏳ {message.author.mention} 你今天已經簽到過囉！請明天 `00:00` 後再來領取。")
            return
        await message.channel.send(
            f"📅✅ **{shown}** 簽到成功！獲得 **`+{granted} TP`**（不計入每日 `200 TP` 上限）與 **`+{ts.DAILY_CHECKIN_DAN_BONUS}` 次今日段位挑戰次數**\n"
            f"• **當前可用 TP**：`{cur_tp:,}` TP｜**累積 TP**：`{total_tp:,}` TP"
        )
        return

    if content.lower() in ("!商店", "!shop", "!外設") or content.lower().startswith(("!商店 ", "!shop ")):
        view = ts.GearShopView(message.author, selected_key="jack_speed")
        await message.channel.send(embed=ts._build_shop_embed(message.author, "jack_speed"), view=view)
        return
    if content.lower() in ("!修練", "!train", "!training") or content.lower().startswith(
            ("!修練 ", "!train ", "!training ")
    ):
        try:
            view = ts.TrainingView(message.author, selected_key="accuracy")
            await message.channel.send(embed=ts._build_training_embed(message.author, "accuracy"), view=view)
        except Exception as e:
            print(f"[Bridge] !修練 執行失敗: {type(e).__name__}: {e}", flush=True)
            await message.channel.send(f"❌ `!修練` 發生錯誤：`{type(e).__name__}: {e}`")
        return

    if content.lower() in ("!狀態", "!status", "!stat") or content.lower().startswith(
            ("!狀態 ", "!status ", "!stat ")
    ):
        target_user = message.mentions[0] if getattr(message, "mentions", None) else message.author
        try:
            await ts.handle_status_command(message.channel, target_user)
        except Exception as e:
            print(f"[Bridge] !狀態 執行失敗: {type(e).__name__}: {e}", flush=True)
            await message.channel.send(f"❌ `!狀態` 發生錯誤：`{type(e).__name__}: {e}`")
        return

    if content.lower() in ("!名片", "!card", "!profile") or content.lower().startswith(
            ("!名片 ", "!card ", "!profile ")):
        target_user = message.mentions[0] if getattr(message, "mentions", None) else message.author
        dc_client.loop.create_task(ts.handle_profile_card_command(message.channel, target_user))
        return

    if content.lower() in ("!字元猜歌", "!20猜歌", "!猜20", "!wordle20") or content.lower().startswith(
            ("!字元猜歌 ", "!20猜歌 ", "!猜20 ", "!wordle20 ")
    ):
        dc_client.loop.create_task(start_wordle20_game_session(message.channel))
        return
    if content in ("!猜圖排名", "!猜圖排行") or content.startswith(("!猜圖排名 ", "!猜圖排行 ")):
        await message.channel.send(format_total_leaderboard(category="image"))
        return

    if content in ("!猜歌排名", "!猜歌排行") or content.startswith(("!猜歌排名 ", "!猜歌排行 ")):
        await message.channel.send(format_total_leaderboard(category="song"))
        return
    if content in ("!填空排名", "!填空排行", "!複製文排名", "!複製文排行") or content.startswith(
            ("!填空排名 ", "!填空排行 ")):
        await message.channel.send(format_total_leaderboard(category="fill_blank"))
        return
    if content.lower() in ("!guess", "!猜圖") or content.lower().startswith(("!guess ", "!猜圖 ")):
        arg_str = content.lower()
        diff_val = "extreme" if ("極難" in arg_str or "extreme" in arg_str) else (
            "hard" if ("困難" in arg_str or "hard" in arg_str) else "normal")
        has_blur = ("模糊" in arg_str or "blur" in arg_str)
        has_crop = ("局部" in arg_str or "crop" in arg_str)
        if has_blur and has_crop:
            mode_val = "blur_crop"
        elif has_blur:
            mode_val = "blur"
        else:
            mode_val = "crop"
        pool_val = "ranked" if ("ranked" in arg_str and "loved" not in arg_str) else "ranked_loved"

        # 解析自訂血量（剔除 <@...> 避免誤抓使用者 ID），支援 血量50 / 血量 50 / hp50
        clean_arg_no_mentions = re.sub(r"<@!?\d+>", "", arg_str)
        hp_match = re.search(r"(?:血量|hp)\s*(\d+)", clean_arg_no_mentions)
        initial_hp = max(1, min(10000, int(hp_match.group(1)))) if hp_match else 100

        if "團體" in arg_str or "team" in arg_str:
            tourney_hp = max(1, min(10000, int(hp_match.group(1)))) if hp_match else 50
            dc_client.loop.create_task(
                start_team_tournament_session(
                    message.channel,
                    host=message.author,
                    category="image",
                    diff_val=diff_val,
                    pool_key=pool_val,
                    game_mode=mode_val,
                    initial_hp=tourney_hp,
                )
            )
            return

        if "錦標賽" in arg_str or "tournament" in arg_str or "tourney" in arg_str:
            tourney_hp = max(1, min(10000, int(hp_match.group(1)))) if hp_match else 30
            dc_client.loop.create_task(
                start_tournament_session(
                    message.channel,
                    host=message.author,
                    category="image",
                    diff_val=diff_val,
                    pool_key=pool_val,
                    game_mode=mode_val,
                    initial_hp=tourney_hp,
                )
            )
            return

        if "單挑" in arg_str or "duel" in arg_str:
            mentions = [u for u in getattr(message, "mentions", []) if not u.bot and u.id != message.author.id]
            if not mentions:
                await message.channel.send("⚠️ 開啟單挑模式請務必 `@` 一位對手！例如：`!猜圖 困難 單挑 血量50 @對手`")
                return
            dc_client.loop.create_task(
                start_guess_duel_session(
                    message.channel,
                    challenger=message.author,
                    opponent=mentions[0],
                    diff_val=diff_val,
                    pool_key=pool_val,
                    game_mode=mode_val,
                    initial_hp=initial_hp,
                )
            )
            return

        dc_client.loop.create_task(
            start_guess_game_session(message.channel, diff_val=diff_val, pool_key=pool_val, game_mode=mode_val)
        )
        return

    if content.lower() in ("!song", "!猜歌") or content.lower().startswith(("!song ", "!猜歌 ")):
        arg_str = content.lower()
        has_timed = ("限時" in arg_str or "timed" in arg_str or "time" in arg_str)
        has_adv = ("進階" in arg_str or "advanced" in arg_str or "adv" in arg_str)
        has_hell = ("地獄" in arg_str or "hell" in arg_str)

        if has_hell or (has_timed and has_adv):
            s_mode = "hell"
        elif has_timed:
            s_mode = "timed"
        elif has_adv:
            s_mode = "advanced"
        else:
            s_mode = "normal"

        pool_val = "ranked" if ("ranked" in arg_str and "loved" not in arg_str) else "ranked_loved"

        clean_arg_no_mentions = re.sub(r"<@!?\d+>", "", arg_str)
        hp_match = re.search(r"(?:血量|hp)\s*(\d+)", clean_arg_no_mentions)
        initial_hp = max(1, min(10000, int(hp_match.group(1)))) if hp_match else 100

        if "團體" in arg_str or "team" in arg_str:
            tourney_hp = max(1, min(10000, int(hp_match.group(1)))) if hp_match else 50
            dc_client.loop.create_task(
                start_team_tournament_session(
                    message.channel,
                    host=message.author,
                    category="song",
                    pool_key=pool_val,
                    song_mode=s_mode,
                    initial_hp=tourney_hp,
                )
            )
            return

        if "錦標賽" in arg_str or "tournament" in arg_str or "tourney" in arg_str:
            tourney_hp = max(1, min(10000, int(hp_match.group(1)))) if hp_match else 30
            dc_client.loop.create_task(
                start_tournament_session(
                    message.channel,
                    host=message.author,
                    category="song",
                    pool_key=pool_val,
                    song_mode=s_mode,
                    initial_hp=tourney_hp,
                )
            )
            return

        if "單挑" in arg_str or "duel" in arg_str:
            mentions = [u for u in getattr(message, "mentions", []) if not u.bot and u.id != message.author.id]
            if not mentions:
                await message.channel.send("⚠️ 開啟猜歌單挑請務必 `@` 一位對手！例如：`!猜歌 限時 單挑 血量50 @對手`")
                return
            dc_client.loop.create_task(
                start_song_duel_session(
                    message.channel,
                    challenger=message.author,
                    opponent=mentions[0],
                    pool_key=pool_val,
                    initial_hp=initial_hp,
                    song_mode=s_mode,
                )
            )
            return

        dc_client.loop.create_task(
            start_song_guess_session(message.channel, pool_key=pool_val, song_mode=s_mode)
        )
        return

    if content == "!鑑定" or content.startswith("!鑑定 "):
        global _last_judge_time
        now = time.time()
        remaining = JUDGE_COOLDOWN_SEC - (now - _last_judge_time)
        if remaining > 0:
            await message.channel.send(f"⏳ `!鑑定` 冷卻中，請等待 **{remaining:.1f}** 秒後再試。")
            return

        target_att = None
        avatar_url = None

        # 1. 優先檢查當前訊息或斜線指令是否直接附帶圖片
        if message.attachments:
            for att in message.attachments:
                if att.content_type and att.content_type.startswith("image/"):
                    target_att = att
                    break
        # 2. 若為一般訊息回覆，檢查被回覆的訊息裡是否有圖片；若無則抓該用戶頭像
        elif is_reply and message.reference.message_id:
            try:
                ref_msg = message.reference.resolved or await message.channel.fetch_message(
                    message.reference.message_id)
                if ref_msg:
                    if ref_msg.attachments:
                        for att in ref_msg.attachments:
                            if att.content_type and att.content_type.startswith("image/"):
                                target_att = att
                                break
                    if not target_att and ref_msg.author:
                        avatar_url = ref_msg.author.display_avatar.with_format("png").with_size(512).url
            except Exception as e:
                await message.channel.send(f"無法讀取被回覆的訊息：{e}")
                return
        # 3. 若透過 /鑑定 斜線指令且未上傳圖片，自動抓呼叫者自己的頭像
        elif isinstance(message, SlashMessageProxy):
            avatar_url = message.author.display_avatar.with_format("png").with_size(512).url

        if not target_att and not avatar_url:
            await message.channel.send("請直接上傳圖片，或「回覆」一則包含圖片（或群友發言）的訊息並輸入 `!鑑定`。")
            return

        _last_judge_time = time.time()
        status_msg = await message.channel.send("正在交由 AI 鑑定數據特徵...")

        if target_att:
            img_bytes = await target_att.read()
            mime_type = target_att.content_type or "image/png"
        else:
            async with aiohttp.ClientSession() as session:
                async with session.get(avatar_url) as resp:
                    if resp.status != 200:
                        await status_msg.edit(content="無法下載該用戶的頭像進行鑑定。")
                        return
                    img_bytes = await resp.read()
                    mime_type = "image/png"

        result_text = await analyze_replay_image(img_bytes, mime_type)
        await status_msg.edit(content=result_text[:2000])
        return

    # 以下指令需要轉發至 NoneBot2 或執行 VSRG 本地分析
    group_id = channel_to_group_id(message.channel.id)
    user_id = int(message.author.id % 900000000) + 100000000
    ob_msg_id = int(message.id % 900000000)
    channel_map[group_id] = message.channel

    saved_atts = []
    for att in message.attachments:
        save_path = os.path.join(TEMP_DIR, f"{int(time.time())}_{att.filename}")
        await att.save(save_path)
        fid = f"dc_{att.id}"
        file_registry[fid] = save_path
        file_uri = f"file:///{save_path.replace(os.sep, '/')}"
        saved_atts.append({
            "fid": fid,
            "name": att.filename,
            "size": att.size,
            "url": file_uri
        })

        if ob_ws:
            upload_event = {
                "time": int(time.time()),
                "self_id": 10000,
                "post_type": "notice",
                "notice_type": "group_upload",
                "group_id": group_id,
                "user_id": user_id,
                "file": {
                    "id": fid,
                    "name": att.filename,
                    "size": att.size,
                    "busid": 102,
                    "url": file_uri
                }
            }
            await ob_ws.send(json.dumps(upload_event))
            await asyncio.sleep(0.2)

    if saved_atts:
        msg_attachment_map[ob_msg_id] = saved_atts

    if not content:
        return

    # 關鍵修正：忽略所有不是以 "!" 開頭的普通聊天（如 $ot 5），避免在頻道洗版報錯
    if not content.startswith("!"):
        return

    content = normalize_incoming_cmd(content)
    REPLAY_CMDS = {
        "!分析", "!analyze", "!按压", "!pressingtime",
        "!偏差", "!delta", "!散点", "!scatter",
        "!血条", "!lifebar", "!频谱", "!spectrum",
        "!转换", "!cvtscore",
        "!vsrg", "!深度分析"
    }

    cmd_head = content.split(" ", 1)[0].lower()
    msg_segments = []
    resolved_osr_path: str | None = None

    async def attach_virtual_osr(osr_path: str, fetched_bid: str | None, raw_cmd: str) -> str:
        nonlocal resolved_osr_path
        resolved_osr_path = osr_path

        fid = f"auto_osr_{int(time.time() * 1000)}"
        virtual_msg_id = int(time.time() * 1000) % 900000000
        fname = os.path.basename(osr_path)
        fsize = os.path.getsize(osr_path)
        file_uri = f"file:///{osr_path.replace(os.sep, '/')}"

        file_registry[fid] = osr_path
        msg_attachment_map[virtual_msg_id] = [{
            "fid": fid,
            "name": fname,
            "size": fsize,
            "url": file_uri
        }]

        if ob_ws:
            await ob_ws.send(json.dumps({
                "time": int(time.time()),
                "self_id": 10000,
                "post_type": "notice",
                "notice_type": "group_upload",
                "group_id": group_id,
                "user_id": user_id,
                "file": {
                    "id": fid,
                    "name": fname,
                    "size": fsize,
                    "busid": 102,
                    "url": file_uri
                }
            }))
            await asyncio.sleep(0.15)

        msg_segments.insert(0, {"type": "reply", "data": {"id": str(virtual_msg_id)}})

        cleaned = re.sub(
            r'https?://(?:osu\.ppy\.sh/scores/(?:mania/)?\d+|mania-tracker\.com/replay\?)\S*',
            '',
            raw_cmd
        ).strip()
        if fetched_bid and " " not in cleaned:
            return f"{cleaned} b{fetched_bid}"
        return cleaned

    async def fetch_replay_by_target(src_type: str, target_id: str) -> tuple[str | None, str | None, str]:
        if src_type == "osu_score":
            return await download_osr_from_score_id(target_id)
        if src_type == "mt_import":
            return await download_osr_from_mania_tracker("importId", target_id)
        if src_type == "mt_score":
            path, bid, err = await download_osr_from_score_id(target_id)
            if path:
                return path, bid, err
            return await download_osr_from_mania_tracker("scoreId", target_id)
        return None, None, "不支援的連結格式"

    # 0. 同一則訊息直接上傳 .osr 檔 + 輸入分析指令
    if cmd_head in REPLAY_CMDS and saved_atts:
        osr_att = next((a for a in saved_atts if a["name"].lower().endswith(".osr")), None)
        if osr_att:
            local_osr = file_registry.get(osr_att["fid"], "")
            resolved_osr_path = local_osr
            content = await auto_append_bid_from_local_osr(local_osr, content)
            msg_segments.insert(0, {"type": "reply", "data": {"id": str(ob_msg_id)}})
            saved_atts.clear()

    # 1. 指令本身直接帶有網址（osu! scores 或 mania-tracker replay）
    src_type, target_id = extract_replay_target(content)
    if cmd_head in REPLAY_CMDS and src_type and target_id:
        status_msg = await message.channel.send(f"正在抓取回放檔 `{target_id}`...")
        osr_path, fetched_bid, err_msg = await fetch_replay_by_target(src_type, target_id)
        if not osr_path:
            await status_msg.edit(content=err_msg)
            return
        await status_msg.delete()
        content = await attach_virtual_osr(osr_path, fetched_bid, content)

    # 2. 回覆（Reply）其他訊息
    elif is_reply and message.reference.message_id:
        try:
            raw_ref = await dc_client.http.get_message(message.channel.id, message.reference.message_id)
            if cmd_head in REPLAY_CMDS:
                raw_ref_str = json.dumps(raw_ref, ensure_ascii=False)
                ref_src, ref_tid = extract_replay_target(raw_ref_str)

                if ref_src and ref_tid:
                    status_msg = await message.channel.send(f"正在抓取回放檔 `{ref_tid}`...")
                    osr_path, fetched_bid, err_msg = await fetch_replay_by_target(ref_src, ref_tid)
                    if not osr_path:
                        await status_msg.edit(content=err_msg)
                        return
                    await status_msg.delete()
                    content = await attach_virtual_osr(osr_path, fetched_bid, content)

                elif any(
                        att.get("filename", "").lower().endswith(".osr") for att in raw_ref.get("attachments", [])):
                    osr_att = next(
                        att for att in raw_ref["attachments"] if att.get("filename", "").lower().endswith(".osr"))
                    status_msg = await message.channel.send(f"正在讀取回放檔 `{osr_att['filename']}`...")
                    async with aiohttp.ClientSession() as session:
                        async with session.get(osr_att["url"]) as resp:
                            if resp.status != 200:
                                await status_msg.edit(content="無法下載該回放附件。")
                                return
                            osr_bytes = await resp.read()
                    safe_name = re.sub(r'[^A-Za-z0-9_.-]', '_', osr_att["filename"])
                    osr_path = os.path.join(TEMP_DIR, f"reply_{int(time.time())}_{safe_name}")
                    with open(osr_path, "wb") as f:
                        f.write(osr_bytes)
                    md5_hash = extract_md5_from_osr(osr_bytes)
                    async with aiohttp.ClientSession() as session:
                        fetched_bid = await lookup_beatmap_id_by_md5(session, md5_hash) if md5_hash else None
                    await status_msg.delete()
                    content = await attach_virtual_osr(osr_path, fetched_bid, content)

                else:
                    beatmap_id, username, target_score = extract_card_info(raw_ref)
                    if beatmap_id and username:
                        status_msg = await message.channel.send(
                            f"正在從 osu! 伺服器搜尋 `{username}` 的線上回放檔...")
                        osr_path, err_msg = await download_osr_from_card(beatmap_id, username, target_score)
                        if not osr_path:
                            await status_msg.edit(content=err_msg)
                            return
                        await status_msg.delete()
                        content = await attach_virtual_osr(osr_path, beatmap_id, content)
            else:
                extracted = extract_beatmap_from_raw(raw_ref)
                if extracted:
                    content = f"{content} {extracted}"
        except Exception as e:
            print(f"[Bridge] 擷取被回覆訊息失敗: {e}", flush=True)

    # 3. 處理 !vsrg / !深度分析（單獨輸出 VSRG Total Analyzer 全套 10 張圖表）
    if cmd_head in ("!vsrg", "!深度分析"):
        if not resolved_osr_path or not os.path.exists(resolved_osr_path):
            await message.channel.send(
                "請附上 `.osr` 檔案，或回覆包含回放檔、`maniabot` 卡片、官網 `scores/` 或 `mania-tracker` 連結的訊息。")
            return

        vsrg_status = await message.channel.send(
            "⏳ 正在生成 VSRG Total Analyzer 深度分析圖表（共 10 張），請稍候...")
        await run_and_send_vsrg_charts(message.channel, resolved_osr_path)
        await vsrg_status.delete()
        return

    if not ob_ws:
        await message.channel.send("⚠️ 本地 NoneBot2 分析後端尚未連線，請稍後再試。")
        return

    for a in saved_atts:
        msg_segments.append({
            "type": "file",
            "data": {
                "file": a["name"],
                "file_id": a["fid"],
                "file_size": str(a["size"]),
                "url": a["url"]
            }
        })

    msg_segments.append({"type": "text", "data": {"text": content}})

    msg_payload = {
        "time": int(time.time()),
        "self_id": 10000,
        "post_type": "message",
        "message_type": "group",
        "sub_type": "normal",
        "message_id": ob_msg_id,
        "group_id": group_id,
        "user_id": user_id,
        "anonymous": None,
        "message": msg_segments,
        "raw_message": content,
        "font": 0,
        "sender": {
            "user_id": user_id,
            "nickname": message.author.display_name,
            "role": "owner"
        }
    }
    await ob_ws.send(json.dumps(msg_payload))


@dc_client.event
async def on_ready():
    print(f"[Discord] 橋接機器人已上線：{dc_client.user}")
    try:
        synced = await tree.sync()
        print(f"[Discord] 已同步 {len(synced)} 個斜線指令")
    except Exception as e:
        print(f"[Discord] 斜線指令同步失敗：{e}")
    dc_client.loop.create_task(onebot_loop())
    dc_client.loop.create_task(cleanup_temp_osr_loop())


@dc_client.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return
    try:
        await process_discord_command(message)
    except Exception as e:
        print(f"[Discord] on_message 異常: {type(e).__name__}: {e}", flush=True)


if __name__ == "__main__":
    dc_client.run(DISCORD_TOKEN)
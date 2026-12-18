from typing import Optional
import discord
from discord import app_commands


GUIDE_SECTIONS: list[dict[str, str]] = [
    {
        "key": "replay",
        "emoji": "📊",
        "menu_label": "回放與數據分析",
        "menu_desc": "回放分析、VSRG 10 張圖表、AI 鑑定與單項圖表用法",
        "title": "📊 一、回放與數據分析",
        "body": (
            "**支援來源方式**（任選其一）：\n"
            "• 直接在訊息附上 `.osr` 檔案\n"
            "• 直接在指令中貼上官網 `scores/` 連結或 `mania-tracker` 回放連結\n"
            "• 在一般聊天中「回覆（Reply）」包含回放檔、`maniabot` 成績卡片或回放連結的訊息\n\n"
            "**主要指令與用法**：\n"
            "• `/分析 [osr_file] [args]`（或 `!分析` / `!analyze`）：產出按壓分佈、脈衝頻譜、判定偏差與散點四合一完整圖表。\n"
            "• `/深度分析 [osr_file] [url]`（或 `!深度分析` / `!vsrg`）：產出全套 10 張深度分析圖表（分兩批發送並附順序說明）。\n"
            "• `/鑑定 [image]`（或 `!鑑定`）：對上傳圖片或圖表進行視覺審查；若用 `/鑑定` 且未傳圖，會自動改抓你自己的頭像；回覆他人訊息輸入 `!鑑定` 則可審查該圖或頭像（有 10 秒冷卻時間）。\n"
            "• 單項圖表（`!按壓`、`!偏差`、`!散点`、`!血条`、`!频谱`）與成績轉換（`!转换` / `!cvtscore`）：可單獨呼叫對應功能。"
        ),
    },
    {
        "key": "beatmap",
        "emoji": "🎼",
        "menu_label": "譜面與插件工具",
        "menu_desc": "MSD 難度查詢、鍵型排列分析與 .osu / 連結支援方式",
        "title": "🎼 二、譜面與插件工具",
        "body": (
            "**支援輸入方式**：\n"
            "• 直接上傳 `.osu` 譜面檔案\n"
            "• 在參數中填入譜面 ID、譜面連結，或回覆一則帶有譜面連結的訊息\n\n"
            "**主要指令與用法**：\n"
            "• `/msd [args] [osu_file]`（或 `!msd`）：查詢或計算譜面 MSD 難度數值，可搭配倍率參數（例如 `1.1x`）。\n"
            "• `/排列 [args] [osu_file]`（或 `!排列` / `!pattern`）：分析譜面按鍵排列與鍵型分佈，方便快速看整張圖的結構偏向。"
        ),
    },
    {
        "key": "training",
        "emoji": "🏋️",
        "menu_label": "修練、模擬打圖與段位系統",
        "menu_desc": "TP 額度、/修練面板、!遊玩規則、!段位門檻與 PP 榜",
        "title": "🏋️ 三、osu!mania 修練、模擬打圖與段位系統",
        "body": (
            "**1. TP、GP 貨幣與額度**\n"
            "• 參與猜圖、猜歌等遊戲可獲得 `TP`，每日獲得上限為 **`200 TP`**。\n"
            "• `/tp [user]`（或 `!tp [@玩家]`）：查詢自己或指定玩家的目前可用 TP、累積 TP 與今日已獲額度。\n"
            "• `/tp排行`（或 `!tp排行`）：查看全服累積 TP 排行榜。\n\n"
            "• `!簽到`（`/簽到`）：每日簽到領取 **`50 TP`**（不計入每日 `200 TP` 上限）與 **`+2` 次**今日段位挑戰次數，每日 `00:00` 重置\n"
            "• `!商店`（`/商店`、`!外設`）：消耗打圖掉落的 **`GP`（裝備點數）** 購買並升級 9 大能力專屬外設，永久強化模擬戰力\n"
            "• `!名片 [@玩家]`（`/名片`）：生成專屬的九維能力雷達圖名片（含段位、流派稱號、總 PP、Top Play 與外設進度）\n"
            "**2. 九大能力修練**\n"
            "• `!修練`（`/修練`）：開啟互動面板，從下拉選單挑選能力（`Lv.0`～`Lv.100`），按 **升級 +1 級** 或 **連升 +5 級** 消耗 TP 提升能力（限指令發起者本人操作）。\n"
            "• `!狀態` / `!status`（`/狀態` [@玩家]）：查看本小時剩餘遊玩次數（含整點重置倒數）、今日剩餘段位挑戰次數、TP/GP 剩餘點數與今日 TP 上限進度。\n\n"
            "**3. 模擬打圖與排行榜**\n"
            "• `!遊玩 <譜面連結或ID> [DT/HT/HR/V2]`（也可回覆含譜面連結的訊息）：僅限 **4K Ranked / Approved** 譜面，每小時上限 **`10` 次**（每整點重置）。\n"
            "• 支援搭配 `DT`、`HT`、`HR`、`V2`（ScoreV2），其中 `HR` 享有 **1.08x** PP 加成；結算會顯示準度、判定、瓶頸建議與總加權 PP。\n"
            "• `/pp [user]`（或 `!pp [@玩家]`）與 `/pp排行`（或 `!pp排行`）：查詢個人模擬加權 PP 與全服 PP 排名。\n\n"
            "• `!bp [@玩家]`：查看自己或指定玩家排名前 **100** 筆的模擬 BP 成績（支援翻頁）\n"
            "• `!topplay`：查看全服所有玩家中 PP 最高的 **100** 筆單次模擬成績（支援翻頁）\n"
            "**4. 段位挑戰與稱號**\n"
            "• `!段位 <段位名稱>`：每人每日基礎限挑戰 **`10` 次**（簽到可額外加贈次數），通過後更新 `[常規/LN]` 稱號。\n"
            "• **常規段位**（`1`～`10`、`α`～`θ`）：通過門檻為 **`96%`**。\n"
            "• **LN 段位**（`1`～`10`、`夜明け`、`夕暮れ`、`夜`、`闇`、`夢`、`夜風`）：通過門檻為 **`97%`**，且強制採用 **ScoreV2**。"
        ),
    },
    {
        "key": "games",
        "emoji": "🎮",
        "menu_label": "互動小遊戲與賽事模式",
        "menu_desc": "猜圖、猜歌、4 階段玩法、1v1 單挑、團體賽與錦標賽",
        "title": "🎮 四、互動小遊戲與賽事模式",
        "body": (
            "**1. 背景猜圖（`/guess` 或 `!guess` / `!猜圖`）**\n"
            "• 難度可選 `普通`、`困難`、`極難`；玩法可選 `局部裁切`、`4階段模糊`（整張背景）或 `地獄模式`（局部裁切＋4階段模糊）。\n"
            "• 題庫可選 `Ranked + Loved` 或 `僅 Ranked`；遊戲中輸入 `hint` / `提示` 看提示、`skip` 跳過、`stop` 結束，連續 `3` 題無人作答自動結束。\n\n"
            "**2. 聽預覽猜歌（`/猜歌` 或 `!猜歌` / `!song`）**\n"
            "• 玩法可選 `標準預覽`、`進階 4 階段`、`限時 4 階段` 或 `地獄混搭 4 階段`。\n"
            "• 第 1 階段答對有較高加分（地獄模式第 1 階段為 `+5 分`），第 2～4 階段答對為 `+1 分`；`/猜圖排名` 與 `/猜歌排名` 可看各自累計總分。\n\n"
            "**3. 1v1 單挑、團體賽與錦標賽**\n"
            "• **1v1 單挑**：在 `/guess` 或 `/猜歌` 選 `opponent`（或指令加 `單挑 @對手 [血量XX]`），對手 60 秒內輸入 `yes` / `y` 接受開打，血量歸零 K.O.。\n"
            "• **團體賽**：指令加 `團體賽 [血量XX]`，60 秒組隊期內可用 `create 隊名`、`join 隊名`、`leave`，主辦人可用 `auto 2` 隨機分隊或 `start` 提前開賽。\n"
            "• **錦標賽**：指令加 `錦標賽 [血量XX]`，45 秒報名期內輸入 `join` 參加單敗淘汰賽，期間輸入 `!賽程表` 看即時樹狀圖；人數與血量達標時冠軍可獲額外 `+5 分`。\n"
            "**4. `!字元猜歌`（`!20猜歌`）：抽 20 張（歌名 ≤ 20 字）圖譜進行字元遮罩猜歌，輸入 `<題號> <歌名>` 猜題或 `翻開 <字元>` 翻字元賺取 `TP`\n"
        ),
    },
    {
        "key": "fun_misc",
        "emoji": "🎲",
        "menu_label": "複製文填空、群組娛樂與日誌",
        "menu_desc": "/填空、語錄與複製文指令、/更新日誌",
        "title": "🎲 五、複製文填空、群組娛樂與日誌",
        "body": (
            "**1. 複製文填空**\n"
            "• `/填空`（或 `!填空`）：隨機抽取複製文並挖空詞彙搶答，每題限時 60 秒，答對 `+1 分`（累計至 `/填空排名` / `!填空排名`，**不發放 TP**）；支援 `hint`、`skip`、`stop`。\n\n"
            "**2. 群組娛樂與更新日誌**\n"
            "• `/c [keyword]`、`/b [keyword]`、`/複製文 [keyword]`：隨機抽一句語錄或複製文，填關鍵字可搜尋包含該詞的內容。\n"
            "• `/聖經`、`/敲擊`、`/機器人教學`：快速呼叫對應的群組娛樂回覆或教學影片。\n"
            "• `/更新日誌 [page]`：分頁檢視歷次改版更新紀錄，可按「上一頁 / 下一頁」翻閱。"
        ),
    },
]

_GUIDE_MAP: dict[str, dict[str, str]] = {item["key"]: item for item in GUIDE_SECTIONS}


def build_guide_embed(section_key: str = "replay") -> discord.Embed:
    sec = _GUIDE_MAP.get(section_key, GUIDE_SECTIONS[0])
    idx = next((i for i, item in enumerate(GUIDE_SECTIONS) if item["key"] == sec["key"]), 0)
    embed = discord.Embed(
        title="📘 ManiaToolkit 幫助中心",
        description=f"### {sec['title']}\n\n{sec['body']}",
        color=discord.Color.blurple(),
    )
    embed.set_footer(text=f"目前分類：{sec['menu_label']}（{idx + 1}/{len(GUIDE_SECTIONS)}）｜點選下方選單切換分類")
    return embed


class GuideSelectMenu(discord.ui.Select):
    def __init__(self, author_id: int, current_key: str):
        self.author_id = author_id
        options = [
            discord.SelectOption(
                emoji=item["emoji"],
                label=item["menu_label"][:100],
                value=item["key"],
                description=item["menu_desc"][:100],
                default=(item["key"] == current_key),
            )
            for item in GUIDE_SECTIONS
        ]
        super().__init__(
            placeholder="選擇主分類...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "⚠️ 這是別人開啟的說明選單，請自己輸入 `/指令` 開啟喔！",
                ephemeral=True,
            )
            return

        selected_key = self.values[0]
        new_view = GuideView(author_id=self.author_id, current_key=selected_key)
        await interaction.response.edit_message(
            embed=build_guide_embed(selected_key),
            view=new_view,
        )


class GuideView(discord.ui.View):
    def __init__(self, author_id: int, current_key: str = "replay", timeout: float = 300.0):
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.current_key = current_key
        self.add_item(GuideSelectMenu(author_id=author_id, current_key=current_key))


def register_guide_slash_commands(tree: app_commands.CommandTree) -> None:
    @tree.command(name="指令", description="開啟 ManiaToolkit 幫助中心，透過下拉選單切換各系統詳細說明")
    @app_commands.describe(category="直接指定要開啟的分類（選填）")
    @app_commands.choices(
        category=[
            app_commands.Choice(name=f"{item['emoji']} {item['menu_label']}", value=item["key"])
            for item in GUIDE_SECTIONS
        ]
    )
    async def slash_guide(
        interaction: discord.Interaction,
        category: Optional[app_commands.Choice[str]] = None,
    ):
        start_key = category.value if category else "replay"
        view = GuideView(author_id=interaction.user.id, current_key=start_key)
        await interaction.response.send_message(
            embed=build_guide_embed(start_key),
            view=view,
        )
import asyncio
import json
import base64
import os
import time
import websockets

WS_URL = "ws://127.0.0.1:8080/onebot/v11/ws"
OUT_DIR = "output_cards"
os.makedirs(OUT_DIR, exist_ok=True)


async def send_command(ws, text: str, file_path: str = None):
    message = [{"type": "text", "data": {"text": text}}]

    # 如果有指定本地檔案（.osu / .osr / .osz），轉換成 OneBot 檔案或圖片格式附帶
    if file_path and os.path.exists(file_path):
        abs_path = os.path.abspath(file_path)
        file_name = os.path.basename(abs_path)
        # 模擬群檔案上傳事件通知插件，或直接附帶檔案路徑
        file_event = {
            "time": int(time.time()),
            "self_id": 10000,
            "post_type": "notice",
            "notice_type": "group_upload",
            "group_id": 999999,
            "user_id": 123456,
            "file": {
                "id": file_name,
                "name": file_name,
                "size": os.path.getsize(abs_path),
                "busid": 102,
                "url": f"file:///{abs_path.replace(os.sep, '/')}"
            }
        }
        await ws.send(json.dumps(file_event))
        await asyncio.sleep(0.3)

    payload = {
        "time": int(time.time()),
        "self_id": 10000,
        "post_type": "message",
        "message_type": "group",
        "sub_type": "normal",
        "message_id": int(time.time() * 1000) % 1000000,
        "group_id": 999999,
        "user_id": 123456,
        "anonymous": None,
        "message": message,
        "raw_message": text,
        "font": 0,
        "sender": {"user_id": 123456, "nickname": "Kloc", "role": "owner"}
    }
    await ws.send(json.dumps(payload))


async def listen(ws):
    while True:
        raw = await ws.recv()
        data = json.loads(raw)
        action = data.get("action")
        params = data.get("params", {})

        if action in ("send_group_msg", "send_private_msg", "send_msg"):
            msg = params.get("message", [])
            if isinstance(msg, str):
                print(f"\n[Bot 回覆]: {msg}\n> ", end="", flush=True)
            else:
                for seg in msg:
                    t = seg.get("type")
                    d = seg.get("data", {})
                    if t == "text":
                        print(f"\n[Bot 回覆]: {d.get('text')}", end="")
                    elif t == "image":
                        file_uri = d.get("file", "")
                        if file_uri.startswith("base64://"):
                            img_bytes = base64.b64decode(file_uri[9:])
                            out_path = os.path.join(OUT_DIR, f"card_{int(time.time())}.png")
                            with open(out_path, "wb") as f:
                                f.write(img_bytes)
                            print(f"\n[Bot 圖卡已儲存]: {out_path}")
                            os.startfile(out_path)  # 自動用 Windows 檢視器打開圖片
                print("\n> ", end="", flush=True)
        elif action == "send_group_forward_msg":
            print("\n[Bot 合併訊息]:")
            for node in params.get("messages", []):
                content = node.get("data", {}).get("content", "")
                print(f"---\n{content}")
            print("> ", end="", flush=True)

        # 回傳假的 API 成功響應，讓插件以為訊息已成功發送
        if "echo" in data:
            await ws.send(json.dumps({
                "status": "ok",
                "retcode": 0,
                "data": {"message_id": int(time.time())},
                "echo": data["echo"]
            }))


async def main():
    headers = {"X-Self-ID": "10000", "X-Client-Role": "Universal"}
    async with websockets.connect(WS_URL, additional_headers=headers) as ws:
        print("已連線至本地 NoneBot2 伺服器！輸入指令開始使用（輸入 exit 離開）：")
        print("範例：/omtk 或 /rework 4182311")
        asyncio.create_task(listen(ws))

        loop = asyncio.get_running_loop()
        while True:
            cmd = await loop.run_in_executor(None, input, "> ")
            if cmd.strip().lower() == "exit":
                break
            if cmd.strip():
                await send_command(ws, cmd.strip())


if __name__ == "__main__":
    asyncio.run(main())
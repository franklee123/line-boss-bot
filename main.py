import asyncio
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from fastapi import FastAPI, Request, HTTPException
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration,
    ApiClient,
    MessagingApi,
    ReplyMessageRequest,
    PushMessageRequest,
    TextMessage,
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "").strip()
# 填你的小群組 C 開頭 group_id，時間快到時主動推播，並限制只回應此群組
NOTIFY_TARGET_ID = os.environ.get("NOTIFY_TARGET_ID", "").strip()

if not CHANNEL_ACCESS_TOKEN or not CHANNEL_SECRET:
    raise RuntimeError("請先設定環境變數：LINE_CHANNEL_ACCESS_TOKEN、LINE_CHANNEL_SECRET")

# 依代號 [1] ~ [13] 定義王名稱與固定重生週期（單位：分鐘）
# 5 星 = 167 小時 = 10020 分鐘（11, 12, 13）
# 4 星 = 71 小時 = 4260 分鐘（其餘 1 ~ 10）
BOSS_DEFINITIONS: dict[int, dict] = {
    1: {"name": "雙面摩爾根", "minutes": 71 * 60},
    2: {"name": "魁儡尼德洛克", "minutes": 71 * 60},
    3: {"name": "遠古龍伊斯特里亞", "minutes": 71 * 60},
    4: {"name": "絕望之影西翁", "minutes": 71 * 60},
    5: {"name": "惡意之影格里姆", "minutes": 71 * 60},
    6: {"name": "墮落英雄魯諾斯猴", "minutes": 71 * 60},
    7: {"name": "欲望之女貝拉莫妮卡", "minutes": 71 * 60},
    8: {"name": "禽獸之王加德隆", "minutes": 71 * 60},
    9: {"name": "燃燒憎恨瓦爾加斯", "minutes": 71 * 60},
    10: {"name": "邊界監視者梅爾卡爾", "minutes": 71 * 60},
    11: {"name": "黑暗深海普勞德", "minutes": 167 * 60},
    12: {"name": "扭曲者克拉特里烏斯", "minutes": 167 * 60},
    13: {"name": "滅亡之光艾斯卡里溫", "minutes": 167 * 60},
}

# 預設簡稱對照表（簡稱 -> 代號）
DEFAULT_ALIASES: dict[str, int] = {
    "摩爾根": 1,
    "魁儡": 2,
    "傀儡": 2,
    "遠古龍": 3,
    "西翁": 4,
    "惡意": 5,
    "魯斯佛": 6,
    "莫妮卡": 7,
    "加德隆": 8,
    "燃燒": 9,
    "邊界": 10,
    "墨魚王": 11,
    "扭曲者": 12,
    "克拉特里烏斯": 12,
    "滅亡之光": 13,
    "艾斯卡里溫": 13,
}

REMIND_BEFORE_SECONDS = 60  # 重生前 60 秒發送主動推播

RIFT_REMIND_HOUR = 19
RIFT_REMIND_MINUTE = 20
RIFT_REMIND_MESSAGE = "⏳【每日提醒】現在 19:20，準備要去打裂縫囉！"

BASE_DIR = Path(__file__).parent
DATA_FILE = BASE_DIR / "boss_timers.json"
ALIAS_FILE = BASE_DIR / "boss_aliases.json"

app = FastAPI()
configuration = Configuration(access_token=CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(CHANNEL_SECRET)
_api_client = ApiClient(configuration)
_messaging_api = MessagingApi(_api_client)

last_rift_remind_date: str | None = None


def format_boss_label(boss_id: int) -> str:
    return f"[{boss_id}]{BOSS_DEFINITIONS[boss_id]['name']}"


def load_aliases() -> dict[str, int]:
    aliases = dict(DEFAULT_ALIASES)
    if ALIAS_FILE.exists():
        try:
            saved = json.loads(ALIAS_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for alias, bid in saved.items():
                    bid_int = int(bid)
                    if bid_int in BOSS_DEFINITIONS and str(alias).strip():
                        aliases[str(alias).strip()] = bid_int
        except Exception:
            pass
    return aliases


def save_aliases(aliases: dict[str, int]) -> None:
    ALIAS_FILE.write_text(
        json.dumps(aliases, ensure_ascii=False, indent=2), encoding="utf-8"
    )


boss_aliases: dict[str, int] = load_aliases()


def get_aliases_for_boss(boss_id: int) -> list[str]:
    return [alias for alias, bid in boss_aliases.items() if bid == boss_id]


def build_alias_report(target_key: str | None = None) -> str:
    if target_key:
        bid = resolve_boss_id(target_key)
        if bid is None:
            return f"找不到「{target_key}」，請輸入代號（1 ~ 13）、王名稱或已設定的簡稱。"
        aliases = get_aliases_for_boss(bid)
        alias_str = "、".join(aliases) if aliases else "（尚未設定簡稱）"
        return f"🏷️ {format_boss_label(bid)} 目前簡稱：\n{alias_str}"

    lines = ["🏷️【全部王簡稱一覽】"]
    for bid in BOSS_DEFINITIONS:
        aliases = get_aliases_for_boss(bid)
        alias_str = "、".join(aliases) if aliases else "（無）"
        lines.append(f"• {format_boss_label(bid)}：{alias_str}")
    return "\n".join(lines)


def resolve_boss_id(raw_key: str) -> int | None:
    """支援輸入代號（如 1、[1]）、完整王名、或已登錄簡稱"""
    key = raw_key.strip()
    if not key:
        return None

    # 1. 代號比對（支援 "1" 或 "[1]"）
    cleaned_id = key[1:-1] if key.startswith("[") and key.endswith("]") else key
    if cleaned_id.isdigit():
        bid = int(cleaned_id)
        if bid in BOSS_DEFINITIONS:
            return bid

    # 2. 完整王名比對
    for bid, info in BOSS_DEFINITIONS.items():
        if key == info["name"]:
            return bid

    # 3. 簡稱比對
    if key in boss_aliases and boss_aliases[key] in BOSS_DEFINITIONS:
        return boss_aliases[key]

    # 4. 唯一子字串比對
    matches = [bid for bid, info in BOSS_DEFINITIONS.items() if key in info["name"]]
    if len(matches) == 1:
        return matches[0]

    return None


def default_timers() -> dict[str, dict]:
    return {
        str(bid): {
            "respawn_at": None,  # None 代表尚未設定，顯示預設 00:00
            "reminded": False,
        }
        for bid in BOSS_DEFINITIONS
    }


def load_timers() -> dict[str, dict]:
    base = default_timers()
    if not DATA_FILE.exists():
        save_timers(base)
        return base
    try:
        saved = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        for bid_str in base:
            if bid_str in saved and isinstance(saved[bid_str], dict):
                base[bid_str] = saved[bid_str]
        return base
    except Exception:
        return base


def save_timers(timers: dict[str, dict]) -> None:
    DATA_FILE.write_text(
        json.dumps(timers, ensure_ascii=False, indent=2), encoding="utf-8"
    )


boss_timers: dict[str, dict] = load_timers()


def format_duration(seconds: int) -> str:
    if seconds <= 0:
        return "已重生（待更新）"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"剩 {days} 天 {hours} 小時 {minutes} 分"
    if hours > 0:
        return f"剩 {hours} 小時 {minutes} 分 {secs} 秒"
    if minutes > 0:
        return f"剩 {minutes} 分 {secs} 秒"
    return f"剩 {secs} 秒"


def format_respawn_label(respawn_dt: datetime, now: datetime) -> str:
    if respawn_dt.date() == now.date():
        return respawn_dt.strftime("%H:%M:%S")
    return respawn_dt.strftime("%m/%d %H:%M:%S")


def parse_future_datetime(text: str) -> datetime | None:
    """解析手動設定的下一次重生時間：支援 HH:MM、HH:MM:SS、MM/DD HH:MM、MM/DD HH:MM:SS"""
    now = datetime.now()
    cleaned = text.strip()

    for fmt in ("%m/%d %H:%M:%S", "%m/%d %H:%M", "%m-%d %H:%M:%S", "%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(cleaned, fmt)
            target = parsed.replace(year=now.year, microsecond=0)
            if fmt.endswith("%H:%M"):
                target = target.replace(second=0)
            if target < now - timedelta(days=180):
                target = target.replace(year=now.year + 1)
            return target
        except ValueError:
            continue

    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            parsed = datetime.strptime(cleaned, fmt)
            target = now.replace(
                hour=parsed.hour,
                minute=parsed.minute,
                second=parsed.second if fmt == "%H:%M:%S" else 0,
                microsecond=0,
            )
            if target <= now:
                target += timedelta(days=1)
            return target
        except ValueError:
            continue

    return None


def parse_kill_time(time_str: str | None) -> datetime | None:
    now = datetime.now()
    if not time_str:
        return now
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            parsed = datetime.strptime(time_str.strip(), fmt)
            kill_dt = now.replace(
                hour=parsed.hour,
                minute=parsed.minute,
                second=parsed.second if fmt == "%H:%M:%S" else 0,
                microsecond=0,
            )
            if kill_dt > now + timedelta(minutes=5):
                kill_dt -= timedelta(days=1)
            return kill_dt
        except ValueError:
            continue
    return None


def build_kb_report() -> str:
    now = datetime.now()
    active_items = []
    unset_items = []

    for bid in BOSS_DEFINITIONS:
        info = boss_timers.get(str(bid), {})
        respawn_iso = info.get("respawn_at")
        if not respawn_iso:
            unset_items.append(bid)
            continue
        respawn_dt = datetime.fromisoformat(respawn_iso)
        remaining = int((respawn_dt - now).total_seconds())
        active_items.append((remaining, bid, respawn_dt))

    active_items.sort(key=lambda x: x[0])

    lines = [f"【王重生時間表】({now.strftime('%m/%d %H:%M:%S')})"]
    for remaining, bid, respawn_dt in active_items:
        time_label = format_respawn_label(respawn_dt, now)
        status_label = format_duration(remaining)
        lines.append(f"• {format_boss_label(bid)}：{time_label}（{status_label}）")

    for bid in unset_items:
        lines.append(f"• {format_boss_label(bid)}：00:00（未設定）")

    return "\n".join(lines)


def build_help_text() -> str:
    boss_lines = []
    for bid, info in BOSS_DEFINITIONS.items():
        hours = info["minutes"] // 60
        boss_lines.append(f"[{bid}] {info['name']}（{hours}h）")

    return (
        "📖【王表機器人指令說明】\n"
        "王名稱欄位皆可輸入「代號」、「完整王名」或「簡稱」。\n\n"
        "1️⃣ 查詢所有王重生時間\n"
        "• 指令：kb\n"
        "• 範例：kb\n\n"
        "2️⃣ 登記擊殺（自動往後推算下次重生）\n"
        "• 指令：k 王 [擊殺時間]\n"
        "• 說明：不填時間預設為現在；有填時間支援 HH:MM 或 HH:MM:SS\n"
        "• 範例：k 1 ／ k 摩爾根 ／ k 1 21:15\n\n"
        "3️⃣ 手動指定下次重生時間\n"
        "• 指令：set 王 重生時間\n"
        "• 說明：支援 HH:MM、HH:MM:SS、MM/DD HH:MM\n"
        "• 範例：set 1 22:30 ／ set 11 12/09 18:00\n\n"
        "4️⃣ 新增王簡稱\n"
        "• 指令：add 代號 簡稱\n"
        "• 範例：add 1 摩\n\n"
        "5️⃣ 查詢王目前設定的簡稱\n"
        "• 指令：alias [王] 或 簡稱 [王]\n"
        "• 說明：輸入王代號/王名可看該王所有簡稱；不填參數則列出全部 13 隻王的簡稱\n"
        "• 範例：alias 1 ／ alias 摩爾根 ／ alias\n\n"
        "6️⃣ 取消單隻王時間（重置為 00:00）\n"
        "• 指令：取消 王\n"
        "• 範例：取消 1 ／ 取消 摩爾根\n\n"
        "7️⃣ 全部重置（13 隻王皆歸零）\n"
        "• 指令：reset /all\n"
        "• 範例：reset /all\n\n"
        "8️⃣ 查詢聊天室 ID\n"
        "• 指令：id\n\n"
        "⏰【自動推播提醒】\n"
        "• 王重生前 60 秒自動提醒\n"
        "• 每日 19:20 裂縫提醒\n\n"
        "📋【王代號對照表】\n"
        + "\n".join(boss_lines)
    )


def reply_text(reply_token: str, text: str) -> None:
    _messaging_api.reply_message(
        ReplyMessageRequest(
            reply_token=reply_token,
            messages=[TextMessage(text=text)],
        )
    )


def push_text(target_id: str, text: str) -> None:
    try:
        _messaging_api.push_message(
            PushMessageRequest(
                to=target_id,
                messages=[TextMessage(text=text)],
            )
        )
    except Exception as e:
        print(
            "PUSH DETAIL ->",
            "status:", getattr(e, "status", None),
            "reason:", getattr(e, "reason", None),
            "body:", getattr(e, "body", None),
            "repr:", repr(e),
        )
        raise


async def reminder_loop():
    global last_rift_remind_date

    while True:
        await asyncio.sleep(5)
        if not NOTIFY_TARGET_ID:
            continue

        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")

        # 1. 每日 19:20 裂縫提醒
        if (
            now.hour == RIFT_REMIND_HOUR
            and now.minute == RIFT_REMIND_MINUTE
            and last_rift_remind_date != today_str
        ):
            try:
                await asyncio.to_thread(push_text, NOTIFY_TARGET_ID, RIFT_REMIND_MESSAGE)
                last_rift_remind_date = today_str
                print(f"[NOTIFY] 已發送 {today_str} 19:20 裂縫提醒")
            except Exception as e:
                print("裂縫推播提醒失敗：", repr(e))

        # 2. 王重生前 60 秒提醒
        if not boss_timers:
            continue

        changed = False
        for bid_str, info in list(boss_timers.items()):
            respawn_iso = info.get("respawn_at")
            if not respawn_iso or info.get("reminded"):
                continue
            if not bid_str.isdigit() or int(bid_str) not in BOSS_DEFINITIONS:
                continue
            bid = int(bid_str)
            respawn_dt = datetime.fromisoformat(respawn_iso)
            remaining = (respawn_dt - now).total_seconds()
            if 0 < remaining <= REMIND_BEFORE_SECONDS:
                msg = (
                    f"⚠️【王重生提醒】\n"
                    f"「{format_boss_label(bid)}」預計在 {int(remaining)} 秒後（{format_respawn_label(respawn_dt, now)}）重生，準備就位！"
                )
                try:
                    await asyncio.to_thread(push_text, NOTIFY_TARGET_ID, msg)
                    info["reminded"] = True
                    changed = True
                    print(f"[NOTIFY] 已發送 {format_boss_label(bid)} 重生提醒")
                except Exception as e:
                    print("推播提醒失敗：", repr(e))

        if changed:
            save_timers(boss_timers)


@app.on_event("startup")
async def on_startup():
    asyncio.create_task(reminder_loop())


@app.get("/")
def health_check():
    return {"status": "ok"}


@app.post("/callback")
async def callback(request: Request):
    signature = request.headers.get("X-Line-Signature", "")
    body = (await request.body()).decode("utf-8")

    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        raise HTTPException(status_code=400, detail="Invalid signature")
    except Exception as e:
        print("Webhook 處理錯誤：", repr(e))
        raise HTTPException(status_code=500, detail="Webhook error")

    return "OK"


@handler.add(MessageEvent, message=TextMessageContent)
def handle_text_message(event: MessageEvent):
    gid = getattr(event.source, "group_id", None)
    # 群組白名單：只回應指定的打王群組，忽略私訊或其他陌生群組
    if NOTIFY_TARGET_ID and gid != NOTIFY_TARGET_ID:
        return

    raw_text = event.message.text.strip()
    lower_text = raw_text.lower()

    # /help：顯示完整指令教學與範例
    if lower_text == "/help":
        reply_text(event.reply_token, build_help_text())
        return

    # alias 或 簡稱：查詢某隻王或全部王目前設定的簡稱
    if lower_text == "alias" or lower_text.startswith("alias ") or raw_text == "簡稱" or raw_text.startswith("簡稱 "):
        parts = raw_text.split(maxsplit=1)
        target_key = parts[1].strip() if len(parts) > 1 else None
        reply_text(event.reply_token, build_alias_report(target_key))
        return

    # 0. id：查詢當前聊天室的 group_id / user_id
    if lower_text == "id":
        uid = getattr(event.source, "user_id", None)
        reply_text(event.reply_token, f"group_id: {gid}\nuser_id: {uid}")
        return

    # 1. kb：列出全部 13 隻王（未設定的顯示 00:00）
    if lower_text == "kb":
        reply_text(event.reply_token, build_kb_report())
        return

    # 2. add 代號 簡稱：新增某隻王的簡稱（例如：add 1 摩）
    if lower_text.startswith("add "):
        parts = raw_text.split(maxsplit=2)
        if len(parts) < 3:
            reply_text(
                event.reply_token,
                "格式：add 代號 簡稱\n例如：add 1 摩",
            )
            return

        bid = resolve_boss_id(parts[1])
        if bid is None:
            reply_text(event.reply_token, f"找不到代號或王「{parts[1]}」，請輸入 1 ~ 13。")
            return

        new_alias = parts[2].strip()
        if not new_alias:
            reply_text(event.reply_token, "簡稱不能為空白。")
            return

        boss_aliases[new_alias] = bid
        save_aliases(boss_aliases)
        reply_text(
            event.reply_token,
            f"🏷️ 已為 {format_boss_label(bid)} 新增簡稱「{new_alias}」",
        )
        return

    # 3. set 王名/代號 時間：手動設定第一次重生時間
    if lower_text.startswith("set "):
        parts = raw_text.split(maxsplit=2)
        if len(parts) < 3:
            reply_text(
                event.reply_token,
                "格式：set 代號/王名 重生時間\n例如：set 1 22:30 或 set 11 12/09 18:00",
            )
            return

        bid = resolve_boss_id(parts[1])
        if bid is None:
            reply_text(event.reply_token, f"找不到「{parts[1]}」，請確認代號、王名稱或簡稱。")
            return

        respawn_dt = parse_future_datetime(parts[2])
        if respawn_dt is None:
            reply_text(
                event.reply_token,
                "時間格式不正確，請輸入 HH:MM（如 22:30）或 MM/DD HH:MM（如 12/09 18:00）。",
            )
            return

        boss_timers[str(bid)] = {
            "respawn_at": respawn_dt.isoformat(),
            "reminded": False,
        }
        save_timers(boss_timers)

        now = datetime.now()
        remaining = int((respawn_dt - now).total_seconds())
        reply_text(
            event.reply_token,
            f"🕒 已手動設定 {format_boss_label(bid)} 重生時間\n"
            f"預計重生：{format_respawn_label(respawn_dt, now)}（{format_duration(remaining)}）",
        )
        return

    # 4. k 王名/代號（可選 HH:MM）：王死當下登記，按定義週期往後推算下次重生
    if lower_text.startswith("k "):
        parts = raw_text.split()
        if len(parts) < 2:
            reply_text(event.reply_token, "格式：k 代號/王名（例如：k 1 或 k 摩）")
            return

        bid = resolve_boss_id(parts[1])
        if bid is None:
            reply_text(event.reply_token, f"找不到「{parts[1]}」，請確認代號、王名稱或簡稱。")
            return

        time_arg = parts[2] if len(parts) >= 3 else None
        kill_dt = parse_kill_time(time_arg)
        if kill_dt is None:
            reply_text(event.reply_token, "時間格式不正確，請用 HH:MM（例如：k 1 21:15）")
            return

        respawn_minutes = BOSS_DEFINITIONS[bid]["minutes"]
        respawn_dt = kill_dt + timedelta(minutes=respawn_minutes)

        boss_timers[str(bid)] = {
            "kill_at": kill_dt.isoformat(),
            "respawn_at": respawn_dt.isoformat(),
            "reminded": False,
        }
        save_timers(boss_timers)

        now = datetime.now()
        print(
            f"[BOSS] 登記={format_boss_label(bid)} | 擊殺={kill_dt.strftime('%H:%M:%S')} | "
            f"下次重生={format_respawn_label(respawn_dt, now)} | user={getattr(event.source, 'user_id', 'unknown')}"
        )

        reply_text(
            event.reply_token,
            f"✅ 已記錄 {format_boss_label(bid)} 擊殺（{kill_dt.strftime('%H:%M:%S')}）\n"
            f"下次重生：{format_respawn_label(respawn_dt, now)}（{respawn_minutes // 60} 小時後）",
        )
        return

    # 5. 取消 王名/代號：重置回 00:00（未設定）
    if raw_text.startswith("取消 "):
        bid = resolve_boss_id(raw_text[3:].strip())
        if bid is None:
            reply_text(event.reply_token, "找不到該代號或王名稱，請確認後再試。")
            return
        boss_timers[str(bid)] = {"respawn_at": None, "reminded": False}
        save_timers(boss_timers)
        reply_text(event.reply_token, f"已將 {format_boss_label(bid)} 重置回 00:00（未設定）。")
        return

    # 6. reset /all：全部 13 隻王重設回 00:00（未設定）
    if lower_text == "reset /all":
        for bid in BOSS_DEFINITIONS:
            boss_timers[str(bid)] = {"respawn_at": None, "reminded": False}
        save_timers(boss_timers)
        reply_text(event.reply_token, "🔄 已將全部 13 隻王重設回 00:00（未設定）。")
        return
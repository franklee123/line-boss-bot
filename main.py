import os
import json
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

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
from linebot.v3.webhooks import MessageEvent, TextMessageContent, JoinEvent

CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "")
NOTIFY_TARGET_ID = os.getenv("NOTIFY_TARGET_ID", "")

TZ = ZoneInfo("Asia/Taipei")
DATA_FILE = "boss_timers.json"
ALIAS_FILE = "boss_aliases.json"
REMIND_BEFORE_SECONDS = 60
RIFT_TIMES = [(11, 20), (19, 20)]

BOSS_DEFINITIONS = {
    1: {"name": "雙面摩爾根", "hours": 71},
    2: {"name": "魁儡尼德洛克", "hours": 71},
    3: {"name": "遠古龍伊斯特里亞", "hours": 167},
    4: {"name": "絕望之影西翁", "hours": 71},
    5: {"name": "惡意之影格里姆", "hours": 71},
    6: {"name": "墮落英雄魯諾斯猴", "hours": 71},
    7: {"name": "欲望之女貝拉莫妮卡", "hours": 71},
    8: {"name": "禽獸之王加德隆", "hours": 71},
    9: {"name": "燃燒憎恨瓦爾加斯", "hours": 71},
    10: {"name": "邊界監視者梅爾卡爾", "hours": 71},
    11: {"name": "黑暗深海普勞德", "hours": 71},
    12: {"name": "扭曲者克拉特里烏斯", "hours": 167},
    13: {"name": "滅亡之光艾斯卡里溫", "hours": 167},
}

DEFAULT_ALIASES = {
    "1": 1, "摩爾根": 1, "雙面": 1,
    "2": 2, "尼德洛克": 2, "魁儡": 2,
    "3": 3, "伊斯特里亞": 3, "遠古龍": 3, "古龍": 3,
    "4": 4, "西翁": 4, "絕望": 4,
    "5": 5, "格里姆": 5, "惡意": 5,
    "6": 6, "魯諾斯猴": 6, "猴子": 6, "猴": 6,
    "7": 7, "貝拉莫妮卡": 7, "欲望": 7, "貝拉": 7,
    "8": 8, "加德隆": 8, "禽獸": 8,
    "9": 9, "瓦爾加斯": 9, "燃燒": 9, "憎恨": 9,
    "10": 10, "梅爾卡爾": 10, "邊界": 10,
    "11": 11, "普勞德": 11, "深海": 11,
    "12": 12, "克拉特里烏斯": 12, "扭曲者": 12, "扭曲": 12,
    "13": 13, "艾斯卡里溫": 13, "滅亡": 13,
}

app = FastAPI()
configuration = Configuration(access_token=CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(CHANNEL_SECRET)


def load_json(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path: str, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_timers() -> dict:
    return load_json(DATA_FILE, {})


def save_timers(data: dict):
    save_json(DATA_FILE, data)


def load_aliases() -> dict:
    saved = load_json(ALIAS_FILE, {})
    merged = {k.lower(): v for k, v in DEFAULT_ALIASES.items()}
    for k, v in saved.items():
        if isinstance(v, int) and v in BOSS_DEFINITIONS:
            merged[k.lower()] = v
    return merged


def save_custom_alias(alias: str, boss_id: int):
    saved = load_json(ALIAS_FILE, {})
    saved[alias.lower()] = boss_id
    save_json(ALIAS_FILE, saved)


boss_timers = load_timers()
alias_map = load_aliases()
sent_rift_keys = set()
failed_rift_counts = {}


def resolve_boss_id(token: str):
    key = token.strip().lower()
    if not key:
        return None
    if key in alias_map:
        return alias_map[key]
    for bid, info in BOSS_DEFINITIONS.items():
        if key in info["name"].lower():
            return bid
    return None


def format_boss_label(bid: int) -> str:
    info = BOSS_DEFINITIONS[bid]
    return f"[{bid}]{info['name']}"


def parse_iso_dt(iso_str: str) -> datetime:
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def format_time_str(dt: datetime, now: datetime) -> str:
    if dt.date() == now.date():
        return dt.strftime("%H:%M:%S")
    return dt.strftime("%m/%d %H:%M:%S")


def format_remaining_text(seconds: float) -> str:
    total = int(seconds)
    if total <= 0:
        return "已重生，尚未擊殺"
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)

    parts = []
    if days > 0:
        parts.append(f"{days} 天")
    if hours > 0:
        parts.append(f"{hours} 小時")
    if minutes > 0:
        parts.append(f"{minutes} 分")
    if days == 0 and hours == 0:
        parts.append(f"{secs} 秒")
    return f"剩 {' '.join(parts)}"


def parse_manual_time(time_str: str, now: datetime):
    s = time_str.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=TZ)
        except ValueError:
            pass
    for fmt in ("%m-%d %H:%M:%S", "%m-%d %H:%M", "%m/%d %H:%M:%S", "%m/%d %H:%M"):
        try:
            parsed = datetime.strptime(s, fmt).replace(year=now.year, tzinfo=TZ)
            if parsed < now - timedelta(days=30):
                parsed = parsed.replace(year=now.year + 1)
            return parsed
        except ValueError:
            pass
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            t = datetime.strptime(s, fmt).time()
            candidate = now.replace(hour=t.hour, minute=t.minute, second=t.second, microsecond=0)
            if candidate <= now:
                candidate += timedelta(days=1)
            return candidate
        except ValueError:
            pass
    return None


def build_board_text(now: datetime) -> str:
    tracked = []
    untracked = []

    for bid in BOSS_DEFINITIONS:
        record = boss_timers.get(str(bid))
        if record and record.get("respawn_at"):
            respawn_dt = parse_iso_dt(record["respawn_at"])
            rem = (respawn_dt - now).total_seconds()
            tracked.append((rem, bid, respawn_dt))
        else:
            untracked.append(bid)

    tracked.sort(key=lambda x: x[0])

    lines = [f"【王重生時間表】({now.strftime('%m/%d %H:%M:%S')})"]
    for rem, bid, respawn_dt in tracked:
        t_str = format_time_str(respawn_dt, now)
        r_str = format_remaining_text(rem)
        lines.append(f"- {format_boss_label(bid)}：{t_str}（{r_str}）")

    for bid in untracked:
        lines.append(f"- {format_boss_label(bid)}：00:00（未設定）")

    return "\n".join(lines)


def build_alias_text() -> str:
    grouped = {bid: [] for bid in BOSS_DEFINITIONS}
    for alias, bid in alias_map.items():
        if alias == str(bid):
            continue
        if bid in grouped and alias not in grouped[bid]:
            grouped[bid].append(alias)

    lines = ["【王編號與簡稱對照表】"]
    for bid in BOSS_DEFINITIONS:
        aliases_str = "、".join(grouped[bid]) if grouped[bid] else "無"
        lines.append(f"- {format_boss_label(bid)}：{aliases_str}")
    lines.append("\n新增簡稱：add <王編號或名稱> <新簡稱>")
    return "\n".join(lines)


def build_help_text() -> str:
    return (
        "【王表機器人指令說明】\n"
        "- kb：查看王重生時間表\n"
        "- k <王>：登記現在擊殺（71h / 167h）\n"
        "- set <王> <時間>：手動設定重生時間\n"
        "- add <王> <簡稱>：新增王的簡稱\n"
        "- alias：查看所有王的簡稱\n"
        "- 取消 <王>：清除單一隻王的紀錄\n"
        "- reset /all：清空全部王的紀錄\n"
        "- id：查看目前群組 ID\n"
        "- /help：查看指令說明\n\n"
        "自動推播：每日 11:20 與 19:20 裂縫提醒、王重生前 60 秒提醒"
    )


def reply_text(reply_token: str, text: str):
    with ApiClient(configuration) as api_client:
        MessagingApi(api_client).reply_message(
            ReplyMessageRequest(
                reply_token=reply_token,
                messages=[TextMessage(text=text)],
            )
        )


def push_text(target_id: str, text: str):
    with ApiClient(configuration) as api_client:
        MessagingApi(api_client).push_message(
            PushMessageRequest(
                to=target_id,
                messages=[TextMessage(text=text)],
            )
        )


async def reminder_loop():
    while True:
        await asyncio.sleep(5)
        try:
            if not NOTIFY_TARGET_ID or not CHANNEL_ACCESS_TOKEN:
                continue

            now = datetime.now(TZ)

            # 1. 每日 11:20 與 19:20 裂縫推播提醒（失敗最多重試 3 次）
            for r_hour, r_min in RIFT_TIMES:
                if now.hour == r_hour and now.minute == r_min:
                    rift_key = f"{now.strftime('%Y-%m-%d')}_{r_hour:02d}:{r_min:02d}"
                    if rift_key not in sent_rift_keys and failed_rift_counts.get(rift_key, 0) < 3:
                        try:
                            await asyncio.to_thread(
                                push_text,
                                NOTIFY_TARGET_ID,
                                f"【裂縫提醒】現在 {r_hour:02d}:{r_min:02d}，準備打裂縫囉！",
                            )
                            sent_rift_keys.add(rift_key)
                            failed_rift_counts.pop(rift_key, None)
                            print(f"[NOTIFY] 已發送 {r_hour:02d}:{r_min:02d} 裂縫提醒")
                        except Exception as e:
                            failed_rift_counts[rift_key] = failed_rift_counts.get(rift_key, 0) + 1
                            print(f"裂縫提醒推播失敗（第 {failed_rift_counts[rift_key]} 次）：", repr(e))

            # 2. 王重生前 60 秒推播提醒（失敗最多重試 3 次）
            if not boss_timers:
                continue

            changed = False
            for bid_str, info in list(boss_timers.items()):
                respawn_iso = info.get("respawn_at")
                if not respawn_iso or info.get("reminded"):
                    continue
                if info.get("retry_count", 0) >= 3:
                    continue
                if not bid_str.isdigit() or int(bid_str) not in BOSS_DEFINITIONS:
                    continue

                bid = int(bid_str)
                respawn_dt = parse_iso_dt(respawn_iso)
                remaining = (respawn_dt - now).total_seconds()
                if 0 < remaining <= REMIND_BEFORE_SECONDS:
                    msg = (
                        f"【王重生提醒】\n"
                        f"{format_boss_label(bid)} 預計在 {int(remaining)} 秒後（{format_time_str(respawn_dt, now)}）重生！"
                    )
                    try:
                        await asyncio.to_thread(push_text, NOTIFY_TARGET_ID, msg)
                        info["reminded"] = True
                        info["retry_count"] = 0
                        changed = True
                        print(f"[NOTIFY] 已發送 {format_boss_label(bid)} 重生提醒")
                    except Exception as e:
                        info["retry_count"] = info.get("retry_count", 0) + 1
                        changed = True
                        print(f"王重生推播失敗（第 {info['retry_count']} 次）：", repr(e))

            if changed:
                save_timers(boss_timers)
        except Exception as e:
            print("[ERROR] reminder_loop 發生未預期錯誤：", repr(e))


@app.on_event("startup")
async def on_startup():
    asyncio.create_task(reminder_loop())


@app.post("/callback")
async def callback(request: Request):
    signature = request.headers.get("X-Line-Signature", "")
    body = (await request.body()).decode("utf-8")
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        raise HTTPException(status_code=400, detail="Invalid signature")
    return "OK"


@handler.add(JoinEvent)
def handle_join(event: JoinEvent):
    gid = getattr(event.source, "group_id", None)
    if gid:
        print(f"[DEBUG] 機器人被加入群組 -> group_id: {gid}")


@handler.add(MessageEvent, message=TextMessageContent)
def handle_text_message(event: MessageEvent):
    gid = getattr(event.source, "group_id", None)
    if gid and gid != NOTIFY_TARGET_ID:
        print(f"[DEBUG] 收到其他群組訊息 -> group_id: {gid}")
    if NOTIFY_TARGET_ID and gid != NOTIFY_TARGET_ID:
        return

    raw = event.message.text.strip()
    lower = raw.lower()
    now = datetime.now(TZ)

    if lower == "id":
        uid = getattr(event.source, "user_id", None)
        rid = getattr(event.source, "room_id", None)
        parts = []
        if gid:
            parts.append(f"group_id: {gid}")
        if rid:
            parts.append(f"room_id: {rid}")
        if uid:
            parts.append(f"user_id: {uid}")
        reply_text(event.reply_token, "\n".join(parts) if parts else "無法取得 ID")
        return

    if lower in ("/help", "help", "指令"):
        reply_text(event.reply_token, build_help_text())
        return

    if lower == "kb":
        reply_text(event.reply_token, build_board_text(now))
        return

    if lower in ("alias", "/alias"):
        reply_text(event.reply_token, build_alias_text())
        return

    if lower == "reset /all":
        boss_timers.clear()
        save_timers(boss_timers)
        reply_text(event.reply_token, "已清空全部王的重生時間紀錄。")
        return

    if raw.startswith("取消 "):
        target = raw[3:].strip()
        bid = resolve_boss_id(target)
        if not bid:
            reply_text(event.reply_token, f"找不到王：「{target}」，可輸入 alias 查看編號與簡稱。")
            return
        if str(bid) in boss_timers:
            del boss_timers[str(bid)]
            save_timers(boss_timers)
            reply_text(event.reply_token, f"已清除 {format_boss_label(bid)} 的計時紀錄。")
        else:
            reply_text(event.reply_token, f"{format_boss_label(bid)} 目前本來就沒有登記時間。")
        return

    if lower.startswith("k "):
        target = raw[2:].strip()
        bid = resolve_boss_id(target)
        if not bid:
            reply_text(event.reply_token, f"找不到王：「{target}」，可輸入 alias 查看編號與簡稱。")
            return
        hours = BOSS_DEFINITIONS[bid]["hours"]
        respawn_dt = now + timedelta(hours=hours)
        boss_timers[str(bid)] = {
            "killed_at": now.isoformat(),
            "respawn_at": respawn_dt.isoformat(),
            "reminded": False,
            "retry_count": 0,
        }
        save_timers(boss_timers)
        reply_text(
            event.reply_token,
            f"已登記擊殺 {format_boss_label(bid)}（{hours}h）\n"
            f"預計重生：{format_time_str(respawn_dt, now)}",
        )
        return

    if lower.startswith("set "):
        parts = raw.split(maxsplit=2)
        if len(parts) < 3:
            reply_text(event.reply_token, "格式錯誤，請輸入：set <王> <時間>\n範例：set 6 21:30 或 set 猴子 12/10 14:00")
            return
        bid = resolve_boss_id(parts[1])
        if not bid:
            reply_text(event.reply_token, f"找不到王：「{parts[1]}」，可輸入 alias 查看編號與簡稱。")
            return
        respawn_dt = parse_manual_time(parts[2], now)
        if not respawn_dt:
            reply_text(event.reply_token, "時間格式無法辨識，支援格式如：21:30、21:30:00、12/10 14:00")
            return
        boss_timers[str(bid)] = {
            "killed_at": None,
            "respawn_at": respawn_dt.isoformat(),
            "reminded": False,
            "retry_count": 0,
        }
        save_timers(boss_timers)
        reply_text(
            event.reply_token,
            f"已手動設定 {format_boss_label(bid)} 重生時間\n"
            f"預計重生：{format_time_str(respawn_dt, now)}",
        )
        return

    if lower.startswith("add "):
        parts = raw.split(maxsplit=2)
        if len(parts) < 3:
            reply_text(event.reply_token, "格式錯誤，請輸入：add <王編號或名稱> <新簡稱>\n範例：add 6 齊天大聖")
            return
        bid = resolve_boss_id(parts[1])
        if not bid:
            reply_text(event.reply_token, f"找不到王：「{parts[1]}」，可輸入 alias 查看編號與簡稱。")
            return
        new_alias = parts[2].strip()
        if not new_alias:
            reply_text(event.reply_token, "新簡稱不能為空。")
            return
        alias_map[new_alias.lower()] = bid
        save_custom_alias(new_alias, bid)
        reply_text(event.reply_token, f"已新增簡稱：「{new_alias}」→ {format_boss_label(bid)}")
        return
# 記得要用3.12版本 不然3.12以上會出現錯誤因套件不相同
#要改 1. tg bot token 2. gandi token 3. domain name 4.tg user id 

import re
import json
import logging
import requests
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Dict, Any, List, Optional, Tuple

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# =================================================
# 🔐 參數設定區 (多管理員支援)
# =================================================
TELEGRAM_TOKEN = "TG token"
GANDI_TOKEN = "Gandi-token"

# 這裡就是你要的「包在一起」！
# 未來有第 3、4 個 ID，直接在括號裡加逗號跟數字就好
ALLOWED_ADMINS = [
    tg id,  # 你本人 可以用 在 Telegram 搜尋並打開 @userinfobot
    TG id ,   # 第二位
    # 這裡可以繼續往下加...
]

DOMAIN = "domain.com"  # 打自己的Doamin
DEFAULT_TTL = 300
TZ = ZoneInfo("Asia/Taipei")

logging.basicConfig(format='%(asctime)s - %(levelname)s - %(message)s', level=logging.INFO)

API_BASE = "https://api.gandi.net/v5/livedns"
HEADERS = {"Authorization": f"Bearer {GANDI_TOKEN}", "Content-Type": "application/json"}

DATA_DIR = Path("./data")
DATA_DIR.mkdir(exist_ok=True)
AUDIT_FILE = DATA_DIR / "audit.jsonl"
WIZ, CART = "wiz", "cart"

# -----------------------
# 🛠 核心美化工具
# -----------------------
def _escape_md(text: str) -> str:
    if not text: return ""
    return text.replace("_", "\\_").replace("*", "\\*").replace("`", "\\`").replace("[", "\\[")

def _is_valid_ip(ip: str) -> bool:
    return bool(re.match(r"^(\d{1,3}\.){3}\d{1,3}$", ip.strip()))

# 這裡也幫你包好了，它會自動對照上面的名單
def _is_allowed(update: Update):
    return update.effective_user.id in ALLOWED_ADMINS

def _audit(action, uid, host, rtype, value=""):
    """存入新版結構，確保分行顯示"""
    try:
        record = {
            "v_ver": "4.0", # 標記新格式
            "t": datetime.now(TZ).strftime("%H:%M:%S"),
            "u": str(uid)[-4:], 
            "a": "➕ 新增" if "加" in action or "ADD" in action else "➖ 刪除",
            "h": str(host),
            "tp": str(rtype),
            "v": value # 這裡是 List 或 String
        }
        with AUDIT_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except: pass

# -----------------------
# 📊 DNS 總覽 (分段不限筆數)
# -----------------------
def _format_pretty_dns_chunks(records: List[Dict[str, Any]]) -> List[str]:
    if not records: return ["📭 目前無紀錄"]
    records.sort(key=lambda x: (x.get("rrset_type"), x.get("rrset_name", "")))
    chunks = []
    header = f"📊 *{_escape_md(DOMAIN)}* DNS 紀錄總覽\n"
    table_head = "```text\nType   | Host         | Value\n" + "-" * 30 + "\n"
    current_msg = header + table_head
    for r in records:
        rtype = r.get("rrset_type")
        name = r.get("rrset_name") or "@"
        for v in r.get("rrset_values", []):
            line = f"{rtype:<6} | {name:<12} | {v[:20]}\n"
            if len(current_msg) + len(line) > 3800:
                chunks.append(current_msg + "```")
                current_msg = "```text\n" + line
            else: current_msg += line
    chunks.append(current_msg + "```")
    return chunks

def kb_main_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔍 查看全部紀錄", callback_data="MENU_VIEW")],
        [InlineKeyboardButton("➕ 新增追加", callback_data="MENU_ADD"), InlineKeyboardButton("🗑️ 多選刪除", callback_data="DEL_STEP1")],
        [InlineKeyboardButton("📜 稽核紀錄 (垂直排版版)", callback_data="MENU_AUDIT")],
        [InlineKeyboardButton("❌ 取消操作", callback_data="MENU_CANCEL")]
    ])

# =================================================
# 🤖 核心處理器 (Handler)
# =================================================

async def send_main_menu(context, chat_id, text="🏠 已回到主選單。"):
    await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=kb_main_menu(), parse_mode="Markdown")

async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data, uid = query.data, update.effective_user.id
    if not _is_allowed(update): return

    if data == "MENU_VIEW":
        await query.edit_message_text("⌛ 正在整理紀錄...")
        r = requests.get(f"{API_BASE}/domains/{DOMAIN}/records", headers=HEADERS)
        chunks = _format_pretty_dns_chunks(r.json())
        await query.edit_message_text(chunks[0], parse_mode="Markdown")
        for i in range(1, len(chunks)): await context.bot.send_message(chat_id=uid, text=chunks[i], parse_mode="Markdown")
        await send_main_menu(context, uid, "🏁 全部顯示完畢。")

    elif data == "MENU_AUDIT":
        if not AUDIT_FILE.exists(): return await query.edit_message_text("📭 尚無紀錄。", reply_markup=kb_main_menu())
        lines = AUDIT_FILE.read_text(encoding="utf-8").splitlines()
        valid_logs = []
        for l in reversed(lines): # 從新的開始找
            try:
                j = json.loads(l)
                if j.get("v_ver") == "4.0": valid_logs.append(j)
                if len(valid_logs) >= 5: break # 只秀最新 5 筆，防止訊息太長
            except: continue
        
        if not valid_logs: return await query.edit_message_text("📭 尚未有新版格式紀錄。", reply_markup=kb_main_menu())
        
        text = "📜 *最新操作稽核 (垂直排版)*\n\n"
        for j in valid_logs:
            text += f"⏰ `{j['t']}` | `ID:{j['u']}` | *{j['a']}*\n"
            text += f"└ 🏠 `{j['h']}` ({j['tp']})\n"
            # 數值垂直往下排
            if isinstance(j['v'], list):
                for sub_v in j['v']: text += f"   - `{sub_v}`\n"
            else:
                text += f"   - `{j['v']}`\n"
            text += "\n"
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=kb_main_menu())

    elif data == "DEL_STEP1":
        r = requests.get(f"{API_BASE}/domains/{DOMAIN}/records", headers=HEADERS)
        records = r.json()
        context.user_data["raw_list"] = records
        hosts = sorted(list(set((rr.get("rrset_name") or "@") for rr in records)))
        rows = [[InlineKeyboardButton(f"📁 {h}", callback_data=f"DH|{h}")] for h in hosts]
        rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="MENU_CANCEL")])
        await query.edit_message_text("🗑️ **多選刪除**：請選主機名稱", reply_markup=InlineKeyboardMarkup(rows))

    elif data.startswith("DH|") or data.startswith("TG|"):
        host = data.split("|")[1]
        if CART not in context.user_data: context.user_data[CART] = []
        if data.startswith("TG|"):
            ukey = str(data.split("|")[2])
            if ukey in context.user_data[CART]: context.user_data[CART].remove(ukey)
            else: context.user_data[CART].append(ukey)
        raw = context.user_data.get("raw_list", [])
        rows = []
        for i, rr in enumerate(raw):
            if (rr.get("rrset_name") or "@") == host:
                rtype = rr["rrset_type"]
                for v_idx, v in enumerate(rr["rrset_values"]):
                    u_key = f"{i}_{v_idx}"
                    label = f"✅ {rtype} | {v[:12]}" if u_key in context.user_data[CART] else f"{rtype} | {v[:12]}"
                    rows.append([InlineKeyboardButton(label, callback_data=f"TG|{host}|{u_key}")])
        rows.append([InlineKeyboardButton(f"🔥 確認刪除 ({len(context.user_data[CART])})", callback_data="BATCH_CONFIRM")])
        rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="DEL_STEP1")])
        await query.edit_message_text(f"🗑️ 主機 `{host}` 內容清單：", reply_markup=InlineKeyboardMarkup(rows))

    elif data == "BATCH_CONFIRM":
        cart, raw = context.user_data.get(CART, []), context.user_data.get("raw_list", [])
        if not cart: return await query.answer("尚未選取項目", show_alert=True)
        text = "⚠️ **確認批次刪除？**\n"
        for ukey in cart:
            ri, vi = map(int, str(ukey).split("_"))
            text += f"• `{raw[ri]['rrset_name'] or '@'}` | `{raw[ri]['rrset_values'][vi]}`\n"
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("💣 確定刪除", callback_data="EXEC_FINAL_DEL")], [InlineKeyboardButton("🔙 取消", callback_data="DEL_STEP1")]])
        await query.edit_message_text(text, reply_markup=kb, parse_mode="Markdown")

    elif data == "EXEC_FINAL_DEL":
        cart, raw = context.user_data.get(CART, []), context.user_data.get("raw_list", [])
        await query.edit_message_text(f"⏳ 正在處理 {len(cart)} 筆刪除任務...")
        for ukey in cart:
            try:
                ri, vi = map(int, str(ukey).split("_"))
                h, t, v = raw[ri]['rrset_name'] or "@", raw[ri]['rrset_type'], raw[ri]['rrset_values'][vi]
                r_get = requests.get(f"{API_BASE}/domains/{DOMAIN}/records/{h}/{t}", headers=HEADERS).json()
                rem = [ov for ov in r_get.get("rrset_values", []) if ov != v]
                if not rem: requests.delete(f"{API_BASE}/domains/{DOMAIN}/records/{h}/{t}", headers=HEADERS)
                else: requests.put(f"{API_BASE}/domains/{DOMAIN}/records/{h}/{t}", headers=HEADERS, json={"rrset_values": rem, "rrset_ttl": DEFAULT_TTL})
                _audit("刪除", uid, h, t, v)
            except: continue
        context.user_data[CART] = []
        await send_main_menu(context, uid, "✅ 批次刪除成功！")

    elif data == "MENU_ADD":
        context.user_data[WIZ] = {"step": "ASK_TYPE"}
        await query.edit_message_text("➕ **[新增追加]** 請選類型：", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("A", callback_data="T_A"), InlineKeyboardButton("CNAME", callback_data="T_CNAME")], [InlineKeyboardButton("TXT", callback_data="T_TXT"), InlineKeyboardButton("MX", callback_data="T_MX")]]))

    elif data.startswith("T_"):
        rtype = data.split("_")[1]
        context.user_data[WIZ].update({"rtype": rtype, "step": "ASK_NAME"})
        await query.edit_message_text(f"📝 類型已選 `{rtype}`，請輸入 **主機名稱 (Host)**：")

    elif data == "EXEC_ADD":
        w = context.user_data.get(WIZ)
        await query.edit_message_text("⏳ 正在同步至 Gandi...")
        r_old = requests.get(f"{API_BASE}/domains/{DOMAIN}/records/{w['name']}/{w['rtype']}", headers=HEADERS)
        vals = r_old.json().get("rrset_values", []) if r_old.status_code == 200 else []
        new_vals = list(set(vals + w["values"]))
        requests.put(f"{API_BASE}/domains/{DOMAIN}/records/{w['name']}/{w['rtype']}", headers=HEADERS, json={"rrset_values": new_vals, "rrset_ttl": DEFAULT_TTL})
        _audit("新增", uid, w['name'], w['rtype'], w['values'])
        context.user_data[WIZ] = {}
        await send_main_menu(context, uid, "✅ 追加寫入成功！")

    elif data == "MENU_CANCEL":
        context.user_data[CART] = []
        await query.edit_message_text("📡 操作已取消。", reply_markup=kb_main_menu())

# -----------------------
# 🚀 文字輸入處理
# -----------------------
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_allowed(update): return
    w = context.user_data.get(WIZ, {})
    if not w.get("step"): return
    text, chat_id = update.message.text.strip(), update.effective_chat.id

    if w["step"] == "ASK_NAME":
        r = requests.get(f"{API_BASE}/domains/{DOMAIN}/records/{text}", headers=HEADERS)
        if r.status_code == 200:
            ext = [rec['rrset_type'] for rec in r.json()]
            if w["rtype"] == "CNAME" or "CNAME" in ext:
                context.user_data[WIZ] = {}
                return await send_main_menu(context, chat_id, f"⚠️ 衝突！`{text}` 已有 {ext}。已重置。")
        w.update({"name": text, "step": "ASK_VALUE"})
        hint = "\n\n💡 *教學範例*：輸入多個 IP 請用逗號隔開。\n例：`1.1.1.1, 2.2.2.2`" if w["rtype"] == "A" else ""
        await update.message.reply_text(f"✅ 名稱可用。請輸入內容：{hint}", parse_mode="Markdown")

    elif w["step"] == "ASK_VALUE":
        vals = [v.strip() for v in text.split(",")]
        if w["rtype"] == "A" and any(not _is_valid_ip(v) for v in vals):
            return await update.message.reply_text("❌ IP 格式錯誤，範例：`1.1.1.1, 2.2.2.2`。請重輸：")
        if w["rtype"] in ["CNAME", "MX"]: vals = [(v if v.endswith(".") else v + ".") for v in vals]
        w.update({"values": vals, "step": "WAIT"})
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ 確定追加", callback_data="EXEC_ADD")], [InlineKeyboardButton("❌ 取消", callback_data="MENU_CANCEL")]])
        await update.message.reply_text(f"📋 *確認資訊*：\n主機: `{w['name']}`\n內容: `{text}`", parse_mode="Markdown", reply_markup=kb)

def main():
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", lambda u, c: u.message.reply_text("📡 DNS 管理系統啟動", reply_markup=kb_main_menu())))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    print("🚀 Gandi Final Waterfall Edition Started.")
    app.run_polling()

if __name__ == "__main__": main()

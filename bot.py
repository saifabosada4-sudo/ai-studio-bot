import os
import re
import io
import time
import json
import base64
import logging
import asyncio
from datetime import datetime, timezone
from urllib.parse import quote

import httpx
import aiosqlite
from telegram import (
    Update, BotCommand, LabeledPrice,
    InlineKeyboardButton, InlineKeyboardMarkup
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters,
    ContextTypes, PreCheckoutQueryHandler, CallbackQueryHandler
)

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

try:
    from docx import Document
except ImportError:
    Document = None

try:
    import openpyxl
except ImportError:
    openpyxl = None


# -------------------- CONFIG --------------------
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
# Keep the environment variable name you already configured.
API_KEY = (
    os.getenv("OPENROUTER_API_KEY")
    or os.getenv("GROQ_API_KEY")
    or ""
).strip()

API_BASE_URL = os.getenv(
    "AI_API_BASE_URL",
    "https://api.groq.com/openai/v1"
).rstrip("/")

CHAT_MODEL = os.getenv("CHAT_MODEL", "openai/gpt-oss-120b")
# Image generation is a separate service from the chat model.
POLLINATIONS_API_KEY = os.getenv("POLLINATIONS_API_KEY", "").strip()
IMAGE_MODEL = os.getenv("IMAGE_MODEL", "black-forest-labs/flux.1-schnell")
VISION_MODEL = os.getenv(
    "VISION_MODEL",
    "meta-llama/llama-4-scout-17b-16e-instruct"
)
ADMIN_ID = int(os.getenv("ADMIN_ID", "7112513322"))
DB_PATH = os.getenv("DB_PATH", "ai_studio.sqlite3")
FREE_MSG_LIMIT = int(os.getenv("FREE_MSG_LIMIT", "30"))
FREE_FILE_LIMIT = int(os.getenv("FREE_FILE_LIMIT", "5"))
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "15"))
HISTORY_LIMIT = 20
SYSTEM_PROMPT = os.getenv(
    "SYSTEM_PROMPT",
    "أنت AI Studio، مساعد محادثة ذكي وودود. تحدث بصورة طبيعية مثل مساعد شخصي، "
    "وأجب بالعربية المصرية أو العربية المبسطة حسب أسلوب المستخدم. افهم الأسئلة القصيرة "
    "والتحيات والمتابعة من سياق المحادثة. إذا طلب المستخدم كودًا، أعد كودًا صحيحًا "
    "داخل كتلة Markdown مع اسم اللغة، ولا تدّع تنفيذ شيء لم تنفذه. إذا طلب صورة "
    "فإن النظام سيتولى توليدها؛ لا تكتفِ بكتابة وصف أو كود رسم. كن واضحًا ولا تخترع."
)

PRO_TIERS = {
    "daily": {"name": "VIP يومي", "hours": 24, "stars": 20},
    "weekly": {"name": "VIP أسبوعي", "hours": 168, "stars": 100},
    "monthly": {"name": "VIP شهري", "hours": 720, "stars": 300},
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
log = logging.getLogger("ai-studio")


# -------------------- DATABASE --------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    first_name TEXT,
    vip_until INTEGER NOT NULL DEFAULT 0,
    vip_tier TEXT,
    credits INTEGER NOT NULL DEFAULT 0,
    last_gift INTEGER NOT NULL DEFAULT 0,
    referrals INTEGER NOT NULL DEFAULT 0,
    referred_by INTEGER
);
CREATE TABLE IF NOT EXISTS usage (
    user_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    msg_count INTEGER NOT NULL DEFAULT 0,
    file_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(user_id, day)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_user_id ON messages(user_id, id);
CREATE TABLE IF NOT EXISTS banned_users (
    user_id INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS support_cooldown (
    user_id INTEGER PRIMARY KEY,
    last_time INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pending_payments (
    payload TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    tier TEXT NOT NULL,
    amount INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
    charge_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    tier TEXT NOT NULL,
    amount INTEGER NOT NULL,
    paid_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS commands_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    command TEXT,
    ts INTEGER
);
"""


async def init_db():
    folder = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(folder, exist_ok=True)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript(SCHEMA)
        await db.commit()


def today_key():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


async def update_user(uid, name=None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO users(user_id, first_name) VALUES(?, ?)",
            (uid, name or "مستخدم")
        )
        if name:
            await db.execute(
                "UPDATE users SET first_name=? WHERE user_id=?",
                (name, uid)
            )
        await db.commit()


async def get_user(uid):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT user_id, first_name, vip_until, vip_tier, credits, "
            "last_gift, referrals, referred_by FROM users WHERE user_id=?",
            (uid,)
        ) as cur:
            return await cur.fetchone()


async def is_banned(uid):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT 1 FROM banned_users WHERE user_id=?", (uid,)
        ) as cur:
            return await cur.fetchone() is not None


async def log_command(uid, command):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO commands_log(user_id, command, ts) VALUES(?,?,?)",
            (uid, command, int(time.time()))
        )
        await db.commit()


async def add_vip(uid, hours, tier):
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO users(user_id, first_name) VALUES(?,?)",
            (uid, "مستخدم")
        )
        async with db.execute(
            "SELECT vip_until FROM users WHERE user_id=?", (uid,)
        ) as cur:
            row = await cur.fetchone()
        start = max(now, int(row[0] or 0))
        until = start + int(hours * 3600)
        await db.execute(
            "UPDATE users SET vip_until=?, vip_tier=? WHERE user_id=?",
            (until, tier, uid)
        )
        await db.commit()
    return until


async def get_usage(uid):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT msg_count, file_count FROM usage WHERE user_id=? AND day=?",
            (uid, today_key())
        ) as cur:
            return await cur.fetchone() or (0, 0)


async def consume_quota(uid, kind):
    """Return (allowed, reason). VIP bypasses daily limits."""
    user = await get_user(uid)
    if not user:
        await update_user(uid)
        user = await get_user(uid)

    if user and int(user[2] or 0) > int(time.time()):
        return True, "vip"

    column = "msg_count" if kind == "message" else "file_count"
    limit = FREE_MSG_LIMIT if kind == "message" else FREE_FILE_LIMIT

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "INSERT OR IGNORE INTO usage(user_id, day) VALUES(?,?)",
            (uid, today_key())
        )
        async with db.execute(
            f"SELECT {column} FROM usage WHERE user_id=? AND day=?",
            (uid, today_key())
        ) as cur:
            row = await cur.fetchone()
        count = int(row[0] or 0)

        if count < limit:
            await db.execute(
                f"UPDATE usage SET {column}={column}+1 WHERE user_id=? AND day=?",
                (uid, today_key())
            )
            await db.commit()
            return True, "free"

        # Credits can be used after the daily free allowance.
        async with db.execute(
            "SELECT credits FROM users WHERE user_id=?", (uid,)
        ) as cur:
            credit_row = await cur.fetchone()
        credits = int(credit_row[0] or 0) if credit_row else 0
        if credits > 0:
            await db.execute(
                "UPDATE users SET credits=credits-1 WHERE user_id=?", (uid,)
            )
            await db.commit()
            return True, "credit"

        await db.commit()
        return False, "limit"


async def get_history(uid):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT role, content FROM messages WHERE user_id=? "
            "ORDER BY id DESC LIMIT ?",
            (uid, HISTORY_LIMIT)
        ) as cur:
            rows = await cur.fetchall()
    return [{"role": role, "content": content} for role, content in reversed(rows)]


async def save_message(uid, role, content):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO messages(user_id, role, content, ts) VALUES(?,?,?,?)",
            (uid, role, content[:20000], int(time.time()))
        )
        await db.commit()


async def clear_history(uid):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM messages WHERE user_id=?", (uid,))
        await db.commit()


# -------------------- AI PROVIDER --------------------
async def ai_request(messages, model=None):
    if not API_KEY:
        raise RuntimeError("إعداد مفتاح خدمة الذكاء الاصطناعي غير موجود.")
    payload = {
        "model": model or CHAT_MODEL,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
        "max_tokens": 2500,
        "temperature": 0.7,
    }
    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
        response = await client.post(
            f"{API_BASE_URL}/chat/completions",
            headers=headers,
            json=payload
        )
        if response.status_code >= 400:
            log.error("AI provider returned %s: %s",
                      response.status_code, response.text[:500])
            raise RuntimeError(
                f"خدمة الذكاء الاصطناعي رجعت خطأ ({response.status_code}). "
                "راجع اسم النموذج وإعدادات الخدمة."
            )
        data = response.json()
        return data["choices"][0]["message"]["content"]


async def analyze_photo(photo_bytes, question):
    if not API_KEY:
        raise RuntimeError("إعداد خدمة الذكاء الاصطناعي غير موجود.")
    encoded = base64.b64encode(photo_bytes).decode("ascii")
    content = [
        {"type": "text", "text": question or "اشرح محتوى الصورة بالتفصيل."},
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}
        },
    ]
    payload = {
        "model": VISION_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ],
        "max_tokens": 1800,
    }
    headers = {"Authorization": f"Bearer {API_KEY}"}
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
        response = await client.post(
            f"{API_BASE_URL}/chat/completions",
            headers=headers,
            json=payload
        )
        if response.status_code >= 400:
            log.error("Vision provider returned %s: %s",
                      response.status_code, response.text[:500])
            raise RuntimeError(
                "تعذر تحليل الصورة. تأكد أن النموذج المحدد يدعم الصور."
            )
        return response.json()["choices"][0]["message"]["content"]


async def generate_image(prompt):
    """Generate an image through the current Pollinations image API."""
    url = (
        "https://gen.pollinations.ai/image/"
        + quote(prompt[:1200], safe="")
        + "?model=" + quote(IMAGE_MODEL, safe="")
        + "&width=1024&height=1024"
    )
    headers = {"Accept": "image/jpeg,image/png,image/*"}
    if POLLINATIONS_API_KEY:
        headers["Authorization"] = f"Bearer {POLLINATIONS_API_KEY}"

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(180.0), follow_redirects=True
    ) as client:
        response = await client.get(url, headers=headers)
        if response.status_code >= 400:
            log.error("Image provider returned %s: %s",
                      response.status_code, response.text[:500])
            if response.status_code in (401, 403):
                raise RuntimeError(
                    "خدمة الصور تحتاج مفتاح Pollinations صالحًا في "
                    "POLLINATIONS_API_KEY. مفتاح المحادثة لا يكفي لتوليد الصور."
                )
            raise RuntimeError(f"خدمة الصور رجعت خطأ HTTP {response.status_code}.")
        content_type = response.headers.get("content-type", "").lower()
        if not content_type.startswith("image/") or len(response.content) < 1000:
            raise RuntimeError(
                "خدمة الصور لم تُرجع ملف صورة صالحًا؛ "
                f"نوع الاستجابة: {content_type or 'غير معروف'}"
            )
        return response.content, content_type


# -------------------- HELPERS --------------------
async def reply_long(message, text):
    text = text or "لم يصل رد."
    # Telegram text message limit is 4096 characters.
    for start in range(0, len(text), 3900):
        await message.reply_text(text[start:start + 3900])


async def send_ai_result(update, answer, status, user_prompt=""):
    try:
        await status.delete()
    except Exception:
        pass

    await reply_long(update.effective_message, answer)

    # Preserve the real language/extension instead of sending every code file as TXT.
    blocks = re.findall(
        r"```([a-zA-Z0-9_+#.-]*)\s*\n(.*?)```", answer, re.DOTALL
    )
    prompt_lower = (user_prompt or "").lower()
    if not blocks and ("html" in prompt_lower or "صفحة" in prompt_lower or "موقع" in prompt_lower):
        html_match = re.search(r"(?is)(<!doctype html.*|<html\b.*?</html>)", answer)
        if html_match:
            blocks = [("html", html_match.group(1))]
    for index, (language, block) in enumerate(blocks[:3], start=1):
        code = block.strip()
        lang = (language or "").lower().strip()
        if not lang:
            if "<!doctype html" in code.lower() or "<html" in code.lower():
                lang = "html"
            elif "<style" in code.lower() or "{" in code and "color:" in code:
                lang = "css"
            elif "def " in code or "import " in code:
                lang = "python"
            elif "function " in code or "console.log" in code:
                lang = "javascript"
            elif "html" in prompt_lower or "صفحة" in prompt_lower:
                lang = "html"
        extensions = {
            "html": "html", "htm": "html", "css": "css",
            "js": "js", "javascript": "js", "typescript": "ts",
            "ts": "ts", "py": "py", "python": "py",
            "json": "json", "xml": "xml", "sql": "sql",
            "java": "java", "cpp": "cpp", "c": "c", "php": "php",
            "sh": "sh", "bash": "sh", "txt": "txt"
        }
        ext = extensions.get(lang, "html" if ("html" in prompt_lower or "صفحة" in prompt_lower) and ("<html" in code.lower() or "<!doctype" in code.lower()) else "txt")
        data = io.BytesIO(code.encode("utf-8"))
        data.name = f"AI_Studio_Code_{index}.{ext}"
        await update.effective_message.reply_document(
            document=data,
            filename=data.name,
            caption=f"📄 ملف الكود ({ext.upper()})"
        )


def image_prompt_from_text(text):
    """Recognize natural-language image requests without requiring /image."""
    cleaned = (text or "").strip()
    patterns = [
        r"^(?:من فضلك\s*)?(?:ممكن\s*)?(?:اصنع|اعمل|أنشئ|انشئ|ولد|ولّد|ارسم|صمم|صمّم)\s+(?:لي\s+)?(?:صورة|صوره|رسم(?:ة)?)\s*(?:لي\s*)?[:：،-]?\s*(.*)$",
        r"^(?:ارسم|ارسملي)\s+(?:لي\s+)?(.+)$",
        r"^(?:عايز|عاوز|عايزة|عاوزة|أريد|اريد)\s+(?:لي\s+)?(?:صورة|صوره)\s+(?:لـ?ي?\s*)?(.*)$",
        r"^(?:generate|create|draw)\s+(?:me\s+)?(?:an?\s+)?(?:image|picture|photo)\s*(?:of)?\s*[:：,-]?\s*(.*)$",
    ]
    for pattern in patterns:
        match = re.match(pattern, cleaned, flags=re.IGNORECASE | re.DOTALL)
        if match:
            prompt = match.group(1).strip(" \t:：،,-")
            return prompt or "صورة جميلة عالية الجودة بأسلوب واقعي"
    return None


async def private_user_allowed(update):
    user = update.effective_user
    if not user:
        return False
    if update.effective_chat and update.effective_chat.type != "private":
        await update.effective_message.reply_text(
            "البوت متاح حاليًا في المحادثة الخاصة فقط."
        )
        return False
    if await is_banned(user.id):
        await update.effective_message.reply_text("🚫 حسابك محظور من استخدام البوت.")
        return False
    await update_user(user.id, user.first_name)
    return True


# -------------------- USER COMMANDS --------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await private_user_allowed(update):
        return
    uid = update.effective_user.id
    await log_command(uid, "/start")

    if context.args and context.args[0].startswith("ref_"):
        try:
            ref_id = int(context.args[0][4:])
            if ref_id != uid:
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute("BEGIN IMMEDIATE")
                    async with db.execute(
                        "SELECT referred_by FROM users WHERE user_id=?", (uid,)
                    ) as cur:
                        row = await cur.fetchone()
                    if row and row[0] is None:
                        async with db.execute(
                            "SELECT 1 FROM users WHERE user_id=?", (ref_id,)
                        ) as cur:
                            ref_exists = await cur.fetchone()
                        if ref_exists:
                            await db.execute(
                                "UPDATE users SET referred_by=? WHERE user_id=?",
                                (ref_id, uid)
                            )
                            await db.execute(
                                "UPDATE users SET referrals=referrals+1 WHERE user_id=?",
                                (ref_id,)
                            )
                            await db.commit()
                            await add_vip(ref_id, 72, "مكافأة إحالة")
                            try:
                                await context.bot.send_message(
                                    ref_id,
                                    "🎉 انضم صديق جديد من رابطك! حصلت على 3 أيام VIP."
                                )
                            except Exception:
                                pass
                        else:
                            await db.commit()
                    else:
                        await db.commit()
        except (ValueError, IndexError):
            pass

    keyboard = [
        [InlineKeyboardButton("🤖 ابدأ المحادثة", callback_data="menu_chat"),
         InlineKeyboardButton("👑 باقات VIP", callback_data="menu_vip")],
        [InlineKeyboardButton("👤 حسابي", callback_data="menu_profile"),
         InlineKeyboardButton("❓ المساعدة", callback_data="menu_help")],
    ]
    await update.effective_message.reply_text(
        "أهلاً بك في AI Studio ✦\n"
        "مساعدك الذكي للمحادثة والبرمجة وتحليل الصور والملفات.\n\n"
        "أرسل رسالتك للبدء، أو استخدم الأزرار:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "📚 أوامر AI Studio:\n"
        "/start - البداية\n/vip - باقات VIP\n/profile - حسابك ورصيدك\n"
        "/gift - الهدية اليومية\n/invite - رابط الدعوة\n"
        "اكتب طلب إنشاء الصورة مباشرة مثل: اصنع لي صورة كلب\n"
        "/clear - مسح ذاكرة المحادثة\n"
        "/support - التواصل مع الدعم\n/cancel - إلغاء العملية الحالية\n\n"
        "يمكنك أيضًا إرسال صورة لتحليلها أو ملف PDF / DOCX / XLSX / TXT."
    )


async def profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await private_user_allowed(update):
        return
    uid = update.effective_user.id
    user = await get_user(uid)
    msgs, files = await get_usage(uid)
    vip = user[2] > int(time.time())
    vip_text = f"👑 {user[3] or 'VIP'}" if vip else "👤 مجاني"
    remaining = ""
    if vip:
        days = max(0, (user[2] - int(time.time())) // 86400)
        remaining = f"\n📅 المتبقي تقريبًا: {days} يوم"
    await update.effective_message.reply_text(
        f"👤 {user[1] or 'مستخدم'}\n"
        f"🆔 `{uid}`\n"
        f"⭐ الحالة: {vip_text}{remaining}\n"
        f"💬 رسائل اليوم: {'غير محدود' if vip else f'{msgs}/{FREE_MSG_LIMIT}'}\n"
        f"📁 ملفات اليوم: {'غير محدود' if vip else f'{files}/{FREE_FILE_LIMIT}'}\n"
        f"💎 رصيد إضافي: {user[4]}\n"
        f"🔗 الإحالات: {user[6]}",
        parse_mode="Markdown"
    )


async def vip_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await private_user_allowed(update):
        return
    keyboard = [
        [InlineKeyboardButton(
            f"👑 {tier['name']} — {tier['stars']} ⭐",
            callback_data=f"buy_{key}"
        )]
        for key, tier in PRO_TIERS.items()
    ]
    await update.effective_message.reply_text(
        "👑 اختر باقة VIP. الدفع يتم باستخدام Telegram Stars:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def buy_tier_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    uid = query.from_user.id
    key = query.data.removeprefix("buy_")
    tier = PRO_TIERS.get(key)
    if not tier:
        await query.message.reply_text("الباقة غير متاحة.")
        return

    payload = f"vip:{key}:{uid}:{int(time.time())}"
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO pending_payments(payload,user_id,tier,amount,created_at) "
            "VALUES(?,?,?,?,?)",
            (payload, uid, key, tier["stars"], int(time.time()))
        )
        await db.commit()

    await context.bot.send_invoice(
        chat_id=uid,
        title=f"AI Studio - {tier['name']}",
        description=f"اشتراك {tier['name']} في AI Studio",
        payload=payload,
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(tier["name"], tier["stars"])]
    )


async def pre_checkout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.pre_checkout_query
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT user_id, tier, amount FROM pending_payments WHERE payload=?",
                (query.invoice_payload,)
            ) as cur:
                row = await cur.fetchone()
        valid = (
            row is not None
            and int(row[0]) == query.from_user.id
            and row[1] in PRO_TIERS
            and int(row[2]) == query.total_amount
            and query.currency == "XTR"
        )
        if valid:
            await query.answer(ok=True)
        else:
            await query.answer(
                ok=False,
                error_message="بيانات الفاتورة غير صالحة. اطلب فاتورة جديدة."
            )
    except Exception:
        log.exception("Pre-checkout validation failed")
        await query.answer(ok=False, error_message="تعذر التحقق من الدفع.")


async def successful_payment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    payment = update.effective_message.successful_payment
    uid = update.effective_user.id
    charge_id = payment.telegram_payment_charge_id

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT user_id, tier, amount FROM pending_payments WHERE payload=?",
            (payment.invoice_payload,)
        ) as cur:
            row = await cur.fetchone()

        if (
            not row
            or int(row[0]) != uid
            or payment.currency != "XTR"
            or int(row[2]) != int(payment.total_amount)
            or row[1] not in PRO_TIERS
        ):
            await update.effective_message.reply_text(
                "تعذر مطابقة عملية الدفع. تواصل مع الدعم واحتفظ بإيصال تيليجرام."
            )
            return

        try:
            await db.execute(
                "INSERT INTO payments(charge_id,user_id,tier,amount,paid_at) "
                "VALUES(?,?,?,?,?)",
                (charge_id, uid, row[1], payment.total_amount, int(time.time()))
            )
        except aiosqlite.IntegrityError:
            await update.effective_message.reply_text("تم تسجيل عملية الدفع مسبقًا.")
            return
        await db.execute(
            "DELETE FROM pending_payments WHERE payload=?",
            (payment.invoice_payload,)
        )
        await db.commit()

    tier = PRO_TIERS[row[1]]
    await add_vip(uid, tier["hours"], tier["name"])
    await update.effective_message.reply_text(
        f"🎉 تم الدفع بنجاح وتفعيل {tier['name']}!\n"
        "شكرًا لاستخدامك AI Studio."
    )
    try:
        await context.bot.send_message(
            ADMIN_ID,
            f"💰 عملية VIP جديدة\nالمستخدم: {uid}\n"
            f"الباقة: {tier['name']}\nالنجوم: {payment.total_amount}"
        )
    except Exception:
        log.exception("Could not notify admin")


async def gift_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await private_user_allowed(update):
        return
    uid = update.effective_user.id
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT last_gift FROM users WHERE user_id=?", (uid,)
        ) as cur:
            row = await cur.fetchone()
        last = int(row[0] or 0) if row else 0
        if now - last < 86400:
            left = 86400 - (now - last)
            await update.effective_message.reply_text(
                f"⏳ الهدية التالية بعد {left // 3600} ساعة "
                f"{(left % 3600) // 60} دقيقة."
            )
            return
        await db.execute(
            "UPDATE users SET last_gift=?, credits=credits+20 WHERE user_id=?",
            (now, uid)
        )
        await db.commit()
    await update.effective_message.reply_text(
        "🎁 مبروك! أضفنا 20 رصيدًا إضافيًا إلى حسابك."
    )


async def invite_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await private_user_allowed(update):
        return
    me = await context.bot.get_me()
    uid = update.effective_user.id
    user = await get_user(uid)
    link = f"https://t.me/{me.username}?start=ref_{uid}"
    await update.effective_message.reply_text(
        f"🔗 رابط دعوتك:\n{link}\n\n"
        "كل مستخدم جديد ينضم من رابطك يمنحك 3 أيام VIP.\n"
        f"عدد إحالاتك: {user[6]}",
        disable_web_page_preview=True
    )


async def clear_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await private_user_allowed(update):
        return
    await clear_history(update.effective_user.id)
    await update.effective_message.reply_text("🧹 تم مسح ذاكرة محادثتك.")




# -------------------- SUPPORT --------------------
async def support_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await private_user_allowed(update):
        return
    uid = update.effective_user.id
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT last_time FROM support_cooldown WHERE user_id=?", (uid,)
        ) as cur:
            row = await cur.fetchone()
    last = int(row[0]) if row else 0
    if int(time.time()) - last < 7200:
        await update.effective_message.reply_text("⏳ يمكنك إرسال طلب دعم مرة كل ساعتين.")
        return
    context.user_data["waiting_support"] = True
    await update.effective_message.reply_text("📝 اكتب رسالتك للدعم الآن.")


async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    for key in ("waiting_support", "waiting_broadcast", "admin_reply_to", "admin_action"):
        context.user_data.pop(key, None)
    await update.effective_message.reply_text("✅ تم إلغاء العملية الحالية.")


async def handle_support_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    context.user_data["waiting_support"] = False
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO support_cooldown(user_id,last_time) VALUES(?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET last_time=excluded.last_time",
            (uid, int(time.time()))
        )
        await db.commit()
    keyboard = [[InlineKeyboardButton("↩️ رد على المستخدم",
                                      callback_data=f"reply_{uid}")]]
    await context.bot.send_message(
        ADMIN_ID,
        f"📩 طلب دعم جديد\nالمستخدم: {uid}\n\n{update.effective_message.text}",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    await update.effective_message.reply_text("✅ تم إرسال رسالتك للدعم.")


async def admin_reply_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.from_user.id != ADMIN_ID:
        return
    uid = int(query.data.split("_", 1)[1])
    context.user_data["admin_reply_to"] = uid
    await query.message.reply_text("اكتب الرد الذي تريد إرساله للمستخدم.")


# -------------------- ADMIN PANEL --------------------
def admin_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 الإحصائيات", callback_data="admin_stats")],
        [InlineKeyboardButton("📢 إذاعة رسالة", callback_data="admin_broadcast")],
        [InlineKeyboardButton("👑 منح VIP", callback_data="admin_givevip")],
        [InlineKeyboardButton("🚫 حظر مستخدم", callback_data="admin_ban"),
         InlineKeyboardButton("✅ رفع الحظر", callback_data="admin_unban")],
        [InlineKeyboardButton("❌ إغلاق", callback_data="admin_close")],
    ])


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    await update.effective_message.reply_text(
        "🛠 لوحة إدارة AI Studio\nاختر العملية المطلوبة:",
        reply_markup=admin_keyboard()
    )


async def admin_panel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("هذه اللوحة خاصة بالمدير.", show_alert=True)
        return
    await query.answer()
    action = query.data
    if action == "admin_close":
        await query.edit_message_text("تم إغلاق لوحة الإدارة.")
    elif action == "admin_stats":
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT COUNT(*) FROM users") as c:
                users = (await c.fetchone())[0]
            async with db.execute("SELECT COUNT(*) FROM users WHERE vip_until>?", (int(time.time()),)) as c:
                vip = (await c.fetchone())[0]
            async with db.execute("SELECT COUNT(*) FROM messages") as c:
                messages = (await c.fetchone())[0]
            async with db.execute("SELECT COUNT(*) FROM payments") as c:
                payments = (await c.fetchone())[0]
        await query.message.reply_text(
            f"📊 إحصائيات AI Studio\n👥 المستخدمون: {users}\n"
            f"👑 VIP نشط: {vip}\n💬 الرسائل المحفوظة: {messages}\n"
            f"💰 عمليات الدفع: {payments}", reply_markup=admin_keyboard()
        )
    elif action == "admin_broadcast":
        context.user_data["waiting_broadcast"] = True
        await query.message.reply_text("📢 أرسل نص الإذاعة الآن. للإلغاء اكتب /cancel.")
    elif action in ("admin_givevip", "admin_ban", "admin_unban"):
        context.user_data["admin_action"] = action
        prompts = {
            "admin_givevip": "أرسل رقم المستخدم والمدة بالأيام بهذا الشكل: 123456789 30",
            "admin_ban": "أرسل رقم المستخدم المراد حظره.",
            "admin_unban": "أرسل رقم المستخدم المراد رفع الحظر عنه.",
        }
        await query.message.reply_text(prompts[action] + "\nللإلغاء اكتب /cancel.")


# -------------------- ADMIN --------------------
async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM users") as c:
            users = (await c.fetchone())[0]
        async with db.execute(
            "SELECT COUNT(*) FROM users WHERE vip_until>?", (int(time.time()),)
        ) as c:
            vip = (await c.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM messages") as c:
            messages = (await c.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM payments") as c:
            payments = (await c.fetchone())[0]
    await update.effective_message.reply_text(
        f"📊 إحصائيات AI Studio\n👥 المستخدمون: {users}\n"
        f"👑 اشتراكات نشطة: {vip}\n💬 الرسائل المحفوظة: {messages}\n"
        f"💰 عمليات الدفع: {payments}"
    )


async def give_vip_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    try:
        uid = int(context.args[0])
        days = int(context.args[1]) if len(context.args) > 1 else 30
        if days < 1 or days > 3650:
            raise ValueError
        await add_vip(uid, days * 24, "VIP من الإدارة")
        await update.effective_message.reply_text("✅ تم تفعيل VIP للمستخدم.")
        await context.bot.send_message(uid, f"🎉 تم منحك VIP لمدة {days} يومًا.")
    except (IndexError, ValueError):
        await update.effective_message.reply_text(
            "الاستخدام: /give_vip USER_ID DAYS"
        )


async def ban_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    try:
        uid = int(context.args[0])
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("INSERT OR IGNORE INTO banned_users(user_id) VALUES(?)",
                             (uid,))
            await db.commit()
        await update.effective_message.reply_text("🚫 تم حظر المستخدم.")
    except (IndexError, ValueError):
        await update.effective_message.reply_text("الاستخدام: /ban USER_ID")


async def unban_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    try:
        uid = int(context.args[0])
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM banned_users WHERE user_id=?", (uid,))
            await db.commit()
        await update.effective_message.reply_text("✅ تم رفع الحظر.")
    except (IndexError, ValueError):
        await update.effective_message.reply_text("الاستخدام: /unban USER_ID")


async def broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    context.user_data["waiting_broadcast"] = True
    await update.effective_message.reply_text("📢 أرسل نص رسالة الإذاعة الآن.")


async def process_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    if not message or not message.text:
        return

    if context.user_data.get("admin_action") and user.id == ADMIN_ID:
        action = context.user_data.pop("admin_action")
        parts = message.text.strip().split()
        try:
            target_id = int(parts[0])
            if action == "admin_givevip":
                days = int(parts[1]) if len(parts) > 1 else 30
                if not 1 <= days <= 3650:
                    raise ValueError
                await add_vip(target_id, days * 24, "VIP من الإدارة")
                await message.reply_text(f"✅ تم منح المستخدم {target_id} اشتراك VIP لمدة {days} يومًا.")
                try:
                    await context.bot.send_message(target_id, f"🎉 تم منحك VIP لمدة {days} يومًا من إدارة AI Studio.")
                except Exception:
                    pass
            elif action == "admin_ban":
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute("INSERT OR IGNORE INTO banned_users(user_id) VALUES(?)", (target_id,))
                    await db.commit()
                await message.reply_text(f"🚫 تم حظر المستخدم {target_id}.")
            elif action == "admin_unban":
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute("DELETE FROM banned_users WHERE user_id=?", (target_id,))
                    await db.commit()
                await message.reply_text(f"✅ تم رفع الحظر عن المستخدم {target_id}.")
        except (ValueError, IndexError):
            await message.reply_text("صيغة غير صحيحة. افتح /admin وحاول مرة أخرى.")
        return

    if context.user_data.get("waiting_broadcast") and user.id == ADMIN_ID:
        context.user_data["waiting_broadcast"] = False
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT user_id FROM users") as cur:
                recipients = await cur.fetchall()
        sent = 0
        for (uid,) in recipients:
            try:
                await context.bot.send_message(uid, message.text)
                sent += 1
                await asyncio.sleep(0.04)
            except Exception:
                continue
        await message.reply_text(f"✅ تم إرسال الرسالة إلى {sent} مستخدم.")
        return

    if context.user_data.get("admin_reply_to") and user.id == ADMIN_ID:
        uid = context.user_data.pop("admin_reply_to")
        try:
            await context.bot.send_message(uid, f"📬 رد الإدارة:\n{message.text}")
            await message.reply_text("✅ تم إرسال الرد.")
        except Exception:
            await message.reply_text("تعذر إرسال الرد لهذا المستخدم.")
        return

    if context.user_data.get("waiting_support"):
        await handle_support_text(update, context)
        return

    if not await private_user_allowed(update):
        return

    uid = user.id
    text = message.text.strip()
    if not text:
        return

    prompt = image_prompt_from_text(text)
    if prompt is not None:
        allowed, reason = await consume_quota(uid, "message")
        if not allowed:
            await message.reply_text("⛔ انتهى الحد المجاني اليوم. استخدم /gift أو /vip.")
            return
        status = await message.reply_text("🎨 جاري إنشاء الصورة...")
        try:
            photo, mime = await generate_image(prompt)
            await status.delete()
            image_file = io.BytesIO(photo)
            image_file.name = "AI_Studio_Image.png" if "png" in mime else "AI_Studio_Image.jpg"
            await message.reply_photo(photo=image_file, caption="🎨 صورة AI Studio")
        except Exception as exc:
            log.exception("Image generation failed")
            try:
                await status.edit_text(f"تعذر إنشاء الصورة: {str(exc)[:300]}")
            except Exception:
                pass
        return

    allowed, reason = await consume_quota(uid, "message")
    if not allowed:
        await message.reply_text(
            "⛔ انتهى الحد المجاني اليوم.\n"
            "استخدم /gift للحصول على رصيد، أو /vip للاشتراك."
        )
        return

    status = await message.reply_text("⏳ AI Studio يفكر...")
    try:
        history = await get_history(uid)
        history.append({"role": "user", "content": text})
        answer = await ai_request(history)
        await save_message(uid, "user", text)
        await save_message(uid, "assistant", answer)
        await send_ai_result(update, answer, status, user_prompt=text)
    except Exception as exc:
        log.exception("Text request failed")
        try:
            await status.edit_text(
                "عذرًا، حصلت مشكلة أثناء معالجة طلبك. حاول مرة أخرى بعد قليل."
            )
        except Exception:
            pass


# -------------------- FILES & PHOTOS --------------------
async def extract_document_text(filename, data):
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if ext == "pdf":
        if PdfReader is None:
            raise RuntimeError("مكتبة قراءة PDF غير مثبتة.")
        reader = PdfReader(io.BytesIO(data))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    if ext == "docx":
        if Document is None:
            raise RuntimeError("مكتبة Word غير مثبتة.")
        doc = Document(io.BytesIO(data))
        return "\n".join(p.text for p in doc.paragraphs)
    if ext in ("xlsx", "xlsm"):
        if openpyxl is None:
            raise RuntimeError("مكتبة Excel غير مثبتة.")
        workbook = openpyxl.load_workbook(
            io.BytesIO(data), read_only=True, data_only=True
        )
        chunks = []
        for sheet in workbook.worksheets:
            chunks.append(f"ورقة: {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                values = [str(v) for v in row if v is not None]
                if values:
                    chunks.append(" | ".join(values))
        workbook.close()
        return "\n".join(chunks)
    if ext in ("txt", "csv", "md", "json", "py", "js", "html", "css"):
        return data.decode("utf-8-sig", errors="replace")
    raise RuntimeError("نوع الملف غير مدعوم. المدعوم: PDF, DOCX, XLSX, TXT, CSV, MD, JSON, PY, JS.")


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await private_user_allowed(update):
        return
    doc = update.effective_message.document
    if not doc:
        return
    if doc.file_size and doc.file_size > MAX_FILE_MB * 1024 * 1024:
        await update.effective_message.reply_text(
            f"حجم الملف أكبر من الحد المسموح ({MAX_FILE_MB} MB)."
        )
        return

    allowed, reason = await consume_quota(update.effective_user.id, "file")
    if not allowed:
        await update.effective_message.reply_text(
            "⛔ انتهى حد الملفات اليوم. استخدم /vip أو /gift."
        )
        return

    status = await update.effective_message.reply_text("📂 جاري قراءة الملف...")
    try:
        tg_file = await doc.get_file()
        raw = bytes(await tg_file.download_as_bytearray())
        if (doc.mime_type or "").startswith("image/"):
            question = update.effective_message.caption or "حلل هذه الصورة واشرح ما يظهر فيها، وإذا كانت ورقة تدريبات فاستخرج الأسئلة وساعدني في حلها خطوة بخطوة."
            answer = await analyze_photo(raw, question)
            await send_ai_result(update, answer, status)
            return
        extracted = await extract_document_text(doc.file_name or "file.txt", raw)
        if not extracted.strip():
            raise RuntimeError("لم أتمكن من استخراج نص من الملف.")
        prompt = (
            "حلل الملف التالي باللغة العربية. ابدأ بملخص واضح، "
            "ثم أهم النقاط، وأجب عن أي معلومات مفيدة فيه.\n\n"
            + extracted[:18000]
        )
        answer = await ai_request([{"role": "user", "content": prompt}])
        await send_ai_result(update, answer, status)
    except Exception as exc:
        log.exception("Document processing failed")
        try:
            await status.edit_text(f"تعذر معالجة الملف: {str(exc)[:250]}")
        except Exception:
            pass


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await private_user_allowed(update):
        return
    allowed, reason = await consume_quota(update.effective_user.id, "message")
    if not allowed:
        await update.effective_message.reply_text(
            "⛔ انتهى حد الرسائل اليوم. استخدم /gift أو /vip."
        )
        return

    status = await update.effective_message.reply_text("🖼️ جاري تحليل الصورة...")
    try:
        photo = update.effective_message.photo[-1]
        tg_file = await photo.get_file()
        raw = bytes(await tg_file.download_as_bytearray())
        question = update.effective_message.caption or "افحص الصورة جيدًا. إذا كانت ورقة تدريبات أو سؤالًا دراسيًا، اقرأ النص والأسئلة الظاهرة وساعدني في الحل خطوة بخطوة. وإذا كانت صورة عادية، صف ما يظهر فيها."
        answer = await analyze_photo(raw, question)
        await send_ai_result(update, answer, status)
    except Exception:
        log.exception("Photo analysis failed")
        try:
            await status.edit_text(
                "تعذر تحليل الصورة. قد يكون نموذج الرؤية غير متاح أو لا يدعم الصور."
            )
        except Exception:
            pass


# -------------------- BUTTONS / STARTUP --------------------
async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data == "menu_vip":
        await vip_menu_from_query(query)
    elif query.data == "menu_profile":
        uid = query.from_user.id
        user = await get_user(uid)
        msgs, files = await get_usage(uid)
        vip = user and user[2] > int(time.time())
        await query.message.reply_text(
            f"👤 {user[1] or 'مستخدم'}\n🆔 {uid}\n"
            f"⭐ {'VIP' if vip else 'مجاني'}\n"
            f"💬 {msgs}/{FREE_MSG_LIMIT}\n📁 {files}/{FREE_FILE_LIMIT}\n"
            f"💎 الرصيد: {user[4]}\n🔗 الإحالات: {user[6]}"
        )
    elif query.data == "menu_help":
        await query.message.reply_text(
            "أرسل رسالة عادية للمحادثة، أو اكتب طلب الصورة مباشرة، أو أرسل صورة لتحليلها. "
            "الأوامر الجانبية: /vip /profile /gift /invite /clear /support"
        )
    elif query.data == "menu_chat":
        await query.message.reply_text("اكتب سؤالك وسأحاول مساعدتك.")


async def vip_menu_from_query(query):
    keyboard = [
        [InlineKeyboardButton(
            f"👑 {tier['name']} — {tier['stars']} ⭐",
            callback_data=f"buy_{key}"
        )]
        for key, tier in PRO_TIERS.items()
    ]
    await query.message.reply_text(
        "👑 اختر باقة VIP:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.error("Unhandled bot error", exc_info=context.error)


async def post_init(application: Application):
    await init_db()
    await application.bot.set_my_commands([
        BotCommand("start", "بدء استخدام البوت"),
        BotCommand("help", "المساعدة"),
        BotCommand("vip", "باقات VIP"),
        BotCommand("profile", "حسابي ورصيدي"),
        BotCommand("gift", "الهدية اليومية"),
        BotCommand("invite", "رابط دعوة الأصدقاء"),
        BotCommand("clear", "مسح ذاكرة المحادثة"),
        BotCommand("support", "الدعم الفني"),
        BotCommand("cancel", "إلغاء العملية"),
    ])
    log.info("AI Studio initialized")


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing.")
    if not API_KEY:
        raise RuntimeError("OPENROUTER_API_KEY/GROQ_API_KEY environment variable is missing.")

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    app.add_error_handler(error_handler)

    # Commands
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("profile", profile))
    app.add_handler(CommandHandler("vip", vip_menu))
    app.add_handler(CommandHandler("gift", gift_cmd))
    app.add_handler(CommandHandler("invite", invite_cmd))
    app.add_handler(CommandHandler("clear", clear_cmd))
    app.add_handler(CommandHandler("support", support_cmd))
    app.add_handler(CommandHandler("cancel", cancel_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))

    # Admin commands
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CommandHandler("give_vip", give_vip_cmd))
    app.add_handler(CommandHandler("ban", ban_cmd))
    app.add_handler(CommandHandler("unban", unban_cmd))
    app.add_handler(CommandHandler("broadcast", broadcast_cmd))

    # Payments and callbacks
    app.add_handler(CallbackQueryHandler(buy_tier_callback, pattern=r"^buy_"))
    app.add_handler(CallbackQueryHandler(menu_callback, pattern=r"^menu_"))
    app.add_handler(CallbackQueryHandler(admin_reply_callback, pattern=r"^reply_\d+$"))
    app.add_handler(CallbackQueryHandler(admin_panel_callback, pattern=r"^admin_"))
    app.add_handler(PreCheckoutQueryHandler(pre_checkout))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment))

    # Incoming content
    app.add_handler(MessageHandler(filters.PHOTO & filters.ChatType.PRIVATE, handle_photo))
    app.add_handler(MessageHandler(filters.Document.ALL & filters.ChatType.PRIVATE, handle_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, process_text))

    log.info("Starting AI Studio polling...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()

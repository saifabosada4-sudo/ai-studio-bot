# -*- coding: utf-8 -*-
# بوت متجر — النسخة النهائية (بالألوان وبدون أخطاء)
import json, time, asyncio, random, csv, io, html, logging, uuid
from datetime import datetime, timezone
from pathlib import Path
from telegram import (InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice,
                      BotCommand, BotCommandScopeChat)
from telegram.error import BadRequest, RetryAfter, Forbidden
from telegram.ext import (Application, ContextTypes, ConversationHandler,
    MessageHandler, CallbackQueryHandler, CommandHandler,
    PreCheckoutQueryHandler, filters)

# ============ الإعدادات ============
# ⚠️ غير البيانات دي
TOKEN = "8960795505:AAHW06zTO-8MR_-LdjHclT9xzx8lx-e_MIY"
ADMIN_ID = 7112513322
BOT_USERNAME = "store54381bot"

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

DATA = Path("store_data"); DATA.mkdir(exist_ok=True)
def F(n): return DATA / f"{n}.json"

_locks = {}
def get_lock(name):
    if name not in _locks:
        _locks[name] = asyncio.Lock()
    return _locks[name]

def load(p, d):
    try: return json.load(open(p, encoding="utf-8")) if p.is_file() else d
    except: return d

async def save_async(name, data):
    async with get_lock(name):
        with open(F(name), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

products  = load(F("products"), {})
users     = load(F("users"), {})
ratings   = load(F("ratings"), {})
coupons   = load(F("coupons"), {})
tickets   = load(F("tickets"), {})
purchases = load(F("purchases"), {})
payments  = load(F("payments"), {})
lottery   = load(F("lottery"), {"tickets": {}, "last_draw": 0, "pool": 0})
config    = load(F("config"), {})

config.setdefault("star_per_point", 1)
config.setdefault("daily_gift", 20)
config.setdefault("weekly_bonus", 100)
config.setdefault("streak_bonus", 50)
config.setdefault("referral_reward", 50)
config.setdefault("referred_bonus", 25)
config.setdefault("wheel_cooldown", 86400)
config.setdefault("offers", [{"min":100,"discount":10},{"min":500,"discount":20},{"min":1000,"discount":30}])
config.setdefault("bundles", [{"points":100,"stars":90},{"points":500,"stars":400},{"points":1000,"stars":700},{"points":5000,"stars":3000}])
config.setdefault("levels", {"bronze":{"name":"🥉 برونزي","min":0,"discount":0},"silver":{"name":"🥈 فضي","min":500,"discount":5},"gold":{"name":"🥇 ذهبي","min":2000,"discount":10},"diamond":{"name":"💎 ماسي","min":5000,"discount":15}})
config.setdefault("flash_sale", {"active": False, "discount": 0, "ends": 0})
config.setdefault("lottery_ticket_price", 50)
config.setdefault("daily_quests", [{"id":"buy","text":"اشتري منتج","reward":20},{"id":"rate","text":"قيّم منتج","reward":10},{"id":"daily","text":"خد هديتك","reward":5}])

def is_admin(uid): return uid == ADMIN_ID

def get_user(uid):
    uid = str(uid)
    if uid not in users:
        users[uid] = {"points":0,"last_daily":0,"streak":0,"last_streak":0,
            "referred_by":None,"banned":False,"joined":int(time.time()),
            "purchases":[],"wheel_last":0,"mystery_last":0,"quests":{},
            "birthday":None,"lang":"ar","first_name":""}
    u = users[uid]
    if "joined" not in u: u["joined"] = int(time.time())
    defaults = {"points":0,"last_daily":0,"streak":0,"last_streak":0,"referred_by":None,
        "banned":False,"purchases":[],"wheel_last":0,"mystery_last":0,"quests":{},
        "birthday":None,"lang":"ar","first_name":""}
    for k,v in defaults.items(): u.setdefault(k,v)
    return u

def get_level(uid):
    u = get_user(uid); best = config["levels"]["bronze"]
    for lv in config["levels"].values():
        if u["points"] >= lv["min"] and lv["min"] >= best["min"]: best = lv
    return best

def get_offer(amount):
    return max([o["discount"] for o in config["offers"] if amount >= o["min"]] or [0])

def calc_stars(amount, uid=None):
    disc = get_offer(amount)
    if uid: disc += get_level(uid)["discount"]
    fs = config["flash_sale"]
    if fs["active"] and time.time() < fs["ends"]: disc += fs["discount"]
    return max(1, int(amount * config["star_per_point"] * (100-disc) / 100)), disc

def avg(pid):
    r = ratings.get(pid, []); return sum(r)/len(r) if r else 0

def esc(t): return html.escape(str(t))
def today_utc(): return datetime.now(timezone.utc).strftime("%Y-%m-%d")
def check_banned(uid): return get_user(uid)["banned"]

async def safe_edit(msg, text, kb=None, parse_mode=None):
    try: await msg.edit_text(text, reply_markup=kb, parse_mode=parse_mode)
    except BadRequest:
        try: await msg.edit_caption(caption=text, reply_markup=kb, parse_mode=parse_mode)
        except BadRequest: pass

def short_name(name, price):
    txt = f"{name} - {price}"
    return txt[:64] if len(txt) > 64 else txt

def main_kb(uid):
    u = get_user(uid); lvl = get_level(uid)
    b = [
        [InlineKeyboardButton(f"💰 نقاطي: {u['points']} ({lvl['name']})", callback_data="my_points", style="success")],
        [InlineKeyboardButton("🛍️ المتجر", callback_data="shop", style="primary"),
         InlineKeyboardButton("🎁 هدية", callback_data="daily", style="success")],
        [InlineKeyboardButton("🎡 عجلة", callback_data="wheel", style="primary"),
         InlineKeyboardButton("📦 صندوق", callback_data="mystery", style="primary")],
        [InlineKeyboardButton("🏆 متصدرين", callback_data="leaderboard", style="primary"),
         InlineKeyboardButton("🎯 مهامي", callback_data="quests", style="primary")],
        [InlineKeyboardButton("⭐ اشتري نقاط", callback_data="buy_points", style="success"),
         InlineKeyboardButton("🎁 عروض", callback_data="show_offers", style="primary")],
        [InlineKeyboardButton("👥 إحالة", callback_data="referral", style="primary"),
         InlineKeyboardButton("📜 مشترياتي", callback_data="my_purchases", style="primary")],
        [InlineKeyboardButton("🎟️ يانصيب", callback_data="lottery", style="primary"),
         InlineKeyboardButton("🎂 عيد ميلادي", callback_data="birthday", style="primary")],
        [InlineKeyboardButton("📞 دعم", callback_data="support", style="primary"),
         InlineKeyboardButton("🔍 بحث", callback_data="search", style="primary")],
    ]
    if is_admin(uid):
        b.append([InlineKeyboardButton("🔧 لوحة المدير", callback_data="admin_panel", style="danger")])
    return InlineKeyboardMarkup(b)

BUY_PICK, BUY_AMOUNT, BUY_COUPON, BUY_CONFIRM = 100, 101, 102, 103
ADD_NAME, ADD_PRICE, ADD_DESC, ADD_CATEGORY, ADD_FILE = 200, 201, 202, 203, 204
BROADCAST_MSG = 300
SUPPORT_MSG = 400
ADMIN_REPLY = 500
BIRTHDAY_INPUT = 600
SEARCH_INPUT = 700
COUPON_NAME, COUPON_DISC, COUPON_USES = 800, 801, 802
BAN_INPUT, UNBAN_INPUT = 900, 901

# ================== المستخدم ==================
async def start(update, context):
    uid = update.effective_user.id
    u = get_user(uid)
    if u["banned"]:
        await update.message.reply_text("🚫 انت محظور من استخدام البوت")
        return
    
    u["first_name"] = update.effective_user.first_name or "مستخدم"
    await save_async("users", users)
    
    args = context.args
    if args and args[0].startswith("ref_"):
        ref_id = args[0][4:]
        if ref_id != str(uid) and ref_id in users:
            uu = get_user(uid)
            if not uu["referred_by"]:
                uu["referred_by"] = ref_id
                ru = get_user(ref_id); ru["points"] += config["referral_reward"]
                uu["points"] += config["referred_bonus"]
                await save_async("users", users)
                try: await context.bot.send_message(int(ref_id), f"🎉 حد دخل من لينكك! +{config['referral_reward']}")
                except: pass
    u = get_user(uid)
    txt = (f"👋 أهلاً {esc(u.get('first_name',''))}!\n💰 نقاطك: {u['points']}\n"
           f"🏅 مستواك: {get_level(uid)['name']}\n🔥 streak: {u['streak']} يوم")
    await update.message.reply_text(txt, reply_markup=main_kb(uid), parse_mode="HTML")

async def admin_cmd(update, context):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ أنت غير مصرح لك باستخدام هذا الأمر")
        return
    await admin_panel_q(update, context, from_cmd=True)

async def back_main_q(update, context):
    q = update.callback_query; await q.answer()
    context.user_data.clear()
    u = get_user(q.from_user.id)
    txt = (f"👋 القائمة الرئيسية\n💰 نقاطك: {u['points']}\n"
           f"🏅 مستواك: {get_level(q.from_user.id)['name']}\n🔥 streak: {u['streak']}")
    await safe_edit(q.message, txt, main_kb(q.from_user.id))
    return ConversationHandler.END

async def my_points_q(update, context):
    q = update.callback_query; await q.answer()
    u = get_user(q.from_user.id); lvl = get_level(q.from_user.id)
    txt = (f"💰 رصيدك: {u['points']}\n🏅 مستواك: {lvl['name']} (خصم {lvl['discount']}%)\n"
           f"🔥 streak: {u['streak']} يوم")
    await safe_edit(q.message, txt, main_kb(q.from_user.id))

async def show_offers_q(update, context):
    q = update.callback_query; await q.answer()
    txt = "🎁 العروض:\n\n"
    for o in config["offers"]: txt += f"• {o['min']}+ = خصم {o['discount']}%\n"
    fs = config["flash_sale"]
    if fs["active"] and time.time() < fs["ends"]:
        txt += f"\n⚡ flash sale! خصم {fs['discount']}% إضافي\n"
    await safe_edit(q.message, txt, main_kb(q.from_user.id))

async def daily_q(update, context):
    q = update.callback_query
    if check_banned(q.from_user.id):
        await q.answer("🚫 انت محظور", show_alert=True); return
    await q.answer()
    u = get_user(q.from_user.id); now = int(time.time())
    if now - u["last_daily"] < 86400:
        left = 86400 - (now - u["last_daily"])
        await safe_edit(q.message, f"⏳ ارجع بعد {left//3600}س {(left%3600)//60}د", main_kb(q.from_user.id)); return
    u["streak"] = u["streak"]+1 if (now - u["last_streak"] < 172800 and u["last_streak"]) else 1
    u["last_streak"] = now; u["last_daily"] = now
    bonus = config["weekly_bonus"] if u["streak"] % 7 == 0 else 0
    bonus += config["streak_bonus"] * (u["streak"] // 30)
    u["points"] += config["daily_gift"] + bonus
    await save_async("users", users)
    r = await complete_quest(q.from_user.id, "daily")
    txt = f"🎁 +{config['daily_gift']}\n🔥 streak: {u['streak']} يوم"
    if bonus: txt += f"\n🎉 بونص +{bonus}!"
    if r: txt += f"\n🎯 +{r} مهمة"
    txt += f"\n💰 رصيدك: {u['points']}"
    await safe_edit(q.message, txt, main_kb(q.from_user.id))

async def wheel_q(update, context):
    q = update.callback_query
    if check_banned(q.from_user.id):
        await q.answer("🚫 انت محظور", show_alert=True); return
    await q.answer()
    u = get_user(q.from_user.id); now = int(time.time())
    if now - u["wheel_last"] < config["wheel_cooldown"]:
        left = config["wheel_cooldown"] - (now - u["wheel_last"])
        await safe_edit(q.message, f"⏳ العجلة بعد {left//3600}س {(left%3600)//60}د", main_kb(q.from_user.id)); return
    await safe_edit(q.message, "🎡 بتلف...")
    await asyncio.sleep(1.5)
    prize = random.choice([5,5,5,10,10,20,30,50,100])
    u["points"] += prize; u["wheel_last"] = now
    await save_async("users", users)
    await safe_edit(q.message, f"🎉 كسبت {prize} نقطة!\n💰 رصيدك: {u['points']}", main_kb(q.from_user.id))

async def mystery_q(update, context):
    q = update.callback_query
    if check_banned(q.from_user.id):
        await q.answer("🚫 انت محظور", show_alert=True); return
    await q.answer()
    u = get_user(q.from_user.id); now = int(time.time())
    if now - u["mystery_last"] < 86400:
        left = 86400 - (now - u["mystery_last"])
        await safe_edit(q.message, f"⏳ الصندوق بعد {left//3600}س {(left%3600)//60}د", main_kb(q.from_user.id)); return
    await safe_edit(q.message, "📦 بيفتح...")
    await asyncio.sleep(1)
    r = random.random()*100
    if r < 70: prize, t = 10, "10 نقاط"
    elif r < 90: prize, t = 30, "30 نقطة"
    elif r < 98: prize, t = 100, "100 نقطة!"
    else: prize, t = 50, "🎁 جاكبوت 50 نقطة!"
    u["points"] += prize; u["mystery_last"] = now
    await save_async("users", users)
    await safe_edit(q.message, f"🎁 كسبت {t}\n💰 رصيدك: {u['points']}", main_kb(q.from_user.id))

async def leaderboard_q(update, context):
    q = update.callback_query; await q.answer()
    top = sorted(users.items(), key=lambda x: x[1].get("points",0), reverse=True)[:10]
    txt = "🏆 أفضل 10:\n\n"; medals = ["🥇","🥈","🥉"]+["▪️"]*7
    for i,(uid,u) in enumerate(top):
        name = u.get("first_name") or f"مستخدم {uid[:4]}"
        txt += f"{medals[i]} {esc(name)} — {u.get('points',0)}\n"
    await safe_edit(q.message, txt, main_kb(q.from_user.id), parse_mode="HTML")

async def quests_q(update, context):
    q = update.callback_query; await q.answer()
    uid = str(q.from_user.id); u = get_user(uid)
    today_q = u.setdefault("quests", {}).setdefault(today_utc(), {})
    txt = "🎯 مهام النهاردة:\n\n"
    for quest in config["daily_quests"]:
        done = today_q.get(quest["id"], False)
        txt += f"{'✅' if done else '⬜'} {quest['text']} (+{quest['reward']})\n"
    await safe_edit(q.message, txt, main_kb(q.from_user.id))

async def complete_quest(uid, qid):
    uid = str(uid); u = get_user(uid)
    tq = u.setdefault("quests", {}).setdefault(today_utc(), {})
    if tq.get(qid): return 0
    for quest in config["daily_quests"]:
        if quest["id"] == qid:
            tq[qid] = True; u["points"] += quest["reward"]
            await save_async("users", users); return quest["reward"]
    return 0

async def referral_q(update, context):
    q = update.callback_query; await q.answer()
    link = f"https://t.me/{BOT_USERNAME}?start=ref_{q.from_user.id}"
    txt = (f"👥 لينك الإحالة:\n{link}\n\n"
           f"🎁 كل صاحب يجي = +{config['referral_reward']} ليك، +{config['referred_bonus']} ليه")
    await safe_edit(q.message, txt, main_kb(q.from_user.id))

async def my_purchases_q(update, context):
    q = update.callback_query; await q.answer()
    uid = str(q.from_user.id)
    plist = purchases.get(uid, [])
    if not plist:
        await safe_edit(q.message, "📜 مفيش مشتريات", main_kb(q.from_user.id)); return
    txt = "📜 آخر مشترياتك:\n\n"
    for p in plist[-10:]:
        d = datetime.fromtimestamp(p["date"]).strftime("%Y-%m-%d")
        txt += f"• {esc(p['name'])} - {p['price']} ({d})\n"
    await safe_edit(q.message, txt, main_kb(q.from_user.id), parse_mode="HTML")

async def lottery_q(update, context):
    q = update.callback_query
    price = config["lottery_ticket_price"]; uid = str(q.from_user.id)
    my = lottery["tickets"].get(uid, 0); total = sum(lottery["tickets"].values())
    txt = (f"🎟️ اليانصيب\n\n💰 سعر التذكرة: {price}\n🎫 تذاكرك: {my}\n"
           f"👥 إجمالي: {total}\n🏆 الجايزة: {lottery['pool']}")
    kb = [[InlineKeyboardButton("🎫 اشتري تذكرة", callback_data="lottery_buy", style="success")],
          [InlineKeyboardButton("🔙 رجوع", callback_data="back_main", style="danger")]]
    await safe_edit(q.message, txt, InlineKeyboardMarkup(kb))

async def lottery_open_q(update, context):
    q = update.callback_query
    if check_banned(q.from_user.id):
        await q.answer("🚫 انت محظور", show_alert=True); return
    await q.answer()
    await lottery_q(update, context)

async def lottery_buy_q(update, context):
    q = update.callback_query
    if check_banned(q.from_user.id):
        await q.answer("🚫 انت محظور", show_alert=True); return
    uid = str(q.from_user.id); u = get_user(uid); price = config["lottery_ticket_price"]
    if u["points"] < price:
        await q.answer("❌ نقاطك مش كافية", show_alert=True); return
    u["points"] -= price
    lottery["tickets"][uid] = lottery["tickets"].get(uid, 0) + 1
    lottery["pool"] += price
    await save_async("users", users); await save_async("lottery", lottery)
    await q.answer("✅ اشتريت تذكرة!")
    await lottery_q(update, context)

async def birthday_q(update, context):
    q = update.callback_query
    if check_banned(q.from_user.id):
        await q.answer("🚫 انت محظور", show_alert=True); return ConversationHandler.END
    await q.answer()
    u = get_user(q.from_user.id)
    if u["birthday"]:
        await safe_edit(q.message, f"🎂 عيد ميلادك: {u['birthday']}", main_kb(q.from_user.id))
        return ConversationHandler.END
    await q.message.reply_text("🎂 اكتب تاريخ ميلادك (مثال: 15-08)")
    return BIRTHDAY_INPUT

async def birthday_recv(update, context):
    try:
        d, m = update.message.text.strip().split("-")
        if not (1 <= int(d) <= 31 and 1 <= int(m) <= 12): raise ValueError
        u = get_user(update.effective_user.id)
        u["birthday"] = f"{int(d):02d}-{int(m):02d}"
        await save_async("users", users)
        await update.message.reply_text("✅ اتسجل! هتاخد هدية يوم عيد ميلادك 🎁", reply_markup=main_kb(update.effective_user.id))
    except:
        await update.message.reply_text("⚠️ الصيغة: يوم-شهر"); return BIRTHDAY_INPUT
    return ConversationHandler.END

async def search_start(update, context):
    q = update.callback_query; await q.answer()
    await q.message.reply_text("🔍 اكتب اسم المنتج:")
    return SEARCH_INPUT

async def search_recv(update, context):
    term = update.message.text.strip().lower()
    results = [(pid,p) for pid,p in products.items() if term in p["name"].lower()]
    if not results:
        await update.message.reply_text("❌ مفيش نتايج", reply_markup=main_kb(update.effective_user.id))
        return ConversationHandler.END
    kb = [[InlineKeyboardButton(short_name(p['name'], p['points_price']), callback_data=f"view_{pid}", style="primary")] for pid,p in results]
    await update.message.reply_text("نتايج:", reply_markup=InlineKeyboardMarkup(kb))
    return ConversationHandler.END

# ================== المتجر ==================
async def shop_q(update, context):
    q = update.callback_query; await q.answer()
    if not products:
        await safe_edit(q.message, "⚠️ المتجر فاضي", main_kb(q.from_user.id)); return
    kb = [[InlineKeyboardButton(short_name(p['name'], p['points_price']), callback_data=f"view_{pid}", style="primary")] for pid,p in products.items()]
    kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="back_main", style="danger")])
    await safe_edit(q.message, "🛍️ اختر:", InlineKeyboardMarkup(kb))

async def view_q(update, context):
    q = update.callback_query; await q.answer()
    pid = q.data[5:]
    if pid not in products: return
    p = products[pid]; a = avg(pid)
    stars = "★"*int(round(a)) + "☆"*(5-int(round(a)))
    txt = f"<b>{esc(p['name'])}</b>\n{esc(p['desc'])}\n\n💰 {p['points_price']} نقطة\n⭐ {stars} ({a:.1f}/5)"
    kb = [[InlineKeyboardButton(f"✅ اشتري بـ {p['points_price']}", callback_data=f"buy_{pid}", style="success")],
          [InlineKeyboardButton("⭐ قيّم", callback_data=f"rate_menu_{pid}", style="primary")],
          [InlineKeyboardButton("🔙 رجوع", callback_data="shop", style="danger")]]
    
    try:
        if p.get("photo"):
            sent_msg = await q.message.reply_photo(p["photo"], caption=txt, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
        else:
            sent_msg = await q.message.reply_text(txt, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
        try: await q.message.delete()
        except BadRequest: pass
    except Exception as e:
        logger.error(f"view_q error: {e}")

async def buy_tool_q(update, context):
    q = update.callback_query
    pid = q.data[4:]
    if pid not in products or pid == "points":
        await q.answer(); return
    u = get_user(q.from_user.id); p = products[pid]
    if u["banned"]:
        await q.answer("🚫 انت محظور", show_alert=True); return
    if u["points"] < p["points_price"]:
        await q.answer(f"❌ مش كافية! معاك {u['points']}", show_alert=True); return
    await q.answer()
    u["points"] -= p["points_price"]
    await save_async("users", users)
    uid = str(q.from_user.id)
    purchases.setdefault(uid, []).append({"pid":pid,"name":p["name"],"price":p["points_price"],"date":int(time.time())})
    await save_async("purchases", purchases)
    r = await complete_quest(q.from_user.id, "buy")
    txt = f"✅ اشتريت {p['name']}!\n💰 رصيدك: {u['points']}" + (f"\n🎯 +{r} مهمة" if r else "")
    await safe_edit(q.message, txt, main_kb(q.from_user.id))
    if p.get("file"):
        await q.message.reply_document(p["file"], caption=f"📦 {p['name']}")
    elif p.get("photo"):
        await q.message.reply_photo(p["photo"], caption=f"📦 {p['name']}")

async def rate_menu_q(update, context):
    q = update.callback_query; await q.answer()
    pid = q.data[10:]
    kb = [[InlineKeyboardButton(f"{i}★", callback_data=f"rate_{pid}_{i}", style="primary") for i in range(1,6)],
          [InlineKeyboardButton("🔙 رجوع", callback_data=f"view_{pid}", style="danger")]]
    await safe_edit(q.message, "قيّم:", InlineKeyboardMarkup(kb))

async def rate_q(update, context):
    q = update.callback_query
    parts = q.data.split("_")
    if len(parts) != 3:
        await q.answer(); return
    _, pid, s = parts
    if pid not in products:
        await q.answer(); return
    try: score = int(s)
    except:
        await q.answer(); return
    voters = ratings.setdefault(f"__v_{pid}", [])
    if q.from_user.id in voters:
        await q.answer("⚠️ قيّمت قبل كده!", show_alert=True); return
    await q.answer()
    voters.append(q.from_user.id)
    ratings.setdefault(pid, []).append(score)
    await save_async("ratings", ratings)
    r = await complete_quest(q.from_user.id, "rate")
    txt = f"⭐ شكراً! {score} نجوم" + (f"\n🎯 +{r} مهمة" if r else "")
    await safe_edit(q.message, txt, main_kb(q.from_user.id))

# ================== شراء نقاط ==================
async def buy_points_start(update, context):
    q = update.callback_query
    if check_banned(q.from_user.id):
        await q.answer("🚫 انت محظور", show_alert=True); return ConversationHandler.END
    await q.answer()
    txt = "⭐ اشتري نقاط\n\n📦 باقات جاهزة:\n"
    for b in config["bundles"]: txt += f"• {b['points']} نقطة = {b['stars']} ⭐\n"
    kb = [[InlineKeyboardButton(f"{b['points']} نقطة - {b['stars']}⭐", callback_data=f"bundle_{i}", style="success")] for i,b in enumerate(config["bundles"])]
    kb.append([InlineKeyboardButton("✍️ مبلغ مخصص", callback_data="custom_amount", style="primary")])
    kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="back_main", style="danger")])
    await safe_edit(q.message, txt, InlineKeyboardMarkup(kb))
    return BUY_PICK

async def bundle_selected(update, context):
    q = update.callback_query; await q.answer()
    try:
        idx = int(q.data.split("_")[1])
        b = config["bundles"][idx]
        context.user_data["buy_amount"] = b["points"]
        context.user_data["buy_stars"] = b["stars"]
    except:
        await buy_points_start(update, context)
        return BUY_PICK

    await safe_edit(q.message,
        f"📦 {b['points']} نقطة\n⭐ السعر: {b['stars']}\n\n"
        f"اكتب كوبون خصم أو دوس تخطي",
        InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ تخطي", callback_data="skip_coupon", style="danger")]]))
    return BUY_COUPON

async def custom_amount_q(update, context):
    q = update.callback_query; await q.answer()
    await safe_edit(q.message, "✍️ اكتب عدد النقاط:")
    return BUY_AMOUNT

async def buy_amount_recv(update, context):
    try:
        amount = int(update.message.text.strip())
        if amount <= 0 or amount > 100000: raise ValueError
    except:
        await update.message.reply_text("⚠️ اكتب رقم 1-100000"); return BUY_AMOUNT
    context.user_data["buy_amount"] = amount
    stars, disc = calc_stars(amount, update.effective_user.id)
    context.user_data["buy_stars"] = stars
    await update.message.reply_text(
        f"🧾 {amount} نقطة\n🎁 خصم: {disc}%\n⭐ السعر: {stars}\n\nاكتب كوبون أو دوس تخطي",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ تخطي", callback_data="skip_coupon", style="danger")]]))
    return BUY_COUPON

async def coupon_recv(update, context):
    code = update.message.text.strip().upper()
    amount = context.user_data.get("buy_amount")
    base_stars = context.user_data.get("buy_stars")
    if not amount or not base_stars:
        await update.message.reply_text("⚠️ انتهت الجلسة. ابدأ من الأول.", reply_markup=main_kb(update.effective_user.id))
        return ConversationHandler.END

    if code in coupons and coupons[code]["used"] < coupons[code]["uses"]:
        disc = coupons[code]["discount"]
        context.user_data["coupon"] = code
        stars = int(base_stars * (100-disc) / 100)
        context.user_data["buy_stars"] = max(1, stars)
        await update.message.reply_text(f"✅ كوبون {disc}%!\n⭐ السعر الجديد: {stars}")
    else:
        await update.message.reply_text("❌ كوبون غلط")
    
    amount = context.user_data["buy_amount"]; stars = context.user_data["buy_stars"]
    kb = [[InlineKeyboardButton(f"✅ ادفع {stars}⭐", callback_data="confirm_buy", style="success")],
          [InlineKeyboardButton("❌ إلغاء", callback_data="cancel_buy", style="danger")]]
    await update.message.reply_text(f"🧾 {amount} نقطة\n⭐ السعر النهائي: {stars}",
        reply_markup=InlineKeyboardMarkup(kb))
    return BUY_CONFIRM

async def skip_coupon_q(update, context):
    q = update.callback_query; await q.answer()
    amount = context.user_data.get("buy_amount"); stars = context.user_data.get("buy_stars")
    if not amount:
        await safe_edit(q.message, "⚠️ ابدأ من الأول", main_kb(q.from_user.id))
        return ConversationHandler.END
    kb = [[InlineKeyboardButton(f"✅ ادفع {stars}⭐", callback_data="confirm_buy", style="success")],
          [InlineKeyboardButton("❌ إلغاء", callback_data="cancel_buy", style="danger")]]
    await safe_edit(q.message, f"🧾 {amount} نقطة\n⭐ السعر النهائي: {stars}", InlineKeyboardMarkup(kb))
    return BUY_CONFIRM

async def confirm_buy_q(update, context):
    q = update.callback_query; await q.answer()
    amount = context.user_data.get("buy_amount"); stars = context.user_data.get("buy_stars")
    if not amount:
        await safe_edit(q.message, "⚠️ ابدأ من الأول", main_kb(q.from_user.id))
        return ConversationHandler.END
    coupon_code = context.user_data.get("coupon", "")
    payload = f"pts_{q.from_user.id}_{amount}_{coupon_code}"
    await q.message.reply_invoice(title=f"{amount} نقطة", description=f"شراء {amount} نقطة",
        payload=payload, provider_token="", currency="XTR",
        prices=[LabeledPrice(f"{amount} نقطة", stars)])
    context.user_data.clear()
    return ConversationHandler.END

async def cancel_buy_q(update, context):
    q = update.callback_query; await q.answer()
    context.user_data.clear()
    await safe_edit(q.message, "❌ اتلغى", main_kb(q.from_user.id))
    return ConversationHandler.END

async def precheckout(update, context):
    pcq = update.pre_checkout_query
    if check_banned(pcq.from_user.id):
        await pcq.answer(ok=False, error_message="🚫 أنت محظور من الدفع.")
        return
    await pcq.answer(ok=True)

async def success_pay(update, context):
    pay = update.message.successful_payment
    uid = update.effective_user.id
    
    if check_banned(uid):
        await update.message.reply_text("⚠️ تم الدفع ولكن حسابك محظور. يرجى التواصل مع الدعم.")
        return
        
    charge_id = pay.telegram_payment_charge_id
    if charge_id in payments:
        return

    try:
        parts = pay.invoice_payload.split("_", 3)
        if parts[0] != "pts": return
        amount = int(parts[2])
        coupon_code = parts[3] if len(parts) > 3 else ""
    except: return
    
    payments[charge_id] = True
    if len(payments) > 1000:
        keys = list(payments.keys())
        for k in keys[:500]: del payments[k]
    await save_async("payments", payments)
    
    if coupon_code and coupon_code in coupons:
        coupons[coupon_code]["used"] += 1
        await save_async("coupons", coupons)
        
    u = get_user(uid); u["points"] += amount; await save_async("users", users)
    await update.message.reply_text(f"✅ +{amount} نقطة!\n💰 رصيدك: {u['points']}", reply_markup=main_kb(uid))

# ================== دعم ==================
async def support_start(update, context):
    q = update.callback_query; await q.answer()
    await safe_edit(q.message, "📞 اكتب رسالتك للدعم (نص، صورة، فيديو، أو ملف):")
    return SUPPORT_MSG

async def support_recv(update, context):
    uid = update.effective_user.id
    tid = uuid.uuid4().hex[:6].upper()
    msg = update.message
    text = msg.text or msg.caption or "📸 مرفق"
    
    tickets[tid] = {"uid": uid, "msg": text, "date": int(time.time()), "replied": False}
    await save_async("tickets", tickets)
    
    await update.message.reply_text("✅ وصلت! هنرد عليك قريب", reply_markup=main_kb(uid))
    try:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("💬 رد", callback_data=f"reply_ticket_{tid}", style="primary")]])
        caption = f"📩 تذكرة #{tid}\nمن: {uid}\n\n{text}"
        if msg.photo:
            await context.bot.send_photo(ADMIN_ID, msg.photo[-1].file_id, caption=caption, reply_markup=kb)
        elif msg.video:
            await context.bot.send_video(ADMIN_ID, msg.video.file_id, caption=caption, reply_markup=kb)
        elif msg.document:
            await context.bot.send_document(ADMIN_ID, msg.document.file_id, caption=caption, reply_markup=kb)
        else:
            await context.bot.send_message(ADMIN_ID, caption, reply_markup=kb)
    except: pass
    return ConversationHandler.END

# ================== الأدمن ==================
async def admin_panel_q(update, context, from_cmd=False, skip_answer=False):
    q = update.callback_query
    if not from_cmd and not skip_answer: await q.answer()
    if not is_admin(update.effective_user.id): return
    kb = [
        [InlineKeyboardButton("🛒 إضافة منتج", callback_data="add_product", style="success"),
         InlineKeyboardButton("❌ حذف", callback_data="del_product", style="danger")],
        [InlineKeyboardButton("📢 بث", callback_data="broadcast", style="primary"),
         InlineKeyboardButton("🎟️ كوبون", callback_data="add_coupon", style="primary")],
        [InlineKeyboardButton("⚡ flash sale", callback_data="flash_sale", style="primary"),
         InlineKeyboardButton("🎰 سحب اليانصيب", callback_data="draw_lottery", style="primary")],
        [InlineKeyboardButton("📊 إحصائيات", callback_data="stats", style="primary"),
         InlineKeyboardButton("📥 تصدير CSV", callback_data="export_csv", style="primary")],
        [InlineKeyboardButton("📩 التذاكر", callback_data="tickets_list", style="primary"),
         InlineKeyboardButton("🚫 حظر", callback_data="ban_user", style="danger"),
         InlineKeyboardButton("✅ فك حظر", callback_data="unban_user", style="success")],
        [InlineKeyboardButton("📋 المنتجات", callback_data="list_products", style="primary")],
        [InlineKeyboardButton("🔙 رجوع", callback_data="back_main", style="danger")],
    ]
    txt = (f"🔧 لوحة المدير\n👥 مستخدمين: {len(users)}\n"
           f"💰 سعر النقطة: {config['star_per_point']}⭐\n🎁 هدية: {config['daily_gift']}")
    if from_cmd:
        await update.message.reply_text(txt, reply_markup=InlineKeyboardMarkup(kb))
    else:
        await safe_edit(q.message, txt, InlineKeyboardMarkup(kb))

async def admin_panel_open_q(update, context):
    await admin_panel_q(update, context, from_cmd=False)

async def add_start(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    context.user_data.clear()
    await q.message.reply_text("🖊️ اسم المنتج:")
    return ADD_NAME

async def add_name(update, context):
    context.user_data["n"] = update.message.text.strip()
    await update.message.reply_text("💰 السعر (نقاط):"); return ADD_PRICE

async def add_price(update, context):
    try:
        pr = int(update.message.text.strip())
        if pr <= 0: raise ValueError
        context.user_data["pr"] = pr
    except:
        await update.message.reply_text("⚠️ رقم موجب"); return ADD_PRICE
    await update.message.reply_text("📝 الوصف:"); return ADD_DESC

async def add_desc(update, context):
    context.user_data["d"] = update.message.text.strip()
    await update.message.reply_text("🏷️ التصنيف (أو skip):"); return ADD_CATEGORY

async def add_category(update, context):
    txt = update.message.text.strip()
    context.user_data["cat"] = None if txt.lower() == "skip" else txt
    await update.message.reply_text("📎 ابعت ملف (document)، صورة، فيديو، أو skip:"); return ADD_FILE

async def add_file(update, context):
    photo = update.message.photo[-1].file_id if update.message.photo else None
    doc = update.message.document.file_id if update.message.document else None
    video = update.message.video.file_id if update.message.video else None
    txt = (update.message.text or "").strip().lower()
    if not photo and not doc and not video and txt != "skip":
        await update.message.reply_text("⚠️ ملف، صورة، فيديو، أو skip"); return ADD_FILE
    pid = str(max([int(k) for k in products] + [0]) + 1)
    products[pid] = {"name": context.user_data["n"], "points_price": context.user_data["pr"],
        "desc": context.user_data["d"], "photo": photo, "file": doc, "video": video, "category": context.user_data.get("cat")}
    await save_async("products", products)
    await update.message.reply_text(f"✅ ID: {pid}")
    context.user_data.clear(); return ConversationHandler.END

async def del_start(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    if not products:
        await safe_edit(q.message, "⚠️ فاضي"); return
    kb = [[InlineKeyboardButton(short_name(p['name'], '❌'), callback_data=f"del_{pid}", style="danger")] for pid,p in products.items()]
    kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel", style="danger")])
    await safe_edit(q.message, "اختر:", InlineKeyboardMarkup(kb))

async def del_confirm(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    pid = q.data[4:]
    if pid in products:
        del products[pid]
        await save_async("products", products)
    await safe_edit(q.message, "✅ اتحذف", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel", style="danger")]]))

async def list_q(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    if not products:
        await safe_edit(q.message, "فاضي", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel", style="danger")]])); return
    txt = "📋 المنتجات:\n" + "\n".join(f"• {p['name']} — {p['points_price']}" for p in products.values())
    await safe_edit(q.message, txt, InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel", style="danger")]]))

async def broadcast_start(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    await safe_edit(q.message, f"📢 ابعت الرسالة ({len(users)} مستخدم):")
    return BROADCAST_MSG

async def broadcast_recv(update, context):
    msg = update.message; text = msg.text or msg.caption or ""
    sent, failed = 0, 0
    status = await msg.reply_text("⏳ جاري...")
    for uid in list(users.keys()):
        if users[uid].get("banned"): continue
        while True:
            try:
                if msg.photo: await context.bot.send_photo(int(uid), msg.photo[-1].file_id, caption=text or None)
                elif msg.video: await context.bot.send_video(int(uid), msg.video.file_id, caption=text or None)
                elif msg.document: await context.bot.send_document(int(uid), msg.document.file_id, caption=text or None)
                else: await context.bot.send_message(int(uid), text)
                sent += 1
                break
            except RetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except Exception:
                failed += 1
                break
        if sent > 0 and sent % 25 == 0: await asyncio.sleep(1)
    await status.edit_text(f"✅ {sent} وصلت\n❌ {failed} فشلت")
    return ConversationHandler.END

async def stats_q(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    total_pts = sum(u.get("points",0) for u in users.values())
    txt = (f"📊 إحصائيات:\n\n👥 مستخدمين: {len(users)}\n"
           f"💰 نقاط: {total_pts}\n📦 منتجات: {len(products)}\n"
           f"🎟️ تذاكر يانصيب: {sum(lottery['tickets'].values())}\n"
           f"🏆 الجايزة: {lottery['pool']}\n📩 تذاكر دعم: {len(tickets)}")
    await safe_edit(q.message, txt, InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel", style="danger")]]))

async def export_csv_q(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    out = io.StringIO(); w = csv.writer(out)
    w.writerow(["uid","points","streak","referred_by","joined"])
    for uid,u in users.items():
        w.writerow([uid, u.get("points",0), u.get("streak",0), u.get("referred_by",""), u.get("joined",0)])
    out.seek(0)
    await q.message.reply_document(io.BytesIO(out.read().encode("utf-8")), filename="users.csv")

async def flash_sale_q(update, context):
    q = update.callback_query
    if not is_admin(q.from_user.id):
        await q.answer(); return
    fs = config["flash_sale"]
    if fs["active"] and time.time() < fs["ends"]:
        fs["active"] = False
        msg = "✅ اتوقف العرض"
    else:
        fs["active"] = True; fs["discount"] = 20; fs["ends"] = time.time() + 3600
        msg = "⚡ عرض ساعة! خصم 20%"
    await save_async("config", config)
    await q.answer(msg, show_alert=True)
    await admin_panel_q(update, context, from_cmd=False, skip_answer=True)

async def draw_lottery_q(update, context):
    q = update.callback_query
    if not is_admin(q.from_user.id):
        await q.answer(); return
    if not lottery["tickets"]:
        await q.answer("⚠️ مفيش تذاكر", show_alert=True); return
    pool = lottery["pool"]; participants = []
    for uid,c in lottery["tickets"].items(): participants.extend([uid]*c)
    winner = random.choice(participants)
    wu = get_user(winner); wu["points"] += pool; await save_async("users", users)
    lottery["tickets"] = {}; lottery["pool"] = 0; lottery["last_draw"] = int(time.time())
    await save_async("lottery", lottery)
    try: await context.bot.send_message(int(winner), f"🏆 مبروك! كسبت {pool} نقطة في اليانصيب!")
    except: pass
    await q.answer(f"🎉 الفايز: {winner}\n💰 الجايزة: {pool}", show_alert=True)

async def add_coupon_start(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    await q.message.reply_text("🎟️ اسم الكوبون:")
    return COUPON_NAME

async def coupon_name_recv(update, context):
    context.user_data["cname"] = update.message.text.strip().upper()
    await update.message.reply_text("💰 نسبة الخصم %:"); return COUPON_DISC

async def coupon_disc_recv(update, context):
    try: 
        disc = int(update.message.text.strip())
        if not (0 < disc < 100): raise ValueError
        context.user_data["cdisc"] = disc
    except: await update.message.reply_text("⚠️ رقم بين 1 و 99"); return COUPON_DISC
    await update.message.reply_text("🔢 عدد الاستخدامات:"); return COUPON_USES

async def coupon_uses_recv(update, context):
    try: 
        uses = int(update.message.text.strip())
        if uses <= 0: raise ValueError
    except: await update.message.reply_text("⚠️ رقم أكبر من 0"); return COUPON_USES
    name = context.user_data["cname"]
    coupons[name] = {"discount": context.user_data["cdisc"], "uses": uses, "used": 0}
    await save_async("coupons", coupons)
    await update.message.reply_text(f"✅ كوبون {name} جاهز!")
    context.user_data.clear(); return ConversationHandler.END

async def tickets_list_q(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    open_t = {k:v for k,v in tickets.items() if not v["replied"]}
    if not open_t:
        await safe_edit(q.message, "📭 مفيش تذاكر", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel", style="danger")]])); return
    
    kb = []
    for tid,t in list(open_t.items())[:10]:
        kb.append([InlineKeyboardButton(f"رد على تذكرة {tid}", callback_data=f"reply_ticket_{tid}", style="primary")])
    kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel", style="danger")])
    await safe_edit(q.message, "📩 اختر تذكرة للرد عليها:", InlineKeyboardMarkup(kb))

async def reply_ticket_start(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    tid = q.data.split("_")[-1]
    if tid not in tickets: return
    context.user_data["ticket_id"] = tid
    await q.message.reply_text(f"✍️ الرد على تذكرة {tid}:\n\n{tickets[tid]['msg']}")
    return ADMIN_REPLY

async def admin_reply_recv(update, context):
    tid = context.user_data.get("ticket_id")
    if not tid or tid not in tickets:
        await update.message.reply_text("⚠️ التذكرة مش موجودة"); return ConversationHandler.END
    t = tickets[tid]
    try:
        await context.bot.send_message(int(t["uid"]), f"📞 رد الدعم:\n\n{update.message.text}")
        t["replied"] = True; await save_async("tickets", tickets)
        await update.message.reply_text("✅ اتبعت!")
    except Exception as e:
        await update.message.reply_text(f"❌ فشل: {e}")
    context.user_data.clear(); return ConversationHandler.END

async def ban_user_start(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    await q.message.reply_text("🚫 ابعت UID:")
    return BAN_INPUT

async def ban_user_recv(update, context):
    uid = update.message.text.strip()
    if uid == str(ADMIN_ID):
        await update.message.reply_text("⚠️ لا يمكنك حظر نفسك!")
        return ConversationHandler.END
    if uid in users:
        users[uid]["banned"] = True; await save_async("users", users)
        await update.message.reply_text(f"🚫 اتحظر {uid}")
    else:
        await update.message.reply_text("⚠️ مش موجود")
    return ConversationHandler.END

async def unban_user_start(update, context):
    q = update.callback_query; await q.answer()
    if not is_admin(q.from_user.id): return
    await q.message.reply_text("✅ ابعت UID لفك الحظر:")
    return UNBAN_INPUT

async def unban_user_recv(update, context):
    uid = update.message.text.strip()
    if uid in users:
        users[uid]["banned"] = False; await save_async("users", users)
        await update.message.reply_text(f"✅ اتفك الحظر عن {uid}")
    else:
        await update.message.reply_text("⚠️ مش موجود")
    return ConversationHandler.END

async def set_rate_cmd(update, context):
    if not is_admin(update.effective_user.id): return
    if not context.args:
        await update.message.reply_text("⚠️ Usage: /setrate 1"); return
    try: config["star_per_point"] = int(context.args[0]); await save_async("config", config)
    except: await update.message.reply_text("⚠️ اكتب رقم صحيح"); return
    await update.message.reply_text(f"✅ سعر النقطة بقى {config['star_per_point']}⭐")

async def set_daily_cmd(update, context):
    if not is_admin(update.effective_user.id): return
    if not context.args:
        await update.message.reply_text("⚠️ Usage: /setdaily 20"); return
    try: config["daily_gift"] = int(context.args[0]); await save_async("config", config)
    except: await update.message.reply_text("⚠️ اكتب رقم صحيح"); return
    await update.message.reply_text(f"✅ الهدية اليومية بقت {config['daily_gift']}")

async def set_offers_cmd(update, context):
    if not is_admin(update.effective_user.id): return
    if not context.args:
        await update.message.reply_text("⚠️ Usage: /setoffers 100:10 500:20"); return
    try:
        offers = [{"min":int(a.split(":")[0]),"discount":int(a.split(":")[1])} for a in context.args]
        config["offers"] = offers; await save_async("config", config)
    except: await update.message.reply_text("⚠️ صيغة غلط"); return
    await update.message.reply_text("✅ العروض اتحدثت")

async def cancel(update, context):
    context.user_data.clear()
    await update.message.reply_text("❌ اتلغى", reply_markup=main_kb(update.effective_user.id))
    return ConversationHandler.END

async def help_q(update, context):
    q = update.callback_query; await q.answer()
    txt = "📚 كل الأوامر:\n\n/start - القائمة الرئيسية\n/help - المساعدة\n/cancel - إلغاء أي عملية"
    if is_admin(q.from_user.id):
        txt += "\n\n⚙️ أوامر المدير:\n/admin - لوحة المدير\n/setrate - سعر النقطة\n/setdaily - الهدية اليومية\n/setoffers - العروض"
    await safe_edit(q.message, txt, main_kb(q.from_user.id))

async def help_cmd(update, context):
    txt = "📚 كل الأوامر:\n\n/start - القائمة الرئيسية\n/help - المساعدة\n/cancel - إلغاء أي عملية"
    if is_admin(update.effective_user.id):
        txt += "\n\n⚙️ أوامر المدير:\n/admin - لوحة المدير\n/setrate - سعر النقطة\n/setdaily - الهدية اليومية\n/setoffers - العروض"
    await update.message.reply_text(txt, reply_markup=main_kb(update.effective_user.id))

async def post_init(app: Application):
    user_commands = [
        BotCommand("start", "القائمة الرئيسية"),
        BotCommand("help", "المساعدة وكل الأوامر"),
        BotCommand("cancel", "إلغاء أي عملية"),
    ]
    await app.bot.set_my_commands(user_commands)
    
    admin_commands = [
        BotCommand("start", "القائمة الرئيسية"),
        BotCommand("help", "المساعدة"),
        BotCommand("cancel", "إلغاء أي عملية"),
        BotCommand("admin", "لوحة المدير"),
        BotCommand("setrate", "تغيير سعر النقطة"),
        BotCommand("setdaily", "تغيير الهدية اليومية"),
        BotCommand("setoffers", "تعديل العروض"),
    ]
    try:
        await app.bot.set_my_commands(admin_commands, scope=BotCommandScopeChat(chat_id=ADMIN_ID))
    except Exception as e:
        logger.error(f"Failed to set admin commands: {e}")

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Exception while handling an update:", exc_info=context.error)
    try:
        err_txt = f"⚠️ خطأ في البوت:\n{str(context.error)}"
        await context.bot.send_message(ADMIN_ID, err_txt[:4000])
    except: pass

def main():
    app = Application.builder().token(TOKEN).post_init(post_init).build()

    add_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(add_start, pattern="^add_product$")],
        states={
            ADD_NAME:[MessageHandler(filters.TEXT & ~filters.COMMAND, add_name)],
            ADD_PRICE:[MessageHandler(filters.TEXT & ~filters.COMMAND, add_price)],
            ADD_DESC:[MessageHandler(filters.TEXT & ~filters.COMMAND, add_desc)],
            ADD_CATEGORY:[MessageHandler(filters.TEXT & ~filters.COMMAND, add_category)],
            ADD_FILE:[MessageHandler(filters.Document.ALL | filters.PHOTO | filters.VIDEO | (filters.TEXT & ~filters.COMMAND), add_file)],
        },
        fallbacks=[CommandHandler("cancel", cancel)], per_chat=True, per_user=True)

    buy_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(buy_points_start, pattern="^buy_points$")],
        states={
            BUY_PICK:[
                CallbackQueryHandler(bundle_selected, pattern="^bundle_"),
                CallbackQueryHandler(custom_amount_q, pattern="^custom_amount$"),
                CallbackQueryHandler(back_main_q, pattern="^back_main$"),
            ],
            BUY_AMOUNT:[MessageHandler(filters.TEXT & ~filters.COMMAND, buy_amount_recv)],
            BUY_COUPON:[MessageHandler(filters.TEXT & ~filters.COMMAND, coupon_recv),
                       CallbackQueryHandler(skip_coupon_q, pattern="^skip_coupon$")],
            BUY_CONFIRM:[CallbackQueryHandler(confirm_buy_q, pattern="^confirm_buy$"),
                        CallbackQueryHandler(cancel_buy_q, pattern="^cancel_buy$")],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_chat=True, per_user=True)

    broadcast_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(broadcast_start, pattern="^broadcast$")],
        states={BROADCAST_MSG:[MessageHandler(filters.TEXT | filters.PHOTO | filters.VIDEO | filters.Document.ALL, broadcast_recv)]},
        fallbacks=[CommandHandler("cancel", cancel)], per_chat=True, per_user=True)

    support_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(support_start, pattern="^support$")],
        states={SUPPORT_MSG:[MessageHandler(filters.ALL & ~filters.COMMAND, support_recv)]},
        fallbacks=[CommandHandler("cancel", cancel)], per_chat=True, per_user=True)

    birthday_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(birthday_q, pattern="^birthday$")],
        states={BIRTHDAY_INPUT:[MessageHandler(filters.TEXT & ~filters.COMMAND, birthday_recv)]},
        fallbacks=[CommandHandler("cancel", cancel)], per_chat=True, per_user=True)

    search_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(search_start, pattern="^search$")],
        states={SEARCH_INPUT:[MessageHandler(filters.TEXT & ~filters.COMMAND, search_recv)]},
        fallbacks=[CommandHandler("cancel", cancel)], per_chat=True, per_user=True)

    coupon_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(add_coupon_start, pattern="^add_coupon$")],
        states={
            COUPON_NAME:[MessageHandler(filters.TEXT & ~filters.COMMAND, coupon_name_recv)],
            COUPON_DISC:[MessageHandler(filters.TEXT & ~filters.COMMAND, coupon_disc_recv)],
            COUPON_USES:[MessageHandler(filters.TEXT & ~filters.COMMAND, coupon_uses_recv)],
        },
        fallbacks=[CommandHandler("cancel", cancel)], per_chat=True, per_user=True)

    ticket_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(reply_ticket_start, pattern="^reply_ticket_")],
        states={ADMIN_REPLY:[MessageHandler(filters.TEXT & ~filters.COMMAND, admin_reply_recv)]},
        fallbacks=[CommandHandler("cancel", cancel)], per_chat=True, per_user=True)

    ban_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(ban_user_start, pattern="^ban_user$")],
        states={BAN_INPUT:[MessageHandler(filters.TEXT & ~filters.COMMAND, ban_user_recv)]},
        fallbacks=[CommandHandler("cancel", cancel)], per_chat=True, per_user=True)
        
    unban_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(unban_user_start, pattern="^unban_user$")],
        states={UNBAN_INPUT:[MessageHandler(filters.TEXT & ~filters.COMMAND, unban_user_recv)]},
        fallbacks=[CommandHandler("cancel", cancel)], per_chat=True, per_user=True)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("setrate", set_rate_cmd))
    app.add_handler(CommandHandler("setdaily", set_daily_cmd))
    app.add_handler(CommandHandler("setoffers", set_offers_cmd))
    app.add_handler(CommandHandler("cancel", cancel))
    
    for c in [add_conv, buy_conv, broadcast_conv, support_conv, birthday_conv, search_conv, coupon_conv, ticket_conv, ban_conv, unban_conv]:
        app.add_handler(c)

    app.add_handler(CallbackQueryHandler(admin_panel_open_q, pattern="^admin_panel$"))
    app.add_handler(CallbackQueryHandler(my_points_q, pattern="^my_points$"))
    app.add_handler(CallbackQueryHandler(daily_q, pattern="^daily$"))
    app.add_handler(CallbackQueryHandler(show_offers_q, pattern="^show_offers$"))
    app.add_handler(CallbackQueryHandler(shop_q, pattern="^shop$"))
    app.add_handler(CallbackQueryHandler(view_q, pattern="^view_"))
    app.add_handler(CallbackQueryHandler(buy_tool_q, pattern="^buy_(?!points$)"))
    app.add_handler(CallbackQueryHandler(rate_menu_q, pattern="^rate_menu_"))
    app.add_handler(CallbackQueryHandler(rate_q, pattern="^rate_"))
    app.add_handler(CallbackQueryHandler(wheel_q, pattern="^wheel$"))
    app.add_handler(CallbackQueryHandler(mystery_q, pattern="^mystery$"))
    app.add_handler(CallbackQueryHandler(leaderboard_q, pattern="^leaderboard$"))
    app.add_handler(CallbackQueryHandler(quests_q, pattern="^quests$"))
    app.add_handler(CallbackQueryHandler(referral_q, pattern="^referral$"))
    app.add_handler(CallbackQueryHandler(my_purchases_q, pattern="^my_purchases$"))
    app.add_handler(CallbackQueryHandler(lottery_open_q, pattern="^lottery$"))
    app.add_handler(CallbackQueryHandler(lottery_buy_q, pattern="^lottery_buy$"))
    app.add_handler(CallbackQueryHandler(del_start, pattern="^del_product$"))
    app.add_handler(CallbackQueryHandler(del_confirm, pattern="^del_"))
    app.add_handler(CallbackQueryHandler(list_q, pattern="^list_products$"))
    app.add_handler(CallbackQueryHandler(stats_q, pattern="^stats$"))
    app.add_handler(CallbackQueryHandler(export_csv_q, pattern="^export_csv$"))
    app.add_handler(CallbackQueryHandler(flash_sale_q, pattern="^flash_sale$"))
    app.add_handler(CallbackQueryHandler(draw_lottery_q, pattern="^draw_lottery$"))
    app.add_handler(CallbackQueryHandler(tickets_list_q, pattern="^tickets_list$"))
    app.add_handler(CallbackQueryHandler(help_q, pattern="^help$"))
    app.add_handler(CallbackQueryHandler(back_main_q, pattern="^back_main$"))
    app.add_handler(PreCheckoutQueryHandler(precheckout))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, success_pay))

    app.add_error_handler(error_handler)

    print("✅ البوت شغال...")
    app.run_polling()

if __name__ == "__main__":
    main()

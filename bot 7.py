import logging
import os
import json
import hashlib
from datetime import datetime, timedelta
from groq import Groq
from tavily import TavilyClient
import requests
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ChatMember
from telegram.ext import (ApplicationBuilder, CommandHandler, MessageHandler,
                           CallbackQueryHandler, filters, ContextTypes)
from flask import Flask
from threading import Thread

# ============================================================
TELEGRAM_TOKEN   = os.environ.get("TELEGRAM_TOKEN")
GROQ_API_KEY     = os.environ.get("GROQ_API_KEY")
FOOTBALL_API_KEY = os.environ.get("FOOTBALL_API_KEY", "5d44806d63094fdab0090cc5faef770c")
TAVILY_API_KEY   = os.environ.get("TAVILY_API_KEY", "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")
CHANNEL          = "@dasi_bet"
ADMIN_ID         = 7046072164
FREE_LIMIT       = 3
REFERRAL_GOAL    = 5
DB_FILE          = "users.json"
CACHE_FILE       = "cache.json"
CACHE_HOURS      = 6
BOT_USERNAME     = "football_analysist2_bot"
SEASON           = "2025"
# ============================================================

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
groq_client   = Groq(api_key=GROQ_API_KEY)
tavily_client = TavilyClient(api_key=TAVILY_API_KEY)

LEAGUES = {
    "PL":  ("🏴󠁧󠁢󠁥󠁮󠁧󠁿 الإنجليزي", 2021),
    "PD":  ("🇪🇸 الإسباني",   2014),
    "BL1": ("🇩🇪 الألماني",   2002),
    "SA":  ("🇮🇹 الإيطالي",   2019),
    "FL1": ("🇫🇷 الفرنسي",    2015),
    "CL":  ("🌍 أبطال أوروبا", 2001),
}

# ======= Flask =======
flask_app = Flask(__name__)

@flask_app.route('/')
def home():
    return "✅ Bot is running!", 200

def keep_alive():
    Thread(target=lambda: flask_app.run(host='0.0.0.0', port=8080), daemon=True).start()

# ======= Cache =======
def load_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, 'r') as f:
            return json.load(f)
    return {}

def save_cache(cache):
    with open(CACHE_FILE, 'w') as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)

def get_cached(key):
    cache = load_cache()
    if key in cache:
        cached_time = datetime.strptime(cache[key]["time"], "%Y-%m-%d %H:%M")
        if datetime.now() - cached_time < timedelta(hours=CACHE_HOURS):
            return cache[key]["data"]
    return None

def set_cache(key, data):
    cache = load_cache()
    cache[key] = {"data": data, "time": datetime.now().strftime("%Y-%m-%d %H:%M")}
    save_cache(cache)

def make_cache_key(text):
    return hashlib.md5(text.lower().strip().encode()).hexdigest()

# ======= Database =======
def load_db():
    if os.path.exists(DB_FILE):
        with open(DB_FILE, 'r') as f:
            return json.load(f)
    return {"users": {}, "total_requests": 0}

def save_db(db):
    with open(DB_FILE, 'w') as f:
        json.dump(db, f, ensure_ascii=False, indent=2)

def get_user(db, user_id, update=None):
    uid = str(user_id)
    if uid not in db["users"]:
        db["users"][uid] = {
            "name": update.effective_user.full_name if update else "",
            "username": update.effective_user.username if update else "",
            "joined": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "requests_today": 0, "bonus_requests": 0,
            "last_request_date": "", "total_requests": 0,
            "vip": False, "vip_expiry": "", "blocked": False,
            "history": [], "ratings": [], "points": 0,
            "referrals": [], "referred_by": ""
        }
        save_db(db)
    return db["users"][uid]

def is_vip(db, user_id):
    if user_id == ADMIN_ID:
        return True
    user = get_user(db, user_id)
    if not user["vip"]:
        return False
    if user["vip_expiry"] and datetime.now().strftime("%Y-%m-%d") > user["vip_expiry"]:
        user["vip"] = False
        save_db(db)
        return False
    return True

def get_limit(db, user_id):
    if user_id == ADMIN_ID or is_vip(db, user_id):
        return 9999
    return FREE_LIMIT + get_user(db, user_id).get("bonus_requests", 0)

def check_daily_limit(db, user_id):
    if user_id == ADMIN_ID or is_vip(db, user_id):
        return True
    user = get_user(db, user_id)
    today = datetime.now().strftime("%Y-%m-%d")
    if user["last_request_date"] != today:
        user["requests_today"] = 0
        user["last_request_date"] = today
        save_db(db)
    return user["requests_today"] < get_limit(db, user_id)

def remaining_requests(db, user_id):
    if user_id == ADMIN_ID or is_vip(db, user_id):
        return "♾️"
    user = get_user(db, user_id)
    today = datetime.now().strftime("%Y-%m-%d")
    used = user["requests_today"] if user["last_request_date"] == today else 0
    return max(0, get_limit(db, user_id) - used)

def add_points(db, user_id, pts):
    user = get_user(db, user_id)
    user["points"] = user.get("points", 0) + pts
    if user["points"] >= 100:
        user["points"] -= 100
        expiry = datetime.now() + timedelta(days=1)
        user["vip"] = True
        user["vip_expiry"] = expiry.strftime("%Y-%m-%d")
        save_db(db)
        return True
    save_db(db)
    return False

def increment_requests(db, user_id, match):
    user = get_user(db, user_id)
    today = datetime.now().strftime("%Y-%m-%d")
    if user["last_request_date"] != today:
        user["requests_today"] = 0
        user["last_request_date"] = today
    user["requests_today"] += 1
    user["total_requests"] += 1
    db["total_requests"] = db.get("total_requests", 0) + 1
    user["history"].append({"match": match, "date": datetime.now().strftime("%Y-%m-%d %H:%M")})
    if len(user["history"]) > 20:
        user["history"] = user["history"][-20:]
    add_points(db, user_id, 5)
    save_db(db)

def handle_referral(db, new_user_id, referrer_id):
    if str(new_user_id) == str(referrer_id):
        return
    referrer = get_user(db, referrer_id)
    if str(new_user_id) in referrer.get("referrals", []):
        return
    referrer.setdefault("referrals", []).append(str(new_user_id))
    get_user(db, new_user_id)["referred_by"] = str(referrer_id)
    if len(referrer["referrals"]) % REFERRAL_GOAL == 0:
        referrer["bonus_requests"] = referrer.get("bonus_requests", 0) + 1
    add_points(db, referrer_id, 10)
    save_db(db)

def is_arabic(text):
    return sum(1 for c in text if '\u0600' <= c <= '\u06FF') > len(text) * 0.2

# ======= Football API =======
def get_today_matches(league_code):
    cache_key = f"matches_{league_code}_{datetime.now().strftime('%Y-%m-%d')}"
    cached = get_cached(cache_key)
    if cached:
        return cached
    try:
        league_id = LEAGUES[league_code][1]
        today = datetime.now().strftime("%Y-%m-%d")
        url = f"https://api.football-data.org/v4/competitions/{league_id}/matches"
        headers = {"X-Auth-Token": FOOTBALL_API_KEY}
        params = {"dateFrom": today, "dateTo": today, "season": SEASON}
        r = requests.get(url, headers=headers, params=params, timeout=10)
        if r.status_code == 200:
            matches = r.json().get("matches", [])
            result = []
            for m in matches:
                home = m["homeTeam"]["name"]
                away = m["awayTeam"]["name"]
                time = m["utcDate"][11:16]
                result.append({"home": home, "away": away, "time": time})
            set_cache(cache_key, result)
            return result
    except Exception as e:
        logger.error(f"Football API error: {e}")
    return []

def get_all_today_matches():
    cache_key = f"all_matches_{datetime.now().strftime('%Y-%m-%d')}"
    cached = get_cached(cache_key)
    if cached:
        return cached
    all_matches = []
    for code in LEAGUES:
        matches = get_today_matches(code)
        league_name = LEAGUES[code][0]
        for m in matches:
            m["league"] = league_name
            all_matches.append(m)
    set_cache(cache_key, all_matches)
    return all_matches

# ======= Tavily News =======
def get_team_news(team1, team2):
    cache_key = f"news_{make_cache_key(team1+team2)}"
    cached = get_cached(cache_key)
    if cached:
        return cached
    try:
        query = f"{team1} vs {team2} 2025 injuries form news"
        results = tavily_client.search(query=query, max_results=3, search_depth="basic")
        news = []
        for r in results.get("results", []):
            news.append(r.get("content", "")[:300])
        text = "\n".join(news)
        set_cache(cache_key, text)
        return text
    except Exception as e:
        logger.error(f"Tavily error: {e}")
        return ""

# ======= Prompts =======
ANALYSIS_PROMPT = """أنت محلل كرة قدم محترف. حلل المباراة بشكل مختصر واحترافي لموسم 2025/2026 فقط.

قاعدة اللغة: رد بنفس لغة المستخدم.

قدم التحليل بهذا الشكل المختصر:

━━━━━━━━━━━━━━━━━━
⚽ **[ف1] vs [ف2]**
━━━━━━━━━━━━━━━━━━

📊 **الشكل الأخير:**
• [ف1]: [آخر 5 نتائج]
• [ف2]: [آخر 5 نتائج]

🔍 **أبرز الأخبار:**
• [أهم خبر أو إصابة]

🏆 **التوقع:**
• النتيجة الأرجح: **[X-X]**
• التوصية: **[التوقع المقترح]**
• الأود: **[X.XX]**
• الثقة: **[X]%**

⚠️ للترفيه فقط"""

SAFE_BET_PROMPT = """أنت محلل كرة قدم. من قائمة المباريات التالية اختر المباراة الأكثر أماناً للرهان في موسم 2025/2026.

اختر بناءً على: قوة الفريق، الشكل الأخير، الفارق بين الفريقين، الأود المنخفض.

قدم الرد بهذا الشكل المختصر:

🔒 **أضمن رهان اليوم**
━━━━━━━━━━━━━━━━━━
⚽ **[الفريق1] vs [الفريق2]**
✅ التوقع: **[التوقع]**
💰 الأود: **[X.XX]**
📊 الثقة: **[X]%**
💡 السبب: [جملة واحدة]
━━━━━━━━━━━━━━━━━━
⚠️ للترفيه فقط"""

COUPON_PROMPT = """أنت محلل كرة قدم. اختر أفضل 4 توقعات من المباريات لموسم 2025/2026.

🎫 **القسيمة الذهبية**
━━━━━━━━━━━━━━━━━━
[1]. [ف1 vs ف2]
✅ [التوقع] | 💰 [X.XX]

[2]. [ف1 vs ف2]
✅ [التوقع] | 💰 [X.XX]

[3]. [ف1 vs ف2]
✅ [التوقع] | 💰 [X.XX]

[4]. [ف1 vs ف2]
✅ [التوقع] | 💰 [X.XX]
━━━━━━━━━━━━━━━━━━
💰 الأود الكلي: **[X.XX]**
📊 نسبة النجاح: **[X]%**
━━━━━━━━━━━━━━━━━━
⚠️ للترفيه فقط"""

# ======= Keyboards =======
def subscribe_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 اشترك في القناة", url=f"https://t.me/{CHANNEL[1:]}")],
        [InlineKeyboardButton("✅ تحقق", callback_data="check_sub")]
    ])

def main_keyboard(user_id, db):
    vip = is_vip(db, user_id)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🏆 مباريات اليوم", callback_data="leagues"),
         InlineKeyboardButton("🔒 أضمن رهان", callback_data="safe_bet")],
        [InlineKeyboardButton("⚽ توقع مباراة", callback_data="predict"),
         InlineKeyboardButton("🎫 قسيمة ذهبية", callback_data="coupon")],
        [InlineKeyboardButton("👥 أحل صديقاً", callback_data="referral"),
         InlineKeyboardButton("📊 إحصائياتي", callback_data="my_stats")],
        [InlineKeyboardButton("💎 VIP $5/شهر", callback_data="vip_info")
         if not vip else InlineKeyboardButton("💎 VIP نشط ✅", callback_data="my_stats")]
    ])

def leagues_keyboard():
    buttons = []
    row = []
    for code, (name, _) in LEAGUES.items():
        row.append(InlineKeyboardButton(name, callback_data=f"league_{code}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton("🔙 رجوع", callback_data="back_main")])
    return InlineKeyboardMarkup(buttons)

def matches_keyboard(matches, league_code):
    buttons = []
    for i, m in enumerate(matches[:10]):
        label = f"⚽ {m['home']} vs {m['away']}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"match_{league_code}_{i}")])
    buttons.append([InlineKeyboardButton("🔙 رجوع", callback_data="leagues")])
    return InlineKeyboardMarkup(buttons)

def vip_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💳 اشترك الآن $5/شهر", callback_data="pay_vip")],
        [InlineKeyboardButton("🔙 رجوع", callback_data="back_main")]
    ])

def rating_keyboard(match_id):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("1⭐", callback_data=f"rate_1_{match_id}"),
        InlineKeyboardButton("2⭐", callback_data=f"rate_2_{match_id}"),
        InlineKeyboardButton("3⭐", callback_data=f"rate_3_{match_id}"),
        InlineKeyboardButton("4⭐", callback_data=f"rate_4_{match_id}"),
        InlineKeyboardButton("5⭐", callback_data=f"rate_5_{match_id}")
    ]])

# ======= Is Subscribed =======
async def is_subscribed(user_id, context):
    if user_id == ADMIN_ID:
        return True
    try:
        member = await context.bot.get_chat_member(CHANNEL, user_id)
        return member.status in [ChatMember.MEMBER, ChatMember.ADMINISTRATOR, ChatMember.OWNER]
    except:
        return False

# ======= Analysis Helper =======
async def do_analysis(match_text, user_id, db, update_or_query, context, mode="predict"):
    cache_key = make_cache_key(match_text)
    cached = get_cached(cache_key)

    chat_id = update_or_query.message.chat_id if hasattr(update_or_query, 'message') else update_or_query.effective_chat.id

    if cached:
        await context.bot.send_message(chat_id, cached, parse_mode="Markdown")
        await context.bot.send_message(chat_id, "⚡ *تحليل محفوظ* — من الكاش", parse_mode="Markdown")
        return

    parts = match_text.lower().replace(" vs ", " ").replace(" ضد ", " ").split()
    team1 = parts[0] if parts else match_text
    team2 = parts[-1] if len(parts) > 1 else ""
    news = get_team_news(team1, team2)

    prompt = COUPON_PROMPT if mode == "coupon" else ANALYSIS_PROMPT
    user_content = f"المباراة: {match_text}\n\nأخبار وإصابات:\n{news}" if news else f"المباراة: {match_text}"

    response = groq_client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        max_tokens=800,
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": user_content}
        ]
    )
    result = response.choices[0].message.content
    set_cache(cache_key, result)
    increment_requests(db, user_id, match_text)

    try:
        await context.bot.send_message(chat_id, result, parse_mode="Markdown")
    except:
        await context.bot.send_message(chat_id, result)

    remaining = remaining_requests(db, user_id)
    await context.bot.send_message(
        chat_id,
        f"🎯 متبقي: *{remaining}* | قيّم التوقع:",
        parse_mode="Markdown",
        reply_markup=rating_keyboard(cache_key[:8])
    )

# ======= Start =======
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = load_db()
    user_id = update.effective_user.id
    get_user(db, user_id, update)

    if context.args and context.args[0].startswith("ref_"):
        referrer_id = context.args[0].replace("ref_", "")
        handle_referral(db, user_id, referrer_id)

    if not await is_subscribed(user_id, context):
        await update.message.reply_text(
            "⛔ *يجب الاشتراك في قناتنا أولاً!*\n\n"
            f"📢 {CHANNEL}\n\nاشترك ثم اضغط تحقق ✅",
            parse_mode="Markdown",
            reply_markup=subscribe_keyboard()
        )
        return

    user = get_user(db, user_id)
    vip_badge = "💎 VIP" if is_vip(db, user_id) else "🆓 مجاني"
    remaining = remaining_requests(db, user_id)
    points = user.get("points", 0)

    await update.message.reply_text(
        f"🤖 *بوت توقعات المباريات*\n\n"
        f"👤 أهلاً {update.effective_user.first_name}!\n"
        f"🏷️ {vip_badge} | 🎯 متبقي: *{remaining}* | ⭐ {points}/100\n\n"
        f"اختر من القائمة 👇",
        parse_mode="Markdown",
        reply_markup=main_keyboard(user_id, db)
    )

# ======= Button Handler =======
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    db = load_db()
    user_id = query.from_user.id
    data = query.data

    if data == "check_sub":
        if await is_subscribed(user_id, context):
            await query.edit_message_text("✅ تم التحقق! اضغط /start للبدء", parse_mode="Markdown")
        else:
            await query.edit_message_text(f"❌ اشترك في {CHANNEL} أولاً.", reply_markup=subscribe_keyboard())

    elif data == "leagues":
        await query.edit_message_text("🏆 *اختر الدوري:*", parse_mode="Markdown", reply_markup=leagues_keyboard())

    elif data.startswith("league_"):
        code = data.replace("league_", "")
        league_name = LEAGUES.get(code, ("الدوري",))[0]
        await query.edit_message_text(f"⏳ جاري جلب مباريات {league_name} اليوم...")
        matches = get_today_matches(code)
        context.user_data[f"matches_{code}"] = matches
        if not matches:
            await query.edit_message_text(
                f"😔 لا توجد مباريات في {league_name} اليوم.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="leagues")]])
            )
        else:
            await query.edit_message_text(
                f"📅 *مباريات {league_name} اليوم:*\n\nاضغط على أي مباراة للتحليل 👇",
                parse_mode="Markdown",
                reply_markup=matches_keyboard(matches, code)
            )

    elif data.startswith("match_"):
        parts = data.split("_")
        code = parts[1]
        idx = int(parts[2])
        matches = context.user_data.get(f"matches_{code}", [])
        if not matches or idx >= len(matches):
            await query.edit_message_text("❌ حدث خطأ، حاول مرة أخرى.")
            return

        if not check_daily_limit(db, user_id):
            await query.edit_message_text(
                "⛔ *انتهت توقعاتك اليوم!*\n\n💎 اشترك VIP للتوقعات غير المحدودة.",
                parse_mode="Markdown",
                reply_markup=vip_keyboard()
            )
            return

        m = matches[idx]
        match_text = f"{m['home']} vs {m['away']}"
        await query.edit_message_text(f"🔍 جاري تحليل {match_text}...")
        try:
            await do_analysis(match_text, user_id, db, query, context)
        except Exception as e:
            logger.error(e)
            await context.bot.send_message(query.message.chat_id, "❌ حدث خطأ، حاول مرة أخرى.")

    elif data == "safe_bet":
        await query.edit_message_text("🔍 جاري البحث عن أضمن رهان اليوم...")
        cache_key = f"safe_bet_{datetime.now().strftime('%Y-%m-%d')}"
        cached = get_cached(cache_key)
        if cached:
            await query.edit_message_text(cached, parse_mode="Markdown")
            return
        all_matches = get_all_today_matches()
        if not all_matches:
            await query.edit_message_text(
                "😔 لا توجد مباريات كافية اليوم.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="back_main")]])
            )
            return
        matches_text = "\n".join([f"{m['home']} vs {m['away']} ({m.get('league','')})" for m in all_matches[:15]])
        try:
            response = groq_client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                max_tokens=400,
                messages=[
                    {"role": "system", "content": SAFE_BET_PROMPT},
                    {"role": "user", "content": f"مباريات اليوم:\n{matches_text}"}
                ]
            )
            result = response.choices[0].message.content
            set_cache(cache_key, result)
            try:
                await query.edit_message_text(result, parse_mode="Markdown",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="back_main")]]))
            except:
                await query.edit_message_text(result,
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="back_main")]]))
        except Exception as e:
            logger.error(e)
            await query.edit_message_text("❌ حدث خطأ، حاول مرة أخرى.")

    elif data == "predict":
        await query.edit_message_text("⚽ *أرسل اسم المباراة:*\n\nمثال: ريال مدريد vs برشلونة", parse_mode="Markdown")
        context.user_data["mode"] = "predict"

    elif data == "coupon":
        if not is_vip(db, user_id):
            await query.edit_message_text(
                "🔒 *القسيمة الذهبية للـ VIP فقط!*\n\n✅ اشترك بـ $5/شهر",
                parse_mode="Markdown", reply_markup=vip_keyboard()
            )
        else:
            await query.edit_message_text(
                "🎫 *أرسل المباريات (4 أو أكثر):*\n\nمثال:\nريال مدريد vs برشلونة\nليفربول vs مانشستر سيتي\n...",
                parse_mode="Markdown"
            )
            context.user_data["mode"] = "coupon"

    elif data == "referral":
        user = get_user(db, user_id, query)
        ref_link = f"https://t.me/{BOT_USERNAME}?start=ref_{user_id}"
        refs = len(user.get("referrals", []))
        next_b = REFERRAL_GOAL - (refs % REFERRAL_GOAL)
        await query.edit_message_text(
            f"👥 *نظام الإحالة*\n\n"
            f"🔗 رابطك:\n`{ref_link}`\n\n"
            f"📊 إحالاتك: *{refs}* | تحتاج *{next_b}* للتوقع التالي\n"
            f"⭐ كل إحالة = 10 نقاط",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📤 شارك", switch_inline_query=f"أفضل بوت توقعات! {ref_link}")],
                [InlineKeyboardButton("🔙 رجوع", callback_data="back_main")]
            ])
        )

    elif data == "my_stats":
        user = get_user(db, user_id, query)
        vip_badge = "💎 VIP" if is_vip(db, user_id) else "🆓 مجاني"
        await query.edit_message_text(
            f"📊 *إحصائياتك:*\n\n"
            f"🏷️ {vip_badge}\n"
            f"🎯 متبقي اليوم: {remaining_requests(db, user_id)}\n"
            f"📈 إجمالي طلباتك: {user['total_requests']}\n"
            f"👥 إحالاتك: {len(user.get('referrals',[]))}\n"
            f"⭐ نقاطك: {user.get('points',0)}/100\n"
            f"🎁 توقعات مكسوبة: {user.get('bonus_requests',0)}\n"
            f"📅 انضمت: {user['joined']}",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="back_main")]])
        )

    elif data == "vip_info":
        await query.edit_message_text(
            "💎 *VIP - $5/شهر*\n\n"
            "✅ توقعات غير محدودة\n"
            "✅ القسيمة الذهبية\n"
            "✅ أضمن رهان يومي\n"
            "✅ تحليل فوري بلا انتظار\n\n"
            "تواصل مع المشرف للاشتراك 👇",
            parse_mode="Markdown", reply_markup=vip_keyboard()
        )

    elif data == "pay_vip":
        await query.edit_message_text(
            "💳 *للاشتراك VIP:*\n\n👤 @Admin\n💰 $5/شهر\n⚡ تفعيل فوري",
            parse_mode="Markdown"
        )

    elif data == "back_main":
        user = get_user(db, user_id)
        vip_badge = "💎 VIP" if is_vip(db, user_id) else "🆓 مجاني"
        await query.edit_message_text(
            f"🤖 *بوت توقعات المباريات*\n\n"
            f"🏷️ {vip_badge} | 🎯 متبقي: *{remaining_requests(db, user_id)}* | ⭐ {user.get('points',0)}/100\n\n"
            f"اختر من القائمة 👇",
            parse_mode="Markdown", reply_markup=main_keyboard(user_id, db)
        )

    elif data.startswith("rate_"):
        parts = data.split("_")
        stars = int(parts[1])
        user = get_user(db, user_id, query)
        user.setdefault("ratings", []).append({"stars": stars, "date": datetime.now().strftime("%Y-%m-%d")})
        add_points(db, user_id, stars)
        save_db(db)
        await query.edit_message_text(f"{'⭐'*stars} شكراً! +{stars} نقاط 🎉")

# ======= Message Handler =======
async def analyze_match(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = load_db()
    user_id = update.effective_user.id
    user_message = update.message.text.strip()

    if not await is_subscribed(user_id, context):
        await update.message.reply_text(f"⛔ اشترك في {CHANNEL} أولاً!", reply_markup=subscribe_keyboard())
        return

    user = get_user(db, user_id, update)
    if user.get("blocked"):
        return

    mode = context.user_data.get("mode", "predict")
    context.user_data["mode"] = None

    if not check_daily_limit(db, user_id):
        ref_link = f"https://t.me/{BOT_USERNAME}?start=ref_{user_id}"
        await update.message.reply_text(
            f"⛔ *انتهت توقعاتك اليوم!*\n\n"
            f"🆓 شارك رابطك وكل {REFERRAL_GOAL} أصدقاء = توقع مجاني\n`{ref_link}`\n\n"
            f"💎 أو اشترك VIP بـ $5/شهر",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💎 VIP", callback_data="vip_info")],
                [InlineKeyboardButton("👥 رابط الإحالة", callback_data="referral")]
            ])
        )
        return

    wait = await update.message.reply_text("🔍 جاري التحليل...")
    try:
        await wait.delete()
        await do_analysis(user_message, user_id, db, update, context, mode)
    except Exception as e:
        logger.error(e)
        await update.message.reply_text("❌ حدث خطأ، حاول مرة أخرى.")

# ======= Admin =======
async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    db = load_db()
    total = len(db["users"])
    vip_c = sum(1 for u in db["users"].values() if u.get("vip"))
    today = datetime.now().strftime("%Y-%m-%d")
    active = sum(1 for u in db["users"].values() if u.get("last_request_date") == today)
    await update.message.reply_text(
        f"👑 *لوحة التحكم*\n\n👥 {total} | 💎 {vip_c} VIP | 🟢 {active} اليوم\n\n"
        f"/vip [ID] | /unvip [ID] | /ban [ID] | /unban [ID]\n"
        f"/broadcast [رسالة] | /users | /stats | /clearcache",
        parse_mode="Markdown"
    )

async def vip_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or not context.args:
        return
    db = load_db()
    uid = str(context.args[0])
    if uid in db["users"]:
        db["users"][uid]["vip"] = True
        expiry = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
        db["users"][uid]["vip_expiry"] = expiry
        save_db(db)
        await update.message.reply_text(f"✅ VIP لـ {uid} حتى {expiry}")
        try:
            await context.bot.send_message(int(uid), "🎉 *تم تفعيل VIP!*\n\nاضغط /start 🚀", parse_mode="Markdown")
        except:
            pass

async def unvip_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or not context.args:
        return
    db = load_db()
    uid = str(context.args[0])
    if uid in db["users"]:
        db["users"][uid]["vip"] = False
        save_db(db)
        await update.message.reply_text(f"✅ إلغاء VIP لـ {uid}")

async def ban_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or not context.args:
        return
    db = load_db()
    uid = str(context.args[0])
    if uid in db["users"]:
        db["users"][uid]["blocked"] = True
        save_db(db)
        await update.message.reply_text(f"⛔ حظر {uid}")

async def unban_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or not context.args:
        return
    db = load_db()
    uid = str(context.args[0])
    if uid in db["users"]:
        db["users"][uid]["blocked"] = False
        save_db(db)
        await update.message.reply_text(f"✅ فك حظر {uid}")

async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or not context.args:
        return
    db = load_db()
    msg = " ".join(context.args)
    sent = failed = 0
    for uid in db["users"]:
        try:
            await context.bot.send_message(int(uid), f"📢 *من الإدارة:*\n\n{msg}", parse_mode="Markdown")
            sent += 1
        except:
            failed += 1
    await update.message.reply_text(f"✅ {sent} | ❌ {failed}")

async def users_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    db = load_db()
    text = "👥 *المستخدمون:*\n\n"
    for uid, u in list(db["users"].items())[-20:]:
        v = "💎" if u.get("vip") else "🆓"
        text += f"{v} `{uid}` {u.get('name','?')} | {u.get('total_requests',0)}\n"
    await update.message.reply_text(text, parse_mode="Markdown")

async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    db = load_db()
    today = datetime.now().strftime("%Y-%m-%d")
    active = sum(1 for u in db["users"].values() if u.get("last_request_date") == today)
    await update.message.reply_text(
        f"📊 *إحصائيات:*\n\n"
        f"👥 {len(db['users'])} | 💎 {sum(1 for u in db['users'].values() if u.get('vip'))} VIP\n"
        f"🟢 {active} نشط اليوم | 📈 {db.get('total_requests',0)} طلب",
        parse_mode="Markdown"
    )

async def clearcache_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    save_cache({})
    await update.message.reply_text("✅ تم مسح الكاش!")

async def send_daily_report(context: ContextTypes.DEFAULT_TYPE):
    db = load_db()
    today = datetime.now().strftime("%Y-%m-%d")
    active = sum(1 for u in db["users"].values() if u.get("last_request_date") == today)
    try:
        await context.bot.send_message(ADMIN_ID,
            f"📊 *تقرير يومي - {today}*\n\n"
            f"👥 {len(db['users'])} مستخدم\n"
            f"🟢 {active} نشط اليوم\n"
            f"📈 {db.get('total_requests',0)} طلب إجمالي",
            parse_mode="Markdown")
    except:
        pass

# ======= Main =======
def main():
    keep_alive()
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()

    app.job_queue.run_daily(send_daily_report, time=datetime.strptime("08:00", "%H:%M").time())

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("vip", vip_command))
    app.add_handler(CommandHandler("unvip", unvip_command))
    app.add_handler(CommandHandler("ban", ban_command))
    app.add_handler(CommandHandler("unban", unban_command))
    app.add_handler(CommandHandler("broadcast", broadcast_command))
    app.add_handler(CommandHandler("users", users_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CommandHandler("clearcache", clearcache_command))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, analyze_match))

    logger.info("✅ البوت يعمل!")
    app.run_polling()

if __name__ == "__main__":
    main()

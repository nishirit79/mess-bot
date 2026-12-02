import os
import json
import sqlite3
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

# সার্ভার যে টাইমজোনেই চলুক (বেশিরভাগ ক্লাউড/ডকারে UTC), বট সবসময় বাংলাদেশ সময় (BDT, UTC+6)
# অনুযায়ী "আজকের তারিখ"/টাইমস্ট্যাম্প হিসাব করে — নাহলে রাত ১২টা থেকে ভোর ৬টার মধ্যে
# (UTC তে তখনো আগের দিন) এন্ট্রি/রিপোর্ট ভুল তারিখে চলে যেতো
BD_TZ = ZoneInfo("Asia/Dhaka")

def bd_now():
    return datetime.now(BD_TZ)
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand, KeyboardButton, ReplyKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, TypeHandler, filters, ContextTypes
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.units import inch
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.platypus import Image as RLImage
from PIL import Image as PILImage, ImageDraw, ImageFont
import io

# ============ বাংলা টেক্সট রেন্ডারিং (PDF রিপোর্টে সঠিক বাংলা লেখার জন্য) ============
# reportlab নিজে জটিল স্ক্রিপ্ট (বাংলা conjunct/matra reordering) শেপ করতে পারে না,
# তাই Pillow-এর raqm লেআউট ইঞ্জিন দিয়ে সঠিকভাবে শেপ করা টেক্সট ছবি হিসেবে PDF-এ বসানো হয়
_FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fonts')
_BN_REGULAR = os.path.join(_FONT_DIR, 'HindSiliguri-Regular.ttf')
_BN_BOLD = os.path.join(_FONT_DIR, 'HindSiliguri-Medium.ttf')
_BN_FONTS_OK = os.path.exists(_BN_REGULAR) and os.path.exists(_BN_BOLD)

if _BN_FONTS_OK:
    print(f"✅ বাংলা ফন্ট পাওয়া গেছে: {_FONT_DIR}")
else:
    print(f"⚠️⚠️⚠️ বাংলা ফন্ট পাওয়া যায়নি! পাথ চেক করা হয়েছে: {_FONT_DIR}")
    print(f"⚠️ PDF রিপোর্টে বাংলা টেক্সট বক্স/■ দেখাবে। fonts/HindSiliguri-Regular.ttf ও fonts/HindSiliguri-Medium.ttf রিপোতে আছে কিনা যাচাই করুন।")

def bn_text(text, size=11, bold=False, color=(0, 0, 0)):
    """বাংলা/মিশ্র টেক্সটকে সঠিকভাবে শেপ করে reportlab Image flowable হিসেবে রিটার্ন করে।"""
    if not text:
        text = " "
    if not _BN_FONTS_OK:
        # ফন্ট না পাওয়া গেলে সাধারণ Paragraph এ fallback
        styles = getSampleStyleSheet()
        st = ParagraphStyle('fallback', parent=styles['Normal'], fontSize=size,
                             fontName='Helvetica-Bold' if bold else 'Helvetica')
        return Paragraph(text, st)
    
    scale = 4
    px_size = size * scale
    font_path = _BN_BOLD if bold else _BN_REGULAR
    font = ImageFont.truetype(font_path, px_size, layout_engine=ImageFont.Layout.RAQM)
    
    tmp = PILImage.new("RGBA", (10, 10))
    tmp_draw = ImageDraw.Draw(tmp)
    bbox = tmp_draw.textbbox((0, 0), text, font=font)
    w = max(bbox[2] - bbox[0] + 8, 1)
    h = max(bbox[3] - bbox[1] + 8, 1)
    
    img = PILImage.new("RGBA", (w, h), (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)
    draw.text((-bbox[0] + 4, -bbox[1] + 4), text, font=font, fill=color + (255,))
    
    png_buf = io.BytesIO()
    img.save(png_buf, format="PNG")
    png_buf.seek(0)
    
    disp_h = size * 1.15
    disp_w = disp_h * (w / h)
    return RLImage(png_buf, width=disp_w, height=disp_h)

# ============ ডেটাবেস পাথ ============
DB_PATH = '/app/data/mess.db' if os.path.exists('/app/data') else 'mess.db'

# ============ ডেটাবেস ফাংশন ============
# হিসাবে ধরা হবে শুধু যাদের নাম এখনো মেসের সদস্য-তালিকায় (users) আছে —
# ছেড়ে যাওয়া সদস্য তালিকায় থাকে (তাই হিসাবে থাকে), এডমিন রিমুভ করলে তালিকা থেকে যায় (তাই হিসাব থেকে বাদ)
IN_USERS = "username IN (SELECT username FROM users WHERE mess_id = ?)"

def init_db():
    os.makedirs(os.path.dirname(DB_PATH) if '/' in DB_PATH else '.', exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    
    c.execute("PRAGMA table_info(mess_settings)")
    columns = [col[1] for col in c.fetchall()]
    
    if not columns:
        c.execute('''CREATE TABLE mess_settings (
            key TEXT PRIMARY KEY,
            value TEXT,
            start_date TEXT,
            end_date TEXT,
            month_name TEXT
        )''')
        columns = ['key', 'value', 'start_date', 'end_date', 'month_name']
    
    if 'start_date' not in columns:
        c.execute("ALTER TABLE mess_settings ADD COLUMN start_date TEXT")
    if 'end_date' not in columns:
        c.execute("ALTER TABLE mess_settings ADD COLUMN end_date TEXT")
    if 'month_name' not in columns:
        c.execute("ALTER TABLE mess_settings ADD COLUMN month_name TEXT")
    if 'mess_type' not in columns:
        c.execute("ALTER TABLE mess_settings ADD COLUMN mess_type TEXT")
    if 'default_mill_count' not in columns:
        c.execute("ALTER TABLE mess_settings ADD COLUMN default_mill_count REAL")
    if 'creator_user_id' not in columns:
        c.execute("ALTER TABLE mess_settings ADD COLUMN creator_user_id INTEGER")
    if 'type_ordinal' not in columns:
        c.execute("ALTER TABLE mess_settings ADD COLUMN type_ordinal INTEGER")
    if 'default_breakfast' not in columns:
        c.execute("ALTER TABLE mess_settings ADD COLUMN default_breakfast REAL")
    conn.commit()
    
    c.execute('''CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT,
        full_name TEXT,
        mess_id INTEGER,
        added_date TEXT
    )''')
    
    c.execute("PRAGMA table_info(users)")
    user_columns = [col[1] for col in c.fetchall()]
    if 'user_id' not in user_columns:
        c.execute("ALTER TABLE users ADD COLUMN user_id INTEGER")
    if 'left_date' not in user_columns:
        # মেস ছেড়ে যাওয়ার তারিখ (NULL = সক্রিয় সদস্য)
        c.execute("ALTER TABLE users ADD COLUMN left_date TEXT")
    if 'ended_date' not in user_columns:
        # "মেস শেষ" করার তারিখ — মেসে থাকে, কিন্তু তার নামে নতুন কিছু যোগ হয় না
        c.execute("ALTER TABLE users ADD COLUMN ended_date TEXT")
    if 'ended_by' not in user_columns:
        # 'self' = সদস্য নিজে শেষ করেছে (রিনিউতে সাথে যাবে), 'admin' = এডমিন শেষ করেছে (রিনিউতে যাবে না)
        c.execute("ALTER TABLE users ADD COLUMN ended_by TEXT")
    
    c.execute('''CREATE TABLE IF NOT EXISTS deposits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT,
        amount REAL,
        date TEXT,
        note TEXT,
        mess_id INTEGER
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS expenses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        description TEXT,
        amount REAL,
        date TEXT,
        added_by TEXT,
        mess_id INTEGER
    )''')
    
    c.execute("PRAGMA table_info(admins)")
    admin_columns = [col[1] for col in c.fetchall()]
    if admin_columns and 'mess_id' not in admin_columns:
        # আগের (গ্লোবাল) এডমিন টেবিল থেকে নতুন per-mess গঠনে মাইগ্রেট
        c.execute("ALTER TABLE admins RENAME TO admins_old")
        c.execute('''CREATE TABLE admins (
            user_id INTEGER,
            mess_id INTEGER,
            username TEXT,
            added_date TEXT,
            PRIMARY KEY (user_id, mess_id)
        )''')
        c.execute("DROP TABLE admins_old")
    else:
        c.execute('''CREATE TABLE IF NOT EXISTS admins (
            user_id INTEGER,
            mess_id INTEGER,
            username TEXT,
            added_date TEXT,
            PRIMARY KEY (user_id, mess_id)
        )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS user_state (
        user_id INTEGER PRIMARY KEY,
        current_mess_id INTEGER
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS mills (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        mess_id INTEGER NOT NULL,
        username TEXT NOT NULL,
        mill_date TEXT NOT NULL,
        mill_count REAL NOT NULL DEFAULT 1,
        UNIQUE(mess_id, username, mill_date)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS meal_presets (
        mess_id INTEGER NOT NULL,
        username TEXT NOT NULL,
        breakfast REAL NOT NULL DEFAULT 1,
        lunch REAL NOT NULL DEFAULT 1,
        dinner REAL NOT NULL DEFAULT 1,
        PRIMARY KEY (mess_id, username)
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS debt_entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        mess_id INTEGER NOT NULL,
        person_name TEXT NOT NULL,
        entry_date TEXT NOT NULL,
        direction TEXT NOT NULL,
        amount REAL NOT NULL,
        note TEXT,
        created_by INTEGER,
        created_at TEXT
    )''')
    conn.commit()
    
    # পুরনো মেস (creator_user_id/type_ordinal ছাড়া) একবারই ব্যাকফিল করা হয়
    c.execute("SELECT key FROM mess_settings WHERE key LIKE 'mess_%_info' AND (creator_user_id IS NULL OR type_ordinal IS NULL)")
    legacy_keys = [r[0] for r in c.fetchall()]
    if legacy_keys:
        for key in legacy_keys:
            mess_id_legacy = int(key.split('_')[1])
            c.execute("SELECT user_id FROM admins WHERE mess_id = ? ORDER BY user_id LIMIT 1", (mess_id_legacy,))
            admin_row = c.fetchone()
            creator = admin_row[0] if admin_row else 0
            c.execute("UPDATE mess_settings SET creator_user_id = COALESCE(creator_user_id, ?) WHERE key = ?", (creator, key))
        conn.commit()
        
        c.execute("""SELECT key, creator_user_id, mess_type FROM mess_settings
                     WHERE key LIKE 'mess_%_info'
                     ORDER BY CAST(SUBSTR(key, 6, LENGTH(key)-10) AS INTEGER)""")
        all_rows = c.fetchall()
        counters = {}
        for key, creator, mtype in all_rows:
            mtype = mtype or 'simple'
            counters[(creator, mtype)] = counters.get((creator, mtype), 0) + 1
            c.execute("UPDATE mess_settings SET type_ordinal = COALESCE(type_ordinal, ?) WHERE key = ?", (counters[(creator, mtype)], key))
        conn.commit()
    
    conn.close()

def get_setting(key):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT value FROM mess_settings WHERE key = ?", (key,))
    result = c.fetchone()
    conn.close()
    return result[0] if result else None

def set_setting(key, value):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO mess_settings (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()

def get_current_mess_id(user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT current_mess_id FROM user_state WHERE user_id = ?", (user_id,))
    result = c.fetchone()
    conn.close()
    return result[0] if result else None

def set_current_mess_id(user_id, mess_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO user_state (user_id, current_mess_id) VALUES (?, ?)", (user_id, mess_id))
    conn.commit()
    conn.close()

def get_mess_info(mess_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    try:
        c.execute("SELECT start_date, end_date, month_name, mess_type, default_mill_count, creator_user_id, type_ordinal, default_breakfast FROM mess_settings WHERE key = ?", (f'mess_{mess_id}_info',))
        result = c.fetchone()
        conn.close()
        if result:
            return {
                'start_date': result[0] or 'অজানা',
                'end_date': result[1] or 'চলমান',
                'month_name': result[2] or 'অজানা',
                'mess_type': result[3] or 'simple',
                'default_mill_count': result[4] if result[4] is not None else 1.0,
                'creator_user_id': result[5],
                'type_ordinal': result[6],
                'default_breakfast': result[7] if result[7] is not None else 1.0
            }
        return None
    except:
        conn.close()
        return None

def save_mess_info(mess_id, start_date, end_date, month_name, mess_type='simple', default_mill_count=1.0, creator_user_id=None, type_ordinal=None, default_breakfast=1.0):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""INSERT OR REPLACE INTO mess_settings
                 (key, value, start_date, end_date, month_name, mess_type, default_mill_count, creator_user_id, type_ordinal, default_breakfast)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
              (f'mess_{mess_id}_info', f'{start_date}|{end_date}|{month_name}', start_date, end_date, month_name,
               mess_type, default_mill_count, creator_user_id, type_ordinal, default_breakfast))
    conn.commit()
    conn.close()

def get_next_type_ordinal(creator_user_id, mess_type):
    """এই ইউজার এর আগে যে কয়টা এই ধরনের (type) মেস শুরু করেছে, তার পরের নম্বর"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM mess_settings WHERE key LIKE 'mess_%_info' AND creator_user_id = ? AND mess_type = ?",
              (creator_user_id, mess_type))
    count = c.fetchone()[0]
    conn.close()
    return count + 1

MESS_TYPE_SHORT = {'simple': 'Normal', 'student': 'Student', 'personal': 'Personal', 'debt': 'ধার-দেনা'}
MESS_TYPE_SORT_ORDER = {'simple': 0, 'student': 1, 'personal': 2, 'debt': 3}

def mess_display_label(mess_info):
    """ইউজারকে দেখানোর জন্য - যেমন 'Student মেস #1' - যাতে প্রতিটা ইউজার নিজের মতো ১ থেকে শুরু করা মেস নম্বর দেখে"""
    mess_type = mess_info.get('mess_type', 'simple') if mess_info else 'simple'
    ordinal = mess_info.get('type_ordinal') if mess_info else None
    short = MESS_TYPE_SHORT.get(mess_type, mess_type)
    if ordinal:
        return f"{short} মেস #{ordinal}"
    return f"{short} মেস"

def sort_messes_grouped_by_type(messes):
    """তালিকায় Normal-এর সব মেস আগে, তারপর Student, তারপর Personal - প্রতি গ্রুপে সাম্প্রতিকটা আগে"""
    return sorted(
        messes,
        key=lambda m: (MESS_TYPE_SORT_ORDER.get(m.get('mess_type', 'simple'), 99), -(m.get('type_ordinal') or 0))
    )

def get_all_messes():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT key, start_date, end_date, month_name, mess_type, type_ordinal FROM mess_settings WHERE key LIKE 'mess_%_info'")
    results = c.fetchall()
    conn.close()
    
    messes = []
    for key, start_date, end_date, month_name, mess_type, type_ordinal in results:
        mess_id = key.split('_')[1]
        messes.append({
            'id': int(mess_id),
            'start_date': start_date or 'অজানা',
            'end_date': end_date or 'চলমান',
            'month_name': month_name or 'অজানা',
            'mess_type': mess_type or 'simple',
            'type_ordinal': type_ordinal
        })
    return sorted(messes, key=lambda x: x['id'], reverse=True)

def get_user_messes(user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT DISTINCT mess_id FROM admins WHERE user_id = ?
                 UNION
                 SELECT DISTINCT mess_id FROM users WHERE user_id = ? AND left_date IS NULL""", (user_id, user_id))
    mess_ids = [row[0] for row in c.fetchall()]
    conn.close()
    
    messes = []
    for mid in mess_ids:
        info = get_mess_info(mid)
        if info:
            info['id'] = mid
            messes.append(info)
    return sorted(messes, key=lambda x: x['id'], reverse=True)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT username, full_name FROM users WHERE mess_id = ?", (mess_id,))
    users = c.fetchall()
    conn.close()
    return users

def get_users(mess_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT username, full_name FROM users WHERE mess_id = ?", (mess_id,))
    users = c.fetchall()
    conn.close()
    return users

def get_users_full(mess_id):
    """(username, full_name, user_id) - মেস থেকে মেসে ইউজার কপি করার জন্য"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT username, full_name, user_id FROM users WHERE mess_id = ?", (mess_id,))
    users = c.fetchall()
    conn.close()
    return users

def get_users_with_ids(mess_id):
    """(username, user_id) - শুধু যাদের telegram user_id লিংক করা আছে (তাদেরই DM পাঠানো সম্ভব)"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT username, user_id FROM users WHERE mess_id = ? AND user_id IS NOT NULL AND left_date IS NULL", (mess_id,))
    users = c.fetchall()
    conn.close()
    return users

def add_user(username, mess_id, full_name=None, user_id=None):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    try:
        c.execute("SELECT left_date, ended_date FROM users WHERE username = ? AND mess_id = ?", (username, mess_id))
        existing = c.fetchone()
        if existing:
            if existing[0] is None and existing[1] is None:
                return False  # আগে থেকেই সক্রিয় সদস্য
            # মেস ছেড়ে যাওয়া/শেষ করা সদস্যকে আবার যোগ করলে আগের হিসাবসহ সক্রিয় হয়ে যায়
            c.execute("""UPDATE users SET left_date = NULL, ended_date = NULL, ended_by = NULL,
                         user_id = COALESCE(?, user_id) WHERE username = ? AND mess_id = ?""",
                      (user_id, username, mess_id))
            conn.commit()
            return True
        c.execute("INSERT INTO users (username, full_name, mess_id, added_date, user_id) VALUES (?, ?, ?, ?, ?)", 
                 (username, full_name or username, mess_id, bd_now().strftime("%Y-%m-%d %H:%M"), user_id))
        conn.commit()
        return True
    except:
        return False
    finally:
        conn.close()

def link_user_id(username, user_id):
    # কোনো এডমিন @username দিয়ে যোগ করা ইউজার এখন প্রথমবার /start দিলে
    # তার আসল টেলিগ্রাম আইডি users টেবিলে যুক্ত করে দেয়
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    # টেলিগ্রাম ইউজারনেম case-insensitive, তাই বড়/ছোট হাতের অক্ষরের পার্থক্য উপেক্ষা করা হয়
    c.execute("UPDATE users SET user_id = ? WHERE username = ? COLLATE NOCASE AND user_id IS NULL", (user_id, username))
    conn.commit()
    conn.close()

def add_debt_entry(mess_id, person_name, direction, amount, note=None, created_by=None, entry_date=None):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""INSERT INTO debt_entries (mess_id, person_name, entry_date, direction, amount, note, created_by, created_at)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
              (mess_id, person_name, entry_date or bd_now().strftime("%Y-%m-%d"), direction, amount, note, created_by,
               bd_now().strftime("%Y-%m-%d %H:%M")))
    conn.commit()
    entry_id = c.lastrowid
    conn.close()
    return entry_id

def get_debt_persons(mess_id):
    """এই মেসের সব ব্যক্তি, তাদের নেট ব্যালেন্স সহ (০ ব্যালেন্সও দেখানো হয়, ডিলিটের অপশনের জন্য)"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT person_name,
                 SUM(CASE WHEN direction = 'increase' THEN amount ELSE -amount END) AS balance
                 FROM debt_entries WHERE mess_id = ?
                 GROUP BY person_name ORDER BY person_name COLLATE NOCASE""", (mess_id,))
    rows = c.fetchall()
    conn.close()
    return [{'name': name, 'balance': balance or 0.0} for name, balance in rows]

def get_debt_balance(mess_id, person_name):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT SUM(CASE WHEN direction = 'increase' THEN amount ELSE -amount END)
                 FROM debt_entries WHERE mess_id = ? AND person_name = ?""", (mess_id, person_name))
    row = c.fetchone()
    conn.close()
    return (row[0] or 0.0) if row else 0.0

def get_debt_entries(mess_id, person_name):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT id, entry_date, direction, amount, note FROM debt_entries
                 WHERE mess_id = ? AND person_name = ? ORDER BY entry_date, id""", (mess_id, person_name))
    rows = c.fetchall()
    conn.close()
    return rows

def get_debt_entry(entry_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT id, mess_id, person_name, entry_date, direction, amount, note FROM debt_entries WHERE id = ?", (entry_id,))
    row = c.fetchone()
    conn.close()
    if not row:
        return None
    keys = ['id', 'mess_id', 'person_name', 'entry_date', 'direction', 'amount', 'note']
    return dict(zip(keys, row))

def update_debt_entry(entry_id, direction=None, amount=None, note=None, entry_date=None):
    entry = get_debt_entry(entry_id)
    if not entry:
        return False
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""UPDATE debt_entries SET direction = ?, amount = ?, note = ?, entry_date = ? WHERE id = ?""",
              (direction if direction is not None else entry['direction'],
               amount if amount is not None else entry['amount'],
               note if note is not None else entry['note'],
               entry_date if entry_date is not None else entry['entry_date'],
               entry_id))
    conn.commit()
    conn.close()
    return True

def delete_debt_entry(entry_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("DELETE FROM debt_entries WHERE id = ?", (entry_id,))
    conn.commit()
    conn.close()

def delete_debt_person(mess_id, person_name):
    """শুধু ব্যালেন্স একদম ০ হলেই ডিলিট করে, নাহলে False রিটার্ন করে"""
    balance = get_debt_balance(mess_id, person_name)
    if round(balance, 2) != 0:
        return False
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("DELETE FROM debt_entries WHERE mess_id = ? AND person_name = ?", (mess_id, person_name))
    conn.commit()
    conn.close()
    return True

def remove_user(username, mess_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("DELETE FROM users WHERE username = ? AND mess_id = ?", (username, mess_id))
    conn.commit()
    conn.close()

def get_left_usernames(mess_id):
    """যারা মেস ছেড়ে গেছে কিন্তু হিসাবে আছে"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT username FROM users WHERE mess_id = ? AND left_date IS NOT NULL", (mess_id,))
    names = {row[0] for row in c.fetchall()}
    conn.close()
    return names

def get_active_users(mess_id):
    """(username, full_name) — যাদের নামে নতুন জমা/মিল যোগ করা যাবে: ছেড়ে যাওয়া বা মেস শেষ করা সদস্য বাদে।
    হিসাব (সারাংশ/ভাগ/PDF) এর জন্য get_users() ব্যবহার হয়, যেখানে এরা থাকে"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT username, full_name FROM users WHERE mess_id = ? AND left_date IS NULL AND ended_date IS NULL", (mess_id,))
    users = c.fetchall()
    conn.close()
    return users

def get_ended_usernames(mess_id):
    """{username: 'self'|'admin'} — যারা 'মেস শেষ' করেছে কিন্তু এখনো মেসে আছে"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT username, ended_by FROM users WHERE mess_id = ? AND ended_date IS NOT NULL AND left_date IS NULL", (mess_id,))
    data = {row[0]: row[1] for row in c.fetchall()}
    conn.close()
    return data

def end_member(mess_id, username, by):
    """সদস্যের 'মেস শেষ': সে মেসে থাকে ও হিসাবে থাকে, কিন্তু নতুন কিছু তার নামে যোগ হয় না।
    by='self' হলে রিনিউতে সাথে যায়; by='admin' হলে চলমান হিসাবের পরে আর কোনো হিসাবে যায় না।
    সফল হলে True; এডমিন/অজানা/ইতিমধ্যে শেষ/ছেড়ে যাওয়া সদস্য হলে False"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT user_id FROM users WHERE username = ? AND mess_id = ? AND left_date IS NULL AND ended_date IS NULL",
              (username, mess_id))
    row = c.fetchone()
    if not row:
        conn.close()
        return False
    if row[0] is not None and is_admin(row[0], mess_id):
        conn.close()
        return False
    c.execute("UPDATE users SET ended_date = ?, ended_by = ? WHERE username = ? AND mess_id = ?",
              (bd_now().strftime("%Y-%m-%d"), by, username, mess_id))
    conn.commit()
    conn.close()
    return True

def get_member_username(user_id, mess_id):
    """সক্রিয় সদস্যের username (না থাকলে None)"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT username FROM users WHERE user_id = ? AND mess_id = ? AND left_date IS NULL", (user_id, mess_id))
    row = c.fetchone()
    conn.close()
    return row[0] if row else None

def leave_mess_member(user_id, mess_id):
    """সদস্য মেস ছাড়ে: সে আর মেস দেখতে/আপডেট পেতে পারে না, কিন্তু আগের জমা-মিল ও ভাগাভাগির হিসাবে থেকে যায়।
    সফল হলে username ফেরত দেয়; এডমিন বা সক্রিয় সদস্য না হলে None"""
    if is_admin(user_id, mess_id):
        return None
    username = get_member_username(user_id, mess_id)
    if not username:
        return None
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("UPDATE users SET left_date = ? WHERE user_id = ? AND mess_id = ? AND left_date IS NULL",
              (bd_now().strftime("%Y-%m-%d"), user_id, mess_id))
    c.execute("UPDATE user_state SET current_mess_id = NULL WHERE user_id = ? AND current_mess_id = ?", (user_id, mess_id))
    conn.commit()
    conn.close()
    return username

# ============ এডমিন ফাংশন (per-mess) ============
def is_admin(user_id, mess_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT 1 FROM admins WHERE user_id = ? AND mess_id = ?", (user_id, mess_id))
    result = c.fetchone()
    conn.close()
    return result is not None

def has_any_admin(mess_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM admins WHERE mess_id = ?", (mess_id,))
    count = c.fetchone()[0]
    conn.close()
    return count > 0

def add_admin(user_id, mess_id, username=None):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    try:
        c.execute("INSERT OR REPLACE INTO admins (user_id, mess_id, username, added_date) VALUES (?, ?, ?, ?)",
                  (user_id, mess_id, username, bd_now().strftime("%Y-%m-%d %H:%M")))
        conn.commit()
        return True
    except:
        return False
    finally:
        conn.close()

def remove_admin(user_id, mess_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("DELETE FROM admins WHERE user_id = ? AND mess_id = ?", (user_id, mess_id))
    conn.commit()
    conn.close()

def get_admins(mess_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT user_id, username FROM admins WHERE mess_id = ?", (mess_id,))
    result = c.fetchall()
    conn.close()
    return result

def is_member_or_admin(user_id, mess_id):
    if is_admin(user_id, mess_id):
        return True
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT 1 FROM users WHERE user_id = ? AND mess_id = ? AND left_date IS NULL", (user_id, mess_id))
    result = c.fetchone()
    conn.close()
    return result is not None

# ============ নাইটলি ডাইজেস্ট সেটিং (per-mess) ============
def is_digest_enabled(mess_id):
    """রাত ১১টার অটো ডাইজেস্ট এই মেসে চালু আছে কিনা (ডিফল্ট: চালু)"""
    return get_setting(f'digest_enabled_{mess_id}') != '0'

def set_digest_enabled(mess_id, enabled):
    set_setting(f'digest_enabled_{mess_id}', '1' if enabled else '0')

def mark_digest_dirty(mess_id):
    """নতুন জমা/খরচ যোগ হলে চিহ্ন রাখে, যাতে রাতের ডাইজেস্ট পাঠানো হয়
    (তারিখ পিছিয়ে দেওয়া এন্ট্রিও ধরা পড়ে, কারণ এন্ট্রি যোগ করার ঘটনাটাই ট্র্যাক হয়)"""
    set_setting(f'digest_dirty_{mess_id}', '1')

def pop_digest_dirty(mess_id):
    """চিহ্ন আছে কিনা ফেরত দেয় এবং চিহ্নটা মুছে দেয়"""
    was_dirty = get_setting(f'digest_dirty_{mess_id}') == '1'
    if was_dirty:
        set_setting(f'digest_dirty_{mess_id}', '0')
    return was_dirty

def is_user_digest_on(mess_id, user_id):
    """এই সদস্য নিজের জন্য রাতের আপডেট চালু রেখেছে কিনা (ডিফল্ট: চালু)"""
    return get_setting(f'digest_user_off_{mess_id}_{user_id}') != '1'

def set_user_digest(mess_id, user_id, enabled):
    set_setting(f'digest_user_off_{mess_id}_{user_id}', '0' if enabled else '1')

def add_deposit(username, amount, mess_id, note=""):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    date = bd_now().strftime("%Y-%m-%d %H:%M")
    c.execute("INSERT INTO deposits (username, amount, date, note, mess_id) VALUES (?, ?, ?, ?, ?)",
             (username, amount, date, note, mess_id))
    conn.commit()
    conn.close()
    mark_digest_dirty(mess_id)

def add_expense(description, amount, mess_id, added_by="System", date=None):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    if date is None:
        date = bd_now().strftime("%Y-%m-%d %H:%M")
    c.execute("INSERT INTO expenses (description, amount, date, added_by, mess_id) VALUES (?, ?, ?, ?, ?)", 
             (description, amount, date, added_by, mess_id))
    conn.commit()
    conn.close()
    mark_digest_dirty(mess_id)

def get_total_deposits(mess_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT SUM(amount) FROM deposits WHERE mess_id = ? AND " + IN_USERS, (mess_id, mess_id))
    total = c.fetchone()[0] or 0
    conn.close()
    return total

def get_total_expenses(mess_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT SUM(amount) FROM expenses WHERE mess_id = ?", (mess_id,))
    total = c.fetchone()[0] or 0
    conn.close()
    return total

def get_balance(mess_id):
    return get_total_deposits(mess_id) - get_total_expenses(mess_id)

def get_user_deposits(username, mess_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT SUM(amount) FROM deposits WHERE username = ? AND mess_id = ?", (username, mess_id))
    total = c.fetchone()[0] or 0
    conn.close()
    return total

def get_user_deposits_with_date(username, mess_id, start_date, end_date):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT SUM(amount) FROM deposits 
                 WHERE username = ? AND mess_id = ? 
                 AND date BETWEEN ? AND ?""", 
              (username, mess_id, start_date, end_date))
    total = c.fetchone()[0] or 0
    conn.close()
    return total

def get_expenses_with_date(mess_id, start_date, end_date):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT description, amount, date, added_by FROM expenses 
                 WHERE mess_id = ? AND date BETWEEN ? AND ?
                 ORDER BY date""", 
              (mess_id, start_date, end_date))
    data = c.fetchall()
    conn.close()
    return data

def get_deposits_with_date(mess_id, start_date, end_date):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT username, amount, date, note FROM deposits
                 WHERE mess_id = ? AND date BETWEEN ? AND ? AND """ + IN_USERS + """
                 ORDER BY date""",
              (mess_id, start_date, end_date, mess_id))
    data = c.fetchall()
    conn.close()
    return data

def get_recent_deposits(mess_id, limit=10):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT username, amount, date, note FROM deposits WHERE mess_id = ? AND " + IN_USERS + " ORDER BY date DESC LIMIT ?",
             (mess_id, mess_id, limit))
    data = c.fetchall()
    conn.close()
    return data

def get_recent_expenses(mess_id, limit=10):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT description, amount, date, added_by FROM expenses WHERE mess_id = ? ORDER BY date DESC LIMIT ?",
             (mess_id, limit))
    data = c.fetchall()
    conn.close()
    return data

def get_all_deposits_asc(mess_id):
    """মেস শুরু থেকে এখন পর্যন্ত সব ডিপোজিট, পুরনো থেকে নতুন (তারিখ অনুযায়ী ক্রমানুসারে)"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT username, amount, date, note FROM deposits WHERE mess_id = ? AND " + IN_USERS + " ORDER BY date ASC", (mess_id, mess_id))
    data = c.fetchall()
    conn.close()
    return data

def get_all_expenses_asc(mess_id):
    """মেস শুরু থেকে এখন পর্যন্ত সব খরচ, পুরনো থেকে নতুন (তারিখ অনুযায়ী ক্রমানুসারে)"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT description, amount, date, added_by FROM expenses WHERE mess_id = ? ORDER BY date ASC", (mess_id,))
    data = c.fetchall()
    conn.close()
    return data

# ============ মিল (Student Mess) সংক্রান্ত ফাংশন ============
def set_mill(mess_id, username, mill_date, mill_count):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""INSERT INTO mills (mess_id, username, mill_date, mill_count)
                 VALUES (?, ?, ?, ?)
                 ON CONFLICT(mess_id, username, mill_date)
                 DO UPDATE SET mill_count = excluded.mill_count""",
              (mess_id, username, mill_date, mill_count))
    conn.commit()
    conn.close()

def bulk_set_mills_for_date(mess_id, mill_date, usernames, defaults, exceptions=None):
    """defaults: either a single number (same for everyone) or a dict {username: count}
    (from meal presets). exceptions: dict {username: count} that override defaults for that date."""
    exceptions = exceptions or {}
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    for username in usernames:
        if username in exceptions:
            count = exceptions[username]
        elif isinstance(defaults, dict):
            count = defaults.get(username, 1.0)
        else:
            count = defaults
        c.execute("""INSERT INTO mills (mess_id, username, mill_date, mill_count)
                     VALUES (?, ?, ?, ?)
                     ON CONFLICT(mess_id, username, mill_date)
                     DO UPDATE SET mill_count = excluded.mill_count""",
                  (mess_id, username, mill_date, count))
    conn.commit()
    conn.close()

def get_mills_with_date(mess_id, start_date, end_date):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT username, mill_date, mill_count FROM mills
                 WHERE mess_id = ? AND mill_date >= ? AND mill_date <= ? AND """ + IN_USERS + """
                 ORDER BY mill_date""", (mess_id, start_date, end_date, mess_id))
    data = c.fetchall()
    conn.close()
    return data

def get_user_mill_total(mess_id, username, start_date, end_date):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT COALESCE(SUM(mill_count), 0) FROM mills
                 WHERE mess_id = ? AND username = ? AND mill_date >= ? AND mill_date <= ?""",
              (mess_id, username, start_date, end_date))
    total = c.fetchone()[0]
    conn.close()
    return total

def get_total_mills(mess_id, start_date, end_date):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT COALESCE(SUM(mill_count), 0) FROM mills
                 WHERE mess_id = ? AND mill_date >= ? AND mill_date <= ? AND """ + IN_USERS,
              (mess_id, start_date, end_date, mess_id))
    total = c.fetchone()[0]
    conn.close()
    return total

def get_mill_dates_entered(mess_id):
    """যেসব তারিখে ইতিমধ্যে মিল এন্ট্রি করা হয়েছে (ডুপ্লিকেট এন্ট্রি সতর্কতার জন্য)"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT DISTINCT mill_date FROM mills WHERE mess_id = ?", (mess_id,))
    dates = {row[0] for row in c.fetchall()}
    conn.close()
    return dates

def get_daily_mill_totals(mess_id, start_date, end_date):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT mill_date, SUM(mill_count) FROM mills
                 WHERE mess_id = ? AND mill_date >= ? AND mill_date <= ? AND """ + IN_USERS + """
                 GROUP BY mill_date ORDER BY mill_date""", (mess_id, start_date, end_date, mess_id))
    data = {row[0]: row[1] for row in c.fetchall()}
    conn.close()
    return data

# ============ প্রতিদিনের মিল প্রিসেট (সকাল/দুপুর/রাত) ============
def get_meal_preset(mess_id, username):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT breakfast, lunch, dinner FROM meal_presets WHERE mess_id = ? AND username = ?", (mess_id, username))
    result = c.fetchone()
    conn.close()
    if result:
        return {'breakfast': result[0], 'lunch': result[1], 'dinner': result[2]}
    # কেউ নিজে প্রিসেট সেট না করলে, মেস তৈরির সময় বেছে নেওয়া সকালের কনভেনশন (১/২ বা ১) ডিফল্ট হিসেবে ধরা হয়
    mess_info = get_mess_info(mess_id)
    default_bf = mess_info.get('default_breakfast', 1.0) if mess_info else 1.0
    return {'breakfast': default_bf, 'lunch': 1.0, 'dinner': 1.0}

def set_meal_preset(mess_id, username, breakfast, lunch, dinner):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""INSERT INTO meal_presets (mess_id, username, breakfast, lunch, dinner)
                 VALUES (?, ?, ?, ?, ?)
                 ON CONFLICT(mess_id, username)
                 DO UPDATE SET breakfast = excluded.breakfast, lunch = excluded.lunch, dinner = excluded.dinner""",
              (mess_id, username, breakfast, lunch, dinner))
    conn.commit()
    conn.close()

def get_preset_total(mess_id, username):
    p = get_meal_preset(mess_id, username)
    return p['breakfast'] + p['lunch'] + p['dinner']

def get_daily_default_mills(mess_id, usernames):
    """প্রতিটা ইউজারের নিজস্ব সকাল+দুপুর+রাত প্রিসেট অনুযায়ী দৈনিক ডিফল্ট মিল সংখ্যা"""
    return {u: get_preset_total(mess_id, u) for u in usernames}

def auto_fill_missing_mills_for_date(mess_id, mill_date):
    """যাদের জন্য এখনো এই তারিখে কোনো মিল এন্ট্রি হয়নি (admin ম্যানুয়াল দেয়নি), তাদের জন্য
    প্রিসেট অনুযায়ী অটো-ফিল করে। যাদের ইতিমধ্যে এন্ট্রি আছে (admin এর ব্যতিক্রম সহ) তা বদলায় না।"""
    usernames = [u for u, _ in get_active_users(mess_id)]
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    filled = []
    for username in usernames:
        preset_total = get_preset_total(mess_id, username)
        c.execute("""INSERT OR IGNORE INTO mills (mess_id, username, mill_date, mill_count) VALUES (?, ?, ?, ?)""",
                  (mess_id, username, mill_date, preset_total))
        if c.rowcount > 0:
            filled.append((username, preset_total))
    conn.commit()
    conn.close()
    return filled

def get_next_mess_id():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT MAX(CAST(SUBSTR(key, 6, LENGTH(key)-10) AS INTEGER)) FROM mess_settings WHERE key LIKE 'mess_%_info'")
    result = c.fetchone()[0]
    conn.close()
    return (result or 0) + 1

def renumber_type_ordinals(creator_user_id, mess_type):
    """এই ইউজারের এই ধরনের মেসগুলোকে তৈরির ক্রম অনুযায়ী আবার ১,২,৩... নম্বর দেয়
    (মাঝখানের কোনোটা ডিলিট হলে পরেরগুলো এগিয়ে আসে, যেমন ২,৩ ডিলিট হলে ৪ নং হয়ে যায় ২ নং)"""
    if creator_user_id is None:
        return
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT key FROM mess_settings WHERE key LIKE 'mess_%_info'
                 AND creator_user_id = ? AND mess_type = ?
                 ORDER BY CAST(SUBSTR(key, 6, LENGTH(key)-10) AS INTEGER)""",
              (creator_user_id, mess_type))
    keys = [r[0] for r in c.fetchall()]
    for idx, key in enumerate(keys, start=1):
        c.execute("UPDATE mess_settings SET type_ordinal = ? WHERE key = ?", (idx, key))
    conn.commit()
    conn.close()

def delete_mess(mess_id):
    """মেস এবং তার সব ডেটা (সদস্য/এডমিন/ডিপোজিট/খরচ/মিল/প্রিসেট/ধার-দেনা) স্থায়ীভাবে মুছে দেয়,
    তারপর একই ইউজারের একই ধরনের বাকি মেসগুলোর নম্বর আবার ক্রমানুসারে সাজিয়ে দেয়"""
    info = get_mess_info(mess_id)
    if not info:
        return False
    creator_user_id = info.get('creator_user_id')
    mess_type = info.get('mess_type', 'simple')
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("DELETE FROM mess_settings WHERE key = ?", (f'mess_{mess_id}_info',))
    c.execute("DELETE FROM mess_settings WHERE key IN (?, ?)", (f'digest_enabled_{mess_id}', f'digest_dirty_{mess_id}'))
    off_prefix = f'digest_user_off_{mess_id}_'
    c.execute("DELETE FROM mess_settings WHERE substr(key, 1, ?) = ?", (len(off_prefix), off_prefix))
    c.execute("DELETE FROM admins WHERE mess_id = ?", (mess_id,))
    c.execute("DELETE FROM users WHERE mess_id = ?", (mess_id,))
    c.execute("DELETE FROM deposits WHERE mess_id = ?", (mess_id,))
    c.execute("DELETE FROM expenses WHERE mess_id = ?", (mess_id,))
    c.execute("DELETE FROM mills WHERE mess_id = ?", (mess_id,))
    c.execute("DELETE FROM meal_presets WHERE mess_id = ?", (mess_id,))
    c.execute("DELETE FROM debt_entries WHERE mess_id = ?", (mess_id,))
    c.execute("UPDATE user_state SET current_mess_id = NULL WHERE current_mess_id = ?", (mess_id,))
    conn.commit()
    conn.close()
    renumber_type_ordinals(creator_user_id, mess_type)
    return True

def is_mess_completed(mess_id):
    info = get_mess_info(mess_id)
    if info and info['end_date'] != 'চলমান':
        return True
    return False

def complete_mess(mess_id, end_date):
    info = get_mess_info(mess_id)
    if info:
        save_mess_info(mess_id, info['start_date'], end_date, info['month_name'],
                        mess_type=info.get('mess_type', 'simple'),
                        default_mill_count=info.get('default_mill_count', 1.0),
                        creator_user_id=info.get('creator_user_id'),
                        type_ordinal=info.get('type_ordinal'),
                        default_breakfast=info.get('default_breakfast', 1.0))

def generate_pdf_report(mess_id):
    mess_info = get_mess_info(mess_id)
    users = get_users(mess_id)
    mess_type = mess_info.get('mess_type', 'simple')
    
    start_date = mess_info['start_date']
    end_date = mess_info['end_date'] if mess_info['end_date'] != 'চলমান' else bd_now().strftime("%Y-%m-%d")

    # মেসের start_date/end_date দিয়ে বাঁধা রেঞ্জ ব্যবহার করা হয় না — কারণ /addexpense বা /deposit এ
    # ইচ্ছামতো কাস্টম তারিখ (এমনকি start_date-এর আগের তারিখও) দেওয়া যায়। সেই এন্ট্রিগুলো যেন PDF-এ
    # বাদ না পড়ে (আর তাই লাইভ /summary এর সাথে PDF-এর টাকার হিসাব না মিলে যায়), তাই এখানে পুরো
    # রেঞ্জ ব্যবহার হচ্ছে — এই মেসের (mess_id) সব ডিপোজিট/খরচ, তারিখ যাই হোক না কেন
    query_start = "0001-01-01 00:00"
    query_end = "9999-12-31 23:59"

    deposits = get_deposits_with_date(mess_id, query_start, query_end)
    expenses = get_expenses_with_date(mess_id, query_start, query_end)
    
    total_dep = sum(d[1] for d in deposits)
    total_exp = sum(e[1] for e in expenses)
    balance = total_dep - total_exp
    
    buffer = io.BytesIO()
    
    # PDF ডকুমেন্ট তৈরি
    doc = SimpleDocTemplate(
        buffer, 
        pagesize=A4, 
        rightMargin=50, 
        leftMargin=50, 
        topMargin=50, 
        bottomMargin=50
    )
    
    story = []
    
    # টাইটেল
    story.append(bn_text("মেসের ফাইনাল রিপোর্ট", size=20, bold=True, color=(26, 42, 108)))
    story.append(Spacer(1, 14))
    
    # মেস ইনফো
    story.append(bn_text(f"মেস নম্বর: {mess_display_label(mess_info)}", size=12))
    story.append(Spacer(1, 4))
    story.append(bn_text(f"মাস: {mess_info['month_name']}", size=12))
    story.append(Spacer(1, 4))
    story.append(bn_text(f"সময়কাল: {start_date} থেকে {end_date}", size=12))
    story.append(Spacer(1, 4))
    story.append(bn_text(f"জেনারেট: {bd_now().strftime('%Y-%m-%d %H:%M')}", size=12))
    story.append(Spacer(1, 20))
    
    # ইউজার ডিপোজিট টেবিল
    story.append(bn_text("ইউজার ভিত্তিক ডিপোজিট", size=13, bold=True))
    story.append(Spacer(1, 10))
    
    user_data = [[bn_text("ইউজারনেম", size=11, bold=True, color=(255, 255, 255)),
                  bn_text("ডিপোজিট (টাকা)", size=11, bold=True, color=(255, 255, 255))]]
    total_user_dep = 0
    for username, full_name in users:
        dep = get_user_deposits_with_date(username, mess_id, query_start, query_end)
        user_data.append([f"@{username}", f"{dep:.2f}"])
        total_user_dep += dep
    
    if users:
        user_data.append([bn_text("সর্বমোট", size=11, bold=True), f"{total_user_dep:.2f}"])
    
    user_table = Table(user_data, colWidths=[2.5*inch, 2*inch])
    user_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1a5276')),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 1), (-1, -1), 11),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 10),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 6),
        ('BACKGROUND', (0, 1), (-1, -2), colors.HexColor('#eaf2f8')),
        ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#d4e6f1')),
        ('FONTNAME', (1, -1), (1, -1), 'Helvetica-Bold'),
        ('GRID', (0, 0), (-1, -1), 1, colors.black),
        ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.HexColor('#f7f9fa'), colors.HexColor('#eaf2f8')])
    ]))
    story.append(user_table)
    story.append(Spacer(1, 20))
    
    # সারাংশ টেবিল
    story.append(bn_text("সারাংশ", size=13, bold=True))
    story.append(Spacer(1, 10))
    
    summary_data = [
        [bn_text("বিবরণ", size=11, bold=True, color=(255, 255, 255)),
         bn_text("পরিমাণ (টাকা)", size=11, bold=True, color=(255, 255, 255))],
        [bn_text("মোট ডিপোজিট", size=11), f"{total_dep:.2f}"],
        [bn_text("মোট খরচ", size=11), f"{total_exp:.2f}"],
        [bn_text("অবশিষ্ট", size=11, bold=True), f"{balance:.2f}"]
    ]
    
    balance_color = colors.HexColor('#27ae60') if balance >= 0 else colors.HexColor('#e74c3c')
    
    summary_table = Table(summary_data, colWidths=[2.5*inch, 2*inch])
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e8449')),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('FONTNAME', (1, 1), (1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 0), (-1, -1), 11),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 10),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 6),
        ('BACKGROUND', (0, 1), (-1, -2), colors.HexColor('#e8f8f5')),
        ('BACKGROUND', (0, -1), (-1, -1), balance_color),
        ('TEXTCOLOR', (1, -1), (1, -1), colors.whitesmoke),
        ('FONTNAME', (1, -1), (1, -1), 'Helvetica-Bold'),
        ('GRID', (0, 0), (-1, -1), 1, colors.black)
    ]))
    story.append(summary_table)
    story.append(Spacer(1, 20))
    
    # খরচের বিবরণ (তারিখ, বিবরণ, পরিমাণ) — সব ধরনের মেসেই দেখানো হয়
    if expenses:
        story.append(bn_text("খরচের বিবরণ", size=13, bold=True))
        story.append(Spacer(1, 10))
        
        expense_data = [[bn_text("তারিখ", size=10, bold=True, color=(255, 255, 255)),
                         bn_text("বিবরণ", size=10, bold=True, color=(255, 255, 255)),
                         bn_text("পরিমাণ (টাকা)", size=10, bold=True, color=(255, 255, 255)),
                         bn_text("যোগ করেছেন", size=10, bold=True, color=(255, 255, 255))]]
        for description, amount, exp_date, added_by in expenses:
            date_only = exp_date.split(' ')[0] if exp_date else ''
            expense_data.append([date_only, bn_text(str(description), size=9), f"{amount:.2f}", f"@{added_by}" if added_by else ''])
        expense_data.append([bn_text("সর্বমোট", size=10, bold=True), "", bn_text(f"{total_exp:.2f}", size=10, bold=True), ""])
        
        expense_table = Table(expense_data, colWidths=[1*inch, 2.3*inch, 1.2*inch, 1*inch])
        expense_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#a04000')),
            ('ALIGN', (0, 0), (0, -1), 'CENTER'),
            ('ALIGN', (2, 0), (-1, -1), 'CENTER'),
            ('ALIGN', (1, 0), (1, -1), 'LEFT'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
            ('FONTSIZE', (0, 1), (-1, -1), 9),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('BACKGROUND', (0, 1), (-1, -2), colors.HexColor('#fdf2e9')),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#f5cba7')),
            ('SPAN', (0, -1), (1, -1)),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.black),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.HexColor('#fef9f4'), colors.HexColor('#fdf2e9')])
        ]))
        story.append(expense_table)
        story.append(Spacer(1, 20))
    
    # হিসাব (কে ফেরত পাবে / কাকে দিতে হবে) — mess_type অনুযায়ী মাথাপিছু বা মিল-ভিত্তিক
    if users:
        if mess_type == 'student':
            total_mills = get_total_mills(mess_id, start_date, end_date)
            per_mill = (total_exp / total_mills) if total_mills > 0 else 0
            story.append(bn_text("মিল হিসাব", size=13, bold=True))
            story.append(Spacer(1, 8))
            story.append(bn_text(
                f"মোট খরচ {total_exp:.2f} টাকা ÷ মোট {total_mills:g} মিল = প্রতি মিল {per_mill:.2f} টাকা",
                size=10, color=(80, 80, 80)
            ))
            story.append(Spacer(1, 10))
            
            settle_data = [[bn_text("ইউজারনেম", size=10, bold=True, color=(255, 255, 255)),
                            bn_text("মোট মিল", size=10, bold=True, color=(255, 255, 255)),
                            bn_text("জমা দিয়েছে", size=10, bold=True, color=(255, 255, 255)),
                            bn_text("মিল খরচ", size=10, bold=True, color=(255, 255, 255)),
                            bn_text("ফেরত পাবে / দিতে হবে", size=9, bold=True, color=(255, 255, 255))]]
            row_colors = []
            for username, full_name in users:
                dep = get_user_deposits_with_date(username, mess_id, query_start, query_end)
                user_mills = get_user_mill_total(mess_id, username, start_date, end_date)
                mill_cost = user_mills * per_mill
                diff = dep - mill_cost
                if diff >= 0:
                    diff_text = bn_text(f"+{diff:.2f} (ফেরত পাবে)", size=9, color=(30, 100, 40))
                    row_colors.append(colors.HexColor('#d5f5e3'))
                else:
                    diff_text = bn_text(f"{diff:.2f} (দিতে হবে)", size=9, color=(150, 30, 30))
                    row_colors.append(colors.HexColor('#fadbd8'))
                settle_data.append([f"@{username}", f"{user_mills:g}", f"{dep:.2f}", f"{mill_cost:.2f}", diff_text])
            
            settle_table = Table(settle_data, colWidths=[1.3*inch, 0.8*inch, 1.1*inch, 1.1*inch, 1.5*inch])
            settle_style = [
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#6c3483')),
                ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
                ('FONTSIZE', (0, 1), (-1, -1), 9),
                ('TOPPADDING', (0, 0), (-1, -1), 6),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
                ('GRID', (0, 0), (-1, -1), 1, colors.black)
            ]
            for i, rc in enumerate(row_colors, start=1):
                settle_style.append(('BACKGROUND', (0, i), (-1, i), rc))
            settle_table.setStyle(TableStyle(settle_style))
            story.append(settle_table)
            story.append(Spacer(1, 20))
            
            # তারিখ-ভিত্তিক মিল ব্রেকডাউন (কে কবে কয়টা মিল খেয়েছে)
            mill_rows = get_mills_with_date(mess_id, start_date, end_date)
            if mill_rows:
                story.append(bn_text("তারিখ ভিত্তিক মিল বিবরণ", size=13, bold=True))
                story.append(Spacer(1, 10))
                
                dates_sorted = sorted({r[1] for r in mill_rows})
                usernames_sorted = [u for u, _ in users]
                mill_map = {(u, d): cnt for u, d, cnt in mill_rows}
                
                header = [bn_text("তারিখ", size=9, bold=True, color=(255, 255, 255))] + \
                         [bn_text(f"@{u}", size=9, bold=True, color=(255, 255, 255)) for u in usernames_sorted] + \
                         [bn_text("দিনের মোট", size=9, bold=True, color=(255, 255, 255))]
                mill_table_data = [header]
                for d in dates_sorted:
                    row = [d]
                    day_total = 0
                    for u in usernames_sorted:
                        cnt = mill_map.get((u, d))
                        row.append(f"{cnt:g}" if cnt is not None else "-")
                        day_total += cnt or 0
                    row.append(bn_text(f"{day_total:g}", size=9, bold=True))
                    mill_table_data.append(row)
                total_row = [bn_text("মোট", size=9, bold=True)]
                for u in usernames_sorted:
                    total_row.append(f"{get_user_mill_total(mess_id, u, start_date, end_date):g}")
                total_row.append(bn_text(f"{get_total_mills(mess_id, start_date, end_date):g}", size=9, bold=True))
                mill_table_data.append(total_row)
                
                col_widths = [0.9*inch] + [min(0.8*inch, 4.2*inch/max(len(usernames_sorted),1))]*len(usernames_sorted) + [0.9*inch]
                mill_table = Table(mill_table_data, colWidths=col_widths)
                mill_table.setStyle(TableStyle([
                    ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#117864')),
                    ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                    ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                    ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
                    ('FONTSIZE', (0, 1), (-1, -1), 8),
                    ('TOPPADDING', (0, 0), (-1, -1), 4),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                    ('BACKGROUND', (0, 1), (-1, -2), colors.HexColor('#e8f6f3')),
                    ('BACKGROUND', (-1, 1), (-1, -2), colors.HexColor('#d1f2eb')),
                    ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#a3e4d7')),
                    ('GRID', (0, 0), (-1, -1), 0.5, colors.black)
                ]))
                story.append(mill_table)
                story.append(Spacer(1, 20))
        else:
            story.append(bn_text("মাথাপিছু হিসাব", size=13, bold=True))
            story.append(Spacer(1, 8))
            
            per_head = total_exp / len(users)
            story.append(bn_text(f"মোট খরচ {total_exp:.2f} টাকা ÷ {len(users)} জন = মাথাপিছু {per_head:.2f} টাকা", size=10, color=(80, 80, 80)))
            story.append(Spacer(1, 10))
            
            settle_data = [[bn_text("ইউজারনেম", size=10, bold=True, color=(255, 255, 255)),
                            bn_text("জমা দিয়েছে", size=10, bold=True, color=(255, 255, 255)),
                            bn_text("মাথাপিছু খরচ", size=10, bold=True, color=(255, 255, 255)),
                            bn_text("ফেরত পাবে / দিতে হবে", size=10, bold=True, color=(255, 255, 255))]]
            row_colors = []
            for username, full_name in users:
                dep = get_user_deposits_with_date(username, mess_id, query_start, query_end)
                diff = dep - per_head
                if diff >= 0:
                    diff_text = bn_text(f"+{diff:.2f} (ফেরত পাবে)", size=9, color=(30, 100, 40))
                    row_colors.append(colors.HexColor('#d5f5e3'))
                else:
                    diff_text = bn_text(f"{diff:.2f} (দিতে হবে)", size=9, color=(150, 30, 30))
                    row_colors.append(colors.HexColor('#fadbd8'))
                settle_data.append([f"@{username}", f"{dep:.2f}", f"{per_head:.2f}", diff_text])
            
            settle_table = Table(settle_data, colWidths=[1.5*inch, 1.2*inch, 1.2*inch, 1.6*inch])
            settle_style = [
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#6c3483')),
                ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
                ('FONTSIZE', (0, 1), (-1, -1), 9),
                ('TOPPADDING', (0, 0), (-1, -1), 6),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
                ('GRID', (0, 0), (-1, -1), 1, colors.black)
            ]
            for i, rc in enumerate(row_colors, start=1):
                settle_style.append(('BACKGROUND', (0, i), (-1, i), rc))
            settle_table.setStyle(TableStyle(settle_style))
            story.append(settle_table)
            story.append(Spacer(1, 20))
    
    # ইউজার ভিত্তিক ডিপোজিটের বিস্তারিত (তারিখসহ)
    if users:
        story.append(bn_text("ইউজার ভিত্তিক ডিপোজিটের বিস্তারিত", size=13, bold=True))
        story.append(Spacer(1, 10))
        
        deposits_by_user = {}
        for dep_username, dep_amount, dep_date, dep_note in deposits:
            deposits_by_user.setdefault(dep_username, []).append((dep_date, dep_amount))
        
        for username, full_name in users:
            user_deps = sorted(deposits_by_user.get(username, []))
            story.append(bn_text(f"@{username}", size=11, bold=True, color=(26, 82, 118)))
            story.append(Spacer(1, 4))
            
            if user_deps:
                detail_data = [[bn_text("তারিখ", size=10, bold=True, color=(255, 255, 255)),
                                 bn_text("পরিমাণ (টাকা)", size=10, bold=True, color=(255, 255, 255))]]
                user_total = 0
                for dep_date, dep_amount in user_deps:
                    detail_data.append([dep_date[:16], f"{dep_amount:.2f}"])
                    user_total += dep_amount
                detail_data.append([bn_text("মোট", size=10, bold=True), f"{user_total:.2f}"])
                
                detail_table = Table(detail_data, colWidths=[3*inch, 1.5*inch])
                detail_table.setStyle(TableStyle([
                    ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2874a6')),
                    ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                    ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                    ('FONTNAME', (0, 1), (-1, -2), 'Helvetica'),
                    ('FONTSIZE', (0, 1), (-1, -1), 10),
                    ('TOPPADDING', (0, 0), (-1, -1), 5),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
                    ('BACKGROUND', (0, 1), (-1, -2), colors.HexColor('#eaf2f8')),
                    ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#d4e6f1')),
                    ('GRID', (0, 0), (-1, -1), 1, colors.black)
                ]))
                story.append(detail_table)
            else:
                story.append(bn_text("(কোনো ডিপোজিট নেই)", size=10, color=(120, 120, 120)))
            
            story.append(Spacer(1, 14))
    
    # খরচের বিস্তারিত
    if expenses and len(expenses) <= 20:
        story.append(bn_text("খরচের বিস্তারিত", size=13, bold=True))
        story.append(Spacer(1, 10))
        expense_data = [[bn_text("বিবরণ", size=10, bold=True, color=(255, 255, 255)),
                         bn_text("পরিমাণ (টাকা)", size=10, bold=True, color=(255, 255, 255)),
                         bn_text("তারিখ", size=10, bold=True, color=(255, 255, 255)),
                         bn_text("যোগকারী", size=10, bold=True, color=(255, 255, 255))]]
        for desc, amount, date, added_by in expenses:
            expense_data.append([bn_text(desc, size=9), f"{amount:.2f}", date[:10], f"@{added_by}"])
        
        expense_table = Table(expense_data, colWidths=[1.8*inch, 1.2*inch, 1.5*inch, 1.2*inch])
        expense_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#922b21')),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('FONTNAME', (1, 1), (-1, -1), 'Helvetica'),
            ('FONTSIZE', (1, 1), (-1, -1), 9),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 1), (-1, -1), 5),
            ('BACKGROUND', (0, 1), (-1, -1), colors.HexColor('#fdedec')),
            ('GRID', (0, 0), (-1, -1), 1, colors.black)
        ]))
        story.append(expense_table)
    
    if len(expenses) > 20:
        story.append(Spacer(1, 10))
        story.append(bn_text(f"মোট {len(expenses)}টি খরচ। বিস্তারিত টেলিগ্রামে দেখুন।", size=10, color=(80, 80, 80)))
    
    # প্রতিদিনের খরচ (তারিখ ভিত্তিক মোট)
    if expenses:
        story.append(Spacer(1, 20))
        story.append(bn_text("প্রতিদিনের খরচ", size=13, bold=True))
        story.append(Spacer(1, 10))
        
        daily_totals = {}
        for desc, amount, date, added_by in expenses:
            day = date[:10]
            daily_totals[day] = daily_totals.get(day, 0) + amount
        
        daily_data = [[bn_text("তারিখ", size=10, bold=True, color=(255, 255, 255)),
                       bn_text("মোট খরচ (টাকা)", size=10, bold=True, color=(255, 255, 255))]]
        for day in sorted(daily_totals.keys()):
            daily_data.append([day, f"{daily_totals[day]:.2f}"])
        daily_data.append([bn_text("সর্বমোট", size=10, bold=True), f"{sum(daily_totals.values()):.2f}"])
        
        daily_table = Table(daily_data, colWidths=[2.5*inch, 2*inch])
        daily_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#7d3c98')),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('FONTNAME', (0, 1), (-1, -2), 'Helvetica'),
            ('FONTSIZE', (0, 1), (-1, -1), 10),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ('BACKGROUND', (0, 1), (-1, -2), colors.HexColor('#f4ecf7')),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#d7bde2')),
            ('GRID', (0, 0), (-1, -1), 1, colors.black),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.HexColor('#faf5fc'), colors.HexColor('#f4ecf7')])
        ]))
        story.append(daily_table)
    
    # ফুটার
    story.append(Spacer(1, 30))
    story.append(bn_text(f"জেনারেট: {bd_now().strftime('%Y-%m-%d %H:%M:%S')}", size=9, color=(128, 128, 128)))
    story.append(Spacer(1, 3))
    story.append(bn_text("© @mess_accounting_bot", size=9, color=(128, 128, 128)))
    
    # PDF বিল্ড
    doc.build(story)
    buffer.seek(0)
    return buffer

def generate_debt_pdf_report(mess_id):
    mess_info = get_mess_info(mess_id)
    persons = get_debt_persons(mess_id)

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=50, leftMargin=50, topMargin=50, bottomMargin=50)
    story = []

    story.append(bn_text("ধার-দেনার হিসাব রিপোর্ট", size=20, bold=True, color=(26, 42, 108)))
    story.append(Spacer(1, 14))
    story.append(bn_text(f"মেস নম্বর: {mess_display_label(mess_info)}", size=12))
    story.append(Spacer(1, 4))
    story.append(bn_text(f"জেনারেট: {bd_now().strftime('%Y-%m-%d %H:%M')}", size=12))
    story.append(Spacer(1, 20))

    story.append(bn_text("ব্যক্তি ভিত্তিক ব্যালেন্স", size=13, bold=True))
    story.append(Spacer(1, 10))

    person_data = [[bn_text("নাম", size=11, bold=True, color=(255, 255, 255)),
                    bn_text("ব্যালেন্স (টাকা)", size=11, bold=True, color=(255, 255, 255)),
                    bn_text("অবস্থা", size=11, bold=True, color=(255, 255, 255))]]
    total_receivable = 0
    total_payable = 0
    for p in persons:
        bal = p['balance']
        if bal > 0:
            total_receivable += bal
            status_text = bn_text("পাবো", size=10, color=(30, 100, 40))
        elif bal < 0:
            total_payable += -bal
            status_text = bn_text("দেনা", size=10, color=(150, 30, 30))
        else:
            status_text = bn_text("সমান", size=10, color=(80, 80, 80))
        person_data.append([bn_text(p['name'], size=10), f"{abs(bal):.2f}", status_text])
    if not persons:
        person_data.append([bn_text("(কোনো এন্ট্রি নেই)", size=10), "", ""])

    person_table = Table(person_data, colWidths=[2.3*inch, 1.5*inch, 1.2*inch])
    person_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1a5276')),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 1), (-1, -1), 10),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('BACKGROUND', (0, 1), (-1, -1), colors.HexColor('#eaf2f8')),
        ('GRID', (0, 0), (-1, -1), 1, colors.black),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.HexColor('#f7f9fa'), colors.HexColor('#eaf2f8')])
    ]))
    story.append(person_table)
    story.append(Spacer(1, 20))

    story.append(bn_text("সারাংশ", size=13, bold=True))
    story.append(Spacer(1, 10))
    summary_data = [
        [bn_text("বিবরণ", size=11, bold=True, color=(255, 255, 255)),
         bn_text("পরিমাণ (টাকা)", size=11, bold=True, color=(255, 255, 255))],
        [bn_text("মোট পাবো", size=11), f"{total_receivable:.2f}"],
        [bn_text("মোট দেনা", size=11), f"{total_payable:.2f}"],
    ]
    summary_table = Table(summary_data, colWidths=[2.5*inch, 2*inch])
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e8449')),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('FONTSIZE', (0, 0), (-1, -1), 11),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('BACKGROUND', (0, 1), (-1, -1), colors.HexColor('#e8f8f5')),
        ('GRID', (0, 0), (-1, -1), 1, colors.black)
    ]))
    story.append(summary_table)
    story.append(Spacer(1, 20))

    # বিস্তারিত এন্ট্রি হিস্টোরি (প্রতি ব্যক্তির জন্য)
    if persons:
        story.append(bn_text("বিস্তারিত এন্ট্রি", size=13, bold=True))
        story.append(Spacer(1, 10))
        entry_data = [[bn_text("তারিখ", size=9, bold=True, color=(255, 255, 255)),
                       bn_text("নাম", size=9, bold=True, color=(255, 255, 255)),
                       bn_text("ধরন", size=9, bold=True, color=(255, 255, 255)),
                       bn_text("পরিমাণ", size=9, bold=True, color=(255, 255, 255)),
                       bn_text("নোট", size=9, bold=True, color=(255, 255, 255))]]
        for p in persons:
            for entry_id, entry_date, direction, amount, note in get_debt_entries(mess_id, p['name']):
                dir_text = bn_text("বাড়লো" if direction == 'increase' else "ফেরত", size=8)
                entry_data.append([entry_date, bn_text(p['name'], size=8), dir_text, f"{amount:.2f}", bn_text(note or '', size=8)])
        entry_table = Table(entry_data, colWidths=[0.9*inch, 1.1*inch, 0.8*inch, 0.9*inch, 1.3*inch])
        entry_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#a04000')),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
            ('FONTSIZE', (0, 1), (-1, -1), 8),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('BACKGROUND', (0, 1), (-1, -1), colors.HexColor('#fdf2e9')),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.black),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.HexColor('#fef9f4'), colors.HexColor('#fdf2e9')])
        ]))
        story.append(entry_table)
        story.append(Spacer(1, 20))

    story.append(Spacer(1, 10))
    story.append(bn_text(f"জেনারেট: {bd_now().strftime('%Y-%m-%d %H:%M:%S')}", size=9, color=(128, 128, 128)))
    story.append(Spacer(1, 3))
    story.append(bn_text("© @mess_accounting_bot", size=9, color=(128, 128, 128)))

    doc.build(story)
    buffer.seek(0)
    return buffer

# ============ টেলিগ্রাম হ্যান্ডলার ============
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    tg_username = update.effective_user.username
    display_name = tg_username or update.effective_user.first_name

    if tg_username:
        link_user_id(tg_username, user_id)

    my_messes = sort_messes_grouped_by_type(get_user_messes(user_id))
    running_messes = [m for m in my_messes if m['end_date'] == 'চলমান']

    active_mess_id = get_current_mess_id(user_id)
    active_info = get_mess_info(active_mess_id) if active_mess_id else None
    # বর্তমান সক্রিয় (সেট করা) মেসটা যদি এখনো চলমান থাকে, সেটাই দেখানো হয়
    if active_info and is_member_or_admin(user_id, active_mess_id) and active_info['end_date'] == 'চলমান':
        await show_main_menu(update.message, active_mess_id, user_id)
        return

    # বর্তমান মেস সম্পন্ন হয়ে গেছে (বা কখনো সেট হয়নি) - ইউজারের অন্য কোনো চলমান মেস থাকলে
    # সেটাতেই নিয়ে যাওয়া হয়, যাতে রিনিউ/আবার শুরু করার পর /start দিলে রানিং মেসটাই দেখা যায়
    if len(running_messes) == 1:
        set_current_mess_id(user_id, running_messes[0]['id'])
        await show_main_menu(update.message, running_messes[0]['id'], user_id)
        return

    if len(running_messes) > 1:
        keyboard = []
        for mess in running_messes:
            keyboard.append([InlineKeyboardButton(
                f"🟢 {mess_display_label(mess)} - {mess['month_name']}",
                callback_data=f'switch_mess_{mess["id"]}'
            )])
        keyboard.append([InlineKeyboardButton("🆕 নতুন মেস শুরু করুন", callback_data='new_mess')])
        await update.message.reply_text(
            f"🏠 **স্বাগতম, {display_name}!**\n\nআপনি একাধিক চলমান মেসের সাথে যুক্ত আছেন। কোনটা দেখতে চান?",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode='Markdown'
        )
        return

    if my_messes:
        # কোনো চলমান মেস নেই, শুধু আগের সম্পন্ন হওয়া মেস আছে
        keyboard = []
        for mess in my_messes:
            keyboard.append([InlineKeyboardButton(
                f"✅ {mess_display_label(mess)} - {mess['month_name']}",
                callback_data=f'switch_mess_{mess["id"]}'
            )])
        keyboard.append([InlineKeyboardButton("🆕 নতুন মেস শুরু করুন", callback_data='new_mess')])
        await update.message.reply_text(
            f"🏠 **স্বাগতম, {display_name}!**\n\nআপনার কোনো চলমান মেস নেই। আগের কোনোটা দেখতে চান, নাকি নতুন শুরু করবেন?",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode='Markdown'
        )
        return

    keyboard = [
        [InlineKeyboardButton("🆕 নতুন মেস শুরু করুন", callback_data='new_mess')],
        [InlineKeyboardButton("📥 ব্যাকআপ ফাইল থেকে ইমপোর্ট", callback_data='import_prompt')]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(
        f"🏠 **মেসের হিসাব বট**\n\n"
        f"স্বাগতম, {display_name}!\n"
        f"আপনি এখনো কোনো মেসের সাথে যুক্ত নন।\n\n"
        f"নতুন মেস শুরু করলে আপনি সেই মেসের এডমিন হয়ে যাবেন।",
        reply_markup=reply_markup,
        parse_mode='Markdown'
    )

BENGALI_MONTHS = {
    1: "জানুয়ারি", 2: "ফেব্রুয়ারি", 3: "মার্চ", 4: "এপ্রিল", 5: "মে", 6: "জুন",
    7: "জুলাই", 8: "আগস্ট", 9: "সেপ্টেম্বর", 10: "অক্টোবর", 11: "নভেম্বর", 12: "ডিসেম্বর"
}

def current_month_name():
    now = datetime.now(BD_TZ)
    return f"{BENGALI_MONTHS[now.month]} {now.year}"

def month_name_for_date(date_str):
    d = datetime.strptime(date_str, "%Y-%m-%d")
    return f"{BENGALI_MONTHS[d.month]} {d.year}"

async def ask_new_mess_date(query, context, edit=True, prefix=""):
    today = datetime.now(BD_TZ).strftime("%Y-%m-%d")
    keyboard = [
        [InlineKeyboardButton(f"📅 আজকে ({today})", callback_data='newmess_date_today')],
        [InlineKeyboardButton("🗓️ অন্য তারিখ লিখবো", callback_data='newmess_date_custom')]
    ]
    text = f"{prefix}📅 **মেস কবে থেকে শুরু হবে?**\n(মাসের নাম শুরুর তারিখ অনুযায়ী অটোমেটিক বসে যাবে)"
    if edit:
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    else:
        await query.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')

async def finalize_new_mess(reply_target, context, tg_user, start_date, via_edit=False):
    """tg_user: telegram.User object (has .id, .username, .first_name)"""
    user_id = tg_user.id
    mess_type = context.user_data.get('new_mess_type', 'simple')
    month_name = month_name_for_date(start_date)
    mess_id = get_next_mess_id()
    type_ordinal = get_next_type_ordinal(user_id, mess_type)
    default_breakfast = context.user_data.get('new_mess_breakfast', 1.0)
    save_mess_info(mess_id, start_date, 'চলমান', month_name, mess_type=mess_type,
                    creator_user_id=user_id, type_ordinal=type_ordinal, default_breakfast=default_breakfast)
    tg_username = tg_user.username or tg_user.first_name
    add_admin(user_id, mess_id, tg_username)
    add_user(tg_username, mess_id, user_id=user_id)
    set_current_mess_id(user_id, mess_id)
    context.user_data['new_mess_type'] = None
    context.user_data['new_mess_breakfast'] = None
    label = mess_display_label(get_mess_info(mess_id))
    extra_hint = ""
    closing_line = "এখন ইউজার যোগ করুন এবং ডিপোজিট শুরু করুন!"
    if mess_type == 'student':
        extra_hint = "\n\n📌 প্রতিদিন মিল এন্ট্রি দিতে /mill_entry কমান্ড ব্যবহার করুন।"
    elif mess_type == 'personal':
        closing_line = "এখনই /addexpense বা /deposit দিয়ে নিজের হিসাব লেখা শুরু করুন — আলাদা ইউজার যোগ করার দরকার নেই।"
    elif mess_type == 'debt':
        closing_line = "এখনই /debt_add দিয়ে কার কাছ থেকে কত টাকা পাবেন/কাকে দিতে হবে তার হিসাব লেখা শুরু করুন — আলাদা ইউজার যোগ করার দরকার নেই।"
    confirm_text = (
        f"✅ নতুন মেস শুরু হয়েছে!\n\n"
        f"🆔 মেস: {label}\n"
        f"📅 শুরুর তারিখ: {start_date}\n"
        f"📌 মাস: {month_name}\n"
        f"🏷️ ধরন: {MESS_TYPE_LABELS.get(mess_type, mess_type)}\n"
        f"👑 আপনি এই মেসের এডমিন\n"
        f"💰 বর্তমান ব্যালেন্স: 0.00 টাকা\n\n"
        f"{closing_line}{extra_hint}"
    )
    if via_edit:
        await reply_target.edit_message_text(confirm_text)
        await show_main_menu(reply_target.message, mess_id, user_id)
    else:
        await reply_target.reply_text(confirm_text)
        await show_main_menu(reply_target, mess_id, user_id)

async def finalize_renew(reply_target, context, user_id, old_mess_id, start_date, via_edit=False):
    old_info = get_mess_info(old_mess_id)
    mess_type = old_info.get('mess_type', 'simple')
    new_mess_id = get_next_mess_id()
    type_ordinal = get_next_type_ordinal(user_id, mess_type)
    month_name = month_name_for_date(start_date)
    default_breakfast = old_info.get('default_breakfast', 1.0)
    save_mess_info(new_mess_id, start_date, 'চলমান', month_name, mess_type=mess_type,
                    creator_user_id=user_id, type_ordinal=type_ordinal, default_breakfast=default_breakfast)
    
    # পুরনো মেসের সব এডমিন কপি
    copied_user_ids = set()
    for admin_uid, admin_username in get_admins(old_mess_id):
        add_admin(admin_uid, new_mess_id, admin_username)
        copied_user_ids.add(admin_uid)
    # পুরনো মেসের সব সদস্য কপি (ইউজার আইডি সহ)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""SELECT username, full_name, user_id FROM users
                 WHERE mess_id = ? AND left_date IS NULL AND (ended_by IS NULL OR ended_by = 'self')""", (old_mess_id,))
    old_users = c.fetchall()
    conn.close()
    for username, full_name, member_user_id in old_users:
        add_user(username, new_mess_id, full_name=full_name, user_id=member_user_id)
        if member_user_id:
            copied_user_ids.add(member_user_id)
        if mess_type == 'student':
            p = get_meal_preset(old_mess_id, username)
            set_meal_preset(new_mess_id, username, p['breakfast'], p['lunch'], p['dinner'])

    # সব সদস্য/এডমিনের বর্তমান সক্রিয় মেস এই নতুনটায় সেট করে দেওয়া হয়, যাতে তারা
    # /start দিলে বা বট আবার চালু করলে এই রানিং মেসটাই দেখতে পায়
    copied_user_ids.add(user_id)
    for uid in copied_user_ids:
        set_current_mess_id(uid, new_mess_id)
    label = mess_display_label(get_mess_info(new_mess_id))
    confirm_text = (
        f"✅ নতুন হিসাব শুরু হয়েছে!\n\n"
        f"🆔 মেস: {label}\n"
        f"📅 শুরুর তারিখ: {start_date}\n"
        f"📌 মাস: {month_name}\n"
        f"👥 {len(old_users)} জন সদস্য আগের মেস থেকে কপি হয়েছে\n\n"
        f"হিসাব একদম শূন্য থেকে শুরু হয়েছে।"
    )
    if via_edit:
        await reply_target.edit_message_text(confirm_text)
        await show_main_menu(reply_target.message, new_mess_id, user_id)
    else:
        await reply_target.reply_text(confirm_text)
        await show_main_menu(reply_target, new_mess_id, user_id)

def get_completed_user_messes(user_id):
    return [m for m in get_user_messes(user_id) if m['end_date'] != 'চলমান']

async def renew_mess_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    completed = sort_messes_grouped_by_type([m for m in get_completed_user_messes(user_id) if is_admin(user_id, m['id'])])
    if not completed:
        await update.message.reply_text("📭 আপনার কোনো সম্পন্ন হওয়া মেস নেই যেটা থেকে পুনরায় শুরু করা যায়।")
        return
    keyboard = []
    for mess in completed:
        keyboard.append([InlineKeyboardButton(
            f"{mess_display_label(mess)} - {mess['month_name']} ({mess['start_date']} - {mess['end_date']})",
            callback_data=f"renew_pick|{mess['id']}"
        )])
    await update.message.reply_text(
        "🔁 **আগের কোন মেস থেকে একই সদস্যদের নিয়ে নতুন করে শুরু করবেন?**\n\n"
        "নতুন মেসে হিসাব একদম শূন্য থেকে শুরু হবে, কিন্তু সব সদস্য/এডমিন একই থাকবে। "
        "শুরুর তারিখ পরের ধাপে বেছে নিতে পারবেন (আজকে অথবা অন্য কোনো তারিখ), মাসের নাম সেই তারিখ অনুযায়ী অটোমেটিক বসবে।",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode='Markdown'
    )

MESS_TYPE_LABELS = {
    'simple': '🍽️ সাধারণ মেস (মাথাপিছু হিসাব)',
    'student': '🎓 স্টুডেন্ট মেস (মিল হিসাব)',
    'personal': '👤 ব্যক্তিগত হিসাব',
    'debt': '💸 ধার-দেনার হিসাব'
}

async def new_mess(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [InlineKeyboardButton(MESS_TYPE_LABELS['simple'], callback_data='newmess_type_simple')],
        [InlineKeyboardButton(MESS_TYPE_LABELS['student'], callback_data='newmess_type_student')],
        [InlineKeyboardButton(MESS_TYPE_LABELS['personal'], callback_data='newmess_type_personal')],
        [InlineKeyboardButton(MESS_TYPE_LABELS['debt'], callback_data='newmess_type_debt')]
    ]
    text = (
        "🆕 **নতুন মেস**\n\n"
        "কী ধরনের হিসাব রাখতে চান?\n\n"
        "🍽️ সাধারণ মেস — খরচ সবার মধ্যে মাথাপিছু ভাগ হবে\n"
        "🎓 স্টুডেন্ট মেস — প্রতিদিন কে কয়টা মিল খেলো তার হিসাবে খরচ ভাগ হবে\n"
        "👤 ব্যক্তিগত হিসাব — শুধু নিজের আয়-ব্যয় ট্র্যাক করার জন্য\n"
        "💸 ধার-দেনার হিসাব — কার কাছ থেকে কত টাকা পাবেন/কাকে দিতে হবে তার হিসাব রাখার জন্য"
    )
    query = update.callback_query
    if query:
        await query.answer()
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    else:
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')

async def show_main_menu(message, mess_id, user_id=None):
    mess_info = get_mess_info(mess_id)
    if not mess_info:
        await message.reply_text("❌ মেস তথ্য পাওয়া যায়নি! /start দিয়ে নতুন শুরু করুন।")
        return
    
    is_completed = is_mess_completed(mess_id)
    status = "✅ সম্পন্ন" if is_completed else "🟢 চলমান"
    mess_type = mess_info.get('mess_type', 'simple')
    type_label = MESS_TYPE_LABELS.get(mess_type, mess_type)

    info_lines = (
        f"📆 **মেস ইনফো**\n"
        f"🆔 মেস: {mess_display_label(mess_info)}\n"
        f"🏷️ ধরন: {type_label}\n"
        f"📅 শুরু: {mess_info['start_date']}\n"
        f"📅 শেষ: {mess_info['end_date']}\n"
        f"📌 মাস: {mess_info['month_name']}\n"
        f"📊 স্ট্যাটাস: {status}\n"
    )
    if mess_type == 'debt':
        persons = get_debt_persons(mess_id)
        receivable = sum(p['balance'] for p in persons if p['balance'] > 0)
        payable = -sum(p['balance'] for p in persons if p['balance'] < 0)
        info_lines += (
            f"📈 মোট পাবো: {receivable:.2f} টাকা\n"
            f"📉 মোট দেনা: {payable:.2f} টাকা\n\n"
            f"👇 নিচের মেনু থেকে বেছে নিন।"
        )
    else:
        info_lines += (
            f"💰 ব্যালেন্স: {get_balance(mess_id):.2f} টাকা\n\n"
            f"👇 নিচের মেনু থেকে বেছে নিন।"
        )

    await message.reply_text(
        info_lines,
        parse_mode='Markdown',
        reply_markup=build_main_reply_keyboard(mess_type)
    )
    if mess_type == 'debt' and not is_completed:
        keyboard = [
            [InlineKeyboardButton("➕ নতুন এন্ট্রি", callback_data=f'debt_add|{mess_id}')],
            [InlineKeyboardButton("📋 সব হিসাব দেখুন", callback_data=f'debt_list|{mess_id}')]
        ]
        await message.reply_text("💸 **ধার-দেনার হিসাব**", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')

def build_admin_panel(mess_id):
    """এডমিন ম্যানেজমেন্ট প্যানেলের টেক্সট ও কিবোর্ড তৈরি করে"""
    keyboard = [
        [InlineKeyboardButton("👑 নতুন এডমিন বানান", callback_data=f'promote_user_{mess_id}')],
        [InlineKeyboardButton("👤 এডমিন বাদ দিন", callback_data=f'demote_admin_{mess_id}')],
        [InlineKeyboardButton("🏁 সদস্যের মেস শেষ করুন", callback_data=f'end_member_list|{mess_id}')],
        [InlineKeyboardButton("🗑️ ইউজার রিমুভ করুন", callback_data=f'remove_user_{mess_id}')],
        [InlineKeyboardButton("🔙 ব্যাক", callback_data=f'back_main_{mess_id}')],
    ]
    return "⚙️ **এডমিন ম্যানেজমেন্ট**", InlineKeyboardMarkup(keyboard)

def build_myaccounts_view(user_id):
    """'আমার মেস' তালিকার (টেক্সট, কিবোর্ড) তৈরি করে; কোনো মেস না থাকলে None"""
    messes = sort_messes_grouped_by_type(get_user_messes(user_id))
    if not messes:
        return None
    keyboard = []
    for mess in messes:
        status = "✅" if mess['end_date'] != 'চলমান' else "🟢"
        row = [InlineKeyboardButton(
            f"{status} {mess_display_label(mess)} - {mess['month_name']}",
            callback_data=f'switch_mess_{mess["id"]}'
        )]
        if mess.get('mess_type') not in ('personal', 'debt'):
            row.append(InlineKeyboardButton("⚙️", callback_data=f'mess_settings|{mess["id"]}'))
        if is_admin(user_id, mess['id']):
            row.append(InlineKeyboardButton("🗑️", callback_data=f'del_mess|{mess["id"]}'))
        keyboard.append(row)
    keyboard.append([InlineKeyboardButton("➕ নতুন মেস", callback_data='new_mess')])
    keyboard.append([InlineKeyboardButton("📤 এক্সপোর্ট", callback_data='export_all'),
                     InlineKeyboardButton("📥 ইমপোর্ট", callback_data='import_prompt')])
    if is_bot_owner(user_id):
        keyboard.append([InlineKeyboardButton("🗄️ সম্পূর্ণ ব্যাকআপ", callback_data='owner_backup'),
                         InlineKeyboardButton("♻️ রিস্টোর", callback_data='owner_restore')])
    text = ("📂 **আপনার মেসসমূহ:**\n\n"
            "⚙️ মেস সেটিংস (রাতের আপডেট চালু/বন্ধ, মেস ছাড়া)\n"
            "🗑️ অপ্রয়োজনীয় মেস স্থায়ীভাবে ডিলিট (শুধু এডমিন)\n"
            "📤📥 সব মেসের হিসাব এক্সপোর্ট/ইমপোর্ট (ব্যাকআপ)")
    return text, InlineKeyboardMarkup(keyboard)

def build_mess_settings_view(mess_id, user_id):
    """একটা মেসের সেটিংস স্ক্রিনের (টেক্সট, কিবোর্ড) — সদস্য ও এডমিন ভেদে আলাদা অপশন"""
    label = mess_display_label(get_mess_info(mess_id))
    admin = is_admin(user_id, mess_id)
    keyboard = []
    text = f"⚙️ **{label} — মেস সেটিংস**\n\n"

    my_on = is_user_digest_on(mess_id, user_id)
    keyboard.append([InlineKeyboardButton(
        "🌙 আমার রাতের আপডেট: চালু ✅" if my_on else "🌙 আমার রাতের আপডেট: বন্ধ ❌",
        callback_data=f'my_digest_toggle|{mess_id}')])
    text += ("🌙 **রাতের আপডেট:** রাত ১১টায় হিস্টোরি ও সারাংশ আসে — তবে শুধু সেদিন জমা/খরচ যোগ হলেই। "
             "নিজের জন্য বাটনে ট্যাপ করে চালু/বন্ধ করুন।\n")

    if admin:
        mess_on = is_digest_enabled(mess_id)
        keyboard.append([InlineKeyboardButton(
            "👥 সবার জন্য রাতের আপডেট: চালু ✅" if mess_on else "👥 সবার জন্য রাতের আপডেট: বন্ধ ❌",
            callback_data=f'digest_toggle|{mess_id}')])
        text += "\n👥 **সবার জন্য** বন্ধ করলে মেসের কেউই রাতের আপডেট পাবে না (শুধু এডমিন বদলাতে পারে)।\n"
    else:
        ended_by = get_ended_usernames(mess_id).get(get_member_username(user_id, mess_id))
        if ended_by:
            text += "\n🏁 **আপনি মেস শেষ করেছেন** — মেসে আছেন, কিন্তু আপনার নামে নতুন জমা/মিল যোগ হচ্ছে না।\n"
            if ended_by == 'admin':
                text += "(এডমিন শেষ করেছেন — চলমান হিসাবের পর আর কোনো হিসাবে থাকবেন না)\n"
        else:
            keyboard.append([InlineKeyboardButton("🏁 মেস শেষ করুন", callback_data=f'end_self|{mess_id}')])
            text += ("\n🏁 **মেস শেষ করলে** আপনি মেসেই থাকবেন, কিন্তু আপনার নামে আর নতুন জমা/মিল যোগ হবে না। "
                     "রিনিউ হলে আপনি সাথে যাবেন।\n")
        keyboard.append([InlineKeyboardButton("🚪 মেস ছাড়ুন", callback_data=f'leave_mess|{mess_id}')])
        text += ("\n🚪 **মেস ছাড়লে** আপনি এই মেস থেকে বের হয়ে যাবেন — আর মেস দেখতে বা আপডেট পাবেন না, "
                 "তবে আগের জমা ও মিলসহ হিসাব চলমান হিসাবে থেকে যাবে।\n")

    keyboard.append([InlineKeyboardButton("🔙 ব্যাক", callback_data='my_accounts_back')])
    return text, InlineKeyboardMarkup(keyboard)

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user_id = update.effective_user.id
    
    if data == 'new_mess':
        await new_mess(update, context)
    
    elif data == 'show_guide':
        await query.message.reply_text(build_guide_text(), parse_mode='HTML')
    
    elif data.startswith('newmess_type_'):
        mess_type = data.replace('newmess_type_', '')
        context.user_data['new_mess_type'] = mess_type
        if mess_type == 'student':
            keyboard = [
                [InlineKeyboardButton("১/২ (হাফ)", callback_data='newmess_bf|0.5')],
                [InlineKeyboardButton("১ (পূর্ণ)", callback_data='newmess_bf|1')]
            ]
            await query.edit_message_text(
                f"✅ ধরন: {MESS_TYPE_LABELS.get(mess_type, mess_type)}\n\n"
                f"🌅 তোমাদের মেসে সাধারণত সকালের মিল কত ধরে হিসাব হয়?\n"
                f"(এটাই সবার ডিফল্ট হবে, যে কেউ চাইলে /meal_setting দিয়ে নিজেরটা বদলাতে পারবে)",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
        else:
            await ask_new_mess_date(query, context, edit=True)
    
    elif data.startswith('newmess_bf|'):
        value = float(data.split('|')[1])
        context.user_data['new_mess_breakfast'] = value
        await ask_new_mess_date(query, context, edit=True, prefix=f"✅ সকালের ডিফল্ট মিল: {value:g}\n\n")
    
    elif data == 'newmess_date_today':
        today = datetime.now(BD_TZ).strftime("%Y-%m-%d")
        user_obj = query.from_user
        await finalize_new_mess(query, context, user_obj, today, via_edit=True)
    
    elif data == 'newmess_date_custom':
        context.user_data['action'] = 'new_mess_customdate'
        await query.edit_message_text("🗓️ **তারিখ লিখুন** (যেমন: 2026-01-15):", parse_mode='Markdown')
    
    elif data == 'old_messes':
        messes = sort_messes_grouped_by_type(get_user_messes(user_id))
        if not messes:
            await query.edit_message_text("📭 আপনি কোনো মেসের সাথে যুক্ত নন। /start দিয়ে নতুন শুরু করুন।")
            return
        keyboard = []
        for mess in messes:
            status = "✅" if mess['end_date'] != 'চলমান' else "🟢"
            keyboard.append([InlineKeyboardButton(
                f"{status} {mess_display_label(mess)} - {mess['month_name']} ({mess['start_date']} - {mess['end_date']})", 
                callback_data=f'switch_mess_{mess["id"]}'
            )])
        keyboard.append([InlineKeyboardButton("🔙 ব্যাক", callback_data='back_start')])
        await query.edit_message_text("📋 **আপনার মেসসমূহ:**\n\nনিচ থেকে একটি বেছে নিন:", reply_markup=InlineKeyboardMarkup(keyboard))
    
    elif data.startswith('switch_mess_'):
        mess_id = int(data.replace('switch_mess_', ''))
        if not is_member_or_admin(user_id, mess_id):
            await query.answer("❌ আপনি এই মেসের সদস্য নন!", show_alert=True)
            return
        set_current_mess_id(user_id, mess_id)
        await query.edit_message_text(f"✅ {mess_display_label(get_mess_info(mess_id))} এ স্যুইচ করা হয়েছে!")
        await show_main_menu(query.message, mess_id, user_id)

    elif data.startswith('del_mess_confirm|'):
        mess_id = int(data.split('|', 1)[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিনই মেস ডিলিট করতে পারবেন!", show_alert=True)
            return
        label = mess_display_label(get_mess_info(mess_id))
        delete_mess(mess_id)
        await query.edit_message_text(f"🗑️ **{label}** স্থায়ীভাবে ডিলিট হয়ে গেছে।\n\nবাকি মেসগুলোর নম্বর নতুন করে সাজানো হয়েছে।", parse_mode='Markdown')

    elif data == 'export_all':
        await do_user_export(query.message, user_id)

    elif data == 'import_prompt':
        await start_import_prompt(query.message, context)

    elif data == 'owner_backup':
        await do_owner_backup(query.message, user_id)

    elif data == 'owner_restore':
        await start_restore_prompt(query.message, context, user_id)

    elif data.startswith('del_mess|'):
        mess_id = int(data.split('|', 1)[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিনই মেস ডিলিট করতে পারবেন!", show_alert=True)
            return
        label = mess_display_label(get_mess_info(mess_id))
        keyboard = [
            [InlineKeyboardButton("✅ হ্যাঁ, স্থায়ীভাবে ডিলিট করুন", callback_data=f'del_mess_confirm|{mess_id}')],
            [InlineKeyboardButton("❌ না", callback_data='my_accounts_back')]
        ]
        await query.edit_message_text(
            f"⚠️ **{label}** কি স্থায়ীভাবে ডিলিট করতে চান?\n\nএর সব ডিপোজিট/খরচ/মিল/ধার-দেনার হিসাব হারিয়ে যাবে — এটা আর ফিরিয়ে আনা যাবে না!",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown'
        )

    elif data == 'my_accounts_back':
        view = build_myaccounts_view(user_id)
        if not view:
            await query.edit_message_text("📭 আপনি কোনো মেসের সাথে যুক্ত নন। /new দিয়ে নতুন শুরু করুন, অথবা /import দিয়ে ব্যাকআপ ফাইল থেকে ফিরিয়ে আনুন।")
            return
        text, markup = view
        await query.edit_message_text(text, reply_markup=markup, parse_mode='Markdown')

    elif data == 'back_start':
        await start(update, context)
    
    elif data == 'change_mess':
        messes = get_user_messes(user_id)
        keyboard = []
        for mess in messes:
            status = "✅" if mess['end_date'] != 'চলমান' else "🟢"
            keyboard.append([InlineKeyboardButton(
                f"{status} #{mess['id']} - {mess['month_name']}", 
                callback_data=f'switch_mess_{mess["id"]}'
            )])
        keyboard.append([InlineKeyboardButton("➕ নতুন মেস", callback_data='new_mess')])
        await query.edit_message_text("📂 **মেস পরিবর্তন করুন:**", reply_markup=InlineKeyboardMarkup(keyboard))
    
    elif data.startswith('mill_date_today|'):
        mess_id = int(data.split('|')[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিন মিল এন্ট্রি দিতে পারবেন!", show_alert=True)
            return
        today = bd_now().strftime("%Y-%m-%d")
        await start_mill_exception_flow(query, context, mess_id, today, via_edit=True)
    
    elif data.startswith('mill_date_custom|'):
        mess_id = int(data.split('|')[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিন মিল এন্ট্রি দিতে পারবেন!", show_alert=True)
            return
        context.user_data['action'] = f'mill_custom_date|{mess_id}'
        await query.edit_message_text("🗓️ **তারিখ লিখুন** (যেমন: 2026-01-15):")
    
    elif data.startswith('mill_exc_no|'):
        mess_id = int(data.split('|')[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        mill_date = context.user_data.get('mill_date')
        usernames = [u for u, _ in get_active_users(mess_id)]
        presets = get_daily_default_mills(mess_id, usernames)
        bulk_set_mills_for_date(mess_id, mill_date, usernames, presets, {})
        context.user_data['mill_exceptions'] = {}
        lines = "\n".join(f"@{u}: {presets[u]:g}" for u in usernames)
        await query.edit_message_text(
            f"✅ **{mill_date}** তারিখের জন্য যার যার প্রিসেট অনুযায়ী মিল সেভ হয়েছে!\n\n{lines}",
            parse_mode='Markdown'
        )
    
    elif data.startswith('mill_exc_yes|'):
        mess_id = int(data.split('|')[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        await show_mill_exception_menu(query, context, mess_id, edit=True)
    
    elif data.startswith('mill_user|'):
        _, mess_id_s, username = data.split('|')
        mess_id = int(mess_id_s)
        if not is_admin(user_id, mess_id):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        keyboard = [[InlineKeyboardButton(label, callback_data=f'mill_set|{mess_id}|{username}|{val}') for label, val in MILL_QUICK_VALUES[:3]],
                    [InlineKeyboardButton(label, callback_data=f'mill_set|{mess_id}|{username}|{val}') for label, val in MILL_QUICK_VALUES[3:]],
                    [InlineKeyboardButton("✍️ অন্য সংখ্যা লিখবো", callback_data=f'mill_custom_val|{mess_id}|{username}')],
                    [InlineKeyboardButton("🔙 ব্যাক", callback_data=f'mill_exc_yes|{mess_id}')]]
        await query.edit_message_text(
            f"@{username} — কয়টা মিল খেয়েছে (তারিখ: {context.user_data.get('mill_date')})?",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
    
    elif data.startswith('mill_set|'):
        _, mess_id_s, username, value = data.split('|')
        mess_id = int(mess_id_s)
        if not is_admin(user_id, mess_id):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        context.user_data.setdefault('mill_exceptions', {})[username] = _mill_val_to_float(value)
        await show_mill_exception_menu(query, context, mess_id, edit=True)
    
    elif data.startswith('mill_custom_val|'):
        _, mess_id_s, username = data.split('|')
        mess_id = int(mess_id_s)
        if not is_admin(user_id, mess_id):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        context.user_data['action'] = f'mill_custom_value|{mess_id}|{username}'
        await query.edit_message_text(f"✍️ @{username} এর মিল সংখ্যা লিখুন (যেমন: 1.5):")
    
    elif data.startswith('mill_confirm|'):
        mess_id = int(data.split('|')[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        mill_date = context.user_data.get('mill_date')
        exceptions = context.user_data.get('mill_exceptions', {})
        usernames = [u for u, _ in get_active_users(mess_id)]
        presets = get_daily_default_mills(mess_id, usernames)
        bulk_set_mills_for_date(mess_id, mill_date, usernames, presets, exceptions)
        lines = "\n".join(
            f"@{u}: {exceptions.get(u, presets[u]):g}" + ("" if u in exceptions else " (প্রিসেট)")
            for u in usernames
        )
        context.user_data['mill_exceptions'] = {}
        await query.edit_message_text(f"✅ **{mill_date}** তারিখের মিল সেভ হয়েছে!\n\n{lines}", parse_mode='Markdown')
    
    elif data.startswith('meal_step|'):
        _, mess_id_s, meal, value = data.split('|')
        mess_id = int(mess_id_s)
        context.user_data.setdefault('meal_values', {})[meal] = _mill_val_to_float(value)
        idx = MEAL_ORDER.index(meal)
        if idx + 1 < len(MEAL_ORDER):
            await ask_meal_step(query, context, mess_id, MEAL_ORDER[idx + 1], edit=True)
        else:
            username = context.user_data.get('meal_username') or (update.effective_user.username or update.effective_user.first_name)
            await _finish_meal_preset(query, context, mess_id, username)
    
    elif data.startswith('meal_custom|'):
        _, mess_id_s, meal = data.split('|')
        mess_id = int(mess_id_s)
        context.user_data['action'] = f'meal_custom_text|{mess_id}|{meal}'
        await query.edit_message_text(f"✍️ {MEAL_LABELS[meal]} এ কয়টা মিল খাও, লিখো (যেমন: 0.5):")
    
    elif data.startswith('add_user_'):
        mess_id = int(data.replace('add_user_', ''))
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিন ইউজার যোগ করতে পারবেন!", show_alert=True)
            return
        if is_mess_completed(mess_id):
            await query.edit_message_text("❌ এই মেস সম্পন্ন হয়েছে! নতুন ইউজার যোগ করা যাবে না।")
            return
        if get_mess_info(mess_id).get('mess_type') == 'personal':
            await query.edit_message_text("❌ এটি একটি ব্যক্তিগত (Personal) হিসাব — এখানে আলাদা ইউজার যোগ করার দরকার নেই।")
            return
        if get_mess_info(mess_id).get('mess_type') == 'debt':
            await query.edit_message_text("❌ এই মেসে নতুন সদস্য যুক্ত করার প্রয়োজন নেই — বরং /debt_add দিয়ে নাম লিখে/বেছে নিয়ে ধার-দেনার হিসাব যুক্ত করুন।")
            return
        context.user_data['action'] = f'add_user_{mess_id}'
        await query.edit_message_text("👤 **ইউজার যোগ করুন**\n\n@username লিখুন (যেমন: @rahim):")
    
    elif data.startswith('deposit_user_'):
        parts = data.split('_', 3)
        mess_id = int(parts[2])
        username = parts[3]
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিন ডিপোজিট যোগ করতে পারবেন!", show_alert=True)
            return
        if username not in [u for u, _ in get_active_users(mess_id)]:
            await query.answer("❌ এই সদস্যের নামে নতুন জমা যোগ করা যাবে না (মেস শেষ/ছেড়ে গেছে)!", show_alert=True)
            return
        context.user_data['deposit_user'] = username
        context.user_data['deposit_mess_id'] = mess_id
        context.user_data['action'] = f'deposit_amount_{mess_id}'
        await query.edit_message_text(f"💵 @{username} এর ডিপোজিটের পরিমাণ লিখুন (শুধু সংখ্যা):")
    
    elif data.startswith('deposit_'):
        mess_id = int(data.replace('deposit_', ''))
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিন ডিপোজিট যোগ করতে পারবেন!", show_alert=True)
            return
        if is_mess_completed(mess_id):
            await query.edit_message_text("❌ এই মেস সম্পন্ন হয়েছে! ডিপোজিট করা যাবে না।")
            return
        users = get_active_users(mess_id)
        if not users:
            await query.edit_message_text("❌ কোনো সক্রিয় ইউজার নেই! আগে ইউজার যোগ করুন।\n(মেস শেষ করা বা ছেড়ে যাওয়া সদস্যের নামে নতুন জমা যোগ করা যায় না)")
            return
        if len(users) == 1:
            # ব্যক্তিগত/একক-ইউজার মেসে সরাসরি amount জিজ্ঞেস করি, বাছাইয়ের ধাপ বাদ দিয়ে
            username = users[0][0]
            context.user_data['deposit_user'] = username
            context.user_data['deposit_mess_id'] = mess_id
            context.user_data['action'] = f'deposit_amount_{mess_id}'
            await query.edit_message_text(f"💵 জমার পরিমাণ লিখুন (শুধু সংখ্যা):")
            return
        keyboard = []
        for username, full_name in users:
            keyboard.append([InlineKeyboardButton(f"@{username}", callback_data=f'deposit_user_{mess_id}_{username}')])
        keyboard.append([InlineKeyboardButton("🔙 ব্যাক", callback_data=f'back_main_{mess_id}')])
        await query.edit_message_text("👤 **কে ডিপোজিট করবেন?**", reply_markup=InlineKeyboardMarkup(keyboard))
    
    elif data.startswith('expense_date_today|'):
        mess_id = int(data.split('|')[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিন খরচ যোগ করতে পারবেন!", show_alert=True)
            return
        desc = context.user_data.get('expense_desc')
        amount = context.user_data.get('expense_amount')
        add_expense(desc, amount, mess_id, query.from_user.username or "User")
        await query.edit_message_text(f"✅ '{desc}' খরচ {amount:.2f} টাকা যোগ হয়েছে!\n💰 বর্তমান ব্যালেন্স: {get_balance(mess_id):.2f} টাকা")
        await show_main_menu(query.message, mess_id, user_id)
    
    elif data.startswith('expense_date_custom|'):
        mess_id = int(data.split('|')[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিন খরচ যোগ করতে পারবেন!", show_alert=True)
            return
        context.user_data['action'] = f'expense_customdate_{mess_id}'
        await query.edit_message_text("🗓️ **তারিখ লিখুন** (যেমন: 2026-01-15):")
    
    elif data.startswith('renew_pick|'):
        old_mess_id = int(data.split('|')[1])
        if not is_admin(user_id, old_mess_id):
            await query.answer("❌ আপনি এই মেসের এডমিন নন!", show_alert=True)
            return
        old_info = get_mess_info(old_mess_id)
        if not old_info:
            await query.edit_message_text("❌ পুরনো মেসের তথ্য পাওয়া যায়নি।")
            return
        today = datetime.now(BD_TZ).strftime("%Y-%m-%d")
        keyboard = [
            [InlineKeyboardButton(f"📅 আজকে ({today})", callback_data=f'renew_date_today|{old_mess_id}')],
            [InlineKeyboardButton("🗓️ অন্য তারিখ লিখবো", callback_data=f'renew_date_custom|{old_mess_id}')]
        ]
        await query.edit_message_text(
            f"✅ {mess_display_label(old_info)} থেকে সদস্য কপি হবে\n\n"
            f"📅 **নতুন হিসাব কবে থেকে শুরু হবে?**\n(মাসের নাম শুরুর তারিখ অনুযায়ী অটোমেটিক বসে যাবে)",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode='Markdown'
        )
    
    elif data.startswith('renew_date_today|'):
        old_mess_id = int(data.split('|')[1])
        if not is_admin(user_id, old_mess_id):
            await query.answer("❌ আপনি এই মেসের এডমিন নন!", show_alert=True)
            return
        today = datetime.now(BD_TZ).strftime("%Y-%m-%d")
        await finalize_renew(query, context, user_id, old_mess_id, today, via_edit=True)
    
    elif data.startswith('renew_date_custom|'):
        old_mess_id = int(data.split('|')[1])
        if not is_admin(user_id, old_mess_id):
            await query.answer("❌ আপনি এই মেসের এডমিন নন!", show_alert=True)
            return
        context.user_data['action'] = f'renew_customdate|{old_mess_id}'
        await query.edit_message_text("🗓️ **তারিখ লিখুন** (যেমন: 2026-01-15):", parse_mode='Markdown')
    
    elif data.startswith('add_expense_'):
        mess_id = int(data.replace('add_expense_', ''))
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিন খরচ যোগ করতে পারবেন!", show_alert=True)
            return
        if is_mess_completed(mess_id):
            await query.edit_message_text("❌ এই মেস সম্পন্ন হয়েছে! খরচ যোগ করা যাবে না।")
            return
        context.user_data['action'] = f'expense_desc_{mess_id}'
        await query.edit_message_text("📝 **খরচের বিবরণ লিখুন:**")
    
    elif data.startswith('admin_panel_'):
        mess_id = int(data.replace('admin_panel_', ''))
        if not is_admin(user_id, mess_id):
            await query.answer("❌ আপনি এডমিন নন!", show_alert=True)
            return
        text, markup = build_admin_panel(mess_id)
        await query.edit_message_text(text, reply_markup=markup, parse_mode='Markdown')

    elif data.startswith('mess_settings|'):
        mess_id = int(data.split('|')[1])
        if not is_member_or_admin(user_id, mess_id):
            await query.answer("❌ আপনি এই মেসের সদস্য নন!", show_alert=True)
            return
        text, markup = build_mess_settings_view(mess_id, user_id)
        await query.edit_message_text(text, reply_markup=markup, parse_mode='Markdown')

    elif data.startswith('digest_toggle|'):
        mess_id = int(data.split('|')[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিন সবার জন্য বদলাতে পারবেন!", show_alert=True)
            return
        set_digest_enabled(mess_id, not is_digest_enabled(mess_id))
        text, markup = build_mess_settings_view(mess_id, user_id)
        await query.edit_message_text(text, reply_markup=markup, parse_mode='Markdown')

    elif data.startswith('my_digest_toggle|'):
        mess_id = int(data.split('|')[1])
        if not is_member_or_admin(user_id, mess_id):
            await query.answer("❌ আপনি এই মেসের সদস্য নন!", show_alert=True)
            return
        set_user_digest(mess_id, user_id, not is_user_digest_on(mess_id, user_id))
        text, markup = build_mess_settings_view(mess_id, user_id)
        await query.edit_message_text(text, reply_markup=markup, parse_mode='Markdown')

    elif data.startswith('end_self|'):
        mess_id = int(data.split('|')[1])
        if is_admin(user_id, mess_id):
            await query.answer("❌ এডমিন নিজে মেস শেষ করতে পারবেন না!", show_alert=True)
            return
        username = get_member_username(user_id, mess_id)
        if not username or username in get_ended_usernames(mess_id):
            await query.answer("❌ মেস শেষ করা যাচ্ছে না!", show_alert=True)
            return
        label = mess_display_label(get_mess_info(mess_id))
        keyboard = [
            [InlineKeyboardButton("✅ হ্যাঁ, মেস শেষ করব", callback_data=f'end_self_confirm|{mess_id}')],
            [InlineKeyboardButton("❌ না", callback_data=f'mess_settings|{mess_id}')]
        ]
        await query.edit_message_text(
            f"🏁 **{label}** — আপনার মেস শেষ করতে চান?\n\n"
            "• আপনি মেসেই থাকবেন, আগের জমা-মিল হিসাবে থাকবে\n"
            "• আপনার নামে আর নতুন জমা/মিল যোগ হবে না\n"
            "• রিনিউ করলে আপনি সাথে যাবেন",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown'
        )

    elif data.startswith('end_self_confirm|'):
        mess_id = int(data.split('|')[1])
        username = get_member_username(user_id, mess_id)
        if not username or is_admin(user_id, mess_id) or not end_member(mess_id, username, 'self'):
            await query.answer("❌ মেস শেষ করা যায়নি!", show_alert=True)
            return
        label = mess_display_label(get_mess_info(mess_id))
        await query.edit_message_text(
            f"🏁 আপনি **{label}** শেষ করেছেন।\n\nআপনি মেসে আছেন, কিন্তু আপনার নামে আর নতুন জমা/মিল যোগ হবে না। রিনিউ হলে সাথে যাবেন।",
            parse_mode='Markdown')
        for admin_uid, _ in get_admins(mess_id):
            try:
                await context.bot.send_message(
                    chat_id=admin_uid,
                    text=f"🏁 @{username} {label} শেষ করেছে।\nসে মেসে আছে ও হিসাবে আছে, তবে তার নামে নতুন জমা/মিল যোগ হবে না। রিনিউতে সাথে যাবে।")
            except Exception:
                pass

    elif data.startswith('end_member_list|'):
        mess_id = int(data.split('|')[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ আপনি এডমিন নন!", show_alert=True)
            return
        admin_ids = {uid for uid, _ in get_admins(mess_id)}
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT username, user_id FROM users WHERE mess_id = ? AND left_date IS NULL AND ended_date IS NULL", (mess_id,))
        candidates = [u for u, uid in cur.fetchall() if uid not in admin_ids]
        conn.close()
        if not candidates:
            await query.edit_message_text(
                "ℹ️ মেস শেষ করার মতো কোনো সক্রিয় সদস্য নেই।",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ব্যাক", callback_data=f'admin_panel_{mess_id}')]]))
            return
        keyboard = [[InlineKeyboardButton(f"@{u}", callback_data=f'end_member_ask|{mess_id}|{u}')] for u in candidates]
        keyboard.append([InlineKeyboardButton("🔙 ব্যাক", callback_data=f'admin_panel_{mess_id}')])
        await query.edit_message_text(
            "🏁 **কার মেস শেষ করবেন?**\n\nচলমান হিসাব পর্যন্ত সে থাকবে, কিন্তু আর নতুন জমা/মিল যোগ হবে না এবং রিনিউতে সে যাবে না।",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')

    elif data.startswith('end_member_ask|'):
        _, mid_s, uname = data.split('|', 2)
        mess_id = int(mid_s)
        if not is_admin(user_id, mess_id):
            await query.answer("❌ আপনি এডমিন নন!", show_alert=True)
            return
        keyboard = [
            [InlineKeyboardButton("✅ হ্যাঁ, মেস শেষ করুন", callback_data=f'end_member_do|{mess_id}|{uname}')],
            [InlineKeyboardButton("❌ না", callback_data=f'end_member_list|{mess_id}')]
        ]
        await query.edit_message_text(
            f"🏁 @{uname} এর মেস শেষ করবেন?\n\n"
            "• চলমান হিসাব পর্যন্ত সে মেসে ও হিসাবে (মাথাপিছু ভাগ সহ) থাকবে\n"
            "• তার নামে আর নতুন জমা/মিল যোগ হবে না\n"
            "• রিনিউ করলে সে নতুন মেসে যাবে না",
            reply_markup=InlineKeyboardMarkup(keyboard))

    elif data.startswith('end_member_do|'):
        _, mid_s, uname = data.split('|', 2)
        mess_id = int(mid_s)
        if not is_admin(user_id, mess_id):
            await query.answer("❌ আপনি এডমিন নন!", show_alert=True)
            return
        if not end_member(mess_id, uname, 'admin'):
            await query.edit_message_text(f"❌ @{uname} এর মেস শেষ করা যায়নি।")
            return
        label = mess_display_label(get_mess_info(mess_id))
        await query.edit_message_text(f"✅ @{uname} এর মেস শেষ করা হয়েছে।\nচলমান হিসাবে সে থাকবে, রিনিউতে যাবে না।")
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM users WHERE username = ? AND mess_id = ?", (uname, mess_id))
        row = cur.fetchone()
        conn.close()
        if row and row[0]:
            try:
                await context.bot.send_message(
                    chat_id=row[0],
                    text=f"🏁 এডমিন {label} এ আপনার মেস শেষ করেছেন।\nচলমান হিসাব পর্যন্ত আপনি থাকবেন, কিন্তু নতুন জমা/মিল যোগ হবে না এবং রিনিউতে যাবেন না।")
            except Exception:
                pass

    elif data.startswith('leave_mess|'):
        mess_id = int(data.split('|')[1])
        if is_admin(user_id, mess_id):
            await query.answer("❌ এডমিন সরাসরি মেস ছাড়তে পারবেন না — আগে অন্য এডমিন আপনাকে এডমিন থেকে বাদ দিন।", show_alert=True)
            return
        if not get_member_username(user_id, mess_id):
            await query.answer("❌ আপনি এই মেসের সদস্য নন!", show_alert=True)
            return
        label = mess_display_label(get_mess_info(mess_id))
        keyboard = [
            [InlineKeyboardButton("✅ হ্যাঁ, মেস ছাড়ব", callback_data=f'leave_confirm|{mess_id}')],
            [InlineKeyboardButton("❌ না", callback_data=f'mess_settings|{mess_id}')]
        ]
        await query.edit_message_text(
            f"🚪 **{label}** ছেড়ে দিতে চান?\n\n"
            "• আপনি আর মেস দেখতে বা রাতের আপডেট পাবেন না\n"
            "• আপনার আগের জমা ও মিলসহ হিসাব মেসের হিসাবে থেকে যাবে\n"
            "• এডমিন আবার যোগ করলে ফিরে আসতে পারবেন",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown'
        )

    elif data.startswith('leave_confirm|'):
        mess_id = int(data.split('|')[1])
        label = mess_display_label(get_mess_info(mess_id))
        username = leave_mess_member(user_id, mess_id)
        if not username:
            await query.answer("❌ মেস ছাড়া যায়নি!", show_alert=True)
            return
        await query.edit_message_text(f"🚪 আপনি **{label}** ছেড়ে দিয়েছেন।\n\nআপনার হিসাব মেসের হিসাবে থেকে যাবে।", parse_mode='Markdown')
        for admin_uid, _ in get_admins(mess_id):
            try:
                await context.bot.send_message(
                    chat_id=admin_uid,
                    text=f"🚪 @{username} {label} ছেড়ে গেছে।\nতার হিসাব মেসের হিসাবে থাকবে। হিসাব থেকে বাদ দিতে চাইলে ⚙️ এডমিন → ইউজার রিমুভ করুন।")
            except Exception:
                pass

    elif data.startswith('promote_user_'):
        mess_id = int(data.replace('promote_user_', ''))
        if not is_admin(user_id, mess_id):
            await query.answer("❌ আপনি এডমিন নন!", show_alert=True)
            return
        users = get_users(mess_id)
        if not users:
            await query.edit_message_text("❌ কোনো ইউজার নেই!")
            return
        keyboard = []
        for username, full_name in users:
            keyboard.append([InlineKeyboardButton(f"@{username}", callback_data=f'confirm_promote_{mess_id}_{username}')])
        keyboard.append([InlineKeyboardButton("🔙 ব্যাক", callback_data=f'admin_panel_{mess_id}')])
        await query.edit_message_text("👑 **কাকে এডমিন বানাবেন?**\n\n⚠️ তাকে আগে অন্তত একবার বটে /start করতে হবে।", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    
    elif data.startswith('confirm_promote_'):
        parts = data.split('_', 3)
        mess_id = int(parts[2])
        username = parts[3]
        if not is_admin(user_id, mess_id):
            await query.answer("❌ আপনি এডমিন নন!", show_alert=True)
            return
        try:
            chat = await context.bot.get_chat(f"@{username}")
            add_admin(chat.id, mess_id, username)
            await query.edit_message_text(f"✅ @{username} কে এডমিন করা হয়েছে!")
        except Exception:
            await query.edit_message_text(f"❌ @{username} কে এডমিন করা যায়নি।\n\nতাকে আগে বটে /start দিতে বলুন, তারপর আবার চেষ্টা করুন।")
        await show_main_menu(query.message, mess_id, user_id)
    
    elif data.startswith('demote_admin_'):
        mess_id = int(data.replace('demote_admin_', ''))
        if not is_admin(user_id, mess_id):
            await query.answer("❌ আপনি এডমিন নন!", show_alert=True)
            return
        admins = get_admins(mess_id)
        if not admins:
            await query.edit_message_text("❌ কোনো এডমিন নেই!")
            return
        keyboard = []
        for admin_id, admin_username in admins:
            label = f"@{admin_username}" if admin_username else str(admin_id)
            keyboard.append([InlineKeyboardButton(label, callback_data=f'confirmdemote_{mess_id}_{admin_id}')])
        keyboard.append([InlineKeyboardButton("🔙 ব্যাক", callback_data=f'admin_panel_{mess_id}')])
        await query.edit_message_text("👤 **কাকে এডমিন থেকে বাদ দেবেন?**", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    
    elif data.startswith('confirmdemote_'):
        parts = data.split('_')
        mess_id = int(parts[1])
        target_id = int(parts[2])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ আপনি এডমিন নন!", show_alert=True)
            return
        remove_admin(target_id, mess_id)
        await query.edit_message_text("✅ এডমিন বাদ দেওয়া হয়েছে!")
        await show_main_menu(query.message, mess_id, user_id)
    
    elif data.startswith('remove_user_'):
        mess_id = int(data.replace('remove_user_', ''))
        if not is_admin(user_id, mess_id):
            await query.answer("❌ আপনি এডমিন নন!", show_alert=True)
            return
        users = get_users(mess_id)
        if not users:
            await query.edit_message_text("❌ কোনো ইউজার নেই!")
            return
        left = get_left_usernames(mess_id)
        ended = get_ended_usernames(mess_id)
        keyboard = []
        for username, full_name in users:
            tag = " 🚪 (ছেড়ে গেছে)" if username in left else (" 🏁 (মেস শেষ)" if username in ended else "")
            keyboard.append([InlineKeyboardButton(f"@{username}{tag}", callback_data=f'confirmremove_{mess_id}_{username}')])
        keyboard.append([InlineKeyboardButton("🔙 ব্যাক", callback_data=f'admin_panel_{mess_id}')])
        await query.edit_message_text(
            "🗑️ **কোন ইউজার রিমুভ করবেন?**\n\n⚠️ রিমুভ করলে তার জমা ও মিল হিসাব থেকে বাদ যাবে। "
            "শুধু মেস ছাড়তে চাইলে সে নিজেই ⚙️ সেটিংস থেকে ছাড়তে পারবে (তখন হিসাবে থাকবে)।",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    
    elif data.startswith('confirmremove_'):
        parts = data.split('_', 2)
        mess_id = int(parts[1])
        username = parts[2]
        if not is_admin(user_id, mess_id):
            await query.answer("❌ আপনি এডমিন নন!", show_alert=True)
            return
        remove_user(username, mess_id)
        await query.edit_message_text(f"✅ @{username} কে রিমুভ করা হয়েছে!")
        await show_main_menu(query.message, mess_id, user_id)
    
    elif data.startswith('summary_'):
        mess_id = int(data.replace('summary_', ''))
        if not is_member_or_admin(user_id, mess_id):
            await query.answer("❌ আপনি এই মেসের সদস্য নন!", show_alert=True)
            return
        await show_summary(query, mess_id)
    
    elif data.startswith('history_'):
        mess_id = int(data.replace('history_', ''))
        if not is_member_or_admin(user_id, mess_id):
            await query.answer("❌ আপনি এই মেসের সদস্য নন!", show_alert=True)
            return
        await show_history(query, mess_id)
    
    elif data.startswith('gen_report|'):
        mess_id = int(data.split('|')[1])
        if not is_member_or_admin(user_id, mess_id):
            await query.answer("❌ আপনি এই মেসের সদস্য নন!", show_alert=True)
            return
        await query.edit_message_text("⏳ **PDF রিপোর্ট তৈরি হচ্ছে...** দয়া করে অপেক্ষা করুন।")
        try:
            mess_type_pdf = get_mess_info(mess_id).get('mess_type', 'simple')
            pdf_buffer = generate_debt_pdf_report(mess_id) if mess_type_pdf == 'debt' else generate_pdf_report(mess_id)
            await query.message.reply_document(
                document=pdf_buffer,
                filename=f"mess_report_{mess_id}_{bd_now().strftime('%Y%m%d')}.pdf",
                caption=f"📄 {mess_display_label(get_mess_info(mess_id))} এর ফাইনাল রিপোর্ট"
            )
            await query.delete_message()
        except Exception as e:
            await query.edit_message_text(f"❌ PDF তৈরি করতে সমস্যা হয়েছে: {str(e)}")

    elif data.startswith('pdf_report_'):
        mess_id = int(data.replace('pdf_report_', ''))
        if not is_member_or_admin(user_id, mess_id):
            await query.answer("❌ আপনি এই মেসের সদস্য নন!", show_alert=True)
            return
        await query.edit_message_text("⏳ **PDF রিপোর্ট তৈরি হচ্ছে...** দয়া করে অপেক্ষা করুন।")
        try:
            mess_type_pdf = get_mess_info(mess_id).get('mess_type', 'simple')
            pdf_buffer = generate_debt_pdf_report(mess_id) if mess_type_pdf == 'debt' else generate_pdf_report(mess_id)
            await query.message.reply_document(
                document=pdf_buffer,
                filename=f"mess_report_{mess_id}_{bd_now().strftime('%Y%m%d')}.pdf",
                caption=f"📄 {mess_display_label(get_mess_info(mess_id))} এর ফাইনাল রিপোর্ট"
            )
            await query.delete_message()
        except Exception as e:
            await query.edit_message_text(f"❌ PDF তৈরি করতে সমস্যা হয়েছে: {str(e)}")
    
    elif data.startswith('end_mess_'):
        mess_id = int(data.replace('end_mess_', ''))
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিন মেস শেষ করতে পারবেন!", show_alert=True)
            return
        await query.edit_message_text("📅 **মেস শেষ করার তারিখ লিখুন** (যেমন: 2026-01-31):\n\n⚠️ মনে রাখবেন: একবার শেষ করলে আর ডিপোজিট/খরচ যোগ করা যাবে না!")
        context.user_data['action'] = f'end_mess_{mess_id}'
    
    elif data.startswith('back_main_'):
        mess_id = int(data.replace('back_main_', ''))
        await show_main_menu(query.message, mess_id, user_id)

    elif data.startswith('debt_add|'):
        mess_id = int(data.split('|', 1)[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিনই এন্ট্রি যুক্ত করতে পারবেন!", show_alert=True)
            return
        await _debt_show_person_picker(query, context, mess_id, edit=True)

    elif data.startswith('debt_newname|'):
        mess_id = int(data.split('|', 1)[1])
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিনই এন্ট্রি যুক্ত করতে পারবেন!", show_alert=True)
            return
        context.user_data['debt_mess_id'] = mess_id
        context.user_data['action'] = f'debt_newname|{mess_id}'
        await query.edit_message_text("✍️ **নাম লিখুন:**", parse_mode='Markdown')

    elif data.startswith('debt_pick|'):
        _, mess_id_s, person_name = data.split('|', 2)
        mess_id = int(mess_id_s)
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিনই এন্ট্রি যুক্ত করতে পারবেন!", show_alert=True)
            return
        await _debt_ask_direction(query, context, mess_id, person_name, edit=True)

    elif data.startswith('debt_dir|'):
        _, mess_id_s, direction = data.split('|', 2)
        mess_id = int(mess_id_s)
        if not is_admin(user_id, mess_id):
            await query.answer("❌ শুধুমাত্র এডমিনই এন্ট্রি যুক্ত করতে পারবেন!", show_alert=True)
            return
        context.user_data['debt_direction'] = direction
        context.user_data['action'] = f'debt_amount|{mess_id}'
        await query.edit_message_text(
            f"💵 **{context.user_data.get('debt_person')}** এর পরিমাণ লিখুন (শুধু সংখ্যা):",
            parse_mode='Markdown'
        )

    elif data.startswith('debt_list|'):
        mess_id = int(data.split('|', 1)[1])
        if not is_member_or_admin(user_id, mess_id):
            await query.answer("❌ আপনি এই মেসের সদস্য নন!", show_alert=True)
            return
        await _debt_show_list(query, context, mess_id, edit=True)

    elif data.startswith('debt_view|'):
        _, mess_id_s, person_name = data.split('|', 2)
        mess_id = int(mess_id_s)
        if not is_member_or_admin(user_id, mess_id):
            await query.answer("❌ আপনি এই মেসের সদস্য নন!", show_alert=True)
            return
        await _debt_show_person_detail(query, context, mess_id, person_name, edit=True)

    elif data.startswith('debt_editentry|'):
        entry_id = int(data.split('|', 1)[1])
        entry = get_debt_entry(entry_id)
        if not entry or not is_admin(user_id, entry['mess_id']):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        keyboard = [
            [InlineKeyboardButton("💵 পরিমাণ পরিবর্তন", callback_data=f'debt_edit_amt|{entry_id}')],
            [InlineKeyboardButton("🔁 ধরন পরিবর্তন (বাড়লো ⇄ ফেরত)", callback_data=f'debt_edit_dir|{entry_id}')],
            [InlineKeyboardButton("📝 নোট পরিবর্তন", callback_data=f'debt_edit_note|{entry_id}')],
            [InlineKeyboardButton("🔙 ব্যাক", callback_data=f"debt_view|{entry['mess_id']}|{entry['person_name']}")]
        ]
        await query.edit_message_text(
            f"✏️ **#{entry_id} এন্ট্রি এডিট**\n\n{entry['entry_date']} — {entry['amount']:.2f} টাকা"
            + (f" ({entry['note']})" if entry['note'] else ""),
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown'
        )

    elif data.startswith('debt_edit_amt|'):
        entry_id = int(data.split('|', 1)[1])
        entry = get_debt_entry(entry_id)
        if not entry or not is_admin(user_id, entry['mess_id']):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        context.user_data['action'] = f'debt_editamount|{entry_id}'
        await query.edit_message_text("💵 নতুন পরিমাণ লিখুন:")

    elif data.startswith('debt_edit_dir|'):
        entry_id = int(data.split('|', 1)[1])
        entry = get_debt_entry(entry_id)
        if not entry or not is_admin(user_id, entry['mess_id']):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        new_dir = 'decrease' if entry['direction'] == 'increase' else 'increase'
        update_debt_entry(entry_id, direction=new_dir)
        await query.answer("✅ ধরন পরিবর্তন হয়েছে!")
        await _debt_show_person_detail(query, context, entry['mess_id'], entry['person_name'], edit=True)

    elif data.startswith('debt_edit_note|'):
        entry_id = int(data.split('|', 1)[1])
        entry = get_debt_entry(entry_id)
        if not entry or not is_admin(user_id, entry['mess_id']):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        context.user_data['action'] = f'debt_editnote|{entry_id}'
        await query.edit_message_text("📝 নতুন নোট লিখুন (না রাখতে চাইলে 'স্কিপ' লিখুন):")

    elif data.startswith('debt_delentry_confirm|'):
        entry_id = int(data.split('|', 1)[1])
        entry = get_debt_entry(entry_id)
        if not entry or not is_admin(user_id, entry['mess_id']):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        delete_debt_entry(entry_id)
        await query.answer("✅ এন্ট্রি ডিলিট হয়েছে!")
        await _debt_show_person_detail(query, context, entry['mess_id'], entry['person_name'], edit=True)

    elif data.startswith('debt_delentry|'):
        entry_id = int(data.split('|', 1)[1])
        entry = get_debt_entry(entry_id)
        if not entry or not is_admin(user_id, entry['mess_id']):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        keyboard = [
            [InlineKeyboardButton("✅ হ্যাঁ, ডিলিট করুন", callback_data=f'debt_delentry_confirm|{entry_id}')],
            [InlineKeyboardButton("❌ না", callback_data=f"debt_view|{entry['mess_id']}|{entry['person_name']}")]
        ]
        await query.edit_message_text(
            f"⚠️ **#{entry_id} এন্ট্রি ({entry['amount']:.2f} টাকা) ডিলিট করতে চান?**",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown'
        )

    elif data.startswith('debt_delperson_confirm|'):
        _, mess_id_s, person_name = data.split('|', 2)
        mess_id = int(mess_id_s)
        if not is_admin(user_id, mess_id):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        if delete_debt_person(mess_id, person_name):
            await query.answer("✅ ডিলিট হয়েছে!")
            await _debt_show_list(query, context, mess_id, edit=True)
        else:
            await query.answer("❌ ব্যালেন্স ০ না হলে ডিলিট করা যাবে না!", show_alert=True)
            await _debt_show_person_detail(query, context, mess_id, person_name, edit=True)

    elif data.startswith('debt_delperson|'):
        _, mess_id_s, person_name = data.split('|', 2)
        mess_id = int(mess_id_s)
        if not is_admin(user_id, mess_id):
            await query.answer("❌ অনুমতি নেই!", show_alert=True)
            return
        balance = get_debt_balance(mess_id, person_name)
        if round(balance, 2) != 0:
            await query.answer("❌ ব্যালেন্স ০ না হলে ডিলিট করা যাবে না!", show_alert=True)
            return
        keyboard = [
            [InlineKeyboardButton("✅ হ্যাঁ, ডিলিট করুন", callback_data=f'debt_delperson_confirm|{mess_id}|{person_name}')],
            [InlineKeyboardButton("❌ না", callback_data=f'debt_view|{mess_id}|{person_name}')]
        ]
        await query.edit_message_text(
            f"⚠️ **{person_name}** কে ডিলিট করতে চান? (ব্যালেন্স ০)",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown'
        )

def build_summary_text(mess_id):
    users = get_users(mess_id)
    total_dep = get_total_deposits(mess_id)
    total_exp = get_total_expenses(mess_id)
    balance = get_balance(mess_id)
    mess_info = get_mess_info(mess_id)
    
    if not mess_info:
        return None
    
    text = f"📊 **মেসের সারাংশ**\n"
    text += f"🆔 মেস: {mess_display_label(mess_info)}\n"
    text += f"📅 মাস: {mess_info['month_name']}\n"
    text += f"📅 সময়কাল: {mess_info['start_date']} - {mess_info['end_date']}\n"
    text += "="*30 + "\n\n"
    
    left = get_left_usernames(mess_id)
    ended = get_ended_usernames(mess_id)
    def _tag(u):
        if u in left:
            return " 🚪"
        if u in ended:
            return " 🏁"
        return ""

    text += "💰 **ডিপোজিটের তালিকা:**\n"
    if users:
        for username, full_name in users:
            dep = get_user_deposits(username, mess_id)
            text += f"  @{username}{_tag(username)}: {dep:.2f} টাকা\n"
    else:
        text += "  (কোনো ইউজার নেই)\n"
    
    text += f"\n📈 **মোট ডিপোজিট:** {total_dep:.2f} টাকা"
    text += f"\n📉 **মোট খরচ:** {total_exp:.2f} টাকা"
    text += f"\n💵 **অবশিষ্ট:** {balance:.2f} টাকা"
    
    if balance < 0:
        text += "\n\n⚠️ *সতর্কতা: খরচ ডিপোজিটের চেয়ে বেশি!*"
    
    mess_type = mess_info.get('mess_type', 'simple')
    
    if mess_type == 'student' and users:
        s_date = mess_info['start_date']
        e_date = mess_info['end_date'] if mess_info['end_date'] != 'চলমান' else bd_now().strftime("%Y-%m-%d")
        daily_totals = get_daily_mill_totals(mess_id, s_date, e_date)
        if daily_totals:
            text += "\n\n🍽️ **সাম্প্রতিক দিনের মোট মিল:**\n"
            for d in sorted(daily_totals.keys())[-7:]:
                text += f"  {d}: {daily_totals[d]:g} মিল\n"
        total_mills = get_total_mills(mess_id, s_date, e_date)
        if total_mills > 0:
            per_mill = total_exp / total_mills
            text += f"\n🧮 **মিল হিসাব**\n"
            text += f"মোট খরচ {total_exp:.2f} ÷ মোট {total_mills:g} মিল = প্রতি মিল {per_mill:.2f} টাকা\n"
            for username, full_name in users:
                dep = get_user_deposits(username, mess_id)
                user_mills = get_user_mill_total(mess_id, username, s_date, e_date)
                diff = dep - (user_mills * per_mill)
                if diff >= 0:
                    text += f"  @{username}{_tag(username)}: {user_mills:g} মিল, +{diff:.2f} টাকা (ফেরত পাবে)\n"
                else:
                    text += f"  @{username}{_tag(username)}: {user_mills:g} মিল, {diff:.2f} টাকা (দিতে হবে)\n"
    
    # মাথাপিছু হিসাব — শুধু খরচ ৫০০০ টাকা বা তার বেশি হলে দেখাবে (simple/personal মেসের জন্য)
    if mess_type != 'student' and users and total_exp >= 5000:
        per_head = total_exp / len(users)
        text += f"\n\n🧮 **মাথাপিছু হিসাব**\n"
        text += f"মোট খরচ {total_exp:.2f} ÷ {len(users)} জন = মাথাপিছু {per_head:.2f} টাকা\n"
        for username, full_name in users:
            dep = get_user_deposits(username, mess_id)
            diff = dep - per_head
            if diff >= 0:
                text += f"  @{username}{_tag(username)}: +{diff:.2f} টাকা (ফেরত পাবে)\n"
            else:
                text += f"  @{username}{_tag(username)}: {diff:.2f} টাকা (দিতে হবে)\n"

    if left or ended:
        legend = []
        if left:
            legend.append("🚪 = মেস ছেড়ে গেছে")
        if ended:
            legend.append("🏁 = মেস শেষ করেছে")
        text += "\n\n" + ", ".join(legend) + " — তবে চলমান হিসাবে আছে"

    return text

async def show_summary(query, mess_id):
    text = build_summary_text(mess_id)
    if text is None:
        await query.edit_message_text("❌ মেস তথ্য পাওয়া যায়নি!")
        return
    await query.edit_message_text(text, parse_mode='Markdown')

def build_history_text(mess_id):
    """মেস শুরু থেকে এখন পর্যন্ত সব ডিপোজিট+খরচ একসাথে, তারিখ অনুযায়ী ক্রমানুসারে (পুরনো থেকে নতুন)"""
    deposits = get_all_deposits_asc(mess_id)
    expenses = get_all_expenses_asc(mess_id)

    events = []
    for username, amount, date, note in deposits:
        events.append((date, f"💰 @{username}: {amount:.2f} টাকা জমা"))
    for desc, amount, date, added_by in expenses:
        by_text = f" (যোগ করেছেন @{added_by})" if added_by else ""
        events.append((date, f"💸 {desc}: {amount:.2f} টাকা খরচ{by_text}"))
    events.sort(key=lambda e: e[0])

    text = f"📋 মেসের হিস্টোরি ({mess_display_label(get_mess_info(mess_id))})\n"
    text += "="*30 + "\n\n"

    if events:
        for date, line in events:
            text += f"📅 {date}\n{line}\n\n"
    else:
        text += "(এখনো কোনো লেনদেন নেই)\n"

    return text.rstrip()

def split_long_text(text, limit=3500):
    """টেলিগ্রামের মেসেজ-লেন্থ সীমার জন্য লম্বা টেক্সটকে লাইন-বাউন্ডারিতে কয়েকটা অংশে ভাগ করে"""
    if len(text) <= limit:
        return [text]
    parts = []
    current = ""
    for line in text.split("\n"):
        if len(current) + len(line) + 1 > limit:
            parts.append(current.rstrip())
            current = ""
        current += line + "\n"
    if current.strip():
        parts.append(current.rstrip())
    return parts

async def show_history(query, mess_id):
    text = build_history_text(mess_id)
    chunks = split_long_text(text)
    await query.edit_message_text(chunks[0])
    for chunk in chunks[1:]:
        await query.message.reply_text(chunk)

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    
    if text in MENU_BUTTON_ACTIONS:
        context.user_data['action'] = None
        await MENU_BUTTON_ACTIONS[text](update, context)
        return
    
    action = context.user_data.get('action')
    
    if not action:
        return
    
    if action == 'new_mess_customdate':
        try:
            start_date = text.strip()
            datetime.strptime(start_date, "%Y-%m-%d")
            context.user_data['action'] = None
            await finalize_new_mess(update.message, context, update.effective_user, start_date, via_edit=False)
        except ValueError:
            await update.message.reply_text("❌ ভুল ফরম্যাট! তারিখটি YYYY-MM-DD ফরম্যাটে দিন (যেমন: 2026-01-15)।")
    
    elif action.startswith('renew_customdate|'):
        old_mess_id = int(action.split('|')[1])
        if not is_admin(update.effective_user.id, old_mess_id):
            context.user_data['action'] = None
            return
        try:
            start_date = text.strip()
            datetime.strptime(start_date, "%Y-%m-%d")
            context.user_data['action'] = None
            await finalize_renew(update.message, context, update.effective_user.id, old_mess_id, start_date, via_edit=False)
        except ValueError:
            await update.message.reply_text("❌ ভুল ফরম্যাট! তারিখটি YYYY-MM-DD ফরম্যাটে দিন (যেমন: 2026-01-15)।")
    
    elif action.startswith('end_mess_'):
        mess_id = int(action.replace('end_mess_', ''))
        if not is_admin(update.effective_user.id, mess_id):
            context.user_data['action'] = None
            return
        try:
            end_date = text
            datetime.strptime(end_date, "%Y-%m-%d")
            complete_mess(mess_id, end_date)
            context.user_data['action'] = None
            await update.message.reply_text(f"✅ **{mess_display_label(get_mess_info(mess_id))} সম্পন্ন হয়েছে!**\n📅 শেষ তারিখ: {end_date}\n\nফাইনাল রিপোর্ট দেখতে '📄 ফাইনাল রিপোর্ট (PDF)' বাটনে ক্লিক করুন।")
            await show_main_menu(update.message, mess_id, update.effective_user.id)
        except ValueError:
            await update.message.reply_text("❌ ভুল ফরম্যাট! তারিখটি YYYY-MM-DD ফরম্যাটে দিন।")
    
    elif action.startswith('meal_custom_text|'):
        _, mess_id_s, meal = action.split('|')
        mess_id = int(mess_id_s)
        try:
            value = float(text.strip())
            if value < 0:
                raise ValueError
            context.user_data.setdefault('meal_values', {})[meal] = value
            context.user_data['action'] = None
            idx = MEAL_ORDER.index(meal)
            if idx + 1 < len(MEAL_ORDER):
                await ask_meal_step(update.message, context, mess_id, MEAL_ORDER[idx + 1], edit=False)
            else:
                username = context.user_data.get('meal_username') or (update.effective_user.username or update.effective_user.first_name)
                await _finish_meal_preset(update.message, context, mess_id, username)
        except ValueError:
            await update.message.reply_text("❌ দয়া করে ০ বা তার বেশি একটি সংখ্যা দিন (যেমন: 0, 0.5, 1):")
    
    elif action.startswith('mill_custom_date|'):
        mess_id = int(action.split('|')[1])
        if not is_admin(update.effective_user.id, mess_id):
            context.user_data['action'] = None
            return
        try:
            mill_date = text.strip()
            datetime.strptime(mill_date, "%Y-%m-%d")
            context.user_data['action'] = None
            await start_mill_exception_flow(update.message, context, mess_id, mill_date)
        except ValueError:
            await update.message.reply_text("❌ ভুল ফরম্যাট! তারিখটি YYYY-MM-DD ফরম্যাটে দিন (যেমন: 2026-01-15)।")
    
    elif action.startswith('mill_custom_value|'):
        _, mess_id_s, username = action.split('|')
        mess_id = int(mess_id_s)
        try:
            value = float(text.strip())
            if value < 0:
                raise ValueError
            context.user_data.setdefault('mill_exceptions', {})[username] = value
            context.user_data['action'] = None
            await show_mill_exception_menu(update.message, context, mess_id, edit=False)
        except ValueError:
            await update.message.reply_text("❌ দয়া করে ০ বা তার বেশি একটি সংখ্যা দিন (যেমন: 0, 0.5, 1, 2):")
    
    elif action.startswith('add_user_'):
        mess_id = int(action.replace('add_user_', ''))
        if not is_admin(update.effective_user.id, mess_id):
            await update.message.reply_text("❌ শুধুমাত্র এডমিন ইউজার যোগ করতে পারবেন!")
            context.user_data['action'] = None
            return
        username = text.replace('@', '').strip()
        resolved_id = None
        try:
            chat = await context.bot.get_chat(f"@{username}")
            resolved_id = chat.id
        except Exception:
            resolved_id = None
        if add_user(username, mess_id, user_id=resolved_id):
            if resolved_id:
                await update.message.reply_text(f"✅ @{username} যোগ করা হয়েছে!")
            else:
                await update.message.reply_text(
                    f"✅ @{username} যোগ করা হয়েছে!\n\n"
                    f"⚠️ তাকে একবার এই বটে /start দিতে বলুন — তাহলেই মেসটা তার কাছে দেখা যাবে।"
                )
        else:
            await update.message.reply_text(f"❌ @{username} আগেই আছে!")
        context.user_data['action'] = None
        await show_main_menu(update.message, mess_id, update.effective_user.id)

    elif action.startswith('deposit_amount_'):
        mess_id = int(action.replace('deposit_amount_', ''))
        try:
            amount = float(text)
            username = context.user_data.get('deposit_user')
            add_deposit(username, amount, mess_id)
            await update.message.reply_text(f"✅ @{username} এর {amount:.2f} টাকা ডিপোজিট হয়েছে!\n💰 বর্তমান ব্যালেন্স: {get_balance(mess_id):.2f} টাকা")
            context.user_data['action'] = None
            await show_main_menu(update.message, mess_id, update.effective_user.id)
        except ValueError:
            await update.message.reply_text("❌ দয়া করে সঠিক সংখ্যা দিন!")
    
    elif action.startswith('expense_desc_'):
        mess_id = int(action.replace('expense_desc_', ''))
        context.user_data['expense_desc'] = text
        context.user_data['expense_mess_id'] = mess_id
        context.user_data['action'] = f'expense_amount_{mess_id}'
        await update.message.reply_text(f"💸 '{text}' খরচের পরিমাণ লিখুন (শুধু সংখ্যা):")
    
    elif action.startswith('expense_amount_'):
        mess_id = int(action.replace('expense_amount_', ''))
        if not is_admin(update.effective_user.id, mess_id):
            await update.message.reply_text("❌ শুধুমাত্র এডমিন খরচ যোগ করতে পারবেন!")
            context.user_data['action'] = None
            return
        try:
            amount = float(text)
            context.user_data['expense_amount'] = amount
            context.user_data['action'] = None
            today = bd_now().strftime("%Y-%m-%d")
            keyboard = [
                [InlineKeyboardButton(f"📅 আজকে ({today})", callback_data=f'expense_date_today|{mess_id}')],
                [InlineKeyboardButton("🗓️ অন্য তারিখ লিখবো", callback_data=f'expense_date_custom|{mess_id}')]
            ]
            await update.message.reply_text("📅 কোন তারিখের খরচ এটা?", reply_markup=InlineKeyboardMarkup(keyboard))
        except ValueError:
            await update.message.reply_text("❌ দয়া করে সঠিক সংখ্যা দিন!")
    
    elif action.startswith('expense_customdate_'):
        mess_id = int(action.replace('expense_customdate_', ''))
        if not is_admin(update.effective_user.id, mess_id):
            context.user_data['action'] = None
            return
        try:
            expense_date = text.strip()
            datetime.strptime(expense_date, "%Y-%m-%d")
            desc = context.user_data.get('expense_desc')
            amount = context.user_data.get('expense_amount')
            add_expense(desc, amount, mess_id, update.effective_user.username or "User", date=f"{expense_date} 00:00")
            context.user_data['action'] = None
            await update.message.reply_text(
                f"✅ '{desc}' খরচ {amount:.2f} টাকা যোগ হয়েছে! (তারিখ: {expense_date})\n"
                f"💰 বর্তমান ব্যালেন্স: {get_balance(mess_id):.2f} টাকা"
            )
            await show_main_menu(update.message, mess_id, update.effective_user.id)
        except ValueError:
            await update.message.reply_text("❌ ভুল ফরম্যাট! তারিখটি YYYY-MM-DD ফরম্যাটে দিন (যেমন: 2026-01-15)।")

    elif action.startswith('debt_newname|'):
        mess_id = int(action.split('|', 1)[1])
        if not is_admin(update.effective_user.id, mess_id):
            context.user_data['action'] = None
            return
        person_name = text.strip()
        if not person_name:
            await update.message.reply_text("❌ একটা নাম লিখুন।")
            return
        context.user_data['action'] = None
        await _debt_ask_direction(update.message, context, mess_id, person_name, edit=False)

    elif action.startswith('debt_amount|'):
        mess_id = int(action.split('|', 1)[1])
        if not is_admin(update.effective_user.id, mess_id):
            context.user_data['action'] = None
            return
        try:
            amount = float(text.strip())
            if amount <= 0:
                raise ValueError
            context.user_data['debt_amount'] = amount
            context.user_data['action'] = f'debt_note|{mess_id}'
            await update.message.reply_text("📝 নোট লিখতে চাইলে লিখুন, নাহলে 'স্কিপ' লিখুন:")
        except ValueError:
            await update.message.reply_text("❌ দয়া করে ০ এর বেশি একটি সংখ্যা দিন!")

    elif action.startswith('debt_note|'):
        mess_id = int(action.split('|', 1)[1])
        if not is_admin(update.effective_user.id, mess_id):
            context.user_data['action'] = None
            return
        note = text.strip()
        if note.lower() in ('স্কিপ', 'skip', '-'):
            note = None
        person_name = context.user_data.get('debt_person')
        direction = context.user_data.get('debt_direction')
        amount = context.user_data.get('debt_amount')
        add_debt_entry(mess_id, person_name, direction, amount, note=note, created_by=update.effective_user.id)
        context.user_data['action'] = None
        balance = get_debt_balance(mess_id, person_name)
        await update.message.reply_text(
            f"✅ **{person_name}** এর এন্ট্রি যুক্ত হয়েছে!\n💰 বর্তমান ব্যালেন্স: {_debt_balance_label(balance)}",
            parse_mode='Markdown'
        )
        await _debt_show_person_detail(update.message, context, mess_id, person_name, edit=False)

    elif action.startswith('debt_editamount|'):
        entry_id = int(action.split('|', 1)[1])
        entry = get_debt_entry(entry_id)
        if not entry or not is_admin(update.effective_user.id, entry['mess_id']):
            context.user_data['action'] = None
            return
        try:
            amount = float(text.strip())
            if amount <= 0:
                raise ValueError
            update_debt_entry(entry_id, amount=amount)
            context.user_data['action'] = None
            await update.message.reply_text("✅ পরিমাণ পরিবর্তন হয়েছে!")
            await _debt_show_person_detail(update.message, context, entry['mess_id'], entry['person_name'], edit=False)
        except ValueError:
            await update.message.reply_text("❌ দয়া করে ০ এর বেশি একটি সংখ্যা দিন!")

    elif action.startswith('debt_editnote|'):
        entry_id = int(action.split('|', 1)[1])
        entry = get_debt_entry(entry_id)
        if not entry or not is_admin(update.effective_user.id, entry['mess_id']):
            context.user_data['action'] = None
            return
        note = text.strip()
        if note.lower() in ('স্কিপ', 'skip', '-'):
            note = None
        update_debt_entry(entry_id, note=note)
        context.user_data['action'] = None
        await update.message.reply_text("✅ নোট পরিবর্তন হয়েছে!")
        await _debt_show_person_detail(update.message, context, entry['mess_id'], entry['person_name'], edit=False)

async def myaccounts_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    view = build_myaccounts_view(update.effective_user.id)
    if not view:
        await update.message.reply_text("📭 আপনি কোনো মেসের সাথে যুক্ত নন। /new দিয়ে নতুন শুরু করুন, অথবা /import দিয়ে ব্যাকআপ ফাইল থেকে ফিরিয়ে আনুন।")
        return
    text, markup = view
    await update.message.reply_text(text, reply_markup=markup, parse_mode='Markdown')

async def _active_mess_or_prompt(update: Update):
    """বর্তমান সক্রিয় মেস রিটার্ন করে; না থাকলে ইউজারকে জানিয়ে None রিটার্ন করে।"""
    user_id = update.effective_user.id
    mess_id = get_current_mess_id(user_id)
    if not mess_id or not get_mess_info(mess_id) or not is_member_or_admin(user_id, mess_id):
        await update.message.reply_text(
            "❌ কোনো সক্রিয় মেস নেই।\n\n📂 /myaccounts দিয়ে বেছে নিন অথবা 🆕 /new দিয়ে নতুন শুরু করুন।"
        )
        return None
    return mess_id

async def adduser_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mess_id = await _active_mess_or_prompt(update)
    if not mess_id:
        return
    user_id = update.effective_user.id
    if not is_admin(user_id, mess_id):
        await update.message.reply_text("❌ শুধুমাত্র এডমিন ইউজার যোগ করতে পারবেন!")
        return
    if is_mess_completed(mess_id):
        await update.message.reply_text("❌ এই মেস সম্পন্ন হয়েছে! নতুন ইউজার যোগ করা যাবে না।")
        return
    mess_info = get_mess_info(mess_id)
    if mess_info.get('mess_type') == 'personal':
        await update.message.reply_text("❌ এটি একটি ব্যক্তিগত (Personal) হিসাব — এখানে আলাদা ইউজার যোগ করার দরকার নেই, শুধু আপনার নিজের হিসাবই থাকে।")
        return
    if mess_info.get('mess_type') == 'debt':
        await update.message.reply_text("❌ এই মেসে নতুন সদস্য যুক্ত করার প্রয়োজন নেই — বরং /debt_add দিয়ে নাম লিখে/বেছে নিয়ে ধার-দেনার হিসাব যুক্ত করুন।")
        return
    context.user_data['action'] = f'add_user_{mess_id}'
    await update.message.reply_text("👤 **ইউজার যোগ করুন**\n\n@username লিখুন (যেমন: @rahim):")

async def deposit_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mess_id = await _active_mess_or_prompt(update)
    if not mess_id:
        return
    user_id = update.effective_user.id
    if not is_admin(user_id, mess_id):
        await update.message.reply_text("❌ শুধুমাত্র এডমিন ডিপোজিট যোগ করতে পারবেন!")
        return
    if is_mess_completed(mess_id):
        await update.message.reply_text("❌ এই মেস সম্পন্ন হয়েছে! ডিপোজিট করা যাবে না।")
        return
    users = get_active_users(mess_id)
    if not users:
        await update.message.reply_text("❌ কোনো সক্রিয় ইউজার নেই! আগে /adduser দিয়ে ইউজার যোগ করুন।\n(মেস শেষ করা বা ছেড়ে যাওয়া সদস্যের নামে নতুন জমা যোগ করা যায় না)")
        return
    if len(users) == 1:
        username = users[0][0]
        context.user_data['deposit_user'] = username
        context.user_data['deposit_mess_id'] = mess_id
        context.user_data['action'] = f'deposit_amount_{mess_id}'
        await update.message.reply_text("💵 জমার পরিমাণ লিখুন (শুধু সংখ্যা):")
        return
    keyboard = []
    for username, full_name in users:
        keyboard.append([InlineKeyboardButton(f"@{username}", callback_data=f'deposit_user_{mess_id}_{username}')])
    await update.message.reply_text("👤 **কে ডিপোজিট করবেন?**", reply_markup=InlineKeyboardMarkup(keyboard))

async def summary_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mess_id = await _active_mess_or_prompt(update)
    if not mess_id:
        return
    text = build_summary_text(mess_id)
    await update.message.reply_text(text or "❌ মেস তথ্য পাওয়া যায়নি!", parse_mode='Markdown')

async def addexpense_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mess_id = await _active_mess_or_prompt(update)
    if not mess_id:
        return
    user_id = update.effective_user.id
    if not is_admin(user_id, mess_id):
        await update.message.reply_text("❌ শুধুমাত্র এডমিন খরচ যোগ করতে পারবেন!")
        return
    if is_mess_completed(mess_id):
        await update.message.reply_text("❌ এই মেস সম্পন্ন হয়েছে! খরচ যোগ করা যাবে না।")
        return
    context.user_data['action'] = f'expense_desc_{mess_id}'
    await update.message.reply_text("📝 **খরচের বিবরণ লিখুন:**")

async def history_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mess_id = await _active_mess_or_prompt(update)
    if not mess_id:
        return
    for chunk in split_long_text(build_history_text(mess_id)):
        await update.message.reply_text(chunk)

async def report_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    messes = sort_messes_grouped_by_type(get_user_messes(user_id))
    if not messes:
        await update.message.reply_text("📭 আপনি কোনো মেসের সাথে যুক্ত নন। /new দিয়ে নতুন শুরু করুন, অথবা /import দিয়ে ব্যাকআপ ফাইল থেকে ফিরিয়ে আনুন।")
        return
    active_mess_id = get_current_mess_id(user_id)
    if len(messes) == 1:
        await _generate_and_send_report(update.message, messes[0]['id'])
        return
    keyboard = []
    for mess in messes:
        status = "🟢" if mess['end_date'] == 'চলমান' else "✅"
        current_tag = " (চলমান)" if mess['id'] == active_mess_id else ""
        keyboard.append([InlineKeyboardButton(
            f"{status} {mess_display_label(mess)} - {mess['month_name']}{current_tag}",
            callback_data=f'gen_report|{mess["id"]}'
        )])
    await update.message.reply_text(
        "📄 **কোন মেসের জন্য PDF রিপোর্ট চান?**",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode='Markdown'
    )

async def _generate_and_send_report(message, mess_id):
    status_msg = await message.reply_text("⏳ **PDF রিপোর্ট তৈরি হচ্ছে...** দয়া করে অপেক্ষা করুন।")
    try:
        mess_type = get_mess_info(mess_id).get('mess_type', 'simple')
        pdf_buffer = generate_debt_pdf_report(mess_id) if mess_type == 'debt' else generate_pdf_report(mess_id)
        await message.reply_document(
            document=pdf_buffer,
            filename=f"mess_report_{mess_id}_{bd_now().strftime('%Y%m%d')}.pdf",
            caption=f"📄 {mess_display_label(get_mess_info(mess_id))} এর ফাইনাল রিপোর্ট"
        )
        await status_msg.delete()
    except Exception as e:
        await status_msg.edit_text(f"❌ PDF তৈরি করতে সমস্যা হয়েছে: {str(e)}")

# ============ ধার-দেনার হিসাব (debt mess type) ============

def _debt_balance_label(balance):
    balance = round(balance, 2)
    if balance > 0:
        return f"+{balance:.2f} টাকা (পাবো)"
    elif balance < 0:
        return f"{balance:.2f} টাকা (দেনা)"
    return "0.00 টাকা (সমান)"

async def _debt_guard(update: Update, context: ContextTypes.DEFAULT_TYPE, require_not_completed=True):
    """ধার-দেনা মেস, সক্রিয় মেস, এডমিন - সব গার্ড একসাথে চেক করে, না মিললে মেসেজ দিয়ে None রিটার্ন করে"""
    mess_id = await _active_mess_or_prompt(update)
    if not mess_id:
        return None
    mess_info = get_mess_info(mess_id)
    if mess_info.get('mess_type') != 'debt':
        await update.message.reply_text("❌ এটি ধার-দেনার হিসাবের মেস নয়। /myaccounts দিয়ে সঠিক মেসে যান।")
        return None
    user_id = update.effective_user.id
    if not is_admin(user_id, mess_id):
        await update.message.reply_text("❌ শুধুমাত্র এই মেসের এডমিনই (যিনি শুরু করেছেন) হিসাব যুক্ত/এডিট করতে পারবেন!")
        return None
    if require_not_completed and is_mess_completed(mess_id):
        await update.message.reply_text("❌ এই মেস সম্পন্ন হয়েছে! নতুন এন্ট্রি যোগ করা যাবে না।")
        return None
    return mess_id

async def debt_add_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mess_id = await _debt_guard(update, context)
    if not mess_id:
        return
    await _debt_show_person_picker(update.message, context, mess_id)

async def debt_list_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mess_id = await _debt_guard(update, context, require_not_completed=False)
    if not mess_id:
        return
    await _debt_show_list(update.message, context, mess_id)

async def _debt_show_person_picker(reply_target, context, mess_id, edit=False):
    persons = get_debt_persons(mess_id)
    keyboard = []
    for p in persons:
        keyboard.append([InlineKeyboardButton(
            f"{p['name']} — {_debt_balance_label(p['balance'])}",
            callback_data=f"debt_pick|{mess_id}|{p['name']}"
        )])
    keyboard.append([InlineKeyboardButton("➕ নতুন নাম লিখবো", callback_data=f'debt_newname|{mess_id}')])
    text = "👤 **কার নামে এন্ট্রি দিবেন?**\n\nআগের কোনো নাম বেছে নিন, অথবা নতুন নাম লিখুন।"
    if edit:
        await reply_target.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    else:
        await reply_target.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')

async def _debt_show_list(reply_target, context, mess_id, edit=False):
    persons = get_debt_persons(mess_id)
    mess_info = get_mess_info(mess_id)
    if not persons:
        text = f"📋 **{mess_display_label(mess_info)} — ধার-দেনার হিসাব**\n\nএখনো কোনো এন্ট্রি নেই। /debt_add দিয়ে শুরু করুন।"
        keyboard = []
    else:
        text = f"📋 **{mess_display_label(mess_info)} — ধার-দেনার হিসাব**\n\nবিস্তারিত দেখতে কারো নামে ক্লিক করুন:"
        keyboard = [[InlineKeyboardButton(
            f"{p['name']} — {_debt_balance_label(p['balance'])}",
            callback_data=f"debt_view|{mess_id}|{p['name']}"
        )] for p in persons]
    keyboard.append([InlineKeyboardButton("➕ নতুন এন্ট্রি", callback_data=f'debt_add|{mess_id}')])
    if edit:
        await reply_target.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    else:
        await reply_target.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')

async def _debt_ask_direction(reply_target, context, mess_id, person_name, edit=False):
    context.user_data['debt_person'] = person_name
    context.user_data['debt_mess_id'] = mess_id
    keyboard = [
        [InlineKeyboardButton("🔺 তার থেকে পাওনা বাড়লো (ধার দিলাম)", callback_data=f'debt_dir|{mess_id}|increase')],
        [InlineKeyboardButton("🔻 সে টাকা ফেরত দিলো (পাওনা কমলো)", callback_data=f'debt_dir|{mess_id}|decrease')]
    ]
    text = f"👤 **{person_name}**\n\nএই এন্ট্রিতে কী হয়েছে বেছে নিন:"
    if edit:
        await reply_target.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    else:
        await reply_target.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')

async def _debt_show_person_detail(reply_target, context, mess_id, person_name, edit=False):
    entries = get_debt_entries(mess_id, person_name)
    balance = get_debt_balance(mess_id, person_name)
    text = f"👤 **{person_name}**\n💰 বর্তমান ব্যালেন্স: {_debt_balance_label(balance)}\n\n"
    if entries:
        text += "📜 **এন্ট্রি হিস্টোরি:**\n"
        for entry_id, entry_date, direction, amount, note in entries:
            dir_label = "🔺 বাড়লো" if direction == 'increase' else "🔻 ফেরত দিলো"
            text += f"  #{entry_id} — {entry_date} — {dir_label} — {amount:.2f} টাকা"
            if note:
                text += f" ({note})"
            text += "\n"
    else:
        text += "(কোনো এন্ট্রি নেই)\n"
    keyboard = []
    for entry_id, entry_date, direction, amount, note in entries:
        keyboard.append([
            InlineKeyboardButton(f"✏️ #{entry_id} এডিট", callback_data=f'debt_editentry|{entry_id}'),
            InlineKeyboardButton(f"🗑️ #{entry_id} ডিলিট", callback_data=f'debt_delentry|{entry_id}')
        ])
    keyboard.append([InlineKeyboardButton("➕ নতুন এন্ট্রি", callback_data=f'debt_pick|{mess_id}|{person_name}')])
    if round(balance, 2) == 0:
        keyboard.append([InlineKeyboardButton("🗑️ এই ব্যক্তিকে ডিলিট করুন", callback_data=f'debt_delperson|{mess_id}|{person_name}')])
    keyboard.append([InlineKeyboardButton("🔙 সব হিসাব", callback_data=f'debt_list|{mess_id}')])
    if edit:
        await reply_target.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    else:
        await reply_target.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')

MILL_QUICK_VALUES = [("নাই", "0"), ("হাফ", "0_5"), ("১", "1"), ("দেড়", "1_5"), ("২", "2")]

def _mill_val_to_float(v):
    return float(v.replace('_', '.'))

async def auto_nightly_digest_job(context: ContextTypes.DEFAULT_TYPE):
    """প্রতিদিন রাত ১১টায় (বাংলাদেশ সময়) চলে - পার্সোনাল ও ধার-দেনা বাদে সব ধরনের মেসের প্রতিটা সদস্যকে
    তাদের /summary ও /history অটোমেটিক পাঠিয়ে দেয়, যাতে সবাই দিন শেষে হিসাবটা দেখে নিতে পারে"""
    for mess in get_all_messes():
        if mess.get('mess_type') in ('personal', 'debt'):
            continue
        if is_mess_completed(mess['id']):
            continue
        if not is_digest_enabled(mess['id']):
            continue
        # আজ কোনো জমা/খরচ যোগ না হলে ডাইজেস্ট পাঠানো হবে না
        if not pop_digest_dirty(mess['id']):
            continue
        members = get_users_with_ids(mess['id'])
        if not members:
            continue
        summary_text = build_summary_text(mess['id'])
        history_chunks = split_long_text(f"🌙 রাত ১১টার দৈনিক আপডেট\n\n{build_history_text(mess['id'])}")
        if not summary_text:
            continue
        for username, member_user_id in members:
            if not is_user_digest_on(mess['id'], member_user_id):
                continue
            try:
                # আগে হিস্টোরি (মেস শুরু থেকে এখন পর্যন্ত, তারিখ অনুযায়ী ক্রমানুসারে), তারপর তার নিচে সারাংশ
                for chunk in history_chunks:
                    await context.bot.send_message(chat_id=member_user_id, text=chunk)
                await context.bot.send_message(chat_id=member_user_id, text=summary_text, parse_mode='Markdown')
            except Exception:
                pass

async def auto_apply_daily_mills_job(context: ContextTypes.DEFAULT_TYPE):
    """প্রতিদিন রাত ১০টায় (বাংলাদেশ সময়) চলে - যাদের সেদিনের মিল এখনো এন্ট্রি হয়নি
    (admin ম্যানুয়ালি কিছু করে থাকলে সেটা বাদে) তাদের জন্য নিজ নিজ প্রিসেট অনুযায়ী অটো-ফিল করে"""
    today = datetime.now(BD_TZ).strftime("%Y-%m-%d")
    for mess in get_all_messes():
        if mess.get('mess_type') != 'student':
            continue
        if is_mess_completed(mess['id']):
            continue
        if not get_users(mess['id']):
            continue
        filled = auto_fill_missing_mills_for_date(mess['id'], today)
        if not filled:
            continue
        lines = "\n".join(f"@{u}: {c:g} (প্রিসেট)" for u, c in filled)
        text = (
            f"🌙 <b>{mess_display_label(get_mess_info(mess['id']))} — {today}</b>\n\n"
            f"রাত ১০টায় অটো মিল এন্ট্রি হয়েছে (যাদের আজ ম্যানুয়াল এন্ট্রি হয়নি):\n{lines}\n\n"
            f"কারো ভুল হলে /mill_entry দিয়ে ঠিক করে নিতে পারবেন।"
        )
        for admin_user_id, _ in get_admins(mess['id']):
            try:
                await context.bot.send_message(chat_id=admin_user_id, text=text, parse_mode='HTML')
            except Exception:
                pass

def build_guide_text():
    return (
        "📖 <b>ব্যবহারবিধি — মেস ম্যানেজমেন্ট বট</b>\n\n"
        "🆕 <b>নতুন মেস শুরু</b>\n"
        "/new দিয়ে শুরু করুন। ৪ ধরনের মেস আছে:\n"
        "  🍽️ Normal — খরচ সবার মধ্যে মাথাপিছু ভাগ হয়\n"
        "  🎓 Student — প্রতিদিন কে কয়টা মিল খেলো তার হিসাবে খরচ ভাগ হয়\n"
        "  👤 Personal — শুধু নিজের হিসাব রাখার জন্য\n"
        "  💸 ধার-দেনা — কার কাছ থেকে কত টাকা পাবেন/কাকে দিতে হবে তার হিসাব রাখার জন্য\n"
        "প্রতিটা মেস \"টাইপ মেস #নম্বর\" আকারে দেখা যায় (যেমন Student মেস #1) — নিজের প্রতিটা ধরনের মেস ১ থেকে গোনা হয়।\n\n"
        "🔁 <b>পুরনো মেস থেকে নতুন করে শুরু (একই সদস্য নিয়ে)</b>\n"
        "মেস শেষ (/endmess) করার পর নতুন মাসের জন্য আবার শুরু করতে চাইলে /new দিয়ে নতুন করে সব ইউজার যোগ করতে হবে না — /renew দিয়ে আগের কোন মেস থেকে শুরু করবেন বেছে নিলে সেই মেসের সব সদস্য/এডমিন এমনিই চলে আসবে, শুধু হিসাব (ডিপোজিট/খরচ/মিল) শূন্য থেকে শুরু হবে। শুরুর তারিখ ও মাসের নাম অটোমেটিক আজকের দিন/মাস অনুযায়ী বসবে।\n\n"
        "👥 <b>সদস্য যোগ</b>\n"
        "/adduser দিয়ে @username যোগ করুন (এডমিন)।\n\n"
        "💰 <b>ডিপোজিট ও খরচ</b>\n"
        "/deposit — কে কত জমা দিলো তা লিখুন (এডমিন)\n"
        "/addexpense — বাজার/খরচ যোগ করুন (এডমিন) — টাকার পরিমাণ লেখার পর তারিখ হিসেবে আজকে অথবা অন্য কোনো তারিখ বেছে নেওয়া যায়\n\n"
        "🎓 <b>স্টুডেন্ট মেস — মিল হিসাব</b>\n"
        "প্রতিটা সদস্য /meal_setting দিয়ে নিজের সকাল/দুপুর/রাতের মিল সংখ্যা একবার সেট করে রাখবে (যেমন সকাল ১/২, দুপুর ১, রাত ১)।\n"
        "প্রতি রাত ১০টায় বট নিজে থেকেই সবার প্রিসেট অনুযায়ী সেদিনের মিল সেভ করে দেয় — এডমিনকে কিছু করতে হয় না।\n"
        "কারো সেদিন মিল কম/বেশি/অনুপস্থিত থাকলে এডমিন /mill_entry দিয়ে শুধু সেই ব্যতিক্রমটুকু বসিয়ে দিলেই হয় (রাত ১০টার আগে); বাকিদের প্রিসেট অনুযায়ীই থেকে যায়।\n\n"
        "📊 <b>সারাংশ ও রিপোর্ট</b>\n"
        "/summary — এখন পর্যন্তের হিসাব (টেক্সট)\n"
        "/report — ফাইনাল PDF রিপোর্ট (কোন মেসের জন্য চান জিজ্ঞেস করবে — চলমান বা আগের যেকোনো মেস বেছে নেওয়া যায়)\n"
        "/history — সাম্প্রতিক লেনদেন\n"
        "🌙 Normal ও Student মেসে প্রতি রাত ১১টায় প্রতিটা সদস্যকে নিজে থেকেই /summary ও /history পাঠিয়ে দেয় বট (Personal ও ধার-দেনা মেসে এটা হয় না)।\n\n"
        "⚙️ <b>এডমিন</b>\n"
        "/admin — এডমিন প্যানেল (নতুন এডমিন বানানো, সদস্য রিমুভ)\n"
        "/endmess — মেস সম্পন্ন করে ফাইনাল রিপোর্ট তৈরি করুন\n\n"
        "💸 <b>ধার-দেনার হিসাব</b>\n"
        "যে কেউ /new দিয়ে এই ধরনের মেস শুরু করতে পারে — আলাদা ইউজার যোগ করার দরকার নেই।\n"
        "/debt_add দিয়ে কার নামে এন্ট্রি দিবেন তা লিখুন বা আগের কোনো নাম বেছে নিন, তারপর তার থেকে পাওনা বাড়লো (ধার দিলাম) নাকি সে ফেরত দিলো (পাওনা কমলো) সেটা বেছে নিয়ে টাকার পরিমাণ ও (ইচ্ছা করলে) একটা নোট লিখুন।\n"
        "/debt_list দিয়ে সবার বর্তমান ব্যালেন্স দেখুন — কারো নামে ক্লিক করলে তার সব এন্ট্রির হিস্টোরি, এডিট ও ডিলিট অপশন পাবেন।\n"
        "কারো হিসাব একদম ০ হয়ে গেলে তার ডিটেইল পেজে \"এই ব্যক্তিকে ডিলিট করুন\" অপশন চলে আসে — তখন চাইলে তার নাম মুছে দেওয়া যায়।\n\n"
        "🔀 একাধিক মেসের সাথে যুক্ত থাকলে /start দিয়ে যেকোনো একটায় সুইচ করা যায়।"
    )

async def guide_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(build_guide_text(), parse_mode='HTML')

async def mill_entry_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mess_id = await _active_mess_or_prompt(update)
    if not mess_id:
        return
    user_id = update.effective_user.id
    if not is_admin(user_id, mess_id):
        await update.message.reply_text("❌ শুধুমাত্র এডমিন মিল এন্ট্রি দিতে পারবেন!")
        return
    mess_info = get_mess_info(mess_id)
    if mess_info.get('mess_type') != 'student':
        await update.message.reply_text("❌ এই মেসটি স্টুডেন্ট (মিল হিসাব) ধরনের নয়।")
        return
    if is_mess_completed(mess_id):
        await update.message.reply_text("❌ এই মেস সম্পন্ন হয়েছে! মিল এন্ট্রি দেওয়া যাবে না।")
        return
    if not get_active_users(mess_id):
        await update.message.reply_text("❌ কোনো সক্রিয় ইউজার নেই! আগে /adduser দিয়ে ইউজার যোগ করুন।")
        return
    today = bd_now().strftime("%Y-%m-%d")
    keyboard = [
        [InlineKeyboardButton(f"📅 আজকে ({today})", callback_data=f'mill_date_today|{mess_id}')],
        [InlineKeyboardButton("🗓️ অন্য তারিখ লিখবো", callback_data=f'mill_date_custom|{mess_id}')]
    ]
    await update.message.reply_text(
        "🍽️ **মিল এন্ট্রি**\n\nকোন তারিখের জন্য মিল এন্ট্রি দিতে চান?",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode='Markdown'
    )

async def start_mill_exception_flow(update_or_query, context, mess_id, mill_date, via_edit=False):
    context.user_data['mill_mess_id'] = mess_id
    context.user_data['mill_date'] = mill_date
    context.user_data['mill_exceptions'] = {}
    keyboard = [
        [InlineKeyboardButton("✅ হ্যাঁ, ব্যতিক্রম আছে", callback_data=f'mill_exc_yes|{mess_id}')],
        [InlineKeyboardButton("🚀 না, সবাই নিজের প্রিসেট অনুযায়ী খেয়েছে", callback_data=f'mill_exc_no|{mess_id}')]
    ]
    text = f"📅 তারিখ: **{mill_date}**\n\nকারো মিল সংখ্যায় ব্যতিক্রম (কম/বেশি/অনুপস্থিত) আছে কি?"
    if via_edit:
        await update_or_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    else:
        await update_or_query.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')

async def show_mill_exception_menu(message_or_query, context, mess_id, edit=True):
    users = get_active_users(mess_id)
    exceptions = context.user_data.get('mill_exceptions', {})
    mill_date = context.user_data.get('mill_date')
    keyboard = []
    for username, full_name in users:
        preset_total = get_preset_total(mess_id, username)
        if username in exceptions:
            mark = f" ✏️ {exceptions[username]:g}"
        else:
            mark = f" (প্রিসেট: {preset_total:g})"
        keyboard.append([InlineKeyboardButton(f"@{username}{mark}", callback_data=f'mill_user|{mess_id}|{username}')])
    keyboard.append([InlineKeyboardButton("✅ সম্পন্ন — বাকিরা নিজের প্রিসেট", callback_data=f'mill_confirm|{mess_id}')])
    text = f"📅 তারিখ: **{mill_date}**\n\nযাদের আজ ব্যতিক্রম আছে তাদের নামে ট্যাপ করুন (নাহলে যার যার সকাল+দুপুর+রাত প্রিসেট অনুযায়ী মিল বসবে)।\nবাছাই শেষে ✅ চাপুন।"
    if edit and hasattr(message_or_query, 'edit_message_text'):
        await message_or_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    else:
        await message_or_query.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')

MEAL_LABELS = {'breakfast': '🌅 সকাল', 'lunch': '☀️ দুপুর', 'dinner': '🌙 রাত'}
MEAL_ORDER = ['breakfast', 'lunch', 'dinner']

async def ask_meal_step(message_or_query, context, mess_id, meal, edit=False):
    label = MEAL_LABELS[meal]
    keyboard = [
        [InlineKeyboardButton(l, callback_data=f'meal_step|{mess_id}|{meal}|{v}') for l, v in MILL_QUICK_VALUES[:3]],
        [InlineKeyboardButton(l, callback_data=f'meal_step|{mess_id}|{meal}|{v}') for l, v in MILL_QUICK_VALUES[3:]],
        [InlineKeyboardButton("✍️ অন্য সংখ্যা", callback_data=f'meal_custom|{mess_id}|{meal}')]
    ]
    text = f"{label} এ সাধারণত কয়টা মিল খাও?"
    if edit:
        await message_or_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    else:
        await message_or_query.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard))

async def _finish_meal_preset(reply_target, context, mess_id, username):
    vals = context.user_data.get('meal_values', {})
    b, l, d = vals.get('breakfast', 1.0), vals.get('lunch', 1.0), vals.get('dinner', 1.0)
    set_meal_preset(mess_id, username, b, l, d)
    total = b + l + d
    context.user_data['meal_values'] = {}
    text = (
        f"✅ <b>প্রিসেট সেভ হয়েছে!</b>\n\n"
        f"🌅 সকাল {b:g} + ☀️ দুপুর {l:g} + 🌙 রাত {d:g} = <b>দৈনিক {total:g} মিল</b>\n\n"
        f"এখন থেকে admin bulk এন্ট্রি করলে এটাই তোমার ডিফল্ট মিল হিসেবে বসবে। বদলাতে চাইলে আবার /meal_setting করো।"
    )
    if hasattr(reply_target, 'edit_message_text'):
        await reply_target.edit_message_text(text, parse_mode='HTML')
    else:
        await reply_target.reply_text(text, parse_mode='HTML')

async def meal_setting_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mess_id = await _active_mess_or_prompt(update)
    if not mess_id:
        return
    mess_info = get_mess_info(mess_id)
    if mess_info.get('mess_type') != 'student':
        await update.message.reply_text("❌ এই মেসটি স্টুডেন্ট (মিল হিসাব) ধরনের নয়, প্রিসেট প্রযোজ্য নয়।")
        return
    user_id = update.effective_user.id
    if not is_member_or_admin(user_id, mess_id):
        await update.message.reply_text("❌ আপনি এই মেসের সদস্য নন!")
        return
    tg_username = update.effective_user.username or update.effective_user.first_name
    context.user_data['meal_mess_id'] = mess_id
    context.user_data['meal_username'] = tg_username
    context.user_data['meal_values'] = {}
    current = get_meal_preset(mess_id, tg_username)
    await update.message.reply_text(
        f"🍽️ **তোমার দৈনিক মিল প্রিসেট সেট করো**\n\n"
        f"বর্তমান: সকাল {current['breakfast']:g}, দুপুর {current['lunch']:g}, রাত {current['dinner']:g}\n\n"
        f"একে একে সকাল/দুপুর/রাতের মিল সংখ্যা বেছে নাও:",
        parse_mode='Markdown'
    )
    await ask_meal_step(update.message, context, mess_id, 'breakfast')

async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mess_id = await _active_mess_or_prompt(update)
    if not mess_id:
        return
    user_id = update.effective_user.id
    if not is_admin(user_id, mess_id):
        await update.message.reply_text("❌ আপনি এডমিন নন!")
        return
    text, markup = build_admin_panel(mess_id)
    await update.message.reply_text(text, reply_markup=markup, parse_mode='Markdown')

async def endmess_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mess_id = await _active_mess_or_prompt(update)
    if not mess_id:
        return
    user_id = update.effective_user.id
    if not is_admin(user_id, mess_id):
        await update.message.reply_text("❌ শুধুমাত্র এডমিন মেস শেষ করতে পারবেন!")
        return
    context.user_data['action'] = f'end_mess_{mess_id}'
    await update.message.reply_text("📅 **মেস শেষ করার তারিখ লিখুন** (যেমন: 2026-01-31):\n\n⚠️ মনে রাখবেন: একবার শেষ করলে আর ডিপোজিট/খরচ যোগ করা যাবে না!")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "❓ <b>সাহায্য — সব কমান্ড</b>\n\n"
        "🏠 /start — বট শুরু করুন বা মেনু দেখুন\n"
        "🆕 /new — নতুন মেস/হিসাব শুরু করুন\n"
        "🔁 /renew — আগের শেষ হওয়া মেস থেকে (একই সদস্য নিয়ে) নতুন হিসাব শুরু করুন\n"
        "📂 /myaccounts — আপনার সব মেস দেখুন/পরিবর্তন করুন\n"
        "👥 /adduser — ইউজার যোগ করুন (এডমিন)\n"
        "💰 /deposit — ডিপোজিট করুন\n"
        "💸 /addexpense — খরচ যোগ করুন (এডমিন)\n"
        "📊 /summary — সারাংশ দেখুন\n"
        "📋 /history — লেনদেনের ইতিহাস\n"
        "📄 /report — ফাইনাল রিপোর্ট (PDF)\n"
        "🍽️ /mill_entry — দিনের মিল এন্ট্রি (স্টুডেন্ট মেস, এডমিন)\n"
        "🌅 /meal_setting — নিজের সকাল/দুপুর/রাতের মিল প্রিসেট সেট করুন (স্টুডেন্ট মেস)\n"
        "⚙️ /admin — এডমিন ম্যানেজমেন্ট (এডমিন)\n"
        "🔚 /endmess — মেস শেষ করুন (এডমিন)\n"
        "💸 /debt_add — ধার-দেনার নতুন এন্ট্রি যোগ করুন (ধার-দেনা মেস)\n"
        "📋 /debt_list — ধার-দেনার সব ব্যক্তির হিসাব দেখুন (ধার-দেনা মেস)\n"
        "📤 /export — আপনার সব মেসের হিসাব ফাইল হিসেবে এক্সপোর্ট (ব্যাকআপ)\n"
        "📥 /import — এক্সপোর্ট করা ফাইল থেকে মেসগুলো ফিরিয়ে আনুন (অন্য সার্ভারের বটেও চলে)\n"
        "🗄️ /backup, ♻️ /restore — পুরো বটের ব্যাকআপ/রিস্টোর (শুধু বট-মালিক, সার্ভার সরানোর জন্য)\n"
        "🆔 /myid — আপনার টেলিগ্রাম আইডি\n"
        "📖 /guide — বিস্তারিত ব্যবহারবিধি\n"
        "❓ /help — এই সাহায্য বার্তা\n\n"
        "প্রতিটা মেসের নিজস্ব এডমিন থাকে। যে মেস শুরু করে সে-ই সেই মেসের এডমিন।",
        parse_mode='HTML'
    )

# ============ এক্সপোর্ট / ইমপোর্ট (ব্যাকআপ ও অন্য সার্ভারে সরানো) ============
# দুই ধরনের ফাইল:
#  • 'user' — যেকোনো ইউজার নিজের সব মেসের হিসাব এক্সপোর্ট করে। এতে কোনো টেলিগ্রাম আইডি থাকে না।
#             ইমপোর্টে ইমপোর্টকারী সব মেসের এডমিন হয়; সদস্যরা নতুন করে /start দিলেই (একই @username দিয়ে) লিংক হয়ে যায়।
#  • 'full' — শুধু বট-মালিক (BOT_OWNER_IDS)। পুরো বটের সব মেস, এডমিন, সদস্য-আইডি ও সেটিংস সহ।
#             অন্য সার্ভারে বট সরানোর জন্য। ইমপোর্ট সবসময় নতুন মেস-আইডি দিয়ে যোগ হয়, কিছু ওভাররাইট হয় না।
EXPORT_FORMAT = "mess-bot-export"
EXPORT_VERSION = 1
EXPORT_TABLES = ['admins', 'users', 'deposits', 'expenses', 'mills', 'meal_presets', 'debt_entries']
IMPORT_MAX_BYTES = 15 * 1024 * 1024
IMPORT_MAX_MESSES = 500
IMPORT_MAX_ROWS = 500000

def get_owner_ids():
    """বট-মালিকের টেলিগ্রাম আইডি — এনভায়রনমেন্ট ভেরিয়েবল BOT_OWNER_IDS (কমা দিয়ে একাধিক) থেকে"""
    raw = os.environ.get('BOT_OWNER_IDS') or os.environ.get('BOT_OWNER_ID') or ''
    ids = set()
    for part in raw.replace(' ', '').split(','):
        if part.lstrip('-').isdigit():
            ids.add(int(part))
    return ids

def is_bot_owner(user_id):
    return user_id in get_owner_ids()

class ImportValidationError(Exception):
    pass

def build_export_payload(mess_ids, full=False):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    messes = []
    exported_ids = []
    for mid in sorted(set(mess_ids)):
        c.execute("SELECT * FROM mess_settings WHERE key = ?", (f'mess_{mid}_info',))
        row = c.fetchone()
        if not row:
            continue
        info = {k: row[k] for k in row.keys() if k not in ('id', 'key', 'value', 'type_ordinal')}
        if not full:
            info.pop('creator_user_id', None)
        entry = {'orig_id': mid, 'info': info, 'tables': {}, 'settings': {}}
        for t in EXPORT_TABLES:
            if t == 'admins' and not full:
                continue
            c.execute(f"SELECT * FROM {t} WHERE mess_id = ?", (mid,))
            rows = []
            for r in c.fetchall():
                d = {k: r[k] for k in r.keys() if k != 'id'}
                if not full:
                    if t == 'users':
                        d['user_id'] = None
                    if t == 'debt_entries':
                        d['created_by'] = None
                rows.append(d)
            entry['tables'][t] = rows
        c.execute("SELECT value FROM mess_settings WHERE key = ?", (f'digest_enabled_{mid}',))
        r = c.fetchone()
        if r and r[0] in ('0', '1'):
            entry['settings']['digest_enabled'] = r[0]
        if full:
            prefix = f'digest_user_off_{mid}_'
            c.execute("SELECT key, value FROM mess_settings WHERE substr(key, 1, ?) = ?", (len(prefix), prefix))
            offs = {k[len(prefix):]: v for k, v in c.fetchall() if v == '1'}
            if offs:
                entry['settings']['digest_user_off'] = offs
        messes.append(entry)
        exported_ids.append(mid)
    payload = {
        'format': EXPORT_FORMAT,
        'version': EXPORT_VERSION,
        'scope': 'full' if full else 'user',
        'exported_at': bd_now().strftime("%Y-%m-%d %H:%M"),
        'messes': messes,
    }
    if full:
        c.execute("SELECT user_id, current_mess_id FROM user_state")
        payload['user_state'] = [{'user_id': u, 'current_mess_id': m} for u, m in c.fetchall() if m in set(exported_ids)]
    conn.close()
    return payload

def _clean_row(row, allowed_cols):
    """অজানা কলাম বাদ, শুধু সাধারণ ভ্যালু (টেক্সট/সংখ্যা/null) গ্রহণ"""
    if not isinstance(row, dict):
        raise ImportValidationError("ফাইলের সারি (row) ভুল ফরম্যাটে আছে")
    out = {}
    for k, v in row.items():
        if k not in allowed_cols:
            continue
        if not isinstance(v, (str, int, float, type(None))):
            raise ImportValidationError("ফাইলে অপ্রত্যাশিত ধরনের ডেটা আছে")
        if isinstance(v, str) and len(v) > 2000:
            raise ImportValidationError("ফাইলে অস্বাভাবিক লম্বা লেখা আছে")
        out[k] = v
    return out

def import_payload(payload, importer_id, importer_username=None, full=False):
    """পেলোড ভ্যালিডেট করে সব মেস নতুন আইডি দিয়ে যোগ করে। (new_mess_id, লেবেল) এর তালিকা ফেরত দেয়।
    কোনো ত্রুটি হলে কিছুই যোগ হয় না (একটাই ট্রানজ্যাকশন)।"""
    if not isinstance(payload, dict) or payload.get('format') != EXPORT_FORMAT:
        raise ImportValidationError("এটা এই বটের এক্সপোর্ট ফাইল নয়")
    if not isinstance(payload.get('version'), int) or payload['version'] > EXPORT_VERSION:
        raise ImportValidationError("ফাইলের ভার্সন এই বট সাপোর্ট করে না (বটটা আপডেট করুন)")
    scope = payload.get('scope')
    if full and scope != 'full':
        raise ImportValidationError("এটা সম্পূর্ণ ব্যাকআপ ফাইল নয় — সাধারণ /import দিয়ে ইমপোর্ট করুন")
    if not full and scope != 'user':
        raise ImportValidationError("এটা সম্পূর্ণ ব্যাকআপ ফাইল — শুধু বট-মালিক /restore দিয়ে ইমপোর্ট করতে পারবেন")
    messes = payload.get('messes')
    if not isinstance(messes, list) or not messes:
        raise ImportValidationError("ফাইলে কোনো মেস নেই")
    if len(messes) > IMPORT_MAX_MESSES:
        raise ImportValidationError("ফাইলে অতিরিক্ত বেশি মেস আছে")

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    try:
        allowed = {}
        for t in EXPORT_TABLES:
            c.execute(f"PRAGMA table_info({t})")
            allowed[t] = {r[1] for r in c.fetchall() if r[1] != 'id'}
        total_rows = 0
        id_map = {}
        pairs = set()
        new_ids = []
        for entry in messes:
            if not isinstance(entry, dict) or not isinstance(entry.get('info'), dict) or not isinstance(entry.get('tables'), dict):
                raise ImportValidationError("মেসের তথ্য ভুল ফরম্যাটে আছে")
            info = entry['info']
            start_date, end_date, month_name = info.get('start_date'), info.get('end_date'), info.get('month_name')
            if not all(isinstance(x, str) and 0 < len(x) <= 100 for x in (start_date, end_date, month_name)):
                raise ImportValidationError("মেসের তারিখ/মাসের তথ্য ঠিক নেই")
            mess_type = info.get('mess_type') or 'simple'
            if mess_type not in MESS_TYPE_SHORT:
                raise ImportValidationError("অজানা মেস ধরন")
            for fld in ('default_mill_count', 'default_breakfast'):
                if info.get(fld) is not None and not isinstance(info.get(fld), (int, float)):
                    raise ImportValidationError("মেসের সেটিংয়ে ভুল সংখ্যা আছে")
            creator = importer_id
            if full and isinstance(info.get('creator_user_id'), int):
                creator = info['creator_user_id']

            c.execute("SELECT MAX(CAST(SUBSTR(key, 6, LENGTH(key)-10) AS INTEGER)) FROM mess_settings WHERE key LIKE 'mess_%_info'")
            new_id = (c.fetchone()[0] or 0) + 1
            c.execute("""INSERT INTO mess_settings
                         (key, value, start_date, end_date, month_name, mess_type, default_mill_count, creator_user_id, type_ordinal, default_breakfast)
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                      (f'mess_{new_id}_info', f'{start_date}|{end_date}|{month_name}', start_date, end_date, month_name,
                       mess_type, info.get('default_mill_count') if info.get('default_mill_count') is not None else 1.0,
                       creator, 0, info.get('default_breakfast') if info.get('default_breakfast') is not None else 1.0))
            if isinstance(entry.get('orig_id'), int):
                id_map[entry['orig_id']] = new_id
            pairs.add((creator, mess_type))
            new_ids.append(new_id)

            for t in EXPORT_TABLES:
                rows = entry['tables'].get(t) or []
                if not isinstance(rows, list):
                    raise ImportValidationError("মেসের টেবিল-ডেটা ভুল ফরম্যাটে আছে")
                if t == 'admins' and not full:
                    continue
                total_rows += len(rows)
                if total_rows > IMPORT_MAX_ROWS:
                    raise ImportValidationError("ফাইলটা অতিরিক্ত বড়")
                for raw in rows:
                    row = _clean_row(raw, allowed[t])
                    row['mess_id'] = new_id
                    if not full:
                        if t == 'users':
                            row['user_id'] = None
                            if importer_username and str(row.get('username', '')).lower() == importer_username.lower():
                                row['user_id'] = importer_id
                        if t == 'debt_entries':
                            row['created_by'] = importer_id
                    if full and t in ('admins', 'users', 'debt_entries'):
                        for fld in ('user_id', 'created_by'):
                            if fld in row and row[fld] is not None and not isinstance(row[fld], int):
                                raise ImportValidationError("ফাইলে ভুল আইডি আছে")
                    cols = list(row.keys())
                    c.execute(f"INSERT OR IGNORE INTO {t} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                              [row[k] for k in cols])

            if not full:
                c.execute("INSERT OR REPLACE INTO admins (user_id, mess_id, username, added_date) VALUES (?, ?, ?, ?)",
                          (importer_id, new_id, importer_username, bd_now().strftime("%Y-%m-%d %H:%M")))

            settings = entry.get('settings') if isinstance(entry.get('settings'), dict) else {}
            if settings.get('digest_enabled') in ('0', '1'):
                c.execute("INSERT OR REPLACE INTO mess_settings (key, value) VALUES (?, ?)",
                          (f'digest_enabled_{new_id}', settings['digest_enabled']))
            if full and isinstance(settings.get('digest_user_off'), dict):
                for uid, val in settings['digest_user_off'].items():
                    if str(uid).lstrip('-').isdigit() and val == '1':
                        c.execute("INSERT OR REPLACE INTO mess_settings (key, value) VALUES (?, '1')",
                                  (f'digest_user_off_{new_id}_{int(uid)}',))

        if full:
            for st in payload.get('user_state') or []:
                if isinstance(st, dict) and isinstance(st.get('user_id'), int) and st.get('current_mess_id') in id_map:
                    c.execute("INSERT OR REPLACE INTO user_state (user_id, current_mess_id) VALUES (?, ?)",
                              (st['user_id'], id_map[st['current_mess_id']]))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    for creator, mess_type in pairs:
        renumber_type_ordinals(creator, mess_type)
    return [(nid, mess_display_label(get_mess_info(nid))) for nid in new_ids]

def _export_filename(prefix):
    return f"{prefix}_{bd_now().strftime('%Y%m%d_%H%M')}.json"

async def do_user_export(message, user_id):
    mess_ids = [m['id'] for m in get_user_messes(user_id)]
    if not mess_ids:
        await message.reply_text("📭 এক্সপোর্ট করার মতো কোনো মেস নেই।")
        return
    payload = build_export_payload(mess_ids, full=False)
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    await message.reply_document(
        document=io.BytesIO(data), filename=_export_filename("mess_export"),
        caption=(f"📤 {len(payload['messes'])} টা মেসের হিসাব এক্সপোর্ট হয়েছে।\n\n"
                 "এই ফাইল নিরাপদে রেখে দিন। যেকোনো সময় /import দিয়ে ফাইলটা পাঠালে সব মেস ফিরে পাবেন "
                 "(অন্য সার্ভারের বটেও)।"))

async def start_import_prompt(message, context):
    context.user_data['action'] = 'import_file'
    await message.reply_text(
        "📥 **ইমপোর্ট**\n\n"
        "এক্সপোর্ট করা `.json` ফাইলটা এখন এখানে পাঠান।\n\n"
        "• প্রতিটা মেস **নতুন মেস হিসেবে** যোগ হবে, আগের কিছু বদলাবে না\n"
        "• আপনি সবগুলোর এডমিন হবেন\n"
        "• সদস্যরা বটে /start দিলেই (একই @username দিয়ে) মেসে যুক্ত হয়ে যাবে\n"
        "• একই মেস আবার ইমপোর্ট করলে কপি তৈরি হবে",
        parse_mode='Markdown')

async def do_owner_backup(message, user_id):
    if not get_owner_ids():
        await message.reply_text(
            "❌ বট-মালিক সেট করা নেই।\n\n"
            "১) /myid দিয়ে আপনার আইডি জেনে নিন\n"
            "২) Coolify-তে এনভায়রনমেন্ট ভেরিয়েবল `BOT_OWNER_IDS` = আপনার আইডি দিন, তারপর redeploy করুন",
            parse_mode='Markdown')
        return
    if not is_bot_owner(user_id):
        await message.reply_text("❌ শুধুমাত্র বট-মালিক এটা করতে পারবেন।")
        return
    ids = [m['id'] for m in get_all_messes()]
    if not ids:
        await message.reply_text("📭 বটে কোনো মেস নেই।")
        return
    payload = build_export_payload(ids, full=True)
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    await message.reply_document(
        document=io.BytesIO(data), filename=_export_filename("mess_FULL_backup"),
        caption=(f"🗄️ সম্পূর্ণ ব্যাকআপ — {len(payload['messes'])} টা মেস (সব ইউজারের)।\n\n"
                 "⚠️ এতে সবার হিসাব ও টেলিগ্রাম আইডি আছে, তাই কারো সাথে শেয়ার করবেন না।\n"
                 "নতুন সার্ভারে একই BOT_TOKEN দিয়ে বট চালিয়ে /restore দিয়ে এই ফাইল পাঠান।"))

async def start_restore_prompt(message, context, user_id):
    if not get_owner_ids():
        await do_owner_backup(message, user_id)  # একই সেটআপ-নির্দেশনা দেখাবে
        return
    if not is_bot_owner(user_id):
        await message.reply_text("❌ শুধুমাত্র বট-মালিক এটা করতে পারবেন।")
        return
    context.user_data['action'] = 'restore_file'
    await message.reply_text(
        "♻️ **সম্পূর্ণ রিস্টোর**\n\n"
        "`mess_FULL_backup_....json` ফাইলটা এখন পাঠান।\n\n"
        "• সব মেস, এডমিন ও সদস্য আগের মতোই ফিরে আসবে\n"
        "• নতুন মেস হিসেবে যোগ হয়, আগের কিছু মোছা/বদলানো হয় না\n"
        "• একই ফাইল দুইবার রিস্টোর করবেন না (কপি তৈরি হবে)",
        parse_mode='Markdown')

async def export_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await do_user_export(update.message, update.effective_user.id)

async def import_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start_import_prompt(update.message, context)

async def backup_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await do_owner_backup(update.message, update.effective_user.id)

async def restore_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start_restore_prompt(update.message, context, update.effective_user.id)

async def myid_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"🆔 আপনার টেলিগ্রাম আইডি: `{update.effective_user.id}`", parse_mode='Markdown')

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    action = context.user_data.get('action')
    if action not in ('import_file', 'restore_file'):
        return
    user = update.effective_user
    full = (action == 'restore_file')
    if full and not is_bot_owner(user.id):
        context.user_data['action'] = None
        await update.message.reply_text("❌ শুধুমাত্র বট-মালিক এটা করতে পারবেন।")
        return
    doc = update.message.document
    if doc.file_size and doc.file_size > IMPORT_MAX_BYTES:
        await update.message.reply_text("❌ ফাইলটা অনেক বড় (সর্বোচ্চ ১৫ MB)।")
        return
    try:
        tg_file = await doc.get_file()
        raw = bytes(await tg_file.download_as_bytearray())
        if len(raw) > IMPORT_MAX_BYTES:
            raise ImportValidationError("ফাইলটা অনেক বড় (সর্বোচ্চ ১৫ MB)")
        try:
            payload = json.loads(raw.decode('utf-8'))
        except Exception:
            raise ImportValidationError("ফাইলটা পড়া যায়নি — সঠিক এক্সপোর্ট ফাইল (.json) পাঠান")
        imported = import_payload(payload, user.id, user.username, full=full)
    except ImportValidationError as e:
        await update.message.reply_text(f"❌ ইমপোর্ট হয়নি: {e}\n\nআবার ফাইল পাঠান, অথবা অন্য কিছু করতে যেকোনো কমান্ড দিন।")
        return
    except Exception:
        await update.message.reply_text("❌ ইমপোর্টে সমস্যা হয়েছে, কিছুই যোগ হয়নি। ফাইলটা ঠিক আছে কিনা দেখে আবার চেষ্টা করুন।")
        return
    context.user_data['action'] = None
    lines = "\n".join(f"• {label}" for _, label in imported[:40])
    more = f"\n… আরও {len(imported) - 40} টা" if len(imported) > 40 else ""
    await update.message.reply_text(
        f"✅ {len(imported)} টা মেস ইমপোর্ট হয়েছে:\n\n{lines}{more}\n\n📂 /myaccounts দিয়ে দেখুন।")

# ============ মেইন ফাংশন ============
async def post_init(application: Application):
    # ৪-ডট মেনু বাটনে (Telegram commands menu) এই কমান্ডগুলো দেখাবে
    await application.bot.set_my_commands([
        BotCommand("start", "🏠 মেনু দেখুন"),
        BotCommand("deposit", "💰 ডিপোজিট করুন"),
        BotCommand("summary", "📊 সারাংশ দেখুন"),
        BotCommand("addexpense", "💸 খরচ যোগ করুন"),
        BotCommand("history", "📋 লেনদেনের ইতিহাস"),
        BotCommand("report", "📄 ফাইনাল রিপোর্ট (PDF)"),
        BotCommand("mill_entry", "🍽️ দিনের মিল এন্ট্রি"),
        BotCommand("meal_setting", "🌅 আমার মিল প্রিসেট সেট করো"),
        BotCommand("adduser", "👥 ইউজার যোগ করুন"),
        BotCommand("admin", "⚙️ এডমিন ম্যানেজমেন্ট"),
        BotCommand("endmess", "🔚 মেস শেষ করুন"),
        BotCommand("myaccounts", "📂 আমার মেসসমূহ"),
        BotCommand("new", "🆕 নতুন মেস শুরু করুন"),
        BotCommand("renew", "🔁 আগের মেস থেকে (একই সদস্য) নতুন শুরু"),
        BotCommand("debt_add", "💸 ধার-দেনার এন্ট্রি যোগ করুন"),
        BotCommand("debt_list", "📋 ধার-দেনার হিসাব দেখুন"),
        BotCommand("export", "📤 সব মেস এক্সপোর্ট (ব্যাকআপ)"),
        BotCommand("import", "📥 ফাইল থেকে মেস ইমপোর্ট"),
        BotCommand("help", "❓ সাহায্য"),
        BotCommand("guide", "📖 ব্যবহারবিধি")
    ])

MENU_BUTTON_ROWS = [
    ["📊 সারাংশ", "💰 ডিপোজিট", "💸 খরচ"],
    ["🍽️ মিল এন্ট্রি", "🌅 মিল প্রিসেট", "📄 রিপোর্ট"],
    ["📋 হিস্টোরি", "⚙️ এডমিন", "📂 আমার মেস"],
    ["🆕 নতুন মেস", "🔁 রিনিউ", "📖 গাইড"],
]

DEBT_MENU_BUTTON_ROWS = [
    ["🧾 নতুন এন্ট্রি", "📋 সব হিসাব"],
    ["⚙️ এডমিন", "📂 আমার মেস"],
    ["🆕 নতুন মেস", "🔁 রিনিউ", "📖 গাইড"],
]

def build_main_reply_keyboard(mess_type=None):
    rows = DEBT_MENU_BUTTON_ROWS if mess_type == 'debt' else MENU_BUTTON_ROWS
    keyboard = [[KeyboardButton(label) for label in row] for row in rows]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, is_persistent=True)

async def debt_add_menu_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await debt_add_command(update, context)

async def debt_list_menu_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await debt_list_command(update, context)

MENU_BUTTON_ACTIONS = {
    "📊 সারাংশ": summary_command,
    "💰 ডিপোজিট": deposit_command,
    "💸 খরচ": addexpense_command,
    "🍽️ মিল এন্ট্রি": mill_entry_command,
    "🌅 মিল প্রিসেট": meal_setting_command,
    "📄 রিপোর্ট": report_command,
    "📋 হিস্টোরি": history_command,
    "⚙️ এডমিন": admin_command,
    "📂 আমার মেস": myaccounts_command,
    "🆕 নতুন মেস": new_mess,
    "🔁 রিনিউ": renew_mess_command,
    "📖 গাইড": guide_command,
    "🧾 নতুন এন্ট্রি": debt_add_menu_button,
    "📋 সব হিসাব": debt_list_menu_button,
}

async def track_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # যেকোনো মেসেজ/বাটন/কমান্ডে ইউজারের @username কে তার আসল টেলিগ্রাম আইডির সাথে লিংক করে,
    # যাতে এডমিন যাকে যোগ করেছে সে /start না দিলেও (শুধু বটে কিছু করলেই) মেস দেখতে পায়
    user = update.effective_user
    if user and user.username:
        link_user_id(user.username, user.id)

def main():
    init_db()
    TOKEN = os.environ.get('BOT_TOKEN') or "YOUR_BOT_TOKEN_HERE"
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(TypeHandler(Update, track_user), group=-1)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("new", new_mess))
    app.add_handler(CommandHandler("renew", renew_mess_command))
    app.add_handler(CommandHandler("myaccounts", myaccounts_command))
    app.add_handler(CommandHandler("adduser", adduser_command))
    app.add_handler(CommandHandler("deposit", deposit_command))
    app.add_handler(CommandHandler("summary", summary_command))
    app.add_handler(CommandHandler("addexpense", addexpense_command))
    app.add_handler(CommandHandler("history", history_command))
    app.add_handler(CommandHandler("mill_entry", mill_entry_command))
    app.add_handler(CommandHandler("meal_setting", meal_setting_command))
    app.add_handler(CommandHandler("report", report_command))
    app.add_handler(CommandHandler("admin", admin_command))
    app.add_handler(CommandHandler("endmess", endmess_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("guide", guide_command))
    app.add_handler(CommandHandler("debt_add", debt_add_command))
    app.add_handler(CommandHandler("debt_list", debt_list_command))
    app.add_handler(CommandHandler("export", export_command))
    app.add_handler(CommandHandler("import", import_command))
    app.add_handler(CommandHandler("backup", backup_command))
    app.add_handler(CommandHandler("restore", restore_command))
    app.add_handler(CommandHandler("myid", myid_command))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    
    if app.job_queue is not None:
        app.job_queue.run_daily(auto_apply_daily_mills_job, time=dtime(22, 0, tzinfo=BD_TZ), name="auto_apply_daily_mills")
        app.job_queue.run_daily(auto_nightly_digest_job, time=dtime(23, 0, tzinfo=BD_TZ), name="auto_nightly_digest")
    else:
        print("⚠️ job-queue ইনস্টল করা নেই — রাত ১০/১১টার অটো জব চালু হয়নি। requirements.txt-এ 'python-telegram-bot[job-queue]' যোগ করুন।")
    
    print("🤖 বট চালু হয়েছে...")
    app.run_polling()

if __name__ == "__main__":
    main()

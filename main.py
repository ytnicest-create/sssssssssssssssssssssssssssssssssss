import logging
import sqlite3
import time
import threading
import jdatetime
from pyrubi import Client
from pyrubi.types import Message

# --- تنظیمات اولیه ---
logging.basicConfig(level=logging.ERROR)
client = Client("parsa") 
db_lock = threading.Lock()

# --- دیتابیس ---
conn = sqlite3.connect('voice_pro.db', check_same_thread=False)
cursor = conn.cursor()

with db_lock:
    cursor.execute('''CREATE TABLE IF NOT EXISTS call_memory 
                      (guid TEXT PRIMARY KEY, total_sec REAL, last_start REAL, name TEXT, 
                       is_in_call INTEGER, is_mute INTEGER, is_admin INTEGER)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)''')
    cursor.execute("UPDATE call_memory SET name = 'User'")
    conn.commit()

def clean_name(text):
    if not text: return "User"
    for e in ["🔊", "🔇", "👑", "🎤", "🎙", "📢"]:
        text = text.replace(e, "")
    return text.strip()

def format_duration(seconds):
    hrs, rem = divmod(int(max(0, seconds)), 3600)
    mins, secs = divmod(rem, 60)
    return f"{hrs:02d}:{mins:02d}:{secs:02d}"

def check_daily_reset():
    today = jdatetime.datetime.now().strftime("%Y/%m/%d")
    with db_lock:
        cursor.execute("SELECT value FROM settings WHERE key = 'last_reset'")
        row = cursor.fetchone()
        if not row or row[0] != today:
            # زمان شروع مجدد برای کسانی که در کال هستند را به 'الان' تغییر بده
            now = time.time()
            cursor.execute("UPDATE call_memory SET total_sec = 0, last_start = CASE WHEN is_in_call = 1 THEN ? ELSE NULL END", (now,))
            if not row: cursor.execute("INSERT INTO settings VALUES ('last_reset', ?)", (today,))
            else: cursor.execute("UPDATE settings SET value = ? WHERE key = 'last_reset'", (today,))
            conn.commit()
            print(f"آمار روز جدید ریست شد: {today}")

# --- ناظر هوشمند ---
active_groups = set()

def monitor_logic():
    while True:
        try:
            check_daily_reset()
            for g_guid in list(active_groups):
                try:
                    chat_info = client.get_chat_info(g_guid)
                    # جلوگیری از خطا اگر دیتای چت خالی بود
                    if not chat_info or 'chat' not in chat_info: continue
                    
                    v_id = chat_info.get('chat', {}).get('group_voice_chat_id')
                    now = time.time()

                    if v_id and v_id != "0":
                        response = client.get_voice_chat_participants(g_guid, v_id)
                        if not response or 'participants' not in response: continue
                        
                        participants = response.get('participants', [])
                        current_users = {p['user_guid']: p for p in participants if p.get('user_guid')}

                        with db_lock:
                            # 1. مدیریت خروج (کسانی که قبلاً بودند ولی الان نیستند)
                            cursor.execute("SELECT guid, last_start, total_sec FROM call_memory WHERE is_in_call = 1")
                            for db_guid, l_start, t_sec in cursor.fetchall():
                                if db_guid not in current_users:
                                    added = now - l_start if l_start else 0
                                    # رفع باگ: اضافه کردن زمان به مقدار قبلی
                                    new_total = t_sec + added
                                    cursor.execute("UPDATE call_memory SET total_sec = ?, last_start = NULL, is_in_call = 0, is_mute = 0 WHERE guid = ?", 
                                                   (new_total, db_guid))

                            # 2. مدیریت ورود و آپدیت وضعیت
                            for u_guid, p_data in current_users.items():
                                mute_status = 1 if p_data.get('is_mute') else 0
                                admin_status = 1 if p_data.get('can_manage_voice_chat') else 0
                                
                                cursor.execute("SELECT is_in_call, total_sec FROM call_memory WHERE guid = ?", (u_guid,))
                                row = cursor.fetchone()
                                
                                if not row:
                                    cursor.execute("INSERT INTO call_memory VALUES (?, 0, ?, 'User', 1, ?, ?)", 
                                                   (u_guid, now, mute_status, admin_status))
                                elif row[0] == 0: # اگر آفلاین بود و الان آنلاین شده
                                    cursor.execute("UPDATE call_memory SET is_in_call = 1, last_start = ?, is_mute = ?, is_admin = ? WHERE guid = ?", 
                                                   (now, mute_status, admin_status, u_guid))
                                else: # اگر همچنان آنلاین است، فقط وضعیت مایک و ادمینی
                                    cursor.execute("UPDATE call_memory SET is_mute = ?, is_admin = ? WHERE guid = ?", 
                                                   (mute_status, admin_status, u_guid))
                            conn.commit()
                    else:
                        # اگر کال کلاً بسته شد، زمان همه رو ذخیره کن
                        with db_lock:
                            cursor.execute("SELECT guid, last_start, total_sec FROM call_memory WHERE is_in_call = 1")
                            for db_guid, l_start, t_sec in cursor.fetchall():
                                added = now - l_start if l_start else 0
                                cursor.execute("UPDATE call_memory SET total_sec = ?, last_start = NULL, is_in_call = 0 WHERE guid = ?", (t_sec + added, db_guid))
                            conn.commit()
                except Exception as e:
                    logging.error(f"خطا در پردازش گروه {g_guid}: {e}")
                    continue
        except Exception as e:
            logging.error(f"خطا در حلقه اصلی monitor_logic: {e}")
        time.sleep(4)

# --- تابع ضد قطعی (Auto Reconnect) ---
def run_with_reconnect():
    while True:
        try:
            print("--- سیستم مانیتورینگ با رفع باگ ریست زمان فعال شد ---")
            client.run()
        except Exception as e:
            logging.error(f"اتصال قطع شد: {e}. تلاش برای reconnect در 5 ثانیه...")
            time.sleep(5)
            continue

# استارت ناظر در یک ترد جداگانه
threading.Thread(target=monitor_logic, daemon=True).start()

@client.on_message()
def voice_handler(message: Message):
    if message.text == "امار کال":
        guid = message.object_guid
        active_groups.add(guid)
        now = time.time()
        
        with db_lock:
            cursor.execute("SELECT name, total_sec, last_start, guid, is_mute, is_admin FROM call_memory WHERE is_in_call = 1")
            users = cursor.fetchall()
            
            if not users:
                return message.reply("🎙 **در حال حاضر کسی در ویس‌کال نیست.**")

            total_count = len(users)
            res_text = f"🎙 **آمار فعالیت در ویس‌کال ({total_count} نفر)**\n"
            res_text += f"━━━━━━━━━━━━━━\n"
            
            for index, (name, t_sec, l_start, u_guid, is_mute, is_admin) in enumerate(users, 1):
                display_name = clean_name(name)
                if display_name == "User":
                    try:
                        u_info = client.get_chat_info(u_guid)
                        u_data = u_info.get('user', {})
                        display_name = clean_name(f"{u_data.get('first_name', 'User')} {u_data.get('last_name', '')}")
                        cursor.execute("UPDATE call_memory SET name = ? WHERE guid = ?", (display_name, u_guid))
                    except: display_name = "User"

                status_icon = "🔇" if is_mute == 1 else "🔊"
                admin_tag = " 👑" if is_admin == 1 else ""
                current_duration = t_sec + (now - l_start if l_start else 0)
                
                res_text += f"{index}. {display_name[:20]}{admin_tag} {status_icon}\n└ ⏱ {format_duration(current_duration)}\n\n"
            
            res_text += f"━━━━━━━━━━━━━━\n📅 {jdatetime.datetime.now().strftime('%Y/%m/%d')}"
            conn.commit()
            
        try:
            client.send_message_api_call(objectGuid=guid, text=res_text, message_id=message.message_id)
        except:
            message.reply(res_text)

# اجرای ربات با قابلیت reconnect خودکار
if __name__ == "__main__":
    run_with_reconnect()
'''
╔══════════════════════════════════════════════╗
║   IQ Option Auto-Trade Bot + Telegram v14    ║
║   ✅ Auto-scan & rank open assets            ║
║   ✅ check_win_v3 — ผลตรงกับบัญชีจริง       ║
║   ✅ Telegram retry + price proof            ║
║   ✅ ADX trend filter + stronger thresholds  ║
║   ✅ ไม่ใช้ pytz / pandas / ta              ║
║   ✅ Web Dashboard (Flask + SocketIO)        ║
║   ✅ สูตร C v3: Williams%R + CCI + ROC +    ║
║      Volume Momentum + Dynamic Threshold     ║
║      → http://localhost:8888                 ║
╚══════════════════════════════════════════════╝
pip install flask flask-socketio
'''

import os
import sys
import json
import uuid
import time
import math
import threading
import requests
import logging
from datetime import (datetime, timezone, timedelta)
from iqoptionapi.stable_api import IQ_Option
import iqoptionapi.constants as OP_code
from flask import (Flask, render_template_string, request, jsonify)
from flask_socketio import SocketIO
from werkzeug.utils import secure_filename
logging.disable(logging.NOTSET)
logging.getLogger('root').setLevel(logging.CRITICAL)
logging.getLogger('werkzeug').setLevel(logging.ERROR)
_tg_log = logging.getLogger('telegram_notifier')
_tg_log.setLevel(logging.WARNING)

def _silent_excepthook(args):
    ignored = ["'underlying'", 'NoneType', 'get_digital', 'get_all_init', 'get_candles']
    if any((x in str(args.exc_value) for x in ignored)):
        return
    print(f'⚠️ [Thread] {args.exc_type.__name__}: {args.exc_value}')

threading.excepthook = _silent_excepthook
if getattr(sys, 'frozen', False):
    _app_dir = os.path.dirname(os.path.abspath(sys.executable))
else:
    _app_dir = os.path.dirname(os.path.abspath(__file__))
if _app_dir not in sys.path:
    sys.path.insert(0, _app_dir)
_config_path = os.path.join(_app_dir, 'config.py')
print(f'[CONFIG] โฟลเดอร์ที่กำลังหา config.py: {_app_dir}')
print(f'[CONFIG] เจอไฟล์ config.py ที่ path นี้ไหม: {os.path.isfile(_config_path)}')
try:
    import importlib.util as _cfg_ilu
    if not os.path.isfile(_config_path):
        raise ImportError(f'ไม่พบไฟล์ config.py ที่ {_config_path}')
    sys.modules.pop('config', None)
    _cfg_spec = _cfg_ilu.spec_from_file_location('config', _config_path)
    _cfg_module = _cfg_ilu.module_from_spec(_cfg_spec)
    _cfg_spec.loader.exec_module(_cfg_module)
    IQ_EMAIL = _cfg_module.IQ_EMAIL
    IQ_PASSWORD = _cfg_module.IQ_PASSWORD
    ACCOUNT_MODE = _cfg_module.ACCOUNT_MODE
    TELEGRAM_TOKEN = _cfg_module.TELEGRAM_TOKEN
    TELEGRAM_CHAT = _cfg_module.TELEGRAM_CHAT
    print(f'[CONFIG] โหลด config.py สำเร็จ (จาก {_config_path}) | Email ที่อ่านได้: {IQ_EMAIL!r}')
except ImportError as _cfg_err:
    print(f'[CONFIG] ⚠️ โหลด config.py ไม่สำเร็จ: {_cfg_err}')
    print('[CONFIG] ⚠️ จะใช้ค่าว่างแทน ต้อง Login ผ่านเว็บแดชบอร์ดเอง')
    IQ_EMAIL = ''
    IQ_PASSWORD = ''
    ACCOUNT_MODE = 'PRACTICE'
    TELEGRAM_TOKEN = ''
    TELEGRAM_CHAT = ''
except Exception as _cfg_err:
    print(f'[CONFIG] ❌ config.py มี error ข้างใน (syntax ผิด หรืออื่นๆ): {type(_cfg_err).__name__}: {_cfg_err}')
    print('[CONFIG] ⚠️ จะใช้ค่าว่างแทน ต้อง Login ผ่านเว็บแดชบอร์ดเอง')
    IQ_EMAIL = ''
    IQ_PASSWORD = ''
    ACCOUNT_MODE = 'PRACTICE'
    TELEGRAM_TOKEN = ''
    TELEGRAM_CHAT = ''
while True:
    import re as _um_re
    import secrets as _um_secrets
    from urllib.parse import urlencode as _um_urlencode
    from flask import (session, redirect)
    from werkzeug.security import (generate_password_hash, check_password_hash)
    USERS_FILE = os.path.join(_app_dir, 'users.json')
    SECRET_FILE = os.path.join(_app_dir, '.secret_key')
    def _load_secret_key() -> str:
        '''คีย์สำหรับเซ็นคุกกี้ล็อกอิน — สุ่มสร้างตอนรันครั้งแรกแล้วเก็บไว้ในไฟล์ .secret_key (ห้ามแชร์ไฟล์นี้ให้ใคร)'''
        try:
            with open(SECRET_FILE, 'r', encoding='utf-8') as f:
                key = f.read().strip()
            if len(key) >= 32:
                return key
        except Exception:
            pass
        key = _um_secrets.token_hex(32)
        try:
            with open(SECRET_FILE, 'w', encoding='utf-8') as f:
                f.write(key)
        except Exception as e:
            print(f'[USER] ⚠️ บันทึกไฟล์ .secret_key ไม่สำเร็จ (ล็อกอินจะหลุดเมื่อรีสตาร์ท): {e}')
        return key

    class UserManager:
        '''
    ระบบสมาชิกของแดชบอร์ด — แอดมินเพิ่ม/ลบ/ต่ออายุสมาชิกเองได้ที่หน้า /admin
    เก็บใน users.json  รูปแบบ:
      { "ชื่อผู้ใช้": {"hash": "รหัสผ่านที่ hash แล้ว", "role": "admin" หรือ "user", "vip": true/false, "expire": "YYYY-MM-DD" หรือ "" = ไม่หมดอายุ} }
    แอดมินใช้สูตร C ได้เสมอ / สมาชิกทั่วไปใช้สูตร C ได้เมื่อถูกติ๊ก VIP
    '''

        def __init__(self, path):
            self.path = path
            self._lock = threading.RLock()
            self._mtime = 0
            self.users = {}
            self._fails = {}
            self._load()

        def _load(self):
            with self._lock:
                try:
                    with open(self.path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    if not isinstance(data, dict):
                        raise ValueError('โครงสร้างไฟล์ไม่ถูกต้อง')
                    self.users = data
                    self._mtime = os.path.getmtime(self.path)
                except FileNotFoundError:
                    self.users = {}
                    self._mtime = 0
                except Exception as e:
                    bak = f'{self.path}.broken-{int(time.time())}'
                    try:
                        os.replace(self.path, bak)
                    except Exception:
                        pass
                    print(f'[USER] ⚠️ อ่าน users.json ไม่ได้ ({e}) — ย้ายไฟล์เดิมไปเก็บที่ {bak} แล้วเริ่มรายชื่อใหม่')
                    self.users = {}
                    self._mtime = 0

        def _reload_if_changed(self):
            try:
                m = os.path.getmtime(self.path)
            except OSError:
                return
            if m != self._mtime:
                self._load()

        def _save(self):
            with self._lock:
                tmp = self.path + '.tmp'
                with open(tmp, 'w', encoding='utf-8') as f:
                    json.dump(self.users, f, ensure_ascii=False, indent=2)
                os.replace(tmp, self.path)
                self._mtime = os.path.getmtime(self.path)

        def _admin_count(self):
            return sum((1 for u in self.users.values() if isinstance(u, dict) and u.get('role') == 'admin'))

        def ensure_default_admin(self):
            '''ถ้ายังไม่มีแอดมินเลย (รันครั้งแรก) สร้างบัญชีแอดมินพร้อมรหัสผ่านสุ่ม แสดงให้เห็นครั้งเดียวใน Console'''
            with self._lock:
                self._reload_if_changed()
                if self._admin_count() > 0:
                    return
                name = 'admin'
                while name in self.users:
                    name += '_'
                pwd = _um_secrets.token_urlsafe(9)
                self.users[name] = {'hash': generate_password_hash(pwd), 'role': 'admin', 'vip': True, 'expire': ''}
                self._save()
            line = '=' * 52
            print(f'\n{line}')
            print('  🔑 สร้างบัญชีแอดมินเริ่มต้นแล้ว (แสดงครั้งเดียวเท่านั้น)')
            print(f'  Username : {name}')
            print(f'  Password : {pwd}')
            print('  → ล็อกอินที่หน้าแดชบอร์ด แล้วเข้าเมนู ⚙️ จัดการสมาชิก (/admin)')
            print('    เพื่อเปลี่ยนรหัสผ่านและเพิ่มสมาชิก')
            print(f'{line}\n')

        def status(self, username):
            '''คืน (ใช้งานได้ไหม, เหตุผล)'''
            self._reload_if_changed()
            rec = self.users.get(username)
            if not isinstance(rec, dict):
                return False, 'ไม่พบบัญชีนี้'
            exp = str(rec.get('expire') or '').strip()
            if exp and rec.get('role') != 'admin':
                try:
                    if datetime.now().date() > datetime.strptime(exp, '%Y-%m-%d').date():
                        return False, f'บัญชีนี้หมดอายุแล้วเมื่อ {exp} — ติดต่อแอดมินเพื่อต่ออายุ'
                except ValueError:
                    return False, f'รูปแบบวันหมดอายุของบัญชีนี้ผิดพลาด: {exp}'
            return True, 'OK'

        def check_login(self, username, password, ip):
            now = time.time()
            cnt, until = self._fails.get(ip, (0, 0))
            if until > now:
                return False, f'ลองผิดหลายครั้งเกินไป กรุณารออีก {int(until - now)} วินาที'
            self._reload_if_changed()
            rec = self.users.get(username)
            good = isinstance(rec, dict) and check_password_hash(str(rec.get('hash', '')), password or '')
            if good:
                ok, why = self.status(username)
                if not ok:
                    return False, why
                self._fails.pop(ip, None)
                return True, 'OK'
            cnt += 1
            self._fails[ip] = (0, now + 60) if cnt >= 5 else (cnt, 0)
            return False, 'ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง'

        def session_user(self):
            '''ชื่อผู้ใช้ที่ล็อกอินอยู่ในเซสชันนี้ (None ถ้ายังไม่ล็อกอิน / ถูกลบ / หมดอายุ)'''
            name = session.get('user')
            if not name:
                return None
            ok, _ = self.status(name)
            return name if ok else None

        def session_is_admin(self):
            name = self.session_user()
            rec = self.users.get(name) if name else None
            return bool(rec and rec.get('role') == 'admin')

        def session_is_vip(self):
            name = self.session_user()
            rec = self.users.get(name) if name else None
            return bool(rec and (rec.get('vip') or rec.get('role') == 'admin'))

        def list_users(self):
            self._reload_if_changed()
            rows = []
            for name in sorted(self.users):
                rec = self.users[name]
                if not isinstance(rec, dict):
                    continue
                ok, why = self.status(name)
                rows.append({'name': name, 'role': rec.get('role', 'user'), 'vip': bool(rec.get('vip')), 'expire': rec.get('expire', ''), 'active': ok, 'why': why})
            return rows

        def upsert(self, username, password, role, vip, expire):
            '''เพิ่มสมาชิกใหม่ หรือแก้ไขสมาชิกเดิม (ชื่อซ้ำ = แก้ไข, เว้นรหัสผ่านว่าง = ใช้รหัสเดิม)'''
            username = (username or '').strip()
            if not _um_re.fullmatch(r'[A-Za-z0-9_.-]{3,32}', username):
                return False, 'ชื่อผู้ใช้ต้องเป็นอังกฤษ/ตัวเลข/_ . - ความยาว 3–32 ตัว'
            expire = (expire or '').strip()
            if expire:
                try:
                    datetime.strptime(expire, '%Y-%m-%d')
                except ValueError:
                    return False, 'รูปแบบวันหมดอายุไม่ถูกต้อง (ต้องเป็น YYYY-MM-DD)'
            role = 'admin' if role == 'admin' else 'user'
            with self._lock:
                self._reload_if_changed()
                old = self.users.get(username)
                if password:
                    if len(password) < 6:
                        return False, 'รหัสผ่านต้องยาวอย่างน้อย 6 ตัวอักษร'
                    pw_hash = generate_password_hash(password)
                elif isinstance(old, dict):
                    pw_hash = old.get('hash', '')
                else:
                    return False, 'สมาชิกใหม่ต้องตั้งรหัสผ่าน'
                if isinstance(old, dict) and old.get('role') == 'admin' and role != 'admin' and self._admin_count() <= 1:
                    return False, 'ต้องมีแอดมินอย่างน้อย 1 คน'
                self.users[username] = {'hash': pw_hash, 'role': role, 'vip': bool(vip), 'expire': expire}
                self._save()
            return True, ('แก้ไขข้อมูลสมาชิกแล้ว: ' if old else 'เพิ่มสมาชิกใหม่แล้ว: ') + username

        def delete(self, username, acting_user):
            with self._lock:
                self._reload_if_changed()
                rec = self.users.get(username)
                if not isinstance(rec, dict):
                    return False, 'ไม่พบสมาชิกที่จะลบ'
                if username == acting_user:
                    return False, 'ลบบัญชีที่กำลังใช้งานอยู่ไม่ได้'
                if rec.get('role') == 'admin' and self._admin_count() <= 1:
                    return False, 'ต้องมีแอดมินอย่างน้อย 1 คน'
                del self.users[username]
                self._save()
            return True, f'ลบสมาชิกแล้ว: {username}'


    user_mgr = UserManager(USERS_FILE)
    user_mgr.ensure_default_admin()
    ASSET_WHITELIST = []
    ASSET_REFRESH_SEC = 60
    MIN_PAYOUT_PCT = 75
    PREFER_OTC = True
    TIMEFRAME = 60
    EXPIRY = 1
    CANDLES_FETCH = 100
    BASE_AMOUNT = 30.0
    PAYOUT_RATE = 0.87
    MIN_CONFIDENCE = 25
    MIN_ADX = 20
    MIN_AGREE = 3
    MAX_OPPOSE = 2
    HTF_CONFIRM = True
    HTF_TIMEFRAME = 300
    HTF_CANDLES = 60
    MARTINGALE = False
    MAX_MARTIN_LV = 3
    CHAIN_ENABLED = False   # ทบไม้: แพ้แล้วเข้าคู่เดิมซ้ำ ไม้ละ BASE x ลำดับ (30/60/90) นับทั้งชุดเป็น 1 WIN/1 LOSS
    CHAIN_PAYOUT_MODE = True  # เปิด/ปิดแยกจากทบไม้: True = คำนวณเงินทบจาก payout (ชนะไม้ไหนก็กำไร) / False = BASE x ลำดับ
    CHAIN_PAYOUT = 0.80     # payout ที่ใช้คำนวณเงินทบ (ตั้งต่ำกว่าจริงเล็กน้อยเพื่อกันพลาด) — ชนะไม้ไหนก็ได้กำไรสุทธิ >= BASE x payout
    CHAIN_MAX = 3           # ทบสูงสุดกี่ไม้ (รวมไม้แรก)
    SESSION_SL = 300.0
    TAKE_PROFIT = 0.0
    STREAK_WARN = 3
    STREAK_PAUSE = 120
    SCAN_DELAY = 0.2
    SCAN_INTERVAL = 1
    COOLDOWN = 5
    ENTRY_ALIGN = True      # เข้าออเดอร์ตรงวินาทีที่ 00 ของนาทีใหม่ -> หมดอายุตรง 60 วิ พอดี
    ENTRY_MAX_WAIT = 60     # เจอสัญญาณตอนไหนก็หยุดรอให้ถึงต้นนาทีแล้วเข้า (60 = รอได้ทุกกรณี / ใส่ 20 = ข้ามสัญญาณที่เหลือเกิน 20 วิ)
    ENTRY_OFFSET = 0.25     # ยิงหลังขึ้นนาทีใหม่ N วินาที (ชดเชย latency ไม่ให้ตกนาทีเก่า)
    SIGNAL_BLOCK = 60
    RESULT_MAX_RETRY = 12
    RESULT_RETRY_SLEEP = 5
    TELEGRAM_RETRY = 3
    TELEGRAM_RETRY_SLEEP = 2
    TZ_OFFSET = timedelta(hours=7)
    UI_PORT = int(os.environ.get("PORT", "8889"))
    if getattr(sys, 'frozen', False):
        BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
    else:
        BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    UPLOAD_DIR = os.path.join(BASE_DIR, 'static', 'uploads')
    THEME_FILE = os.path.join(BASE_DIR, 'theme_state.json')
    ALLOWED_BG_EXT = {'gif', 'jpg', 'png', 'svg', 'jpeg', 'webp'}
    MAX_BG_SIZE_MB = 15
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    def load_theme_state():
        '''โหลดพื้นหลัง/ธีมที่บันทึกไว้ล่าสุด (คงอยู่แม้รีสตาร์ทบอท)'''

        default = {'bg_url': '', 'bg_opacity': 35, 'bg_blur': 0, 'bg_dim': 55}
        try:
            with open(THEME_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                default.update(data)
        except Exception:
            pass
        return default

    def save_theme_state(state):
        try:
            with open(THEME_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, ensure_ascii=False)
        except Exception as e:
            print(f'[theme] บันทึกไม่สำเร็จ: {e}')

    THEME_STATE = load_theme_state()
    app = Flask(__name__)
    app.config['SECRET_KEY'] = _load_secret_key()
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    socketio = SocketIO(app, cors_allowed_origins='*', async_mode='threading')
    LOGIN_HTML = """<!DOCTYPE html>
<html lang="th"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>เข้าสู่ระบบ — IQ AutoBot</title>
<style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#0b0e14;color:#e6e8ee;font-family:system-ui,-apple-system,"Segoe UI",Tahoma,sans-serif}
.card{width:100%;max-width:360px;background:#141923;border:1px solid #232a38;border-radius:14px;padding:28px}
h1{font-size:18px;margin:0 0 4px}p{margin:0 0 18px;color:#8b93a7;font-size:13px}
label{display:block;font-size:12px;color:#8b93a7;margin:12px 0 5px}
input{width:100%;padding:10px 12px;background:#0b0e14;border:1px solid #2a3244;border-radius:8px;color:#e6e8ee;font-size:14px}
input:focus{outline:none;border-color:#3ddc97}
button{width:100%;margin-top:18px;padding:11px;background:#3ddc97;border:0;border-radius:8px;color:#06210f;font-weight:700;font-size:14px;cursor:pointer}
.err{background:rgba(255,92,92,.12);border:1px solid rgba(255,92,92,.35);color:#ff8d8d;padding:9px 12px;border-radius:8px;font-size:13px;margin-bottom:6px}
</style></head><body>
<form class="card" method="post" action="/login">
  <h1>🤖 IQ AutoBot</h1>
  <p>เข้าสู่ระบบแดชบอร์ด (บัญชีสมาชิกที่แอดมินสร้างให้)</p>
  {% if error %}<div class="err">{{ error }}</div>{% endif %}
  <label>ชื่อผู้ใช้</label><input name="username" autocomplete="username" autofocus required>
  <label>รหัสผ่าน</label><input name="password" type="password" autocomplete="current-password" required>
  <button type="submit">เข้าสู่ระบบ</button>
</form>
</body></html>
"""
    ADMIN_HTML = """<!DOCTYPE html>
<html lang="th"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>จัดการสมาชิก — IQ AutoBot</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#0b0e14;color:#e6e8ee;font-family:system-ui,-apple-system,"Segoe UI",Tahoma,sans-serif;font-size:14px}
.wrap{max-width:900px;margin:0 auto;padding:24px 16px}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:18px;gap:12px;flex-wrap:wrap}
h1{font-size:20px;margin:0}h2{font-size:15px;margin:0 0 12px}
a{color:#3ddc97;text-decoration:none;margin-left:14px}
.box{background:#141923;border:1px solid #232a38;border-radius:12px;padding:18px;margin-bottom:18px;overflow-x:auto}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:9px 8px;border-bottom:1px solid #232a38;white-space:nowrap}
th{color:#8b93a7;font-size:12px;font-weight:600}
.ok{color:#3ddc97}.err{color:#ff8d8d}small{color:#8b93a7}
.msg{padding:10px 14px;border-radius:8px;margin-bottom:16px;font-size:13px}
.msg.ok{background:rgba(61,220,151,.1);border:1px solid rgba(61,220,151,.35)}
.msg.err{background:rgba(255,92,92,.12);border:1px solid rgba(255,92,92,.35)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;align-items:end}
label{display:block;font-size:12px;color:#8b93a7;margin-bottom:5px}
input,select{width:100%;padding:9px 11px;background:#0b0e14;border:1px solid #2a3244;border-radius:8px;color:#e6e8ee;font-size:14px}
input[type=checkbox]{width:auto;margin-right:6px}
button{padding:9px 14px;background:#3ddc97;border:0;border-radius:8px;color:#06210f;font-weight:700;cursor:pointer}
button.sec{background:#232a38;color:#e6e8ee;font-weight:500;padding:6px 10px}
button.del{background:rgba(255,92,92,.15);color:#ff8d8d;font-weight:500;padding:6px 10px}
.hint{color:#8b93a7;font-size:12px;margin-top:10px}
</style></head><body><div class="wrap">
<div class="top"><h1>⚙️ จัดการสมาชิก</h1><div><a href="/">← กลับแดชบอร์ด</a><a href="/logout">ออกจากระบบ</a></div></div>
{% if msg %}<div class="msg {{ 'ok' if ok else 'err' }}">{{ msg }}</div>{% endif %}
<div class="box">
  <h2>เพิ่มสมาชิก / แก้ไขสมาชิก</h2>
  <form method="post" action="/admin/save" id="user-form">
    <input type="hidden" name="csrf" value="{{ csrf }}">
    <div class="grid">
      <div><label>ชื่อผู้ใช้</label><input name="username" id="f-name" required pattern="[A-Za-z0-9_.\\-]{3,32}" title="อังกฤษ/ตัวเลข/_ . - ยาว 3–32 ตัว"></div>
      <div><label>รหัสผ่าน</label><input name="password" id="f-pass" type="password" autocomplete="new-password" placeholder="เว้นว่าง = ใช้รหัสเดิม"></div>
      <div><label>วันหมดอายุ</label><input name="expire" id="f-exp" type="date"></div>
      <div><label>ประเภท</label><select name="role" id="f-role"><option value="user">สมาชิก</option><option value="admin">แอดมิน</option></select></div>
      <div><label><input type="checkbox" name="vip" id="f-vip" value="1">VIP (ใช้สูตร C ได้)</label></div>
      <div><button type="submit">บันทึก</button></div>
    </div>
    <div class="hint">ถ้าใส่ชื่อผู้ใช้ที่มีอยู่แล้ว = แก้ไขข้อมูลคนนั้น (ใช้ต่ออายุ / เปลี่ยนรหัสผ่านได้) · เว้นวันหมดอายุว่าง = ไม่หมดอายุ</div>
  </form>
</div>
<div class="box">
  <h2>รายชื่อสมาชิก ({{ users|length }})</h2>
  <table>
    <tr><th>ชื่อผู้ใช้</th><th>ประเภท</th><th>VIP</th><th>หมดอายุ</th><th>สถานะ</th><th></th></tr>
    {% for u in users %}
    <tr>
      <td>{{ u.name }}{% if u.name == me %} <small>(คุณ)</small>{% endif %}</td>
      <td>{{ 'แอดมิน' if u.role == 'admin' else 'สมาชิก' }}</td>
      <td>{{ '👑' if u.vip else '—' }}</td>
      <td>{{ u.expire or 'ไม่หมดอายุ' }}</td>
      <td class="{{ 'ok' if u.active else 'err' }}">{{ 'ใช้งานได้' if u.active else u.why }}</td>
      <td>
        <button type="button" class="sec" data-name="{{ u.name }}" data-role="{{ u.role }}" data-vip="{{ '1' if u.vip else '' }}" data-exp="{{ u.expire }}" onclick="fillForm(this)">แก้ไข</button>
        {% if u.name != me %}
        <form method="post" action="/admin/delete" style="display:inline" onsubmit="return confirm('ยืนยันการลบสมาชิกคนนี้?')">
          <input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="username" value="{{ u.name }}">
          <button type="submit" class="del">ลบ</button>
        </form>
        {% endif %}
      </td>
    </tr>
    {% endfor %}
  </table>
</div>
</div>
<script>
function fillForm(b){
  document.getElementById('f-name').value=b.dataset.name;
  document.getElementById('f-role').value=b.dataset.role;
  document.getElementById('f-vip').checked=!!b.dataset.vip;
  document.getElementById('f-exp').value=b.dataset.exp||'';
  document.getElementById('f-pass').value='';
  document.getElementById('f-pass').focus();
  window.scrollTo({top:0,behavior:'smooth'});
}
</script>
</body></html>
"""
    @app.before_request
    def _require_login():
        '''ทุกหน้า/ทุก API ต้องล็อกอินก่อน (ยกเว้นหน้า login/logout)'''
        if request.endpoint in ('login', 'logout'):
            return None
        if user_mgr.session_user() is not None:
            return None
        session.clear()
        if request.method == 'GET':
            return redirect('/login')
        return (jsonify({'error': 'unauthorized'}), 401)

    @socketio.on('connect')
    def _auth_socket(auth=None):
        '''ไม่ล็อกอิน = ไม่ให้เชื่อมต่อ WebSocket (กันคนนอกสั่งบอทผ่าน socket)'''
        if user_mgr.session_user() is None:
            return False

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        error = ''
        if request.method == 'POST':
            username = request.form.get('username', '').strip()
            ok, msg = user_mgr.check_login(username, request.form.get('password', ''), request.remote_addr)
            if ok:
                session.clear()
                session['user'] = username
                return redirect('/')
            error = msg
        return render_template_string(LOGIN_HTML, error=error)

    @app.route('/logout')
    def logout():
        session.clear()
        return redirect('/login')

    def _csrf_ok():
        token = session.get('csrf') or ''
        return bool(token) and _um_secrets.compare_digest(token, request.form.get('csrf', ''))

    @app.route('/admin')
    def admin_page():
        if not user_mgr.session_is_admin():
            return redirect('/')
        if not session.get('csrf'):
            session['csrf'] = _um_secrets.token_hex(16)
        return render_template_string(ADMIN_HTML, users=user_mgr.list_users(), me=session.get('user'), csrf=session['csrf'], msg=request.args.get('msg', ''), ok=request.args.get('ok', '1') == '1')

    @app.route('/admin/save', methods=['POST'])
    def admin_save():
        if not user_mgr.session_is_admin() or not _csrf_ok():
            return redirect('/')
        ok, msg = user_mgr.upsert(request.form.get('username', ''), request.form.get('password', ''), request.form.get('role', 'user'), request.form.get('vip') == '1', request.form.get('expire', ''))
        return redirect('/admin?' + _um_urlencode({'msg': msg, 'ok': '1' if ok else '0'}))

    @app.route('/admin/delete', methods=['POST'])
    def admin_delete():
        if not user_mgr.session_is_admin() or not _csrf_ok():
            return redirect('/')
        ok, msg = user_mgr.delete(request.form.get('username', ''), session.get('user'))
        return redirect('/admin?' + _um_urlencode({'msg': msg, 'ok': '1' if ok else '0'}))

    DASHBOARD_HTML = '<!DOCTYPE html>\n<html lang="th">\n<head>\n<meta charset="UTF-8">\n<meta name="viewport" content="width=device-width,initial-scale=1">\n<title>IQ AutoBot v16</title>\n<link rel="preconnect" href="https://fonts.googleapis.com">\n<link href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet">\n<script src="https://cdn.socket.io/4.7.5/socket.io.min.js"></script>\n<style>\n:root{\n  --bg:#080b12;\n  --surface:#0d1117;\n  --surface2:#111722;\n  --surface3:#161d2a;\n  --border:rgba(255,255,255,.06);\n  --border2:rgba(255,255,255,.11);\n  --text:#e2e8f5;\n  --muted:#4a5568;\n  --muted2:#6b7280;\n  --accent:#7c6af7;\n  --accent-dim:rgba(124,106,247,.14);\n  --accent-glow:rgba(124,106,247,.35);\n  --green:#10d9a0;\n  --green-dim:rgba(16,217,160,.12);\n  --green-border:rgba(16,217,160,.28);\n  --red:#f05252;\n  --red-dim:rgba(240,82,82,.11);\n  --red-border:rgba(240,82,82,.25);\n  --amber:#f59e0b;\n  --amber-dim:rgba(245,158,11,.11);\n  --gold:#e2b93b;\n  --gold-dim:rgba(226,185,59,.12);\n  --gold-border:rgba(226,185,59,.30);\n  --vip:#a78bfa;\n  --vip-dim:rgba(167,139,250,.12);\n  --vip-border:rgba(167,139,250,.30);\n  --blue:#60a5fa;\n  --r:12px;\n  --r-sm:8px;\n  --r-xs:5px;\n  --font:\'Outfit\',sans-serif;\n  --mono:\'JetBrains Mono\',monospace;\n  --ease:cubic-bezier(.22,.68,0,1.2);\n  --shadow:0 4px 16px rgba(0,0,0,.5);\n  --shadow-lg:0 8px 32px rgba(0,0,0,.6);\n}\n*{box-sizing:border-box;margin:0;padding:0}\nhtml,body{height:100%;background:var(--bg);color:var(--text);font-family:var(--font);font-size:13.5px;line-height:1.5}\n::selection{background:var(--accent-dim)}\n::-webkit-scrollbar{width:5px;height:5px}\n::-webkit-scrollbar-track{background:transparent}\n::-webkit-scrollbar-thumb{background:rgba(255,255,255,.08);border-radius:99px}\n::-webkit-scrollbar-thumb:hover{background:rgba(255,255,255,.15)}\na{color:inherit;text-decoration:none}\nbutton{font-family:var(--font);cursor:pointer;border:none;outline:none}\n\n/* ═══ BG LAYER ═══════════════════════════════════════════ */\n#bg-layer{position:fixed;inset:0;z-index:-2;background-size:cover;background-position:center;transition:all .4s}\n#bg-dim{position:fixed;inset:0;z-index:-1;background:var(--bg);transition:opacity .3s}\n\n/* ═══ LAYOUT ═════════════════════════════════════════════ */\n.app{display:flex;flex-direction:column;min-height:100vh}\n\n/* ═══ TOPBAR ════════════════════════════════════════════ */\n.topbar{\n  display:flex;align-items:center;justify-content:space-between;\n  padding:0 24px;height:56px;\n  background:rgba(13,17,23,.9);\n  backdrop-filter:blur(24px);-webkit-backdrop-filter:blur(24px);\n  border-bottom:1px solid var(--border2);\n  position:sticky;top:0;z-index:200;\n  gap:12px;\n}\n.brand{display:flex;align-items:center;gap:12px;flex-shrink:0}\n.brand-logo{\n  width:34px;height:34px;border-radius:10px;\n  background:linear-gradient(135deg,var(--accent),rgba(124,106,247,.3));\n  display:flex;align-items:center;justify-content:center;\n  font-size:16px;\n  box-shadow:0 0 16px var(--accent-glow);\n}\n.brand-text .name{font-size:15px;font-weight:700;letter-spacing:-.02em}\n.brand-text .ver{font-family:var(--mono);font-size:10px;color:var(--accent);opacity:.85;margin-left:4px}\n.brand-text .sub{font-size:10px;color:var(--muted2);letter-spacing:.05em;text-transform:uppercase;margin-top:1px}\n.topbar-center{flex:1;display:flex;justify-content:center}\n.nav{display:flex;gap:2px;background:var(--surface2);border:1px solid var(--border);border-radius:10px;padding:3px}\n.nb{\n  font-size:12px;font-weight:600;padding:5px 16px;border-radius:7px;\n  color:var(--muted2);background:transparent;transition:all .18s;letter-spacing:.01em;\n  display:flex;align-items:center;gap:6px;\n}\n.nb.active{background:var(--surface3);color:var(--text);box-shadow:var(--shadow)}\n.nb:hover:not(.active){color:var(--text)}\n.topbar-right{display:flex;align-items:center;gap:8px;flex-shrink:0}\n.clock{\n  font-family:var(--mono);font-size:12px;color:var(--text);\n  background:var(--surface2);border:1px solid var(--border);\n  padding:5px 12px;border-radius:var(--r-sm);letter-spacing:.04em;\n  min-width:76px;text-align:center;\n}\n.status-pill{\n  font-size:10px;font-weight:700;font-family:var(--mono);letter-spacing:.06em;\n  padding:5px 12px;border-radius:6px;text-transform:uppercase;white-space:nowrap;\n}\n.status-pill.running{background:var(--green-dim);color:var(--green);border:1px solid var(--green-border)}\n.status-pill.stopped{background:var(--red-dim);color:var(--red);border:1px solid var(--red-border)}\n.status-pill.waiting{background:var(--amber-dim);color:var(--amber);border:1px solid rgba(245,158,11,.28)}\n.status-pill.connected{background:var(--accent-dim);color:var(--accent);border:1px solid var(--accent-glow)}\n.hwid-btn{\n  font-family:var(--mono);font-size:10px;color:var(--muted2);\n  background:var(--surface2);border:1px solid var(--border);\n  padding:5px 10px;border-radius:var(--r-sm);cursor:pointer;\n  transition:border-color .15s;white-space:nowrap;\n}\n.hwid-btn:hover{border-color:var(--accent);color:var(--accent)}\n\n/* ═══ TICKER ════════════════════════════════════════════ */\n.ticker{\n  background:var(--surface);border-bottom:1px solid var(--border);\n  overflow:hidden;height:28px;display:flex;align-items:center;\n}\n.ticker-track{display:flex;gap:0;animation:scroll-left 40s linear infinite;white-space:nowrap}\n@keyframes scroll-left{0%{transform:translateX(0)}100%{transform:translateX(-50%)}}\n.tick{\n  display:inline-flex;align-items:center;gap:6px;\n  padding:0 20px;font-size:11px;font-family:var(--mono);\n  color:var(--muted2);border-right:1px solid var(--border);\n}\n.tick .sym{color:var(--text);font-weight:600}\n.tick .val{color:var(--green)}\n.tick .val.neg{color:var(--red)}\n\n/* ═══ PAGE CONTENT ═════════════════════════════════════ */\n.page{max-width:1380px;margin:0 auto;padding:20px 24px 40px}\n.tab{display:none}.tab.active{display:block}\n\n/* ═══ SECTION TITLE ═════════════════════════════════════ */\n.sec-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:14px}\n.sec-title{font-size:11px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;color:var(--muted2);display:flex;align-items:center;gap:8px}\n.sec-title::before{content:\'\';display:block;width:3px;height:14px;background:var(--accent);border-radius:2px}\n\n/* ═══ LOGIN MODAL ═══════════════════════════════════════ */\n.modal-backdrop{\n  position:fixed;inset:0;z-index:500;\n  background:rgba(0,0,0,.7);backdrop-filter:blur(6px);\n  display:flex;align-items:center;justify-content:center;\n}\n.modal-backdrop.hidden{display:none}\n.modal{\n  background:var(--surface);border:1px solid var(--border2);\n  border-radius:16px;padding:32px 36px;width:420px;max-width:92vw;\n  box-shadow:var(--shadow-lg);\n}\n.modal-icon{width:48px;height:48px;border-radius:14px;margin:0 auto 16px;\n  background:var(--accent-dim);border:1px solid var(--accent-glow);\n  display:flex;align-items:center;justify-content:center;font-size:22px;}\n.modal-title{text-align:center;font-size:18px;font-weight:700;margin-bottom:4px}\n.modal-sub{text-align:center;font-size:12px;color:var(--muted2);margin-bottom:24px}\n.field{margin-bottom:14px}\n.field label{display:block;font-size:11px;font-weight:600;color:var(--muted2);letter-spacing:.04em;text-transform:uppercase;margin-bottom:6px}\n.field input, .field select{\n  width:100%;background:var(--surface2);border:1px solid var(--border2);\n  border-radius:var(--r-sm);color:var(--text);font-family:var(--font);font-size:13px;\n  padding:10px 13px;transition:border-color .15s,box-shadow .15s;\n}\n.field input:focus, .field select:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-dim)}\n.field input[type="password"]{letter-spacing:.12em}\n.mode-row{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:20px}\n.mode-opt{\n  padding:10px;border-radius:var(--r-sm);border:1px solid var(--border2);\n  text-align:center;font-size:12px;font-weight:600;cursor:pointer;\n  transition:all .15s;color:var(--muted2);\n}\n.mode-opt:hover{border-color:var(--accent);color:var(--accent)}\n.mode-opt.sel{background:var(--accent-dim);border-color:var(--accent);color:var(--accent)}\n.mode-opt.sel.real{background:var(--green-dim);border-color:var(--green-border);color:var(--green)}\n.btn-login{\n  width:100%;padding:12px;border-radius:var(--r-sm);\n  background:linear-gradient(135deg,var(--accent),rgba(124,106,247,.7));\n  color:#fff;font-size:14px;font-weight:700;letter-spacing:.02em;\n  transition:opacity .15s,transform .12s;\n}\n.btn-login:hover{opacity:.9;transform:translateY(-1px)}\n.btn-login:active{transform:translateY(0)}\n.modal-footer{text-align:center;font-size:11px;color:var(--muted);margin-top:16px}\n.already-link{color:var(--accent);cursor:pointer;text-decoration:underline}\n\n/* ═══ WAIT BANNER ═══════════════════════════════════════ */\n.wait-banner{\n  display:flex;align-items:center;gap:16px;\n  background:linear-gradient(90deg,rgba(124,106,247,.08),rgba(124,106,247,.03),rgba(124,106,247,.08));\n  border:1px solid var(--accent-glow);border-radius:var(--r);\n  padding:16px 22px;margin-bottom:20px;\n  animation:pulse-glow 2.5s ease-in-out infinite;\n}\n@keyframes pulse-glow{0%,100%{box-shadow:0 0 0 rgba(124,106,247,0)}50%{box-shadow:0 0 24px -6px rgba(124,106,247,.3)}}\n.wait-icon{font-size:24px;flex-shrink:0}\n.wait-text{font-size:14px;color:var(--accent);font-weight:700}\n.wait-sub{font-size:11px;color:var(--muted2);margin-top:3px}\n\n/* ═══ STAT CARDS ════════════════════════════════════════ */\n.stats-grid{\n  display:grid;\n  grid-template-columns:repeat(5,1fr);\n  gap:12px;margin-bottom:20px;\n}\n.stat{\n  background:var(--surface);border:1px solid var(--border);\n  border-radius:var(--r);padding:16px 18px;\n  position:relative;overflow:hidden;transition:border-color .2s;\n}\n.stat::before{content:\'\';position:absolute;top:0;left:0;right:0;height:2px;background:var(--accent);opacity:.4}\n.stat:hover{border-color:var(--border2)}\n.stat-label{font-size:10px;font-weight:600;letter-spacing:.07em;text-transform:uppercase;color:var(--muted2);margin-bottom:8px}\n.stat-val{font-family:var(--mono);font-size:22px;font-weight:700;line-height:1;margin-bottom:5px;letter-spacing:-.02em}\n.stat-val.green{color:var(--green)}\n.stat-val.gold{color:var(--gold)}\n.stat-val.red{color:var(--red)}\n.stat-val.accent{color:var(--accent)}\n.stat-sub{font-size:11px;color:var(--muted2)}\n\n/* ═══ CONTROL BAR ════════════════════════════════════════ */\n.ctrl{\n  display:flex;align-items:center;gap:8px;flex-wrap:wrap;\n  background:var(--surface);border:1px solid var(--border);\n  border-radius:var(--r);padding:12px 16px;margin-bottom:20px;\n}\n.btn-start{\n  padding:9px 22px;border-radius:var(--r-sm);font-size:13px;font-weight:700;\n  background:linear-gradient(135deg,var(--green),rgba(16,217,160,.6));\n  color:#0a2218;letter-spacing:.03em;transition:opacity .15s,transform .12s,box-shadow .15s;\n  box-shadow:0 2px 12px rgba(16,217,160,.25);\n}\n.btn-start:hover{opacity:.9;transform:translateY(-1px)}\n.btn-stop{\n  padding:9px 22px;border-radius:var(--r-sm);font-size:13px;font-weight:700;\n  background:linear-gradient(135deg,var(--red),rgba(240,82,82,.6));\n  color:#fff;letter-spacing:.03em;transition:opacity .15s,transform .12s;\n}\n.btn-stop:hover{opacity:.9}\n.ctrl-div{width:1px;height:28px;background:var(--border2);margin:0 4px}\n.formula-group{display:flex;gap:4px;background:var(--surface2);border:1px solid var(--border);border-radius:var(--r-sm);padding:3px}\n.f-btn{\n  padding:6px 16px;border-radius:6px;font-size:12px;font-weight:600;\n  color:var(--muted2);background:transparent;transition:all .15s;\n}\n.f-btn:hover{color:var(--text)}\n.f-btn.active{background:var(--surface3);color:var(--text);box-shadow:var(--shadow)}\n.f-btn.vip-btn.active{background:var(--vip-dim);color:var(--vip);border:1px solid var(--vip-border)}\n.f-btn:disabled{opacity:.3;cursor:not-allowed}\n.acc-group{display:flex;align-items:center;gap:8px;margin-left:auto}\n.acc-badge{\n  font-size:11px;font-weight:700;font-family:var(--mono);letter-spacing:.05em;\n  padding:5px 12px;border-radius:6px;\n}\n.acc-badge.prac{background:var(--amber-dim);color:var(--amber);border:1px solid rgba(245,158,11,.28)}\n.acc-badge.real{background:var(--green-dim);color:var(--green);border:1px solid var(--green-border)}\n.btn-switch{\n  font-size:11px;font-weight:600;padding:5px 12px;border-radius:6px;\n  background:var(--surface2);color:var(--muted2);border:1px solid var(--border);\n  transition:all .15s;\n}\n.btn-switch:hover{color:var(--text);border-color:var(--border2)}\n.btn-login-topbar{\n  font-size:11px;font-weight:600;padding:5px 12px;border-radius:6px;\n  background:var(--accent-dim);color:var(--accent);border:1px solid var(--accent-glow);\n  transition:all .15s;\n}\n.btn-login-topbar:hover{background:rgba(124,106,247,.22)}\n\n/* ═══ FORMULA CARDS ══════════════════════════════════════ */\n.formula-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-bottom:20px}\n.fcard{\n  background:var(--surface);border:1px solid var(--border);\n  border-radius:var(--r);padding:18px 20px;position:relative;overflow:hidden;\n  transition:border-color .2s,transform .15s;cursor:default;\n}\n.fcard::after{\n  content:\'\';position:absolute;bottom:0;left:0;right:0;height:2px;\n  background:var(--muted);opacity:.2;\n}\n.fcard.fa::after{background:var(--gold)}\n.fcard.fb::after{background:var(--green)}\n.fcard.fc::after{background:var(--vip)}\n.fcard.active-card{border-color:rgba(255,255,255,.16);box-shadow:0 0 0 1px rgba(255,255,255,.06) inset}\n.fcard-badge{\n  display:inline-flex;align-items:center;justify-content:center;\n  width:26px;height:26px;border-radius:8px;font-size:12px;font-weight:800;\n  margin-bottom:12px;font-family:var(--mono);\n}\n.fcard-badge.a{background:var(--gold-dim);color:var(--gold);border:1px solid var(--gold-border)}\n.fcard-badge.b{background:var(--green-dim);color:var(--green);border:1px solid var(--green-border)}\n.fcard-badge.c{background:var(--vip-dim);color:var(--vip);border:1px solid var(--vip-border)}\n.fcard-name{font-size:12px;font-weight:700;margin-bottom:4px}\n.fcard-desc{font-size:10px;color:var(--muted2);margin-bottom:14px}\n.fcard-wr{font-family:var(--mono);font-size:24px;font-weight:700;margin-bottom:4px}\n.fcard-wr.gold{color:var(--gold)}\n.fcard-wr.green{color:var(--green)}\n.fcard-wr.vip{color:var(--vip)}\n.fcard-sub{font-size:11px;color:var(--muted2);margin-bottom:10px}\n.fcard-bar{height:3px;background:var(--border);border-radius:99px;overflow:hidden}\n.fcard-fill{height:100%;border-radius:99px;transition:width .4s var(--ease)}\n.fcard-fill.gold{background:var(--gold)}\n.fcard-fill.green{background:var(--green)}\n.fcard-fill.vip{background:var(--vip)}\n.fcard-live{\n  position:absolute;top:16px;right:16px;\n  font-size:9px;font-weight:700;letter-spacing:.05em;\n  padding:3px 8px;border-radius:4px;display:none;\n}\n.fcard.active-card .fcard-live{display:block;background:var(--green-dim);color:var(--green);border:1px solid var(--green-border)}\n.lock-badge{\n  position:absolute;top:14px;right:14px;font-size:16px;opacity:.5;\n}\n\n/* ═══ MAIN GRID ══════════════════════════════════════════ */\n.main-grid{display:grid;grid-template-columns:1fr 380px;gap:16px}\n\n/* ═══ CARD ════════════════════════════════════════════════ */\n.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);overflow:hidden;margin-bottom:16px}\n.card:last-child{margin-bottom:0}\n.card-head{\n  display:flex;align-items:center;justify-content:space-between;\n  padding:12px 16px;border-bottom:1px solid var(--border);\n}\n.card-title{font-size:11px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--muted2);display:flex;align-items:center;gap:7px}\n.card-title span{color:var(--text);opacity:.7}\n.card-body{padding:14px 16px}\n\n/* ═══ WIN RATE BAR ════════════════════════════════════════ */\n.wr-wrap{margin-bottom:14px}\n.wr-top{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;font-size:11px;color:var(--muted2)}\n.wr-bar{display:flex;height:6px;border-radius:99px;overflow:hidden;background:var(--surface2);gap:2px}\n.wr-seg{height:100%;border-radius:99px;transition:width .4s var(--ease);min-width:0}\n.wr-w{background:var(--green)}\n.wr-d{background:var(--amber)}\n.wr-l{background:var(--red)}\n.wr-legend{display:flex;gap:12px;margin-top:8px}\n.wr-dot{width:7px;height:7px;border-radius:50%;display:inline-block;margin-right:4px}\n\n/* ═══ TRADE LIST ════════════════════════════════════════ */\n.trade-list{display:flex;flex-direction:column;gap:6px;max-height:280px;overflow-y:auto}\n.trade-row{\n  display:flex;align-items:center;gap:10px;\n  padding:8px 12px;border-radius:var(--r-sm);\n  background:var(--surface2);border:1px solid var(--border);\n  font-size:12px;transition:border-color .15s;\n}\n.trade-row:hover{border-color:var(--border2)}\n.trade-icon{font-size:14px;flex-shrink:0}\n.trade-asset{font-weight:600;min-width:80px;font-family:var(--mono);font-size:11px}\n.trade-dir{\n  font-size:10px;font-weight:700;padding:2px 8px;border-radius:4px;\n  font-family:var(--mono);letter-spacing:.04em;\n}\n.trade-dir.buy{background:var(--green-dim);color:var(--green);border:1px solid var(--green-border)}\n.trade-dir.sell{background:var(--red-dim);color:var(--red);border:1px solid var(--red-border)}\n.trade-pl{font-family:var(--mono);font-weight:600;margin-left:auto;font-size:12px}\n.trade-pl.pos{color:var(--green)}\n.trade-pl.neg{color:var(--red)}\n.trade-step{font-size:10px;font-weight:700;padding:2px 8px;border-radius:4px;font-family:var(--mono);background:var(--gold-dim);color:var(--gold);border:1px solid var(--gold-border);white-space:nowrap}\n.trade-form{font-size:10px;color:var(--muted2);font-family:var(--mono)}\n\n/* ═══ INDICATOR GRID ════════════════════════════════════ */\n.ind-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:6px}\n.ind-cell{\n  display:flex;align-items:center;justify-content:space-between;\n  padding:8px 11px;border-radius:var(--r-sm);\n  background:var(--surface2);border:1px solid var(--border);\n  font-size:11px;\n}\n.ind-cell.bull{border-color:var(--green-border);background:var(--green-dim)}\n.ind-cell.bear{border-color:var(--red-border);background:var(--red-dim)}\n.ind-name{color:var(--muted2);font-weight:600}\n.ind-val{font-family:var(--mono);font-weight:600;font-size:11px}\n.ind-cell.bull .ind-val{color:var(--green)}\n.ind-cell.bear .ind-val{color:var(--red)}\n\n/* ═══ TOP SIGNALS ═══════════════════════════════════════ */\n.sig-row{\n  display:flex;align-items:center;gap:10px;\n  padding:8px 12px;border-radius:var(--r-sm);\n  background:var(--surface2);border:1px solid var(--border);\n  margin-bottom:6px;font-size:11px;\n}\n.sig-row:last-child{margin-bottom:0}\n.sig-asset{font-family:var(--mono);font-weight:700;min-width:90px;font-size:11px}\n.sig-dir{font-size:10px;font-weight:700;padding:2px 8px;border-radius:4px;font-family:var(--mono)}\n.sig-dir.buy{background:var(--green-dim);color:var(--green);border:1px solid var(--green-border)}\n.sig-dir.sell{background:var(--red-dim);color:var(--red);border:1px solid var(--red-border)}\n.sig-str{margin-left:auto;font-family:var(--mono);font-weight:600;color:var(--gold)}\n.sig-bar{height:3px;width:80px;background:var(--border);border-radius:99px;overflow:hidden;margin-left:6px}\n.sig-fill{height:100%;background:var(--gold);border-radius:99px}\n\n/* ═══ LOG ════════════════════════════════════════════════ */\n.log-wrap{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);overflow:hidden}\n.log-head{display:flex;align-items:center;justify-content:space-between;padding:10px 14px;border-bottom:1px solid var(--border)}\n.log-body{font-family:var(--mono);font-size:11px;color:var(--muted2);padding:10px 14px;height:120px;overflow-y:auto;display:flex;flex-direction:column-reverse;gap:2px}\n.ll{padding:1px 0}\n.ll.info{color:var(--blue)}.ll.win{color:var(--green)}.ll.warn{color:var(--amber)}.ll.loss{color:var(--red)}\n.log-clear{font-size:10px;color:var(--muted);background:none;border:none;cursor:pointer;padding:3px 8px;border-radius:4px}\n.log-clear:hover{color:var(--text);background:var(--surface2)}\n\n/* ═══ SETTINGS ════════════════════════════════════════════ */\n.settings-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}\n.s-card{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);overflow:hidden}\n.s-card-head{\n  padding:14px 18px;border-bottom:1px solid var(--border);\n  font-size:11px;font-weight:700;letter-spacing:.07em;text-transform:uppercase;\n  color:var(--accent);display:flex;align-items:center;gap:8px;\n}\n.s-card-head::before{content:\'\';display:block;width:3px;height:14px;background:var(--accent);border-radius:2px}\n.s-body{padding:16px 18px}\n.s-row{display:flex;align-items:center;justify-content:space-between;padding:9px 0;border-bottom:1px solid var(--border);gap:12px}\n.s-row:last-child{border-bottom:none}\n.s-label{flex:1}\n.s-label p{font-size:12.5px;font-weight:500}\n.s-label small{font-size:10px;color:var(--muted2);display:block;margin-top:2px}\n.s-input{\n  width:110px;text-align:right;background:var(--surface2);\n  border:1px solid var(--border2);border-radius:var(--r-sm);\n  color:var(--text);font-family:var(--mono);font-size:12px;\n  padding:6px 10px;transition:border-color .15s;\n}\n.s-input:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-dim)}\n.s-save{\n  width:100%;margin-top:16px;padding:11px 0;border-radius:var(--r-sm);\n  background:var(--accent-dim);color:var(--accent);border:1px solid var(--accent-glow);\n  font-size:13px;font-weight:700;letter-spacing:.03em;\n  transition:background .15s,transform .12s;\n}\n.s-save:hover{background:rgba(124,106,247,.22);transform:translateY(-1px)}\n.toggle{width:38px;height:22px;border-radius:99px;border:none;cursor:pointer;position:relative;transition:background .2s;flex-shrink:0}\n.toggle.on{background:var(--green)}.toggle.off{background:var(--surface3);border:1px solid var(--border2)}\n.toggle::after{content:\'\';position:absolute;top:3px;width:16px;height:16px;border-radius:50%;background:#fff;transition:left .18s}\n.toggle.on::after{left:19px}.toggle.off::after{left:3px}\n\n/* bg controls */\n.bg-controls{display:flex;flex-direction:column;gap:12px}\n.bg-row{display:flex;align-items:center;gap:10px}\n.bg-row label{flex:1;font-size:11.5px;color:var(--muted2)}\n.bg-row input[type=range]{width:110px;accent-color:var(--accent)}\n.bg-btns{display:flex;gap:8px;flex-wrap:wrap}\n.file-btn{\n  display:inline-flex;align-items:center;gap:6px;\n  background:var(--accent-dim);color:var(--accent);\n  border:1px solid var(--accent-glow);border-radius:var(--r-sm);\n  padding:7px 13px;font-size:11px;font-weight:600;cursor:pointer;\n  transition:background .15s;\n}\n.file-btn:hover{background:rgba(124,106,247,.22)}\n.clear-btn{\n  background:var(--red-dim);color:var(--red);border:1px solid var(--red-border);\n  border-radius:var(--r-sm);padding:7px 13px;font-size:11px;font-weight:600;cursor:pointer;\n  transition:background .15s;\n}\n.clear-btn:hover{background:rgba(240,82,82,.2)}\n.preset-grid{display:flex;flex-wrap:wrap;gap:8px}\n.swatch{width:34px;height:34px;border-radius:9px;cursor:pointer;border:2px solid var(--border);transition:transform .15s,border-color .15s}\n.swatch:hover{transform:scale(1.12);border-color:var(--accent)}\n.bg-thumb{width:100%;height:60px;border-radius:var(--r-sm);background-size:cover;background-position:center;border:1px solid var(--border);display:flex;align-items:center;justify-content:center;color:var(--muted2);font-size:11px}\n.up-prog{height:3px;background:var(--surface2);border-radius:99px;overflow:hidden;display:none;margin-top:6px}\n.up-prog-bar{height:100%;background:var(--accent);width:0%;transition:width .2s}\n.vip-lock{display:flex;align-items:center;gap:8px;background:var(--vip-dim);border:1px solid var(--vip-border);border-radius:var(--r-sm);padding:10px 14px;margin-bottom:14px;font-size:12px;color:var(--vip)}\n\n/* ═══ RESPONSIVE ══════════════════════════════════════════ */\n@media(max-width:1200px){\n  .stats-grid{grid-template-columns:repeat(3,1fr)}\n  .main-grid{grid-template-columns:1fr}\n}\n@media(max-width:860px){\n  .stats-grid{grid-template-columns:repeat(2,1fr)}\n  .formula-grid{grid-template-columns:1fr}\n  .settings-grid{grid-template-columns:1fr}\n  .nav{display:none}\n}\n@media(max-width:560px){\n  .stats-grid{grid-template-columns:1fr 1fr}\n  .topbar{padding:0 14px}\n  .page{padding:14px}\n}\n</style>\n</head>\n<body>\n\n<div id="bg-layer"></div>\n<div id="bg-dim"></div>\n\n<!-- ═══ LOGIN MODAL ═══════════════════════════════════════ -->\n<div class="modal-backdrop" id="login-modal">\n  <div class="modal">\n    <div class="modal-icon">🔐</div>\n    <div class="modal-title">เชื่อมต่อ IQ Option</div>\n    <div class="modal-sub">กรอก Email และ Password เพื่อเริ่มใช้งานบอท</div>\n    <div class="field">\n      <label>Email</label>\n      <input type="email" id="login-email" placeholder="your@email.com" autocomplete="email">\n    </div>\n    <div class="field">\n      <label>Password</label>\n      <input type="password" id="login-password" placeholder="••••••••" autocomplete="current-password">\n    </div>\n    <div class="field">\n      <label>โหมดบัญชี</label>\n      <div class="mode-row">\n        <div class="mode-opt sel" id="mo-prac" onclick="selMode(\'PRACTICE\')">🧪 PRACTICE</div>\n        <div class="mode-opt" id="mo-real" onclick="selMode(\'REAL\')">💰 REAL</div>\n      </div>\n    </div>\n    <button class="btn-login" onclick="doWebLogin()">🚀 เชื่อมต่อ</button>\n    <div class="modal-footer" id="login-hint">\n      มี config.py อยู่แล้ว?\n      <span class="already-link" onclick="closeLoginModal()">ข้ามขั้นตอนนี้</span>\n    </div>\n  </div>\n</div>\n\n<!-- ═══ TOPBAR ════════════════════════════════════════════ -->\n<header class="topbar">\n  <div class="brand">\n    <div class="brand-logo">⚡</div>\n    <div class="brand-text">\n      <div><span class="name">IQ AutoBot</span><span class="ver">v15</span></div>\n      <div class="sub" id="mode-label">{{ mode }} MODE</div>\n    </div>\n  </div>\n  <div class="topbar-center">\n    <nav class="nav">\n      <button class="nb active" onclick="goTab(\'dashboard\')" id="nb-dash">📊 Dashboard</button>\n      <button class="nb" onclick="goTab(\'settings\')" id="nb-set">⚙️ Settings</button>\n    </nav>\n  </div>\n  <div class="topbar-right">\n    <div class="clock" id="clock">--:--:--</div>\n    <div class="status-pill waiting" id="status-pill">⏸ รอ START</div>\n    <button class="btn-login-topbar" id="btn-topbar-login" onclick="openLoginModal()">🔐 Login</button>\n    <span class="hwid-btn" id="user-chip">👤 {{ username }}{% if is_vip %} 👑{% endif %}</span>\n    {% if is_admin %}<a class="hwid-btn" href="/admin" style="text-decoration:none">⚙️ จัดการสมาชิก</a>{% endif %}\n    <a class="hwid-btn" href="/logout" style="text-decoration:none">ออกจากระบบ</a>\n  </div>\n</header>\n\n<!-- ═══ TICKER ════════════════════════════════════════════ -->\n<div class="ticker">\n  <div class="ticker-track" id="ticker-track">\n    <span class="tick"><span class="sym">⚡ IQ AutoBot v16</span></span>\n    <span class="tick"><span class="sym">รอสัญญาณแรก…</span></span>\n    <span class="tick"><span class="sym">⚡ IQ AutoBot v16</span></span>\n    <span class="tick"><span class="sym">รอสัญญาณแรก…</span></span>\n  </div>\n</div>\n\n<!-- ═══ DASHBOARD TAB ════════════════════════════════════ -->\n<div class="tab active" id="tab-dashboard">\n<div class="page">\n\n  <!-- Wait Banner -->\n  <div class="wait-banner" id="wait-banner">\n    <div class="wait-icon">⏸</div>\n    <div>\n      <div class="wait-text">บอทพร้อมแล้ว — กด ▶ START เพื่อเริ่มเทรด</div>\n      <div class="wait-sub">บอทจะเชื่อมต่อ IQ Option และเริ่มสแกนสัญญาณอัตโนมัติ</div>\n    </div>\n  </div>\n\n  <div class="wait-banner" id="cd-banner" style="display:none"><div class="wait-icon">⏳</div><div><div class="wait-text" id="cd-text"></div><div class="wait-sub" id="cd-sub"></div></div></div>\n\n  <!-- Stats -->\n  <div class="stats-grid">\n    <div class="stat"><div class="stat-label">Balance</div><div class="stat-val green" id="m-balance">$0.00</div><div class="stat-sub" id="m-bal-sub">—</div></div>\n    <div class="stat"><div class="stat-label">Win Rate</div><div class="stat-val gold" id="m-wr">—</div><div class="stat-sub" id="m-wr-sub">0 / 0 ไม้</div></div>\n    <div class="stat"><div class="stat-label">Session P&amp;L</div><div class="stat-val" id="m-pl">$0.00</div><div class="stat-sub">Payout {{ payout }}%</div></div>\n    <div class="stat"><div class="stat-label">Stop-Loss</div><div class="stat-val" id="m-sl">${{ sl }}</div><div class="stat-sub" id="m-sl-sub" style="color:var(--green)">Safe zone</div></div>\n    <div class="stat"><div class="stat-label">Take-Profit</div><div class="stat-val accent" id="m-tp">{{ (\'$\'+tp|string) if tp and tp>0 else \'—\' }}</div><div class="stat-sub" id="m-tp-sub">—</div></div>\n  </div>\n\n  <!-- Control Bar -->\n  <div class="ctrl">\n    <button class="btn-start" id="btn-start" onclick="doStart()">▶ START</button>\n    <button class="btn-stop" id="btn-stop" onclick="doStop()">⏹ STOP</button>\n    <div class="ctrl-div"></div>\n    <div class="formula-group">\n      <button class="f-btn active" id="btn-fA" onclick="setFormula(\'A\')">สูตร A</button>\n      <button class="f-btn" id="btn-fB" onclick="setFormula(\'B\')">สูตร B</button>\n      <button class="f-btn vip-btn{{ \'\' if is_vip else \'\' }}" id="btn-fC"\n        onclick="setFormula(\'C\')"\n        {{ \'disabled title="ต้องมีสิทธิ์ VIP"\' if not is_vip else \'\' }}>\n        สูตร C {{ \'👑\' if is_vip else \'🔒\' }}\n      </button>\n    </div>\n    <div class="acc-group">\n      <span class="acc-badge prac" id="acc-badge">{{ mode }}</span>\n      <button class="btn-switch" onclick="doSwitchAccount()">⇄ สลับบัญชี</button>\n      <button class="btn-login-topbar" onclick="openLoginModal()" style="font-size:11px">🔐 เปลี่ยน Login</button>\n    </div>\n  </div>\n\n  <!-- Formula Cards -->\n  <div class="formula-grid">\n    <div class="fcard fa active-card" id="fcard-A">\n      <div class="fcard-live">● ใช้งาน</div>\n      <div class="fcard-badge a">A</div>\n      <div class="fcard-name">สูตร A — เข้มสูงสุด</div>\n      <div class="fcard-desc">ADX slope + RSI extreme + MACD ต้องตรง EMA</div>\n      <div class="fcard-wr gold" id="fA-wr">—</div>\n      <div class="fcard-sub" id="fA-sub">0 / 0 ไม้</div>\n      <div class="fcard-bar"><div class="fcard-fill gold" id="fA-bar" style="width:0%"></div></div>\n    </div>\n    <div class="fcard fb" id="fcard-B">\n      <div class="fcard-live">● ใช้งาน</div>\n      <div class="fcard-badge b">B</div>\n      <div class="fcard-name">สูตร B — สมดุล</div>\n      <div class="fcard-desc">RSI กว้างขึ้น + MACD bonus + EMA 2 ชั้น</div>\n      <div class="fcard-wr green" id="fB-wr">—</div>\n      <div class="fcard-sub" id="fB-sub">0 / 0 ไม้</div>\n      <div class="fcard-bar"><div class="fcard-fill green" id="fB-bar" style="width:0%"></div></div>\n    </div>\n    <div class="fcard fc" id="fcard-C">\n      <div class="fcard-live">● ใช้งาน</div>\n      {% if not is_vip %}<div class="lock-badge">🔒</div>{% endif %}\n      <div class="fcard-badge c">C</div>\n      <div class="fcard-name">สูตร C VIP — 12 Indicators</div>\n      <div class="fcard-desc">WR+CCI+ROC+Vol+EMA5x25+Pat+HTF</div>\n      <div class="fcard-wr vip" id="fC-wr">—</div>\n      <div class="fcard-sub" id="fC-sub">0 / 0 ไม้</div>\n      <div class="fcard-bar"><div class="fcard-fill vip" id="fC-bar" style="width:0%"></div></div>\n    </div>\n  </div>\n\n  <!-- Main Grid -->\n  <div class="main-grid">\n    <!-- Left: trades -->\n    <div>\n      <div class="card">\n        <div class="card-head">\n          <span class="card-title">📈 ประวัติการเทรด <span id="total-badge">0 ไม้</span></span>\n          <span id="wr-pct-text" style="font-size:11px;color:var(--muted2);font-family:var(--mono)">—</span>\n        </div>\n        <div class="card-body">\n          <div class="wr-wrap">\n            <div class="wr-top"><span>WIN / DRAW / LOSS</span></div>\n            <div class="wr-bar">\n              <div class="wr-seg wr-w" id="wr-w" style="width:0%"></div>\n              <div class="wr-seg wr-d" id="wr-d" style="width:0%"></div>\n              <div class="wr-seg wr-l" id="wr-l" style="width:0%"></div>\n            </div>\n            <div class="wr-legend">\n              <span><span class="wr-dot" style="background:var(--green)"></span>WIN</span>\n              <span><span class="wr-dot" style="background:var(--amber)"></span>DRAW</span>\n              <span><span class="wr-dot" style="background:var(--red)"></span>LOSS</span>\n            </div>\n          </div>\n          <div class="trade-list" id="trade-list">\n            <div style="color:var(--muted2);text-align:center;padding:20px 0;font-size:12px">ยังไม่มีการเทรด</div>\n          </div>\n        </div>\n      </div>\n    </div>\n\n    <!-- Right: indicators + signals -->\n    <div>\n      <div class="card">\n        <div class="card-head"><span class="card-title">🔬 Indicators (ล่าสุด)</span></div>\n        <div class="card-body">\n          <div class="ind-grid" id="ind-grid">\n            <div class="ind-cell neutral"><span class="ind-name">RSI</span><span class="ind-val" id="i-rsi">—</span></div>\n            <div class="ind-cell neutral"><span class="ind-name">EMA 9/21/50</span><span class="ind-val" id="i-ema">—</span></div>\n            <div class="ind-cell neutral"><span class="ind-name">EMA 5/25</span><span class="ind-val" id="i-ema525">—</span></div>\n            <div class="ind-cell neutral"><span class="ind-name">MACD</span><span class="ind-val" id="i-macd">—</span></div>\n            <div class="ind-cell neutral"><span class="ind-name">Stoch %K</span><span class="ind-val" id="i-stk">—</span></div>\n            <div class="ind-cell neutral"><span class="ind-name">BB %</span><span class="ind-val" id="i-bb">—</span></div>\n            <div class="ind-cell neutral"><span class="ind-name">Williams %R</span><span class="ind-val" id="i-wr">—</span></div>\n            <div class="ind-cell neutral"><span class="ind-name">CCI</span><span class="ind-val" id="i-cci">—</span></div>\n            <div class="ind-cell neutral"><span class="ind-name">ROC</span><span class="ind-val" id="i-roc">—</span></div>\n            <div class="ind-cell neutral"><span class="ind-name">ADX</span><span class="ind-val" id="i-adx">—</span></div>\n            <div class="ind-cell neutral"><span class="ind-name">Volume</span><span class="ind-val" id="i-vol">—</span></div>\n          </div>\n        </div>\n      </div>\n      <div class="card">\n        <div class="card-head"><span class="card-title">🏆 สัญญาณแรง</span></div>\n        <div class="card-body">\n          <div id="top-signals"><div style="color:var(--muted2);font-size:11px;text-align:center;padding:14px 0">รอสัญญาณ…</div></div>\n        </div>\n      </div>\n    </div>\n  </div>\n\n  <!-- Log -->\n  <div class="log-wrap">\n    <div class="log-head">\n      <span class="card-title">📋 Activity Log</span>\n      <button class="log-clear" onclick="document.getElementById(\'log-body\').innerHTML=\'\'">ล้าง</button>\n    </div>\n    <div class="log-body" id="log-body"></div>\n  </div>\n\n</div>\n</div>\n\n<!-- ═══ SETTINGS TAB ═════════════════════════════════════ -->\n<div class="tab" id="tab-settings">\n<div class="page">\n<div class="settings-grid">\n\n  <!-- Limits & Amount -->\n  <div class="s-card">\n    <div class="s-card-head">💰 ขนาดออเดอร์ &amp; Limits</div>\n    <div class="s-body">\n      <div class="s-row">\n        <div class="s-label"><p>จำนวนเงินต่อไม้</p><small>BASE_AMOUNT ($)</small></div>\n        <input class="s-input" id="s-amount" type="number" value="{{ amount }}" min="1" step="1">\n      </div>\n      <div class="s-row">\n        <div class="s-label"><p>Stop-Loss เซสชัน</p><small>หยุดเมื่อขาดทุนรวมถึง ($)</small></div>\n        <input class="s-input" id="s-sl" type="number" value="{{ sl }}" min="0">\n      </div>\n      <div class="s-row">\n        <div class="s-label"><p>Take-Profit เซสชัน</p><small>หยุดเมื่อกำไรถึง ($) / 0 = ปิด</small></div>\n        <input class="s-input" id="s-tp" type="number" value="{{ tp }}" min="0">\n      </div>\n      <div class="s-row">\n        <div class="s-label"><p>Martingale</p><small>เพิ่มเงินหลังแพ้</small></div>\n        <button class="toggle {{ \'on\' if martingale else \'off\' }}" id="mart-toggle"\n          onclick="this.classList.toggle(\'on\');this.classList.toggle(\'off\')"></button>\n      </div>\n      <div class="s-row"><div class="s-label"><p>ทบไม้ (Chain)</p><small>แพ้แล้วทบคู่เดิม ชนะไม้ไหนก็นับ 1 WIN / แพ้ครบ = 1 LOSS</small></div><button class="toggle {{ \'on\' if chain else \'off\' }}" id="chain-toggle" onclick="this.classList.toggle(\'on\');this.classList.toggle(\'off\')"></button></div>\n      <div class="s-row"><div class="s-label"><p>ทบสูงสุด (ไม้)</p><small>1-5 ไม้ (รวมไม้แรก)</small></div><input class="s-input" id="s-chain-max" type="number" value="{{ chain_max }}" min="1" max="5"></div>\n      <div class="s-row"><div class="s-label"><p>คำนวณเงินทบตาม Payout</p><small>เปิด = ชนะไม้ไหนก็ได้กำไรสุทธิ (เช่น 300/675/1519) / ปิด = BASE x ลำดับ (300/600/900)</small></div><button class="toggle {{ \'on\' if chain_payout else \'off\' }}" id="chain-payout-toggle" onclick="this.classList.toggle(\'on\');this.classList.toggle(\'off\')"></button></div>\n      <button class="s-save" onclick="saveLimits()">💾 บันทึก Limits</button>\n    </div>\n  </div>\n\n  <!-- Signal Filters -->\n  <div class="s-card">\n    <div class="s-card-head">🎯 Signal Filters</div>\n    <div class="s-body">\n      <div class="s-row">\n        <div class="s-label"><p>Min Confidence (%)</p><small>ค่าต่ำสุดของ strength</small></div>\n        <input class="s-input" id="s-conf" type="number" value="{{ filters.MIN_CONFIDENCE }}" min="0" max="100">\n      </div>\n      <div class="s-row">\n        <div class="s-label"><p>Min ADX</p><small>ความแรงของ trend</small></div>\n        <input class="s-input" id="s-adx" type="number" value="{{ filters.MIN_ADX }}" min="0">\n      </div>\n      <div class="s-row">\n        <div class="s-label"><p>Min Agree (indicators)</p><small>จาก 10 ต้องผ่านกี่ตัว</small></div>\n        <input class="s-input" id="s-agree" type="number" value="{{ filters.MIN_AGREE }}" min="1" max="10">\n      </div>\n      <div class="s-row">\n        <div class="s-label"><p>HTF Confirm (M5)</p><small>ยืนยัน EMA จาก timeframe M5</small></div>\n        <button class="toggle {{ \'on\' if filters.HTF_CONFIRM else \'off\' }}" id="f-htf-toggle"\n          onclick="this.classList.toggle(\'on\');this.classList.toggle(\'off\')"></button>\n      </div>\n      <div class="s-row">\n        <div class="s-label"><p>Telegram Notify</p><small>ส่งสัญญาณเข้า Telegram</small></div>\n        <button class="toggle on" id="tg-toggle"></button>\n      </div>\n      <button class="s-save" onclick="saveFilters()">💾 บันทึก Filters</button>\n    </div>\n  </div>\n\n  <!-- Background / Theme -->\n  <div class="s-card">\n    <div class="s-card-head">🎨 พื้นหลัง &amp; ธีม</div>\n    <div class="s-body">\n      <div class="bg-controls">\n        <div class="bg-btns">\n          <label class="file-btn" for="bg-file">📁 อัพโหลดรูป</label>\n          <input type="file" id="bg-file" accept="image/*" style="display:none" onchange="uploadBg(this)">\n          <button class="clear-btn" onclick="clearBg()">✕ ลบ</button>\n        </div>\n        <div class="up-prog" id="up-prog"><div class="up-prog-bar" id="up-prog-bar"></div></div>\n        <div class="bg-thumb" id="bg-thumb">ไม่มีพื้นหลัง</div>\n        <div class="bg-row"><label>Opacity (%)</label><input type="range" id="r-opacity" min="0" max="100" value="{{ theme.bg_opacity }}" oninput="applyTheme()"><span id="v-opacity">{{ theme.bg_opacity }}</span></div>\n        <div class="bg-row"><label>Blur (px)</label><input type="range" id="r-blur" min="0" max="20" value="{{ theme.bg_blur }}" oninput="applyTheme()"><span id="v-blur">{{ theme.bg_blur }}</span></div>\n        <div class="bg-row"><label>Dim (%)</label><input type="range" id="r-dim" min="0" max="100" value="{{ theme.bg_dim }}" oninput="applyTheme()"><span id="v-dim">{{ theme.bg_dim }}</span></div>\n        <div>\n          <div style="font-size:10px;color:var(--muted2);margin-bottom:8px;letter-spacing:.05em;text-transform:uppercase">Preset Themes</div>\n          <div class="preset-grid" id="preset-swatches"></div>\n        </div>\n      </div>\n    </div>\n  </div>\n\n  <!-- Login Info -->\n  <div class="s-card">\n    <div class="s-card-head">🔐 Login &amp; Account</div>\n    <div class="s-body">\n      <div class="s-row">\n        <div class="s-label"><p>Email</p><small>บัญชี IQ Option</small></div>\n        <span id="disp-email" style="font-family:var(--mono);font-size:11px;color:var(--muted2)">—</span>\n      </div>\n      <div class="s-row">\n        <div class="s-label"><p>โหมด</p><small>Practice / Real</small></div>\n        <span id="disp-mode" style="font-family:var(--mono);font-size:11px;color:var(--gold)">—</span>\n      </div>\n      <button class="s-save" onclick="openLoginModal()" style="background:var(--accent-dim);color:var(--accent);border-color:var(--accent-glow)">🔄 เปลี่ยน Login</button>\n    </div>\n  </div>\n\n</div>\n</div>\n</div>\n\n<script>\nconst socket = io();\nlet loginMode = \'PRACTICE\';\nlet hasCredentials = {{ \'true\' if iq_email else \'false\' }};\n\n// ═══ CLOCK ══════════════════════════════════════\nsetInterval(()=>{\n  const n=new Date();\n  document.getElementById(\'clock\').textContent=\n    n.toLocaleTimeString(\'th-TH\',{hour12:false,hour:\'2-digit\',minute:\'2-digit\',second:\'2-digit\'});\n},1000);\n\n// ═══ TABS ════════════════════════════════════════\nfunction goTab(t){\n  document.querySelectorAll(\'.tab\').forEach(e=>e.classList.remove(\'active\'));\n  document.querySelectorAll(\'.nb\').forEach(e=>e.classList.remove(\'active\'));\n  document.getElementById(\'tab-\'+t).classList.add(\'active\');\n  document.getElementById(\'nb-\'+t.substring(0,4)).classList.add(\'active\');\n  // fix ambiguous id\n  const nb = document.getElementById(\'nb-dash\');\n  if(nb && t===\'dashboard\') nb.classList.add(\'active\');\n  const nbs = document.getElementById(\'nb-set\');\n  if(nbs && t===\'settings\') nbs.classList.add(\'active\');\n}\n\n// ═══ LOGIN MODAL ════════════════════════════════\nfunction openLoginModal(){\n  document.getElementById(\'login-modal\').classList.remove(\'hidden\');\n}\nfunction closeLoginModal(){\n  document.getElementById(\'login-modal\').classList.add(\'hidden\');\n}\nfunction selMode(m){\n  loginMode=m;\n  document.getElementById(\'mo-prac\').classList.toggle(\'sel\', m===\'PRACTICE\');\n  document.getElementById(\'mo-prac\').classList.remove(\'real\');\n  document.getElementById(\'mo-real\').classList.toggle(\'sel\', m===\'REAL\');\n  document.getElementById(\'mo-real\').classList.toggle(\'real\', m===\'REAL\');\n}\nfunction doWebLogin(){\n  const em=document.getElementById(\'login-email\').value.trim();\n  const pw=document.getElementById(\'login-password\').value;\n  if(!em||!pw){ addLog(\'⚠️ กรุณากรอก Email และ Password\',\'warn\'); return; }\n  socket.emit(\'web_login\',{email:em, password:pw, mode:loginMode});\n  document.getElementById(\'login-password\').value=\'\';\n  closeLoginModal();\n  document.getElementById(\'disp-email\').textContent=em;\n  document.getElementById(\'disp-mode\').textContent=loginMode;\n}\n\n// ═══ TRADING CONTROLS ═══════════════════════════\nfunction doStart(){\n  if(!hasCredentials){\n    openLoginModal();\n    addLog(\'⚠️ กรุณา Login ก่อน\',\'warn\');\n    return;\n  }\n  socket.emit(\'start_trading\');\n}\nfunction doStop(){ socket.emit(\'stop_trading\'); }\nfunction setFormula(f){ socket.emit(\'switch_formula\',{formula:f}); }\nfunction doSwitchAccount(){\n  const cur=document.getElementById(\'acc-badge\').textContent.trim();\n  const next=cur===\'PRACTICE\'?\'REAL\':\'PRACTICE\';\n  socket.emit(\'switch_account\',{mode:next});\n}\n\n// ═══ LOG ═════════════════════════════════════════\nfunction addLog(msg,cls=\'\'){\n  const el=document.getElementById(\'log-body\');\n  const d=document.createElement(\'div\');\n  d.className=\'ll \'+(cls||\'\');\n  const t=new Date().toLocaleTimeString(\'th-TH\',{hour12:false});\n  d.textContent=`[${t}] ${msg}`;\n  el.prepend(d);\n  // limit 200 lines\n  while(el.children.length>200) el.removeChild(el.lastChild);\n}\n\n// ═══ SOCKET EVENTS ════════════════════════════════\nsocket.on(\'connect\',()=>{\n  addLog(\'🟢 เชื่อมต่อ Dashboard แล้ว\',\'info\');\n  if(hasCredentials) closeLoginModal();\n});\nsocket.on(\'disconnect\',()=>addLog(\'🔴 Dashboard ขาดการเชื่อมต่อ\',\'warn\'));\n\nsocket.on(\'log\',d=>{\n  // throttle: don\'t spam scan logs\n  addLog(d.msg, d.cls||\'\');\n});\n\nsocket.on(\'state\',d=>{\n  const s=d.stats||{};\n  const total=s.total||0;\n  const win=s.win||0; const loss=s.loss||0; const draw=s.draw||0;\n  const profit=s.profit||0;\n  const bal=d.balance||0;\n  const start=d.bal_start||bal;\n\n  document.getElementById(\'m-balance\').textContent=\'$\'+bal.toFixed(2);\n  document.getElementById(\'m-balance\').className=\'stat-val \'+(bal>=start?\'green\':\'red\');\n  document.getElementById(\'m-bal-sub\').textContent=\'เริ่มต้น $\'+start.toFixed(2);\n\n  if(total>0){\n    const wr=Math.round(win/total*100);\n    document.getElementById(\'m-wr\').textContent=wr+\'%\';\n    document.getElementById(\'m-wr\').className=\'stat-val \'+(wr>=55?\'green\':wr>=45?\'gold\':\'red\');\n    document.getElementById(\'m-wr-sub\').textContent=win+\' / \'+total+\' ไม้\';\n    document.getElementById(\'wr-pct-text\').textContent=wr+\'% win\';\n    document.getElementById(\'wr-w\').style.width=(win/total*100)+\'%\';\n    document.getElementById(\'wr-d\').style.width=(draw/total*100)+\'%\';\n    document.getElementById(\'wr-l\').style.width=(loss/total*100)+\'%\';\n  }\n  document.getElementById(\'total-badge\').textContent=total+\' ไม้\';\n\n  const plEl=document.getElementById(\'m-pl\');\n  plEl.textContent=(profit>=0?\'+\':\'\')+profit.toFixed(2);\n  plEl.className=\'stat-val \'+(profit>0?\'green\':profit<0?\'red\':\'\');\n\n  // formula stats\n  const fs=d.formula_stats||{};\n  [\'A\',\'B\',\'C\'].forEach(f=>{\n    const st=fs[f]||{total:0,win:0};\n    const wr2=st.total>0?Math.round(st.win/st.total*100):0;\n    const clr={A:\'gold\',B:\'green\',C:\'vip\'}[f];\n    document.getElementById(\'f\'+f+\'-wr\').textContent=st.total>0?wr2+\'%\':\'—\';\n    document.getElementById(\'f\'+f+\'-sub\').textContent=st.win+\' / \'+st.total+\' ไม้\';\n    document.getElementById(\'f\'+f+\'-bar\').style.width=(st.total>0?wr2:0)+\'%\';\n  });\n\n  // active formula\n  const af=d.formula||\'A\';\n  [\'A\',\'B\',\'C\'].forEach(f=>{\n    const fc=document.getElementById(\'fcard-\'+f);\n    const fb=document.getElementById(\'btn-f\'+f);\n    if(f===af){ fc.classList.add(\'active-card\'); fb.classList.add(\'active\'); }\n    else{ fc.classList.remove(\'active-card\'); fb.classList.remove(\'active\'); }\n  });\n\n  // account mode\n  const mode=d.account_mode||\'PRACTICE\';\n  document.getElementById(\'mode-label\').textContent=mode+\' MODE\';\n  document.getElementById(\'acc-badge\').textContent=mode;\n  document.getElementById(\'acc-badge\').className=\'acc-badge \'+(mode===\'REAL\'?\'real\':\'prac\');\n\n  // status pill\n  const pill=document.getElementById(\'status-pill\');\n  if(d.trading_active){\n    pill.textContent=\'🟢 กำลังเทรด\'; pill.className=\'status-pill running\';\n    document.getElementById(\'wait-banner\').style.display=\'none\';\n  } else {\n    pill.textContent=\'⏸ รอ START\'; pill.className=\'status-pill waiting\';\n    document.getElementById(\'wait-banner\').style.display=\'\';\n  }\n});\n\nsocket.on(\'signal\',d=>{\n  const ind=d.indicators||{};\n  const cells=[\n    {id:\'i-rsi\',val:ind.rsi?ind.rsi.toFixed(1):\'—\',dir:ind.rsi&&ind.rsi<44?\'bull\':ind.rsi>56?\'bear\':\'neutral\'},\n    {id:\'i-ema\',val:ind.ema9?ind.ema9.toFixed(4):\'—\',dir:d.dir===\'BUY\'?\'bull\':\'bear\'},\n    {id:\'i-macd\',val:ind.macd_cross||\'—\',dir:d.dir===\'BUY\'?\'bull\':\'bear\'},\n    {id:\'i-stk\',val:ind.stk?ind.stk.toFixed(1):\'—\',dir:ind.stk&&ind.stk<30?\'bull\':ind.stk>70?\'bear\':\'neutral\'},\n    {id:\'i-bb\',val:ind.bb?(ind.bb*100).toFixed(0)+\'%\':\'—\',dir:ind.bb&&ind.bb<0.1?\'bull\':ind.bb>0.9?\'bear\':\'neutral\'},\n    {id:\'i-wr\',val:ind.wr?ind.wr.toFixed(0):\'—\',dir:ind.wr&&ind.wr<-65?\'bull\':ind.wr>-35?\'bear\':\'neutral\'},\n    {id:\'i-cci\',val:ind.cci?ind.cci.toFixed(0):\'—\',dir:ind.cci&&ind.cci<-60?\'bull\':ind.cci>60?\'bear\':\'neutral\'},\n    {id:\'i-roc\',val:ind.roc!==undefined?ind.roc.toFixed(2):\'—\',dir:ind.roc&&ind.roc>0?\'bull\':\'bear\'},\n    {id:\'i-adx\',val:d.adx||\'—\',dir:d.adx&&d.adx>20?\'bull\':\'neutral\'},\n    {id:\'i-ema525\',val:ind.ema5&&ind.ema25?(ind.ema5>ind.ema25?\'EMA5↑\':\'EMA5↓\'):\'—\',dir:ind.ema5&&ind.ema25?(ind.ema5>ind.ema25?\'bull\':\'bear\'):\'neutral\'},\n    {id:\'i-vol\',val:\'—\',dir:\'neutral\'},\n  ];\n  cells.forEach(c=>{\n    const el=document.getElementById(c.id);\n    if(el){ el.textContent=c.val; el.parentElement.className=\'ind-cell \'+c.dir; }\n  });\n});\n\nsocket.on(\'result\',d=>{\n  const list=document.getElementById(\'trade-list\');\n  const row=document.createElement(\'div\');\n  row.className=\'trade-row\';\n  const icon=d.outcome===\'win\'?\'🟢\':d.outcome===\'draw\'?\'🟡\':\'🔴\';\n  const plSign=d.pl>=0?\'+\':\'\';\n  row.innerHTML=`\n    <span class="trade-icon">${icon}</span>\n    <span class="trade-asset">${d.asset}</span>\n    <span class="trade-dir ${d.dir===\'BUY\'?\'buy\':\'sell\'}">${d.dir}</span>\n    ${(d.outcome===\'win\'&&d.chain_max>1)?`<span class="trade-step">ชนะไม้ที่ ${d.chain_step}/${d.chain_max}</span>`:\'\'}\n    <span class="trade-pl ${d.pl>=0?\'pos\':\'neg\'}">${plSign}$${Math.abs(d.pl).toFixed(2)}</span>\n  `;\n  if(list.querySelector(\'[style*="padding"]\')) list.innerHTML=\'\';\n  list.prepend(row);\n  while(list.children.length>50) list.removeChild(list.lastChild);\n});\n\nsocket.on(\'top_signals\',d=>{\n  const sigs=d.signals||[];\n  const el=document.getElementById(\'top-signals\');\n  if(!sigs.length) return;\n  const html=sigs.map(s=>`\n    <div class="sig-row">\n      <span class="sig-asset">${s.asset}</span>\n      <span class="sig-dir ${s.dir===\'BUY\'?\'buy\':\'sell\'}">${s.dir}</span>\n      <span class="sig-str">${s.strength}%</span>\n      <div class="sig-bar"><div class="sig-fill" style="width:${s.strength}%"></div></div>\n    </div>\n  `).join(\'\');\n  el.innerHTML=html;\n});\n\nsocket.on(\'trading_status\',d=>{\n  const pill=document.getElementById(\'status-pill\');\n  if(d.active){ pill.textContent=\'🟢 กำลังเทรด\'; pill.className=\'status-pill running\'; }\n  else{ pill.textContent=\'⏸ รอ START\'; pill.className=\'status-pill waiting\'; }\n});\n\nsocket.on(\'connected\',d=>{\n  hasCredentials=true;\n  document.getElementById(\'status-pill\').textContent=\'✅ เชื่อมต่อแล้ว\';\n  document.getElementById(\'status-pill\').className=\'status-pill connected\';\n  addLog(`✅ Login สำเร็จ | ${d.email} | ${d.mode}`,\'win\');\n  document.getElementById(\'btn-topbar-login\').textContent=\'✅ Connected\';\n  document.getElementById(\'disp-email\').textContent=d.email;\n  document.getElementById(\'disp-mode\').textContent=d.mode;\n});\nsocket.on(\'need_login\',()=>{ openLoginModal(); addLog(\'⚠️ กรุณา Login ก่อนเริ่มเทรด\',\'warn\'); });\nsocket.on(\'login_saved\',d=>{\n  addLog(`🔐 บันทึก Credential: ${d.email} [${d.mode}]`,\'info\');\n  hasCredentials=true;\n});\nsocket.on(\'connect_failed\',d=>{\n  addLog(\'❌ เชื่อมต่อ IQ Option ไม่สำเร็จ: \'+d.reason,\'warn\');\n  openLoginModal();\n});\nsocket.on(\'formula_blocked\',d=>addLog(\'🔒 \'+d.reason,\'warn\'));\nsocket.on(\'formula_switched\',d=>{\n  [\'A\',\'B\',\'C\'].forEach(f=>{\n    const btn=document.getElementById(\'btn-f\'+f);\n    if(btn) btn.classList.toggle(\'active\',f===d.formula);\n  });\n});\nsocket.on(\'limits_updated\',d=>{\n  if(d.sl!==undefined) document.getElementById(\'m-sl\').textContent=\'$\'+d.sl.toFixed(0);\n  if(d.tp!==undefined) document.getElementById(\'m-tp\').textContent=d.tp>0?\'$\'+d.tp.toFixed(0):\'—\';\n  if(d.amount!==undefined) document.getElementById(\'s-amount\').value=Math.round(d.amount);\n});\nsocket.on(\'filters_updated\',d=>{\n  if(d.MIN_CONFIDENCE!==undefined) document.getElementById(\'s-conf\').value=d.MIN_CONFIDENCE;\n  if(d.MIN_ADX!==undefined) document.getElementById(\'s-adx\').value=d.MIN_ADX;\n  if(d.MIN_AGREE!==undefined) document.getElementById(\'s-agree\').value=d.MIN_AGREE;\n});\n\n// ticker\nsocket.on(\'top_signals\',d=>{\n  const sigs=d.signals||[];\n  if(!sigs.length) return;\n  const track=document.getElementById(\'ticker-track\');\n  const items=sigs.map(s=>`<span class="tick"><span class="sym">${s.asset}</span><span class="val ${s.dir===\'BUY\'?\'\':\'neg\'}">${s.dir} ${s.strength}%</span></span>`).join(\'\');\n  track.innerHTML=items+items;  // dup for seamless scroll\n});\n\n// ═══ SETTINGS SAVE ════════════════════════════════\nlet cdTimer=null,cdEnd=0;\nsocket.on("countdown",d=>{\n  const b=document.getElementById("cd-banner");\n  if(cdTimer){clearInterval(cdTimer);cdTimer=null;}\n  if(!d.remaining||d.remaining<=0){b.style.display="none";return;}\n  cdEnd=Date.now()+d.remaining*1000;\n  document.getElementById("cd-sub").textContent=`${d.asset} ${d.direction} $${Math.round(d.amount)}`;\n  b.style.display="flex";\n  const tick=()=>{const r=Math.max(0,Math.ceil((cdEnd-Date.now())/1000));document.getElementById("cd-text").textContent=`⏳ รอออเดอร์หมดอายุใน ${r} วินาที...`;if(r<=0){clearInterval(cdTimer);cdTimer=null;}};\n  tick();cdTimer=setInterval(tick,250);\n});\n\nfunction saveFilters(){\n  socket.emit(\'set_filters\',{\n    MIN_CONFIDENCE: +document.getElementById(\'s-conf\').value,\n    MIN_ADX:        +document.getElementById(\'s-adx\').value,\n    MIN_AGREE:      +document.getElementById(\'s-agree\').value,\n    HTF_CONFIRM:    document.getElementById(\'f-htf-toggle\').classList.contains(\'on\'),\n  });\n  addLog(\'✅ บันทึก Filters แล้ว\',\'win\');\n}\nfunction saveLimits(){\n  socket.emit(\'set_limits\',{\n    BASE_AMOUNT:  +document.getElementById(\'s-amount\').value,\n    SESSION_SL:   +document.getElementById(\'s-sl\').value,\n    TAKE_PROFIT:  +document.getElementById(\'s-tp\').value,\n    MARTINGALE:    document.getElementById(\'mart-toggle\').classList.contains(\'on\'),\n    CHAIN_ENABLED: document.getElementById(\'chain-toggle\').classList.contains(\'on\'),\n    CHAIN_MAX:     +document.getElementById(\'s-chain-max\').value,\n    CHAIN_PAYOUT_MODE: document.getElementById(\'chain-payout-toggle\').classList.contains(\'on\'),\n  });\n  addLog(\'✅ บันทึก Limits แล้ว\',\'win\');\n}\n\n// ═══ BACKGROUND / THEME ═══════════════════════════\nconst BG_PRESETS=[\n  {v:\'linear-gradient(135deg,#0a0e1a,#0d1b2a)\'},\n  {v:\'linear-gradient(135deg,#07090f,#0e1117)\'},\n  {v:\'linear-gradient(135deg,#030e0a,#071a10)\'},\n  {v:\'linear-gradient(135deg,#0d0715,#150b25)\'},\n  {v:\'linear-gradient(135deg,#0a0800,#140f00)\'},\n  {v:\'linear-gradient(135deg,#080c14,#101928)\'},\n  {v:\'linear-gradient(135deg,#110814,#1a0a22)\'},\n  {v:\'linear-gradient(135deg,#0c1108,#182210)\'},\n];\n(function(){\n  const el=document.getElementById(\'preset-swatches\');\n  if(!el)return;\n  el.innerHTML=BG_PRESETS.map((p,i)=>`<div class="swatch" style="background:${p.v}" title="Preset ${i+1}" onclick="applyPreset(${i})"></div>`).join(\'\');\n})();\nfunction applyPreset(i){\n  document.getElementById(\'bg-layer\').style.backgroundImage=BG_PRESETS[i].v;\n  document.getElementById(\'bg-thumb\').style.backgroundImage=BG_PRESETS[i].v;\n  document.getElementById(\'bg-thumb\').textContent=\'\';\n  socket.emit(\'set_theme\',{bg_url:\'preset:\'+i,bg_opacity:+document.getElementById(\'r-opacity\').value,bg_blur:+document.getElementById(\'r-blur\').value,bg_dim:+document.getElementById(\'r-dim\').value});\n}\nfunction applyTheme(){\n  const op=document.getElementById(\'r-opacity\').value;\n  const bl=document.getElementById(\'r-blur\').value;\n  const dm=document.getElementById(\'r-dim\').value;\n  document.getElementById(\'v-opacity\').textContent=op;\n  document.getElementById(\'v-blur\').textContent=bl;\n  document.getElementById(\'v-dim\').textContent=dm;\n  document.getElementById(\'bg-layer\').style.filter=`blur(${bl}px)`;\n  document.getElementById(\'bg-layer\').style.opacity=op/100;\n  document.getElementById(\'bg-dim\').style.opacity=dm/100;\n  socket.emit(\'set_theme\',{bg_url:document.getElementById(\'bg-layer\').dataset.url||\'\',bg_opacity:+op,bg_blur:+bl,bg_dim:+dm});\n}\nfunction clearBg(){\n  document.getElementById(\'bg-layer\').style.backgroundImage=\'none\';\n  document.getElementById(\'bg-layer\').dataset.url=\'\';\n  document.getElementById(\'bg-thumb\').style.backgroundImage=\'\';\n  document.getElementById(\'bg-thumb\').textContent=\'ไม่มีพื้นหลัง\';\n  socket.emit(\'set_theme\',{bg_url:\'\',bg_opacity:35,bg_blur:0,bg_dim:55});\n}\nfunction uploadBg(input){\n  if(!input.files.length)return;\n  const file=input.files[0];\n  const prog=document.getElementById(\'up-prog\');\n  const bar=document.getElementById(\'up-prog-bar\');\n  prog.style.display=\'block\'; bar.style.width=\'0%\';\n  const fd=new FormData(); fd.append(\'bg\',file);\n  const xhr=new XMLHttpRequest();\n  xhr.upload.onprogress=e=>{ if(e.lengthComputable) bar.style.width=(e.loaded/e.total*100)+\'%\'; };\n  xhr.onload=()=>{\n    prog.style.display=\'none\';\n    try{\n      const r=JSON.parse(xhr.responseText);\n      if(r.url){\n        document.getElementById(\'bg-layer\').style.backgroundImage=`url(${r.url})`;\n        document.getElementById(\'bg-layer\').dataset.url=r.url;\n        document.getElementById(\'bg-thumb\').style.backgroundImage=`url(${r.url})`;\n        document.getElementById(\'bg-thumb\').textContent=\'\';\n        applyTheme();\n      }\n    }catch(e){}\n  };\n  xhr.open(\'POST\',\'/upload_background\'); xhr.send(fd);\n}\nsocket.on(\'theme_updated\',t=>{\n  if(t.bg_url&&!t.bg_url.startsWith(\'preset:\')){\n    document.getElementById(\'bg-layer\').style.backgroundImage=`url(${t.bg_url})`;\n    document.getElementById(\'bg-layer\').dataset.url=t.bg_url;\n    document.getElementById(\'bg-thumb\').style.backgroundImage=`url(${t.bg_url})`;\n    document.getElementById(\'bg-thumb\').textContent=\'\';\n  } else if(t.bg_url&&t.bg_url.startsWith(\'preset:\')){\n    const idx=parseInt(t.bg_url.replace(\'preset:\',\'\'));\n    if(BG_PRESETS[idx]) document.getElementById(\'bg-layer\').style.backgroundImage=BG_PRESETS[idx].v;\n  }\n  document.getElementById(\'r-opacity\').value=t.bg_opacity;\n  document.getElementById(\'r-blur\').value=t.bg_blur;\n  document.getElementById(\'r-dim\').value=t.bg_dim;\n  applyTheme();\n});\n\n// init theme from server\n(function(){\n  const t={{ theme|tojson }};\n  if(t.bg_url&&!t.bg_url.startsWith(\'preset:\')){\n    document.getElementById(\'bg-layer\').style.backgroundImage=`url(${t.bg_url})`;\n    document.getElementById(\'bg-layer\').dataset.url=t.bg_url;\n    document.getElementById(\'bg-thumb\').style.backgroundImage=`url(${t.bg_url})`;\n    document.getElementById(\'bg-thumb\').textContent=\'\';\n  } else if(t.bg_url&&t.bg_url.startsWith(\'preset:\')){\n    const idx=parseInt(t.bg_url.replace(\'preset:\',\'\'));\n    if(BG_PRESETS[idx]) document.getElementById(\'bg-layer\').style.backgroundImage=BG_PRESETS[idx].v;\n  }\n  applyTheme();\n})();\n\n// init: show login modal if no credentials\nif(!hasCredentials){ setTimeout(openLoginModal, 800); }\n</script>\n</body>\n</html>'
    @app.route('/')
    def index():
        return render_template_string(DASHBOARD_HTML, mode=ACCOUNT_MODE, amount=int(BASE_AMOUNT), expiry=EXPIRY, min_score=MIN_CONFIDENCE, martingale=MARTINGALE, chain=CHAIN_ENABLED, chain_max=CHAIN_MAX, chain_payout=CHAIN_PAYOUT_MODE, sl=int(SESSION_SL), tp=int(TAKE_PROFIT), payout=int(PAYOUT_RATE * 100), theme=THEME_STATE, is_vip=user_mgr.session_is_vip(), username=session.get('user', ''), is_admin=user_mgr.session_is_admin(), iq_email=IQ_EMAIL.strip(), filters={'MIN_CONFIDENCE': MIN_CONFIDENCE, 'MIN_ADX': MIN_ADX, 'MIN_AGREE': MIN_AGREE, 'MAX_OPPOSE': MAX_OPPOSE, 'MIN_PAYOUT_PCT': MIN_PAYOUT_PCT, 'BASE_AMOUNT': BASE_AMOUNT, 'HTF_CONFIRM': HTF_CONFIRM})

    @app.route('/upload_background', methods=['POST'])
    def upload_background():
        '''อัพโหลดรูปพื้นหลัง (รองรับภาพนิ่งและ GIF เคลื่อนไหว) แล้ว broadcast ให้ทุกคนที่เปิดเว็บอยู่เห็นพร้อมกัน'''

        f = request.files.get('bg') or request.files.get('file')
        if f is None:
            return jsonify({'ok': False, 'error': 'ไม่พบไฟล์'}), 400
        if not f or f.filename == '':
            return jsonify({'ok': False, 'error': 'ไม่ได้เลือกไฟล์'}), 400
        ext = f.filename.rsplit('.', 1)[-1].lower() if '.' in f.filename else ''
        if ext not in ALLOWED_BG_EXT:
            return jsonify({'ok': False, 'error': f'ไฟล์ชนิด .{ext} ไม่รองรับ (รองรับ png/jpg/jpeg/gif/webp/svg)'}), 400
        f.seek(0, os.SEEK_END)
        size_mb = f.tell() / 1048576
        f.seek(0)
        if size_mb > MAX_BG_SIZE_MB:
            return jsonify({'ok': False, 'error': f'ไฟล์ใหญ่เกิน {MAX_BG_SIZE_MB}MB'}), 400
        fname = f'{uuid.uuid4().hex}.{ext}'
        fname = secure_filename(fname)
        path = os.path.join(UPLOAD_DIR, fname)
        f.save(path)
        bg_url = f'/static/uploads/{fname}'
        THEME_STATE['bg_url'] = bg_url
        THEME_STATE.pop('preset', None)
        save_theme_state(THEME_STATE)
        socketio.emit('theme_updated', THEME_STATE)
        socketio.emit('log', {'msg': f'พื้นหลังเว็บถูกเปลี่ยนเป็น {fname}', 'cls': 'info'})
        return jsonify({'ok': True, 'filename': fname, 'url': bg_url})

    @socketio.on('set_theme')
    def handle_set_theme(data):
        '''ปรับพื้นหลัง/ความสว่าง/เบลอ/ความมืดทับ — sync แบบ real-time ให้ทุกคนที่เปิดแดชบอร์ดอยู่'''

        global THEME_STATE
        try:
            new_state = {'bg_url': str(data.get('bg_url', THEME_STATE.get('bg_url', ''))), 'bg_opacity': max(0, min(100, int(data.get('bg_opacity', THEME_STATE.get('bg_opacity', 35))))), 'bg_blur': max(0, min(20, int(data.get('bg_blur', THEME_STATE.get('bg_blur', 0))))), 'bg_dim': max(0, min(100, int(data.get('bg_dim', THEME_STATE.get('bg_dim', 55)))))}
            if data.get('preset'):
                new_state['preset'] = str(data['preset'])
            THEME_STATE = new_state
            save_theme_state(THEME_STATE)
            socketio.emit('theme_updated', THEME_STATE)
            return
        except (TypeError, ValueError) as e:
            socketio.emit('log', {'msg': f'ปรับธีมไม่สำเร็จ: {e}', 'cls': 'warn'})

    @socketio.on('set_filters')
    def handle_set_filters(data):
        '''ปรับเงื่อนไขตัวกรองสัญญาณแบบ real-time (ไม่ต้องรีสตาร์ทบอท เพราะ analyze() อ่านค่า global ทุกครั้ง)'''

        global MIN_CONFIDENCE, MIN_ADX, MIN_AGREE, MAX_OPPOSE, MIN_PAYOUT_PCT, BASE_AMOUNT, HTF_CONFIRM
        try:
            MIN_CONFIDENCE = max(0, min(100, float(data.get('MIN_CONFIDENCE', MIN_CONFIDENCE))))
            MIN_ADX = max(0, min(60, float(data.get('MIN_ADX', MIN_ADX))))
            MIN_AGREE = max(1, min(6, int(data.get('MIN_AGREE', MIN_AGREE))))
            MAX_OPPOSE = max(0, min(6, int(data.get('MAX_OPPOSE', MAX_OPPOSE))))
            MIN_PAYOUT_PCT = max(0, min(100, float(data.get('MIN_PAYOUT_PCT', MIN_PAYOUT_PCT))))
            BASE_AMOUNT = max(1.0, float(data.get('BASE_AMOUNT', BASE_AMOUNT)))
            HTF_CONFIRM = bool(data.get('HTF_CONFIRM', HTF_CONFIRM))
            payload = {'MIN_CONFIDENCE': MIN_CONFIDENCE, 'MIN_ADX': MIN_ADX, 'MIN_AGREE': MIN_AGREE, 'MAX_OPPOSE': MAX_OPPOSE, 'MIN_PAYOUT_PCT': MIN_PAYOUT_PCT, 'BASE_AMOUNT': BASE_AMOUNT, 'HTF_CONFIRM': HTF_CONFIRM}
            socketio.emit('filters_updated', payload)
            socketio.emit('log', {'msg': f'ปรับตัวกรอง → Conf≥{MIN_CONFIDENCE}% ADX≥{MIN_ADX} Agree≥{MIN_AGREE} Oppose≤{MAX_OPPOSE} Payout≥{MIN_PAYOUT_PCT}% Amount=${BASE_AMOUNT:.0f} HTF={"ON" if HTF_CONFIRM else "OFF"}', 'cls': 'info'})
            return
        except (TypeError, ValueError) as e:
            socketio.emit('log', {'msg': f'ปรับเงื่อนไขไม่สำเร็จ: {e}', 'cls': 'warn'})

    @socketio.on('set_limits')
    def handle_set_limits(data):
        '''รับค่า BASE_AMOUNT / Stop-Loss / Take-Profit / MARTINGALE ใหม่จากเว็บแดชบอร์ด
    แล้วอัพเดทแบบ real-time ไม่ต้องรีสตาร์ทบอท'''

        global BASE_AMOUNT, SESSION_SL, TAKE_PROFIT, MARTINGALE, CHAIN_ENABLED, CHAIN_MAX, CHAIN_PAYOUT_MODE
        try:
            CHAIN_ENABLED = bool(data.get('CHAIN_ENABLED', CHAIN_ENABLED))
            CHAIN_PAYOUT_MODE = bool(data.get('CHAIN_PAYOUT_MODE', CHAIN_PAYOUT_MODE))
            CHAIN_MAX = max(1, min(5, int(float(data.get('CHAIN_MAX', CHAIN_MAX)))))
            new_amount = max(1.0, float(data.get('BASE_AMOUNT', data.get('amount', BASE_AMOUNT))))
            new_sl = max(0.0, float(data.get('SESSION_SL', data.get('sl', SESSION_SL))))
            new_tp = max(0.0, float(data.get('TAKE_PROFIT', data.get('tp', TAKE_PROFIT))))
            new_mart = bool(data.get('MARTINGALE', data.get('martingale', MARTINGALE)))
            BASE_AMOUNT = new_amount
            SESSION_SL = new_sl
            TAKE_PROFIT = new_tp
            MARTINGALE = new_mart
            if bot_instance:
                bot_instance.cur_amount = new_amount
            socketio.emit('limits_updated', {'amount': new_amount, 'sl': new_sl, 'tp': new_tp, 'martingale': new_mart})
            socketio.emit('log', {'msg': f'ทบไม้={"ON" if CHAIN_ENABLED else "OFF"} (สูงสุด {CHAIN_MAX} ไม้) | คิดตาม Payout={"ON" if CHAIN_PAYOUT_MODE else "OFF"}', 'cls': 'info'})
            socketio.emit('log', {'msg': f'ปรับ Amount=${new_amount:.0f} | SL=${new_sl:.0f} | TP={"ปิด" if new_tp == 0 else f"${new_tp:.0f}"} | Mart={"ON" if new_mart else "OFF"}', 'cls': 'info'})
            return
        except (TypeError, ValueError) as e:
            socketio.emit('log', {'msg': f'ปรับค่าไม่สำเร็จ: {e}', 'cls': 'warn'})

    TIME_OFFSET = 0.0   # server_time - local_time (วินาที)

    def sync_server_time(iq, samples=5, timeout=8):
        '''ซิงค์กับเวลาเซิร์ฟเวอร์ IQ Option: จับจังหวะที่ server timestamp ขยับ แล้วเอา median ของส่วนต่าง'''
        global TIME_OFFSET
        offs = []
        try:
            last = iq.get_server_timestamp()
            t_end = time.time() + timeout
            while len(offs) < samples and time.time() < t_end:
                time.sleep(0.005)
                cur = iq.get_server_timestamp()
                if cur != last:
                    offs.append(float(cur) - time.time())
                    last = cur
        except Exception:
            pass
        if offs:
            offs.sort()
            TIME_OFFSET = offs[len(offs) // 2]
            return True
        return False

    def now_ts():
        '''เวลาจริงตามเซิร์ฟเวอร์ IQ Option'''
        return time.time() + TIME_OFFSET

    def _ema(values, period):
        k = 2 / (period + 1)
        result = [values[0]]
        for v in values[1:]:
            result.append(v * k + result[-1] * (1 - k))
        return result

    def calc_rsi(closes, period=14):
        if len(closes) < period + 1:
            return 50.0
        gains = []
        losses = []
        for i in range(1, len(closes)):
            d = closes[i] - closes[i - 1]
            gains.append(max(d, 0))
            losses.append(max(-d, 0))
        ag = sum(gains[-period:]) / period
        al = sum(losses[-period:]) / period
        if al == 0:
            return 100.0
        return 100 - 100 / (1 + ag / al)

    def calc_ema(closes, period):
        if len(closes) < period:
            return closes[-1]
        return _ema(closes, period)[-1]

    def calc_macd(closes):
        if len(closes) < 35:
            return (0, 0, 0, 0)
        ema12 = _ema(closes, 12)
        ema26 = _ema(closes, 26)
        ml = [ema12[i] - ema26[i] for i in range(len(closes))]
        sl = _ema(ml, 9)
        return ml[-1], sl[-1], ml[-2], sl[-2]

    def calc_stoch(highs, lows, closes, k=14, d=3):
        if len(closes) < k:
            return (50.0, 50.0)
        kv = []
        for i in range(k - 1, len(closes)):
            h = max(highs[i - k + 1:i + 1])
            l = min(lows[i - k + 1:i + 1])
            kv.append(0 if h == l else (closes[i] - l) / (h - l) * 100)
        return kv[-1], _ema(kv, d)[-1]

    def calc_bb_pct(closes, period=20):
        if len(closes) < period:
            return 0.5
        w = closes[-period:]
        mean = sum(w) / period
        std = math.sqrt(sum(((x - mean) ** 2 for x in w)) / period)
        if std == 0:
            return 0.5
        return (closes[-1] - (mean - 2 * std)) / (4 * std)

    def calc_adx(highs, lows, closes, period=14):
        '''ADX ยิ่งสูงยิ่ง trending แรง — >20 = มี trend, >25 = trend ดี'''

        if len(closes) < period * 2:
            return 0.0
        tr_list = []
        pdm_list = []
        ndm_list = []
        for i in range(1, len(closes)):
            h, l, pc = highs[i], lows[i], closes[i - 1]
            tr = max(h - l, abs(h - pc), abs(l - pc))
            pdm = max(highs[i] - highs[i - 1], 0) if highs[i] - highs[i - 1] > lows[i - 1] - lows[i] else 0
            ndm = max(lows[i - 1] - lows[i], 0) if lows[i - 1] - lows[i] > highs[i] - highs[i - 1] else 0
            tr_list.append(tr)
            pdm_list.append(pdm)
            ndm_list.append(ndm)
        def smooth(lst, p):
            s = sum(lst[:p])
            out = [s]
            for v in lst[p:]:
                s = s - s / p + v
                out.append(s)
            return out

        atr = smooth(tr_list, period)
        pdm_ = smooth(pdm_list, period)
        ndm_ = smooth(ndm_list, period)
        dx_list = []
        for i in range(len(atr)):
            pdi = 100 * pdm_[i] / atr[i] if atr[i] else 0
            ndi = 100 * ndm_[i] / atr[i] if atr[i] else 0
            s = pdi + ndi
            dx_list.append(100 * abs(pdi - ndi) / s if s else 0)
        if len(dx_list) < period:
            return 0.0
        return sum(dx_list[-period:]) / period

    def calc_williams_r(highs, lows, closes, period=14):
        '''Williams %R — Oversold < -80, Overbought > -20'''

        if len(closes) < period:
            return -50.0
        h = max(highs[-period:])
        l = min(lows[-period:])
        if h == l:
            return -50.0
        return -100 * (h - closes[-1]) / (h - l)

    def calc_cci(highs, lows, closes, period=20):
        '''Commodity Channel Index — Oversold < -100, Overbought > +100'''

        if len(closes) < period:
            return 0.0
        tp = [(highs[i] + lows[i] + closes[i]) / 3 for i in range(len(closes))]
        tp_w = tp[-period:]
        mean = sum(tp_w) / period
        mad = sum((abs(v - mean) for v in tp_w)) / period
        if mad == 0:
            return 0.0
        return (tp[-1] - mean) / (0.015 * mad)

    def calc_ema5_ema25_cross(closes):
        '''
    EMA 5 และ EMA 25 crossover
    คืน (signal_str, gap_pct)
    BUY        = EMA5 cross ขึ้น (Golden Cross)
    SELL       = EMA5 cross ลง  (Death Cross)
    BULL_ALIGN = EMA5 > EMA25 ยังไมcross
    BEAR_ALIGN = EMA5 < EMA25 ยังไมcross
    '''

        if len(closes) < 26:
            return (None, 0.0)
        ema5_arr = _ema(closes, 5)
        ema25_arr = _ema(closes, 25)
        cur5, cur25 = ema5_arr[-1], ema25_arr[-1]
        prev5, prev25 = ema5_arr[-2], ema25_arr[-2]
        gap_pct = abs(cur5 - cur25) / cur25 * 100 if cur25 != 0 else 0.0
        if prev5 <= prev25 and cur5 > cur25:
            return 'BUY', gap_pct
        if prev5 >= prev25 and cur5 < cur25:
            return 'SELL', gap_pct
        if cur5 > cur25:
            return 'BULL_ALIGN', gap_pct
        return 'BEAR_ALIGN', gap_pct

    def calc_roc(closes, period=10):
        '''Rate of Change — momentum indicator. Positive = bullish momentum'''

        if len(closes) <= period:
            return 0.0
        prev = closes[-(period + 1)]
        if prev == 0:
            return 0.0
        return (closes[-1] - prev) / prev * 100

    def calc_volume_momentum(candles, period=10):
        """
    Volume Momentum — คะแนนทิศทางของ volume-weighted price
    คืน ('BUY'|'SELL'|None, score 0-15)
    ถ้า IQ Option ไม่มีข้อมูล volume จะใช้ body size แทน (proxy volume)
    """

        if len(candles) < period + 1:
            return (None, 0)
        buy_vol = 0.0
        sell_vol = 0.0
        for c in candles[-period:]:
            vol = float(c.get('volume', c.get('tick_volume', 0)))
            body = abs(float(c['close']) - float(c['open']))
            proxy = vol if vol > 0 else body
            if float(c['close']) >= float(c['open']):
                buy_vol += proxy
            else:
                sell_vol += proxy
        total = buy_vol + sell_vol
        if total == 0:
            return (None, 0)
        ratio = buy_vol / total
        if ratio > 0.62:
            return 'BUY', int(min(15, (ratio - 0.5) * 100))
        if ratio < 0.38:
            return 'SELL', int(min(15, (0.5 - ratio) * 100))
        return (None, 0)

    def _candle_pattern_shared(candles):
        """คืน ('BUY'|'SELL'|None, score) — ใช้ร่วมกันทั้ง 2 สูตร"""

        if len(candles) < 3:
            return (None, 0)
        c = candles[-1]
        c1 = candles[-2]
        o, cl = float(c['open']), float(c['close'])
        o1, cl1 = float(c1['open']), float(c1['close'])
        h = float(c.get('max', c.get('high', cl)))
        l = float(c.get('min', c.get('low', cl)))
        body = abs(cl - o)
        upper_wick = h - max(o, cl)
        lower_wick = min(o, cl) - l
        score = 0
        direction = None
        if cl1 < o1 and cl > o and cl > o1 and o < cl1:
            direction = 'BUY'
            score = 20
        elif cl1 > o1 and cl < o and cl < o1 and o > cl1:
            direction = 'SELL'
            score = 20
        elif body > 0 and lower_wick > body * 2 and upper_wick < body * 0.5:
            direction = 'BUY'
            score = 15
        elif body > 0 and upper_wick > body * 2 and lower_wick < body * 0.5:
            direction = 'SELL'
            score = 15
        last3 = candles[-3:]
        bull3 = sum((1 for c_ in last3 if float(c_['close']) > float(c_['open'])))
        bear3 = sum((1 for c_ in last3 if float(c_['close']) < float(c_['open'])))
        if bull3 == 3 and (direction == 'BUY' or direction is None):
            direction = 'BUY'
            score += 10
            return direction, score
        if bear3 == 3 and (direction == 'SELL' or direction is None):
            direction = 'SELL'
            score += 10
        return direction, score

    class SignalAnalyzer:
        '''
    สูตร A — เข้มสูงสุด:
    - ADX >= MIN_ADX (default 25) + ต้องมี ADX Slope เป็นบวก
    - RSI ต้องหลุด Oversold/Overbought (<25/>75) เท่านั้น
    - EMA 3 ชั้นเรียงสมบูรณ์ (9>21>50 หรือกลับ) + slope ยืนยัน
    - MACD cross ต้องตรงกับ EMA เสมอ (bonus 35 / ไม่ตรง = ไม่นับ)
    - Stochastic เข้มมาก (<15/>85) + ต้อง cross
    - BB ต้องแตะขอบ (<0.01/>0.99)
    - HTF M5 EMA ต้องยืนยัน
    - MIN_AGREE >= 4 จาก 6 (default เดิมคือ 3)
    '''

        def __init__(self):
            self._last = {}

        def analyze(self, candles, asset, iq=None):
            '''สูตร A — เข้มสูงสุด: ADX slope / RSI <25>75 / MACD ต้องตรง EMA / Stoch <15>85 / BB <0.01>0.99'''

            if len(candles) < 50:
                return {'valid': False, 'reason': 'ข้อมูลแท่งเทียนไม่พอ (A)'}
            closes = [float(c['close']) for c in candles]
            highs = [float(c.get('max', c.get('high', closes[-1]))) for c in candles]
            lows = [float(c.get('min', c.get('low', closes[-1]))) for c in candles]
            adx_all = calc_adx(highs, lows, closes)
            adx_prev = calc_adx(highs[:-3], lows[:-3], closes[:-3]) if len(closes) > 53 else adx_all
            adx = adx_all
            adx_min = max(MIN_ADX, 25)
            if adx < adx_min:
                return {'valid': False, 'reason': f'[A] ADX {adx:.1f} < {adx_min}'}
            if adx < adx_prev - 4:
                return {'valid': False, 'reason': f'[A] ADX อ่อนตัว {adx:.1f}<{adx_prev:.1f}'}
            scores = {'BUY': 0, 'SELL': 0}
            votes = {'BUY': 0, 'SELL': 0}
            reasons = []
            rsi = calc_rsi(closes)
            if rsi < 32:
                scores['BUY'] += 30
                votes['BUY'] += 1
                reasons.append(f'RSI({rsi:.0f}↑)')
            elif rsi > 68:
                scores['SELL'] += 30
                votes['SELL'] += 1
                reasons.append(f'RSI({rsi:.0f}↓)')
            e9 = calc_ema(closes, 9)
            e21 = calc_ema(closes, 21)
            e50 = calc_ema(closes, 50)
            ema_bull = e9 > e21 > e50 and closes[-1] > e9
            ema_bear = e9 < e21 < e50 and closes[-1] < e9
            if ema_bull:
                scores['BUY'] += 30
                votes['BUY'] += 1
                reasons.append('EMA↑')
            elif ema_bear:
                scores['SELL'] += 30
                votes['SELL'] += 1
                reasons.append('EMA↓')
            mc, sc_v, mp, sp = calc_macd(closes)
            if mp < sp and mc > sc_v and ema_bull:
                scores['BUY'] += 35
                votes['BUY'] += 1
                reasons.append('MACD↑✓')
            elif mp > sp and mc < sc_v and ema_bear:
                scores['SELL'] += 35
                votes['SELL'] += 1
                reasons.append('MACD↓✓')
            stk, std_ = calc_stoch(highs, lows, closes)
            if stk < 25 and stk > std_:
                scores['BUY'] += 15
                votes['BUY'] += 1
                reasons.append('STOCH↑')
            elif stk > 75 and stk < std_:
                scores['SELL'] += 15
                votes['SELL'] += 1
                reasons.append('STOCH↓')
            bbp = calc_bb_pct(closes)
            if bbp < 0.05:
                scores['BUY'] += 15
                votes['BUY'] += 1
                reasons.append('BB↓')
            elif bbp > 0.95:
                scores['SELL'] += 15
                votes['SELL'] += 1
                reasons.append('BB↑')
            pat_dir, pat_score = _candle_pattern_shared(candles)
            if pat_dir == 'BUY':
                scores['BUY'] += pat_score
                votes['BUY'] += 1
                reasons.append('Pat↑')
            elif pat_dir == 'SELL':
                scores['SELL'] += pat_score
                votes['SELL'] += 1
                reasons.append('Pat↓')
            direction = 'BUY' if scores['BUY'] >= scores['SELL'] else 'SELL'
            opposite = 'SELL' if direction == 'BUY' else 'BUY'
            diff = abs(scores['BUY'] - scores['SELL'])
            MAX_POSSIBLE_DIFF = 155
            confidence = min(round(diff / MAX_POSSIBLE_DIFF * 100), 100)
            A_MIN_CONFIDENCE = 30
            if confidence < A_MIN_CONFIDENCE:
                return {'valid': False, 'adx': round(adx, 1), 'reason': f'[A] Conf {confidence}% < {A_MIN_CONFIDENCE}%'}
            agree_min = max(MIN_AGREE, 3)
            if votes[direction] < agree_min:
                return {'valid': False, 'adx': round(adx, 1), 'reason': f'[A] Agree {votes[direction]}/6 < {agree_min}'}
            if votes[opposite] > MAX_OPPOSE:
                return {'valid': False, 'adx': round(adx, 1), 'reason': f'[A] Oppose {votes[opposite]} > {MAX_OPPOSE}'}
            if HTF_CONFIRM:
                if iq is not None:
                    try:
                        htf = iq.get_candles(asset, HTF_TIMEFRAME, HTF_CANDLES, time.time())
                    except Exception:
                        htf = None
                    if not htf or len(htf) < 30:
                        return {'valid': False, 'adx': round(adx, 1), 'reason': '[A] HTF ข้อมูลไม่พอ'}
                    htf_closes = [float(c['close']) for c in htf]
                    htf_e9 = calc_ema(htf_closes, 9)
                    htf_e21 = calc_ema(htf_closes, 21)
                    htf_e50 = calc_ema(htf_closes, min(50, len(htf_closes)))
                    if direction == 'BUY':
                        if not htf_e9 > htf_e21 > htf_e50:
                            return {'valid': False, 'adx': round(adx, 1), 'reason': '[A] HTF(M5) EMA สวนทาง'}
                    if direction == 'SELL':
                        if not htf_e9 < htf_e21 < htf_e50:
                            return {'valid': False, 'adx': round(adx, 1), 'reason': '[A] HTF(M5) EMA สวนทาง'}
                    reasons.append('HTF✓')
            key = f'A_{asset}_{direction}'
            if time.time() - self._last.get(key, 0) < SIGNAL_BLOCK:
                return {'valid': False, 'adx': round(adx, 1), 'reason': '[A] signal block'}
            self._last[key] = time.time()
            macd_cross = '↑ Cross' if mp < sp and mc > sc_v else '↓ Cross' if mp > sp and mc < sc_v else '—'
            return {'valid': True, 'formula': 'A', 'asset': asset, 'direction': direction, 'reasons': reasons, 'strength': confidence, 'scores': scores, 'votes': votes, 'adx': round(adx, 1), 'indicators': {'rsi': rsi, 'ema9': e9, 'macd_cross': macd_cross, 'stk': stk, 'bb': bbp}}


    class SignalAnalyzerB:
        '''
    สูตร B — ปานกลาง:
    - ADX >= MIN_ADX (ค่า default จาก config ไม่บวก 5 เหมือน A)
    - RSI <35 / >65
    - EMA 2 ชั้น (9>21) ก็พอ
    - MACD นับแม้ไม่ตรง EMA (แต่ได้คะแนนน้อยกว่า)
    - Stochastic <25 / >75
    - BB <0.05 / >0.95
    - MIN_AGREE >= 3 (ตาม config)
    - HTF: optional ตาม config
    '''

        def __init__(self):
            self._last = {}

        def analyze(self, candles, asset, iq=None):
            '''สูตร B — ปานกลาง: เกณฑ์ผ่อนคลายกว่า A ทำให้เทรดบ่อยกว่า'''

            if len(candles) < 40:
                return {'valid': False, 'reason': 'ข้อมูลแท่งเทียนไม่พอ (B)'}
            closes = [float(c['close']) for c in candles]
            highs = [float(c.get('max', c.get('high', closes[-1]))) for c in candles]
            lows = [float(c.get('min', c.get('low', closes[-1]))) for c in candles]
            adx = calc_adx(highs, lows, closes)
            if adx < MIN_ADX:
                return {'valid': False, 'reason': f'[B] ADX {adx:.1f} < {MIN_ADX}'}
            scores = {'BUY': 0, 'SELL': 0}
            votes = {'BUY': 0, 'SELL': 0}
            reasons = []
            rsi = calc_rsi(closes)
            if rsi < 35:
                scores['BUY'] += 25
                votes['BUY'] += 1
                reasons.append(f'RSI({rsi:.0f}↑)')
            elif rsi > 65:
                scores['SELL'] += 25
                votes['SELL'] += 1
                reasons.append(f'RSI({rsi:.0f}↓)')
            elif rsi < 45:
                scores['BUY'] += 10
                votes['BUY'] += 1
                reasons.append(f'RSI({rsi:.0f})')
            elif rsi > 55:
                scores['SELL'] += 10
                votes['SELL'] += 1
                reasons.append(f'RSI({rsi:.0f})')
            e9 = calc_ema(closes, 9)
            e21 = calc_ema(closes, 21)
            e50 = calc_ema(closes, min(50, len(closes)))
            ema_bull = e9 > e21
            ema_bear = e9 < e21
            if ema_bull:
                scores['BUY'] += 25
                votes['BUY'] += 1
                reasons.append('EMA↑')
            elif ema_bear:
                scores['SELL'] += 25
                votes['SELL'] += 1
                reasons.append('EMA↓')
            mc, sc_v, mp, sp = calc_macd(closes)
            if mp < sp and mc > sc_v:
                bonus = 28 if ema_bull else 18
                scores['BUY'] += bonus
                votes['BUY'] += 1
                reasons.append('MACD↑')
            elif mp > sp and mc < sc_v:
                bonus = 28 if ema_bear else 18
                scores['SELL'] += bonus
                votes['SELL'] += 1
                reasons.append('MACD↓')
            stk, std_ = calc_stoch(highs, lows, closes)
            if stk < 25 and stk > std_:
                scores['BUY'] += 15
                votes['BUY'] += 1
                reasons.append('STOCH↑')
            elif stk > 75 and stk < std_:
                scores['SELL'] += 15
                votes['SELL'] += 1
                reasons.append('STOCH↓')
            bbp = calc_bb_pct(closes)
            if bbp < 0.05:
                scores['BUY'] += 12
                votes['BUY'] += 1
                reasons.append('BB↓')
            elif bbp > 0.95:
                scores['SELL'] += 12
                votes['SELL'] += 1
                reasons.append('BB↑')
            pat_dir, pat_score = _candle_pattern_shared(candles)
            if pat_dir == 'BUY':
                scores['BUY'] += pat_score
                votes['BUY'] += 1
                reasons.append('Pat↑')
            elif pat_dir == 'SELL':
                scores['SELL'] += pat_score
                votes['SELL'] += 1
                reasons.append('Pat↓')
            direction = 'BUY' if scores['BUY'] >= scores['SELL'] else 'SELL'
            opposite = 'SELL' if direction == 'BUY' else 'BUY'
            diff = abs(scores['BUY'] - scores['SELL'])
            MAX_POSSIBLE_DIFF = 135
            confidence = min(round(diff / MAX_POSSIBLE_DIFF * 100), 100)
            if confidence < MIN_CONFIDENCE:
                return {'valid': False, 'adx': round(adx, 1), 'reason': f'[B] Conf {confidence}% < {MIN_CONFIDENCE}%'}
            if votes[direction] < MIN_AGREE:
                return {'valid': False, 'adx': round(adx, 1), 'reason': f'[B] Agree {votes[direction]}/6 < {MIN_AGREE}'}
            if votes[opposite] > MAX_OPPOSE:
                return {'valid': False, 'adx': round(adx, 1), 'reason': f'[B] Oppose {votes[opposite]} > {MAX_OPPOSE}'}
            if HTF_CONFIRM:
                if iq is not None:
                    try:
                        htf = iq.get_candles(asset, HTF_TIMEFRAME, HTF_CANDLES, time.time())
                    except Exception:
                        htf = None
                    if htf and len(htf) >= 20:
                        htf_closes = [float(c['close']) for c in htf]
                        htf_e9 = calc_ema(htf_closes, 9)
                        htf_e21 = calc_ema(htf_closes, 21)
                        if direction == 'BUY' and not htf_e9 > htf_e21:
                            return {'valid': False, 'adx': round(adx, 1), 'reason': '[B] HTF สวนทาง'}
                        if direction == 'SELL' and not htf_e9 < htf_e21:
                            return {'valid': False, 'adx': round(adx, 1), 'reason': '[B] HTF สวนทาง'}
                        reasons.append('HTF✓')
            key = f'B_{asset}_{direction}'
            if time.time() - self._last.get(key, 0) < SIGNAL_BLOCK:
                return {'valid': False, 'adx': round(adx, 1), 'reason': '[B] signal block'}
            self._last[key] = time.time()
            macd_cross = '↑ Cross' if mp < sp and mc > sc_v else '↓ Cross' if mp > sp and mc < sc_v else '—'
            return {'valid': True, 'formula': 'B', 'asset': asset, 'direction': direction, 'reasons': reasons, 'strength': confidence, 'scores': scores, 'votes': votes, 'adx': round(adx, 1), 'indicators': {'rsi': rsi, 'ema9': e9, 'macd_cross': macd_cross, 'stk': stk, 'bb': bbp}}


    class SignalAnalyzerC:
        '''
    สูตร C (VIP) v4 — ปรับปรุงใหม่ v16:
    ─────────────────────────────────────────────────────────────────────────
    12 Indicators (เพิ่ม EMA5/EMA25 Cross จาก v3 ที่มี 10):
      1.  RSI          (period=14)  — oversold/overbought
      2.  EMA 9/21/50  3-ชั้น      — trend alignment
      3.  MACD cross               — momentum + bonus EMA
      4.  Stochastic  <25/>75      — reversal zone + cross
      5.  Bollinger %  <0.08/>0.92 — ขอบแบนด์ (เข้มขึ้นจาก 0.10)
      6.  Williams %R  <-80/>-20   — overbought/oversold
      7.  CCI          <-100/>100  — extreme momentum
      8.  ROC          period=10   — rate of change
      9.  Volume Momentum          — volume flow proxy
      10. Candle Pattern + Mom     — engulfing/hammer/star + big body
      11. EMA5/EMA25 Cross ใหม่   — golden/death cross เล็ก (indicator ที่ 11)
      12. EMA5/EMA25 Alignment     — ทิศทาง EMA5 vs EMA25 (indicator ที่ 12)

    การปรับหลัก v4:
      EMA5/EMA25   : ตรวจ cross ขึ้น/ลง = strong signal (คะแนนสูง)
                     ตรวจ alignment = weak signal (คะแนนน้อย)
      ADX          : >= 18 (เข้มขึ้นนิดนึงจาก 15)
      RSI          : <38 / >62 strong | <46 / >54 weak (เข้มขึ้น)
      Stochastic   : <25 / >75 (เข้มขึ้นจาก 30/70)
      BB           : <0.08 / >0.92 (เข้มขึ้นจาก 0.10/0.90)
      Agree        : >= 7 จาก 12 indicators (58% — สมดุลระหว่างแม่นและออกบ่อย)
      Oppose       : <= 2 (เข้มขึ้นจาก 3)
      Confidence   : >= 20%
      MAX_POSSIBLE : ปรับตาม 12 indicators ใหม่
      Signal block : 35 วิ
    ─────────────────────────────────────────────────────────────────────────
    '''

        C_SIGNAL_BLOCK = 35
        C_MIN_CONFIDENCE = 20
        C_AGREE_MIN = 6
        C_MAX_OPPOSE = 2
        C_ADX_MIN = 18
        def __init__(self):
            self._last = {}

        def analyze(self, candles, asset, iq=None):
            if len(candles) < 40:
                return {'valid': False, 'reason': 'ข้อมูลแท่งเทียนไม่พอ (C)'}
            closes = [float(c['close']) for c in candles]
            highs = [float(c.get('max', c.get('high', closes[-1]))) for c in candles]
            lows = [float(c.get('min', c.get('low', closes[-1]))) for c in candles]
            adx = calc_adx(highs, lows, closes)
            adx_min = max(MIN_ADX, self.C_ADX_MIN)
            if adx < adx_min:
                return {'valid': False, 'reason': f'[C] ADX {adx:.1f} < {adx_min}'}
            scores = {'BUY': 0, 'SELL': 0}
            votes = {'BUY': 0, 'SELL': 0}
            reasons = []
            rsi = calc_rsi(closes)
            if rsi < 38:
                scores['BUY'] += 28
                votes['BUY'] += 1
                reasons.append(f'RSI({rsi:.0f}↑↑)')
            elif rsi < 46:
                scores['BUY'] += 18
                votes['BUY'] += 1
                reasons.append(f'RSI({rsi:.0f}↑)')
            elif rsi > 62:
                scores['SELL'] += 28
                votes['SELL'] += 1
                reasons.append(f'RSI({rsi:.0f}↓↓)')
            elif rsi > 54:
                scores['SELL'] += 18
                votes['SELL'] += 1
                reasons.append(f'RSI({rsi:.0f}↓)')
            e9 = calc_ema(closes, 9)
            e21 = calc_ema(closes, 21)
            e50 = calc_ema(closes, min(50, len(closes)))
            ema_bull3 = e9 > e21 > e50 and closes[-1] > e9
            ema_bear3 = e9 < e21 < e50 and closes[-1] < e9
            ema_bull2 = e9 > e21
            ema_bear2 = e9 < e21
            if ema_bull3:
                scores['BUY'] += 30
                votes['BUY'] += 1
                reasons.append('EMA↑↑↑')
            elif ema_bull2:
                scores['BUY'] += 18
                votes['BUY'] += 1
                reasons.append('EMA↑')
            elif ema_bear3:
                scores['SELL'] += 30
                votes['SELL'] += 1
                reasons.append('EMA↓↓↓')
            elif ema_bear2:
                scores['SELL'] += 18
                votes['SELL'] += 1
                reasons.append('EMA↓')
            ema_bull = ema_bull2
            ema_bear = ema_bear2
            mc, sc_v, mp, sp = calc_macd(closes)
            if mp < sp and mc > sc_v:
                bonus = 28 if ema_bull else 14
                scores['BUY'] += bonus
                votes['BUY'] += 1
                reasons.append('MACD↑✓' if ema_bull else 'MACD↑')
            elif mp > sp and mc < sc_v:
                bonus = 28 if ema_bear else 14
                scores['SELL'] += bonus
                votes['SELL'] += 1
                reasons.append('MACD↓✓' if ema_bear else 'MACD↓')
            stk, std_ = calc_stoch(highs, lows, closes)
            if stk < 25 and stk > std_:
                scores['BUY'] += 18
                votes['BUY'] += 1
                reasons.append('STOCH↑')
            elif stk > 75 and stk < std_:
                scores['SELL'] += 18
                votes['SELL'] += 1
                reasons.append('STOCH↓')
            bbp = calc_bb_pct(closes)
            if bbp < 0.08:
                scores['BUY'] += 14
                votes['BUY'] += 1
                reasons.append('BB↓')
            elif bbp > 0.92:
                scores['SELL'] += 14
                votes['SELL'] += 1
                reasons.append('BB↑')
            wr = calc_williams_r(highs, lows, closes)
            if wr < -80:
                scores['BUY'] += 22
                votes['BUY'] += 1
                reasons.append(f'WR({wr:.0f}↑↑)')
            elif wr < -65:
                scores['BUY'] += 13
                votes['BUY'] += 1
                reasons.append(f'WR({wr:.0f}↑)')
            elif wr > -20:
                scores['SELL'] += 22
                votes['SELL'] += 1
                reasons.append(f'WR({wr:.0f}↓↓)')
            elif wr > -35:
                scores['SELL'] += 13
                votes['SELL'] += 1
                reasons.append(f'WR({wr:.0f}↓)')
            cci = calc_cci(highs, lows, closes)
            if cci < -100:
                scores['BUY'] += 20
                votes['BUY'] += 1
                reasons.append(f'CCI({cci:.0f}↑↑)')
            elif cci < -60:
                scores['BUY'] += 11
                votes['BUY'] += 1
                reasons.append(f'CCI({cci:.0f}↑)')
            elif cci > 100:
                scores['SELL'] += 20
                votes['SELL'] += 1
                reasons.append(f'CCI({cci:.0f}↓↓)')
            elif cci > 60:
                scores['SELL'] += 11
                votes['SELL'] += 1
                reasons.append(f'CCI({cci:.0f}↓)')
            roc = calc_roc(closes, period=10)
            if roc > 0.06:
                scores['BUY'] += 15
                votes['BUY'] += 1
                reasons.append('ROC↑')
            elif roc < -0.06:
                scores['SELL'] += 15
                votes['SELL'] += 1
                reasons.append('ROC↓')
            elif roc > 0.03:
                scores['BUY'] += 7
                votes['BUY'] += 1
                reasons.append('ROC+')
            elif roc < -0.03:
                scores['SELL'] += 7
                votes['SELL'] += 1
                reasons.append('ROC-')
            vol_dir, vol_score = calc_volume_momentum(candles)
            if vol_dir == 'BUY':
                scores['BUY'] += vol_score
                votes['BUY'] += 1
                reasons.append('Vol↑')
            elif vol_dir == 'SELL':
                scores['SELL'] += vol_score
                votes['SELL'] += 1
                reasons.append('Vol↓')
            pat_dir, pat_score = _candle_pattern_shared(candles)
            if pat_dir == 'BUY':
                scores['BUY'] += pat_score
                votes['BUY'] += 1
                reasons.append('Pat↑')
            elif pat_dir == 'SELL':
                scores['SELL'] += pat_score
                votes['SELL'] += 1
                reasons.append('Pat↓')
            if len(candles) >= 5:
                last_body = abs(closes[-1] - float(candles[-1]['open']))
                avg_bodies = sum((abs(float(c['close']) - float(c['open'])) for c in candles[-6:-1])) / 5
                if avg_bodies > 0 and last_body > avg_bodies * 1.6:
                    last_bull = closes[-1] > float(candles[-1]['open'])
                    if last_bull and ema_bull:
                        scores['BUY'] += 12
                        votes['BUY'] += 1
                        reasons.append('Mom↑')
                    elif not last_bull:
                        if ema_bear:
                            scores['SELL'] += 12
                            votes['SELL'] += 1
                            reasons.append('Mom↓')
            ema5_25_sig, ema5_25_gap = calc_ema5_ema25_cross(closes)
            if ema5_25_sig == 'BUY':
                gap_bonus = min(int(ema5_25_gap * 50), 10)
                scores['BUY'] += 25 + gap_bonus
                votes['BUY'] += 1
                reasons.append('EMA5x25↑')
            elif ema5_25_sig == 'SELL':
                gap_bonus = min(int(ema5_25_gap * 50), 10)
                scores['SELL'] += 25 + gap_bonus
                votes['SELL'] += 1
                reasons.append('EMA5x25↓')
            if ema5_25_sig == 'BULL_ALIGN':
                scores['BUY'] += 10
                votes['BUY'] += 1
                reasons.append('EMA5>25')
            elif ema5_25_sig == 'BEAR_ALIGN':
                scores['SELL'] += 10
                votes['SELL'] += 1
                reasons.append('EMA5<25')
            direction = 'BUY' if scores['BUY'] >= scores['SELL'] else 'SELL'
            opposite = 'SELL' if direction == 'BUY' else 'BUY'
            diff = abs(scores['BUY'] - scores['SELL'])
            MAX_POSSIBLE_DIFF = 257
            confidence = min(round(diff / MAX_POSSIBLE_DIFF * 100), 100)
            if confidence < self.C_MIN_CONFIDENCE:
                return {'valid': False, 'adx': round(adx, 1), 'reason': f'[C] Conf {confidence}% < {self.C_MIN_CONFIDENCE}%'}
            if votes[opposite] >= 3 and confidence < 35:
                return {'valid': False, 'adx': round(adx, 1), 'reason': f'[C] Oppose={votes[opposite]} ต้องการ Conf≥35% (ได้ {confidence}%)'}
            if votes[direction] < self.C_AGREE_MIN:
                return {'valid': False, 'adx': round(adx, 1), 'reason': f'[C] Agree {votes[direction]}/12 < {self.C_AGREE_MIN}'}
            if votes[opposite] > self.C_MAX_OPPOSE:
                return {'valid': False, 'adx': round(adx, 1), 'reason': f'[C] Oppose {votes[opposite]} > {self.C_MAX_OPPOSE}'}
            if HTF_CONFIRM:
                if iq is not None:
                    try:
                        htf = iq.get_candles(asset, HTF_TIMEFRAME, HTF_CANDLES, time.time())
                    except Exception:
                        htf = None
                    if htf and len(htf) >= 26:
                        htf_closes = [float(c['close']) for c in htf]
                        htf_e9 = calc_ema(htf_closes, 9)
                        htf_e21 = calc_ema(htf_closes, 21)
                        htf_ema5_25_sig, _ = calc_ema5_ema25_cross(htf_closes)
                        htf_bull = htf_e9 > htf_e21 and htf_ema5_25_sig in ('BUY', 'BULL_ALIGN', None)
                        htf_bear = htf_e9 < htf_e21 and htf_ema5_25_sig in ('SELL', 'BEAR_ALIGN', None)
                        if direction == 'BUY' and not htf_bull:
                            return {'valid': False, 'adx': round(adx, 1), 'reason': '[C] HTF(M5) สวนทาง'}
                        if direction == 'SELL' and not htf_bear:
                            return {'valid': False, 'adx': round(adx, 1), 'reason': '[C] HTF(M5) สวนทาง'}
                        reasons.append('HTF✓')
            key = f'C_{asset}_{direction}'
            if time.time() - self._last.get(key, 0) < self.C_SIGNAL_BLOCK:
                return {'valid': False, 'adx': round(adx, 1), 'reason': '[C] signal block'}
            self._last[key] = time.time()
            macd_cross = '↑ Cross' if mp < sp and mc > sc_v else '↓ Cross' if mp > sp and mc < sc_v else '—'
            ema5_arr = _ema(closes, 5)
            ema25_arr = _ema(closes, 25)
            return {'valid': True, 'formula': 'C', 'asset': asset, 'direction': direction, 'reasons': reasons, 'strength': confidence, 'scores': scores, 'votes': votes, 'adx': round(adx, 1), 'indicators': {'rsi': rsi, 'ema9': e9, 'macd_cross': macd_cross, 'stk': stk, 'bb': bbp, 'wr': wr, 'cci': cci, 'roc': roc, 'ema5': round(ema5_arr[-1], 5), 'ema25': round(ema25_arr[-1], 5)}}


    class TelegramNotifier:
        @property
        def BASE(self):
            return f'https://api.telegram.org/bot{TELEGRAM_TOKEN}'

        def _send(self, text):
            '''ส่งพร้อม retry และ log ถ้าล้มเหลว — ไม่เงียบ'''

            if not TELEGRAM_TOKEN or not TELEGRAM_CHAT:
                return False
            for attempt in range(1, TELEGRAM_RETRY + 1):
                try:
                    resp = requests.post(f'{self.BASE}/sendMessage', json={'chat_id': TELEGRAM_CHAT, 'text': text, 'parse_mode': 'Markdown'}, timeout=8)
                    if resp.status_code == 200:
                        return True
                except requests.exceptions.Timeout:
                    print(f'[TG] attempt {attempt}/{TELEGRAM_RETRY} timeout')
                except Exception as e:
                    print(f'[TG] attempt {attempt}/{TELEGRAM_RETRY} error: {e}')
                try:
                    err = resp.json().get('description', resp.text[:100])
                    print(f'[TG] attempt {attempt}/{TELEGRAM_RETRY} HTTP {resp.status_code}: {err}')
                except requests.exceptions.Timeout:
                    print(f'[TG] attempt {attempt}/{TELEGRAM_RETRY} timeout')
                except Exception as e:
                    print(f'[TG] attempt {attempt}/{TELEGRAM_RETRY} error: {e}')
                if attempt < TELEGRAM_RETRY:
                    time.sleep(TELEGRAM_RETRY_SLEEP * attempt)
            print(f'[TG] ❌ ส่งไม่สำเร็จหลัง {TELEGRAM_RETRY} ครั้ง')
            return False

        def _now(self):
            return (datetime.now(timezone.utc) + TZ_OFFSET).strftime('%H:%M:%S')

        def send_text(self, text):
            '''ส่งข้อความทั่วไปแบบตรงๆ — ใช้โดยส่วนที่ไม่มี template เฉพาะ'''

            return self._send(text)

        def signal(self, signal, amount, trade_no):
            d = signal['direction']
            ast = signal['asset']
            strength = signal['strength']
            bars = '▓' * (strength // 10) + '░' * (10 - strength // 10)
            icon = '📈 BUY/CALL' if d == 'BUY' else '📉 SELL/PUT'
            sc = signal['scores']
            adx = signal.get('adx', '—')
            self._send(f'🔔 *[เปิดออเดอร์ #{trade_no}]*\n━━━━━━━━━━━━━━━━\n📊 `{ast}`\n{icon}\n💵 `${amount:.0f}` | ⏱ M{EXPIRY}\n🧠 `{" | ".join(signal["reasons"])}`\n📶 `{bars}` {strength}%\n🧮 Score BUY:`{sc["BUY"]}` SELL:`{sc["SELL"]}` ADX:`{adx}`\n⏰ {self._now()}')

        def result(self, signal, outcome, pl, balance, trade_no, open_price=None, close_price=None, source='api', chain_step=1, chain_max=1):
            '''
        แจ้งผลพร้อม open/close price จริงจาก IQ Option
        source = "api" (check_win_v3) | "price" (fallback)
        '''

            icon = '✅ WIN' if outcome == 'win' else '🟡 DRAW' if outcome == 'draw' else '❌ LOSS'
            sign = '+' if pl >= 0 else ''
            src_tag = '📡 IQ API' if source == 'api' else '📌 Price'
            step_line = f'🎯 ชนะที่ไม้ที่ `{chain_step}/{chain_max}`\n' if (outcome == 'win' and chain_max > 1) else ''
            price_line = ''
            if open_price is not None and close_price is not None:
                move = '↑' if close_price > open_price else '↓' if close_price < open_price else '→'
                price_line = f'📌 Open:`{open_price:.5f}` → Close:`{close_price:.5f}` {move}\n'
            self._send(f'{icon} *[ผลไม้ #{trade_no}]*\n━━━━━━━━━━━━━━━━\n📊 `{signal["asset"]}` · `{signal["direction"]}`\n{step_line}{price_line}💰 P&L: `{sign}{pl:.2f} บาท`\n🏦 Balance: `{balance:.2f} บาท`\n🔍 Source: {src_tag}\n⏰ {self._now()}')

        def warning(self, streak, pause):
            self._send(f'⚠️ *MARKET WARNING*\nแพ้ติดกัน `{streak}` ไม้\n🛑 พัก `{pause}` วิ...')

        def stoploss(self, loss):
            self._send(f'🛑 *STOP-LOSS TRIGGERED*\nขาดทุนสะสม `{loss:.2f} บาท`\n⛔ บอทหยุดทำงานแล้ว')

        def takeprofit(self, profit):
            self._send(f'🎯 *TAKE-PROFIT TRIGGERED*\nกำไรสะสม `{profit:.2f} บาท`\n✅ ถึงเป้าหมายแล้ว บอทหยุดทำงาน')

        def startup(self, balance, assets_count):
            self._send(f'🤖 *IQ AUTO-TRADE BOT v16 เริ่มทำงาน*\n━━━━━━━━━━━━━━━━\n💰 Balance: `{balance:.2f} บาท`\n📋 Mode: `{ACCOUNT_MODE}`\n💵 Amount: `${BASE_AMOUNT:.0f}` {"(Martingale ON)" if MARTINGALE else ""}\n🛡 Stop-Loss: `${SESSION_SL:.0f}`\n🎯 Min Confidence: `{MIN_CONFIDENCE}%` | ADX >= `{MIN_ADX}` | Agree >= `{MIN_AGREE}/6`\n📈 คู่เงินที่เปิดอยู่: `{assets_count}` คู่\n🌐 Dashboard: http://localhost:{UI_PORT}\n⏰ {self._now()}')

        def asset_update(self, assets):
            '''แจ้งเมื่อ refresh คู่เงินใหม่'''

            top10 = ', '.join((f'`{a}`' for a in assets[:10]))
            self._send(f'🔄 *อัพเดทคู่เงิน*\nพบ `{len(assets)}` คู่ที่เปิดอยู่\nTop: {top10}{"..." if len(assets) > 10 else ""}')

        def summary(self, stats, bal_start, bal_end):
            total = stats['total']
            win = stats['win']
            loss = stats['loss']
            draw = stats['draw']
            profit = stats['profit']
            wr = round(win / total * 100, 1) if total > 0 else 0
            net = round(bal_end - bal_start, 2)
            sign = '+' if net >= 0 else ''
            psign = '+' if profit >= 0 else ''
            hist = ''
            for i, entry in enumerate(stats['history'], 1):
                if isinstance(entry, dict):
                    ast, drct, pl, out = entry['asset'], entry['direction'], entry['pl'], entry['outcome']
                else:
                    ast, drct, pl, out = entry
                ic = '✅' if out == 'win' else '🟡' if out == 'draw' else '❌'
                s = '+' if pl >= 0 else ''
                _cs = entry.get('chain_step', 1) if isinstance(entry, dict) else 1
                _cm = entry.get('chain_max', 1) if isinstance(entry, dict) else 1
                _st = f' (ไม้ {_cs}/{_cm})' if (out == 'win' and _cm > 1) else ''
                hist += f'  {i}. {ic} `{ast}` {drct} `{s}{pl:.2f}`{_st}\n'
            self._send(f'📊 *SESSION SUMMARY*\n━━━━━━━━━━━━━━━━\n🔢 Total: `{total}` ไม้\n✅ WIN: `{win}` ({wr}%)  ❌ LOSS: `{loss}`  🟡 DRAW: `{draw}`\n\n💵 P&L รวม: `{psign}{profit:.2f} บาท`\n🏦 Balance: `{bal_start:.2f}` → `{bal_end:.2f} บาท` (`{sign}{net}`)\n━━━━━━━━━━━━━━━━\n📋 ประวัติ:\n{hist or "  (ไม่มีออเดอร์)"}')


    def check_result(iq, asset, direction, entry_ts, amount, order_id=None):
        '''
    คืน (outcome, pl, open_price, close_price, source)
      outcome : "win" | "loss" | "draw"
      pl      : กำไร/ขาดทุนจริง (ติดลบ = ขาดทุน)
      source  : "api" = check_win_v3 ตรง / "price" = fallback
    '''

        expiry_ts = entry_ts + EXPIRY * 60
        open_price = None
        close_price = None
        wait = expiry_ts - now_ts()
        if wait > 0:
            last_emit = 0
            while True:
                remain = expiry_ts - now_ts()
                if remain <= 0:
                    break
                print(f'\r   ⏳ รอออเดอร์หมดอายุใน {int(remain + 0.999):2d} วินาที... [{asset} {direction}]   ', end='', flush=True)
                if time.time() - last_emit >= 5:
                    last_emit = time.time()
                    try:
                        socketio.emit('countdown', {'asset': asset, 'direction': direction, 'amount': amount, 'remaining': remain})
                    except Exception:
                        pass
                time.sleep(min(1.0, max(0.05, remain)))
            print('\r   ✅ ออเดอร์หมดอายุแล้ว — รอผล...                                   ')
            time.sleep(3)
            try:
                socketio.emit('countdown', {'remaining': 0})
            except Exception:
                pass
        if order_id is not None:
            print(f'   🔍 ตรวจผลจาก IQ API (order_id={order_id})...')
            for attempt in range(RESULT_MAX_RETRY):
                try:
                    raw = iq.check_win_v3(order_id)
                    if isinstance(raw, (int, float)):
                        profit_raw = float(raw)
                    elif isinstance(raw, dict):
                        profit_raw = float(raw.get('profit', raw.get('win', 0)))
                    else:
                        raise ValueError(f'unknown check_win_v3 return: {raw!r}')
                    if profit_raw > 0:
                        outcome = 'win'
                        pl = round(profit_raw, 2)
                    elif profit_raw == 0:
                        outcome = 'draw'
                        pl = 0.0
                    else:
                        outcome = 'loss'
                        pl = round(profit_raw, 2)
                    print(f'   ✅ check_win_v3 → profit_raw={profit_raw:.2f} outcome={outcome}')
                    try:
                        cs_o = iq.get_candles(asset, TIMEFRAME, 2, entry_ts + 5)
                        cs_c = iq.get_candles(asset, TIMEFRAME, 2, expiry_ts + 5)
                        if cs_o:
                            open_price = float(cs_o[-1]['open'])
                        if cs_c:
                            close_price = float(cs_c[-1]['close'])
                    except Exception:
                        pass
                    return outcome, pl, open_price, close_price, 'api'
                except Exception as e:
                    print(f'   ⏳ check_win_v3 attempt {attempt + 1}/{RESULT_MAX_RETRY}: {e}')
                    time.sleep(RESULT_RETRY_SLEEP)
            print('   ⚠️ check_win_v3 ล้มเหลวทุก attempt → fallback price compare')
        print('   🔄 Fallback: เปรียบราคา open/close...')
        for _ in range(5):
            try:
                cs = iq.get_candles(asset, TIMEFRAME, 2, entry_ts + 5)
                if cs:
                    open_price = float(cs[-1]['open'])
                    break
            except Exception:
                pass
            time.sleep(1)
        if open_price is None:
            return ('draw', 0.0, None, None, 'price')
        print(f'   📌 ราคาเปิด Open = {open_price}')
        for _ in range(5):
            try:
                cs = iq.get_candles(asset, TIMEFRAME, 2, expiry_ts + 5)
                if cs:
                    close_price = float(cs[-1]['close'])
                    break
            except Exception:
                pass
            time.sleep(1)
        if close_price is None:
            return 'draw', 0.0, open_price, None, 'price'
        print(f'   📌 ราคาปิด Close = {close_price}')
        if close_price == open_price:
            return 'draw', 0.0, open_price, close_price, 'price'
        won = close_price > open_price if direction == 'BUY' else close_price < open_price
        if won:
            return 'win', round(amount * PAYOUT_RATE, 2), open_price, close_price, 'price'
        return 'loss', -amount, open_price, close_price, 'price'

    def safe_get_all_open_time(iq):
        """
    ทดแทน iq.get_all_open_time() ของไลบรารี iqoptionapi

    สาเหตุของ error 'underlying': ฟังก์ชัน get_digital_underlying_list_data()
    ในตัวไลบรารีมีบั๊ก — ลูป while ของมัน return ข้อมูลตั้งแต่รอบแรกโดยไม่รอ
    ผลตอบจาก websocket จริงๆ (ไม่มี pass ในลูป) ทำให้ข้อมูลที่ได้มาไม่มี
    key 'underlying' อยู่เสมอ ไม่ว่าจะ retry กี่ครั้งก็ไม่หาย เพราะมันพังที่
    โค้ดของไลบรารีเอง ไม่ใช่ปัญหา timing

    ฟังก์ชันนี้จึงสร้างผลลัพธ์แบบเดียวกันเอง โดยดึง binary/turbo ตรงๆ
    (พอเพียงสำหรับบอทแล้ว) ส่วน digital ลองดึงแบบ best-effort แต่ถ้าพัง
    ก็ข้ามไปเฉยๆ แทนที่จะทำให้ทั้งฟังก์ชัน fail
    """

        OPEN_TIME = {'binary': {}, 'turbo': {}, 'digital': {}}
        try:
            init_data = iq.get_all_init_v2()
            for option in ('binary', 'turbo'):
                pass
            try:
                actives = init_data[option]['actives']
                for actives_id, active in actives.items():
                    name = str(active['name']).split('.')[1]
                    OP_code.ACTIVES[name.upper()] = int(actives_id)
                    if active.get('enabled'):
                        OPEN_TIME[option][name] = {'open': not active.get('is_suspended', False)}
                    else:
                        OPEN_TIME[option][name] = {'open': False}
            except Exception as e:
                print(f'[safe_get_all_open_time] อ่าน {option} ไม่ได้: {e}')
        except Exception as e:
            print(f'[safe_get_all_open_time] get_all_init_v2 ล้มเหลว: {e}')
        try:
            digital_data = iq.get_digital_underlying_list_data()['underlying']
            for digital in digital_data:
                name = digital['underlying']
                is_open = False
                for sched in digital.get('schedule', []):
                    if sched['open'] < time.time() < sched['close']:
                        is_open = True
                        time.time()
                        break
                OPEN_TIME['digital'][name] = {'open': is_open}
        except Exception:
            pass
        return OPEN_TIME

    class AssetManager:
        '''
    ดึงรายการคู่เงินที่เปิดอยู่จาก IQ Option แบบ real-time
    - กรองตาม MIN_PAYOUT_PCT
    - จัดลำดับ OTC ก่อน (ถ้า PREFER_OTC=True)
    - รองรับ ASSET_WHITELIST
    '''

        def __init__(self):
            self._assets = []
            self._lock = threading.Lock()
            self._last_ts = 0

        def refresh(self, iq, retries=3, retry_delay=3):
            '''ดึงข้อมูลใหม่จาก IQ Option API (ใช้ safe_get_all_open_time แทนของไลบรารีที่มีบั๊ก)'''

            all_open = None
            for attempt in range(1, retries + 1):
                try:
                    all_open = safe_get_all_open_time(iq)
                    if all_open and (all_open.get('binary') or all_open.get('turbo') or all_open.get('digital')):
                        break
                except Exception as e:
                    print(f'[AssetManager] safe_get_all_open_time error (พยายามครั้งที่ {attempt}/{retries}): {e}')
                if attempt < retries:
                    time.sleep(retry_delay)
            if not all_open:
                print('[AssetManager] ดึงรายการคู่เงินไม่สำเร็จหลังจาก retry ครบแล้ว')
                return
            candidates = []
            for market_type in ('binary', 'turbo', 'digital'):
                mt_data = all_open.get(market_type, {})
                for asset_name, info in mt_data.items():
                    if not info or not info.get('open'):
                        continue
                    if ASSET_WHITELIST:
                        if asset_name.upper() not in [a.upper() for a in ASSET_WHITELIST]:
                            continue
                    payout = info.get('profit', {})
                    if isinstance(payout, dict):
                        pct = payout.get('Commission', 0) or payout.get('value', 0)
                    else:
                        pct = float(payout) if payout else 0
                    if pct > 0:
                        if pct < MIN_PAYOUT_PCT:
                            continue
                    candidates.append(asset_name.upper())
                continue
            seen = set()
            unique = []
            for a in candidates:
                if a not in seen:
                    seen.add(a)
                    unique.append(a)
            if PREFER_OTC:
                otc = [a for a in unique if 'OTC' in a]
                non_otc = [a for a in unique if 'OTC' not in a]
                unique = otc + non_otc
            with self._lock:
                old_count = len(self._assets)
                self._assets = unique
                self._last_ts = time.time()
            print(f'[AssetManager] refresh → {len(unique)} คู่เงิน (เดิม {old_count})')
            if unique:
                sample = ', '.join(unique[:8]) + ('...' if len(unique) > 8 else '')
                print(f'   ตัวอย่าง: {sample}')
            return unique

        def get_assets(self, iq):
            '''คืนรายการคู่เงินปัจจุบัน (refresh ถ้าเกิน ASSET_REFRESH_SEC)'''

            with self._lock:
                age = time.time() - self._last_ts
                current = list(self._assets)
            if age > ASSET_REFRESH_SEC or not current:
                refreshed = self.refresh(iq)
                if refreshed:
                    return refreshed
            return current


    class IQAutoBot:
        def __init__(self):
            self.iq = None
            self.running = False
            self.trading_active = False
            self._waiting_notified = False
            self.formula = 'A'
            self.analyzer_a = SignalAnalyzer()
            self.analyzer_b = SignalAnalyzerB()
            self.analyzer_c = SignalAnalyzerC()
            self.notifier = TelegramNotifier()
            self.asset_mgr = AssetManager()
            self.lock = threading.Lock()
            self.stats = {'total': 0, 'win': 0, 'loss': 0, 'draw': 0, 'profit': 0.0, 'history': []}
            self.formula_stats = {'A': {'total': 0, 'win': 0, 'loss': 0, 'draw': 0}, 'B': {'total': 0, 'win': 0, 'loss': 0, 'draw': 0}, 'C': {'total': 0, 'win': 0, 'loss': 0, 'draw': 0}}
            self.bal_start = 0.0
            self.loss_streak = 0
            self.cur_amount = BASE_AMOUNT

        @property
        def analyzer(self):
            if self.formula == 'A':
                return self.analyzer_a
            if self.formula == 'B':
                return self.analyzer_b
            return self.analyzer_c

        def _connect(self):
            email = IQ_EMAIL.strip()
            pwd = IQ_PASSWORD.strip()
            if not email or not pwd:
                print('[⚠️] ยังไม่มี Email/Password — รอ Login จากเว็บแดชบอร์ด')
                self._emit('log', {'msg': '⚠️ กรุณา Login ผ่านแดชบอร์ดก่อนกด START', 'cls': 'warn'})
                self._emit('need_login', {})
                return False
            print(f'[*] กำลังเชื่อมต่อ IQ Option ({email})...')
            self._emit('log', {'msg': '🔌 กำลังเชื่อมต่อ IQ Option…', 'cls': 'info'})
            self.iq = IQ_Option(email, pwd)
            ok, reason = self.iq.connect()
            if ok:
                self.iq.change_balance(ACCOUNT_MODE)
                print(f'[✅] เชื่อมต่อสำเร็จ! โหมด: {ACCOUNT_MODE}')
                self._emit('log', {'msg': f'✅ เชื่อมต่อสำเร็จ | โหมด {ACCOUNT_MODE}', 'cls': 'win'})
                self._emit('connected', {'mode': ACCOUNT_MODE, 'email': email})
                return True
            print(f'[❌] เชื่อมต่อไม่ได้: {reason}')
            self._emit('log', {'msg': f'❌ เชื่อมต่อไม่ได้: {reason}', 'cls': 'warn'})
            self._emit('connect_failed', {'reason': str(reason)})
            return False

        def _emit(self, event, data):
            try:
                socketio.emit(event, data)
                return
            except Exception:
                return

        def _emit_state(self):
            try:
                bal = self.iq.get_balance()
            except Exception:
                bal = self.bal_start + self.stats['profit']
            self._emit('state', {'stats': self.stats, 'balance': bal, 'bal_start': self.bal_start, 'formula_stats': self.formula_stats, 'formula': self.formula, 'trading_active': self.trading_active, 'account_mode': ACCOUNT_MODE})

        def _ensure_connected(self):
            if self.iq and self.iq.check_connect():
                return
            print('[🔄] ขาดการเชื่อมต่อ กำลังต่อใหม่...')
            for _ in range(5):
                if self._connect():
                    return
                time.sleep(5)

        def _record(self, signal, outcome, pl, trade_no, open_price=None, close_price=None, source='api', chain_step=1, chain_max=1):
            formula = signal.get('formula', self.formula)
            with self.lock:
                self.stats[outcome] += 1
                self.stats['profit'] = round(self.stats['profit'] + pl, 2)
                self.stats['history'].append({'asset': signal['asset'], 'direction': signal['direction'], 'pl': pl, 'outcome': outcome, 'open': open_price, 'close': close_price, 'formula': formula, 'chain_step': chain_step, 'chain_max': chain_max})
                fs = self.formula_stats.get(formula, self.formula_stats['A'])
                fs['total'] += 1
                fs[outcome] += 1
            try:
                bal = self.iq.get_balance()
            except Exception:
                bal = self.bal_start + self.stats['profit']
            self.notifier.result(signal, outcome, pl, bal, trade_no, open_price=open_price, close_price=close_price, source=source, chain_step=chain_step, chain_max=chain_max)
            self._emit('result', {'asset': signal['asset'], 'dir': signal['direction'], 'pl': pl, 'outcome': outcome, 'chain_step': chain_step, 'chain_max': chain_max})
            self._emit_state()
            if outcome == 'loss':
                self.loss_streak += 1
                if MARTINGALE and not CHAIN_ENABLED and self.loss_streak <= MAX_MARTIN_LV:
                    self.cur_amount = BASE_AMOUNT * 2 ** self.loss_streak
                if self.loss_streak >= STREAK_WARN:
                    self.notifier.warning(self.loss_streak, STREAK_PAUSE)
                    self._emit('warning', {'msg': f'แพ้ {self.loss_streak} ติด พัก {STREAK_PAUSE} วิ'})
                    time.sleep(STREAK_PAUSE)
                    self.loss_streak = 0
            else:
                self.loss_streak = 0
                self.cur_amount = BASE_AMOUNT
            if self.stats['profit'] <= -SESSION_SL:
                self.notifier.stoploss(-self.stats['profit'])
                self._emit('stoploss', {'msg': f'ขาดทุน {-self.stats["profit"]:.2f}'})
                self.running = False
            if TAKE_PROFIT > 0:
                if self.stats['profit'] >= TAKE_PROFIT:
                    self.notifier.takeprofit(self.stats['profit'])
                    self._emit('takeprofit', {'msg': f'ถึงเป้ากำไร {self.stats["profit"]:.2f}'})
                    self.running = False

        def _print_summary(self):
            s = self.stats
            total = s['total']
            if total == 0:
                print('\n[ไม่มีออเดอร์ในเซสชันนี้]\n')
                return
            wr = round(s['win'] / total * 100, 1)
            try:
                bal_end = self.iq.get_balance()
            except:
                bal_end = self.bal_start + s['profit']
            net = round(bal_end - self.bal_start, 2)
            sign = '+' if net >= 0 else ''
            print('\n====================================================')
            print('  📊  SESSION SUMMARY')
            print('====================================================')
            print(f'  Total  : {total} ไม้')
            print(f'  🟢 WIN : {s["win"]:>3} ({wr}%)')
            print(f'  🔴 LOSS: {s["loss"]:>3}')
            print(f'  🟡 DRAW: {s["draw"]:>3}')
            print(f'  P&L    : {"+" if s["profit"] >= 0 else ""}{s["profit"]:.2f}')
            print(f'  Balance: {self.bal_start:.2f} → {bal_end:.2f} ({sign}{net})')
            print('====================================================')
            self.notifier.summary(s, self.bal_start, bal_end)

        def run(self):
            if not self._connect():
                return
            time.sleep(8)
            self.bal_start = self.iq.get_balance()
            print(f'💰 ยอดเงินเริ่มต้น: {self.bal_start:.2f}\n')
            print('[🔍] กำลังดึงรายการคู่เงินที่เปิดอยู่จาก IQ Option...')
            assets = self.asset_mgr.refresh(self.iq)
            if not assets:
                print('[⚠️] ไม่พบคู่เงินที่เปิดอยู่ บอทจะลองอีกครั้งในลูป')
                assets = []
            self.notifier.startup(self.bal_start, len(assets))
            self.running = True
            self._emit_state()
            print(f'\n{"===================================================="}')
            print('  🤖 IQ AUTO-TRADE BOT v16')
            print(f'  Mode      : {ACCOUNT_MODE}')
            print(f'  Amount    : ${BASE_AMOUNT:.0f}')
            print(f'  MinConf   : {MIN_CONFIDENCE}%  |  ADX >= {MIN_ADX}  |  Agree >= {MIN_AGREE}/6  |  HTF: {"ON" if HTF_CONFIRM else "OFF"}')
            print(f'  Assets    : {len(assets)} คู่เงิน (auto-refresh ทุก {ASSET_REFRESH_SEC}s)')
            print(f'{"===================================================="}\n')
            last_notified_assets = len(assets)
            if sync_server_time(self.iq):
                print(f'  🕒 ซิงค์เวลาเซิร์ฟเวอร์ IQ แล้ว (เครื่องคุณ {"ช้ากว่า" if TIME_OFFSET > 0 else "เร็วกว่า"}เซิร์ฟเวอร์ {abs(TIME_OFFSET):.2f}s)')
            else:
                print('  [⚠️] ซิงค์เวลาเซิร์ฟเวอร์ไม่ได้ ใช้เวลาเครื่องแทน')
            self._last_sync = time.time()
            try:
                while self.running:
                    self._ensure_connected()
                    if time.time() - getattr(self, '_last_sync', 0) > 300 and sync_server_time(self.iq):
                        self._last_sync = time.time()
                    assets = self.asset_mgr.get_assets(self.iq)
                    if not assets:
                        print('  [⚠️] ยังไม่พบคู่เงินที่เปิดอยู่ รอ...')
                        time.sleep(SCAN_INTERVAL)
                        continue
                    if abs(len(assets) - last_notified_assets) >= 3:
                        self.notifier.asset_update(assets)
                        last_notified_assets = len(assets)
                    found = False
                    if not self.trading_active:
                        if not getattr(self, '_waiting_notified', False):
                            self._emit('log', {'msg': '⏸ รอคำสั่ง START — กดปุ่ม ▶ START ในแดชบอร์ดเพื่อเริ่มเทรด', 'cls': 'warn'})
                            self._waiting_notified = True
                        time.sleep(1)
                        continue
                    self._waiting_notified = False
                    recent_sigs = getattr(self, '_recent_signals', [])
                    for asset in assets:
                        if not self.running:
                            break
                        if not self.trading_active:
                            break
                        try:
                            candles = self.iq.get_candles(asset, TIMEFRAME, CANDLES_FETCH, time.time())
                        except Exception:
                            candles = []
                        if not candles or len(candles) < 40:
                            time.sleep(SCAN_DELAY)
                            continue
                        ts = (datetime.now(timezone.utc) + TZ_OFFSET).strftime('%H:%M:%S')
                        try:
                            signal = self.analyzer.analyze(candles, asset, iq=self.iq)
                        except Exception as e:
                            print(f'  [{ts}] {asset:<18} ⚠️ วิเคราะห์ไม่สำเร็จ: {e}')
                            time.sleep(SCAN_DELAY)
                            continue
                        if not signal['valid']:
                            print(f'  [{ts}] {asset:<18} → {signal["reason"]}')
                            time.sleep(SCAN_DELAY)
                            continue
                        direction = signal['direction']
                        amount = self.cur_amount
                        if ENTRY_ALIGN:
                            to_next = 60 - (now_ts() % 60)
                            if to_next > ENTRY_MAX_WAIT:
                                print(f'  [{ts}] {asset:<18} ⏭ มีสัญญาณ {direction} แต่เหลือ {to_next:.0f}s กว่าแท่งจะจบ (รอบหน้าค่อยเข้า)')
                                time.sleep(SCAN_DELAY)
                                continue
                        print(f'  [{ts}] {asset:<18} ✅ {direction} {signal["strength"]}% | {" | ".join(signal["reasons"])}')
                        self._emit('signal', {'asset': asset, 'dir': direction, 'strength': signal['strength'], 'adx': signal.get('adx'), 'indicators': signal.get('indicators', {})})
                        recent_sigs = ([{'asset': asset, 'dir': direction, 'strength': signal['strength']}] + [r for r in recent_sigs if r['asset'] != asset])[:8]
                        self._recent_signals = recent_sigs
                        self._emit('top_signals', {'signals': recent_sigs})
                        chain_on = CHAIN_ENABLED
                        chain_max = max(1, CHAIN_MAX) if chain_on else 1
                        step = 1
                        chain_pl = 0.0
                        chain_outcome = None
                        trade_no = None
                        last_res = (None, None, 'api')
                        placed_any = False
                        stop_all = False
                        skip_signal = False
                        while step <= chain_max:
                            amount = (math.ceil(BASE_AMOUNT + max(0.0, -chain_pl) / CHAIN_PAYOUT) if CHAIN_PAYOUT_MODE else BASE_AMOUNT * step) if (chain_on and step > 1) else (BASE_AMOUNT if chain_on else self.cur_amount)
                            try:
                                balance_now = self.iq.get_balance()
                            except Exception:
                                balance_now = None
                            if balance_now is not None and balance_now < amount:
                                print(f'  [⚠️] ยอดเงินไม่พอ (เหลือ {balance_now:.2f} < ไม้ละ {amount:.2f}) — หยุดเทรด')
                                self._emit('log', {'msg': f'⚠️ ยอดเงินไม่พอ ({balance_now:.2f}) — หยุดเทรดอัตโนมัติ', 'cls': 'warn'})
                                self.trading_active = False
                                self._emit('trading_status', {'active': False, 'mode': ACCOUNT_MODE})
                                stop_all = True
                                break
                            if chain_on and step > 1:  # ไม้ทบ: วิเคราะห์ตลาดใหม่ก่อน แล้วค่อยเข้าตามทิศล่าสุด
                                try:
                                    _cd = self.iq.get_candles(asset, TIMEFRAME, CANDLES_FETCH, time.time())
                                    _ns = self.analyzer.analyze(_cd, asset, iq=self.iq) if _cd and len(_cd) >= 40 else None
                                except Exception as e:
                                    _ns = None
                                    print(f'  ⚠️ วิเคราะห์ใหม่ก่อนทบไม้ไม่สำเร็จ: {e}')
                                if _ns and _ns.get('valid'):
                                    _nd = _ns['direction']
                                    if _nd != direction:
                                        msg = f'🧠 วิเคราะห์ใหม่ก่อนทบไม้ {step}/{chain_max}: ตลาดเปลี่ยนทิศ {direction} → {_nd} ({asset})'
                                    else:
                                        msg = f'🧠 วิเคราะห์ใหม่ก่อนทบไม้ {step}/{chain_max}: ยังเป็น {_nd} ({asset})'
                                    direction = _nd
                                    signal = _ns
                                else:
                                    msg = f'🧠 วิเคราะห์ใหม่ก่อนทบไม้ {step}/{chain_max}: ไม่มีสัญญาณชัด ใช้ทิศเดิม {direction} ({asset})'
                                print('  ' + msg)
                                self._emit('log', {'msg': msg, 'cls': 'info'})
                            action = 'call' if direction == 'BUY' else 'put'
                            boundary = None
                            if ENTRY_ALIGN and step == 1:  # ไม้ทบ (step>1) เข้าทันที ไม่รอต้นนาที
                                boundary = (int(now_ts() // 60) + 1) * 60
                                wait_s = boundary + ENTRY_OFFSET - now_ts()
                                if wait_s > 0:
                                    print(f'  ⏱ รอ {wait_s:.1f}s ให้ถึงต้นนาทีแล้วค่อยเข้า {asset} {direction}')
                                    time.sleep(wait_s)
                                if now_ts() - boundary > 3:
                                    if step == 1:
                                        print(f'  [⚠️] เลยเวลาเข้าไป {now_ts() - boundary:.1f}s — ข้ามสัญญาณนี้')
                                        skip_signal = True
                                        break
                                    boundary = None
                            try:
                                ok, order_id = self.iq.buy(amount, asset, action, EXPIRY)
                            except Exception as e:
                                ok, order_id = (False, e)
                            if not ok:
                                print(f'  [{ts}] {asset:<18} ⚠️ เปิดออเดอร์ไม่สำเร็จ: {order_id}')
                                if placed_any:
                                    chain_outcome = 'loss'
                                else:
                                    skip_signal = True
                                    time.sleep(SCAN_DELAY)
                                break
                            entry_ts = boundary if boundary else time.time()
                            if boundary:
                                print(f'  ⏱ ยิงจริงช้ากว่าต้นนาที {now_ts() - boundary:.2f}s | หมดอายุที่ {datetime.fromtimestamp(boundary + EXPIRY * 60, timezone.utc).__add__(TZ_OFFSET).strftime("%H:%M:%S")}')
                            if not placed_any:
                                with self.lock:
                                    self.stats['total'] += 1
                                    trade_no = self.stats['total']
                                placed_any = True
                            step_tag = f' [ทบ {step}/{chain_max}]' if chain_on else ''
                            print(f'  🚀 เปิดออเดอร์ #{trade_no}{step_tag} {asset} {direction} ${amount:.0f} (order_id={order_id})')
                            self._emit('log', {'msg': f'🚀 เปิดออเดอร์ #{trade_no}{step_tag} {asset} {direction} ${amount:.0f}', 'cls': 'info'})
                            self.notifier.signal(signal, amount, trade_no)
                            outcome, pl, open_price, close_price, source = check_result(self.iq, asset, direction, entry_ts, amount, order_id)
                            chain_pl += pl
                            last_res = (open_price, close_price, source)
                            if outcome == 'win':
                                chain_outcome = 'win'
                                if chain_on and step > 1:
                                    msg = f'🏆 ชนะที่ไม้ {step}/{chain_max} ({asset}) → นับ 1 WIN | สุทธิทั้งชุด {chain_pl:+.2f}'
                                    print('  ' + msg)
                                    self._emit('log', {'msg': msg, 'cls': 'win'})
                                break
                            if outcome == 'draw':
                                chain_outcome = 'draw' if step == 1 else 'loss'
                                break
                            if step >= chain_max or not self.running:
                                chain_outcome = 'loss'
                                if chain_on:
                                    msg = f'❌ แพ้ครบ {step}/{chain_max} ไม้ ({asset}) → นับ 1 LOSS | สุทธิทั้งชุด {chain_pl:+.2f}'
                                    print('  ' + msg)
                                    self._emit('log', {'msg': msg, 'cls': 'loss'})
                                break
                            msg = f'🔁 แพ้ไม้ {step}/{chain_max} ({pl:+.2f}) → ทบไม้ต่อคู่เดิม {asset} {direction} ${(math.ceil(BASE_AMOUNT + max(0.0, -chain_pl) / CHAIN_PAYOUT) if CHAIN_PAYOUT_MODE else BASE_AMOUNT * (step + 1)):.0f}'
                            print('  ' + msg)
                            self._emit('log', {'msg': msg, 'cls': 'warn'})
                            step += 1
                        if skip_signal:
                            continue
                        if not placed_any:
                            if stop_all:
                                break
                            continue
                        if chain_outcome is None:
                            chain_outcome = 'loss'
                        self._record(signal, chain_outcome, round(chain_pl, 2), trade_no, last_res[0], last_res[1], last_res[2], chain_step=step, chain_max=chain_max)
                        found = True
                        time.sleep(COOLDOWN)
                        break
                    if not found:
                        time.sleep(SCAN_INTERVAL)
            except KeyboardInterrupt:
                print('\n[🛑] หยุดโดยผู้ใช้')
            self.running = False
            self._print_summary()


    bot_instance = None
    __annotations__['bot_instance'] = 'IQAutoBot | None'
    @socketio.on('start_trading')
    def handle_start_trading():
        if bot_instance and bot_instance.running:
            bot_instance.trading_active = True
            bot_instance.formula_stats = {'A': {'total': 0, 'win': 0, 'loss': 0, 'draw': 0}, 'B': {'total': 0, 'win': 0, 'loss': 0, 'draw': 0}, 'C': {'total': 0, 'win': 0, 'loss': 0, 'draw': 0}}
            bot_instance._emit_state()
            socketio.emit('log', {'msg': '▶ เริ่มเทรดแล้ว', 'cls': 'info'})
            socketio.emit('trading_status', {'active': True, 'mode': ACCOUNT_MODE})
            return
        socketio.emit('log', {'msg': '⚠ บอทยังไม่ได้เชื่อมต่อ', 'cls': 'warn'})

    @socketio.on('stop_trading')
    def handle_stop_trading():
        if bot_instance and bot_instance.running:
            bot_instance.trading_active = False
            bot_instance._emit_state()
            if bot_instance:
                bot_instance._waiting_notified = False
            socketio.emit('log', {'msg': '⏹ หยุดเทรดแล้ว — กด ▶ START เพื่อเริ่มใหม่', 'cls': 'warn'})
            socketio.emit('trading_status', {'active': False, 'mode': ACCOUNT_MODE})
            return
        socketio.emit('log', {'msg': '⚠ บอทยังไม่ได้เชื่อมต่อ', 'cls': 'warn'})

    @socketio.on('switch_account')
    def handle_switch_account(data):
        '''สลับ PRACTICE/REAL — ต้องกด STOP ก่อน'''

        global ACCOUNT_MODE
        if bot_instance and bot_instance.trading_active:
            socketio.emit('log', {'msg': '⚠ กด STOP ก่อนสลับบัญชี', 'cls': 'warn'})
            return
        new_mode = data.get('mode', 'PRACTICE').upper()
        if new_mode not in ('PRACTICE', 'REAL'):
            socketio.emit('log', {'msg': f'⚠ โหมดไม่ถูกต้อง: {new_mode}', 'cls': 'warn'})
            return
        ACCOUNT_MODE = new_mode
        if bot_instance and bot_instance.iq:
            try:
                bot_instance.iq.change_balance(ACCOUNT_MODE)
                bot_instance.bal_start = bot_instance.iq.get_balance()
            except Exception as e:
                socketio.emit('log', {'msg': f'⚠ สลับบัญชีไม่สำเร็จ: {e}', 'cls': 'warn'})
        socketio.emit('log', {'msg': f'✅ สลับเป็น {ACCOUNT_MODE} แล้ว', 'cls': 'info'})
        socketio.emit('account_switched', {'mode': ACCOUNT_MODE})
        if bot_instance:
            bot_instance._emit_state()

    @socketio.on('switch_formula')
    def handle_switch_formula(data):
        '''สลับสูตร A/B/C — ทำได้ระหว่างที่ STOP อยู่หรือ START อยู่ก็ได้ แต่สูตร C ต้องมีสิทธิ์ VIP เท่านั้น'''

        formula = data.get('formula', 'A').upper()
        if formula not in ('A', 'B', 'C'):
            return
        if formula == 'C' and not user_mgr.session_is_vip():
            socketio.emit('log', {'msg': '🔒 สูตร C ใช้ได้เฉพาะสิทธิ์ VIP — บัญชีนี้ยังไม่มีสิทธิ์ VIP', 'cls': 'warn'})
            socketio.emit('formula_blocked', {'formula': 'C', 'reason': 'ต้องมีสิทธิ์ VIP จึงใช้สูตร C ได้'})
            return
        if bot_instance:
            bot_instance.formula = formula
            bot_instance._emit_state()
        socketio.emit('log', {'msg': f'🔀 สลับเป็นสูตร {formula} แล้ว', 'cls': 'info'})
        socketio.emit('formula_switched', {'formula': formula})

    @socketio.on('web_login')
    def handle_web_login(data):
        '''รับ email/password จากเว็บแดชบอร์ด แล้วอัพเดท credential ทันที'''

        global IQ_EMAIL, IQ_PASSWORD, ACCOUNT_MODE
        email = str(data.get('email', '')).strip()
        pwd = str(data.get('password', '')).strip()
        mode = str(data.get('mode', 'PRACTICE')).upper()
        if not email or not pwd:
            socketio.emit('log', {'msg': '⚠️ กรุณากรอก Email และ Password', 'cls': 'warn'})
            return
        if mode not in ('PRACTICE', 'REAL'):
            mode = 'PRACTICE'
        IQ_EMAIL = email
        IQ_PASSWORD = pwd
        ACCOUNT_MODE = mode
        socketio.emit('log', {'msg': f'🔐 บันทึก Credential แล้ว ({email}) — กด ▶ START เพื่อเริ่ม', 'cls': 'info'})
        socketio.emit('login_saved', {'email': email, 'mode': mode})

    def start_bot():
        global bot_instance
        bot_instance = IQAutoBot()
        bot_instance.run()

    if __name__ == '__main__':
        print(f'\n{"===================================================="}')
        print('  🤖 IQ AUTO-TRADE BOT v16')
        print(f'  🌐 Dashboard → http://localhost:{UI_PORT}')
        print(f'{"===================================================="}\n')
        bot_thread = threading.Thread(target=start_bot, daemon=True)
        bot_thread.start()
        socketio.run(app, host='0.0.0.0', port=UI_PORT, debug=False, use_reloader=False)
        break
    brea
import os
import re
import io
import uuid
import time
import json
import math
import html
import zlib
import base64
import random
import string
import struct
import hashlib
import sqlite3
import secrets
import logging
import asyncio
import threading
from copy import deepcopy
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    import brotli
    HAS_BROTLI = True
except ImportError:
    brotli = None
    HAS_BROTLI = False

try:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import pad, unpad
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
)

# ==============================================================================
#  CONFIGURACION PRINCIPAL (BULL CLONE - ARCHIVO UNICO)
# ==============================================================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "7922103965") or 7922103965)
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "themoyshop").lstrip("@").casefold()

SOURCE_EMAIL = os.getenv("SOURCE_EMAIL", "").strip()
SOURCE_PASSWORD = os.getenv("SOURCE_PASSWORD", "")

FIXED_ACCOUNT_PASSWORD = "123456789"

FK = "AIzaSyBW1ZbMiUeDZHYUO2bY8Bfnf5rRgrQGPTM"
LOAD_URL = "https://europe-west1-cp-multiplayer.cloudfunctions.net/GetPlayerRecords3"
SAVE_URL = "https://europe-west1-cp-multiplayer.cloudfunctions.net/SavePlayerRecordsPartially8"
RANK_URL = "https://us-central1-cp-multiplayer.cloudfunctions.net/SetUserRating5"
CPM_CARS_FETCH_URL = "https://europe-west1-cp-multiplayer.cloudfunctions.net/GetAllCars2"
CPM_CARS_SAVE_URL = "https://europe-west1-cp-multiplayer.cloudfunctions.net/SaveCarsPartially8"

MAX_MONEY = 50_000_000
MAX_COIN = 500_000

GAME_HEADERS = {
    "Accept": "*/*",
    "Accept-Encoding": "gzip",
    "Content-Type": "application/json",
    "User-Agent": "UnityPlayer/2022.3.62f2 (UnityWebRequest/1.0, libcurl/8.10.1-DEV)",
    "X-Unity-Version": "2022.3.62f2",
}

http_session = requests.Session()
adapter = requests.adapters.HTTPAdapter(pool_connections=50, pool_maxsize=50, max_retries=3)
http_session.mount("https://", adapter)

db_path = "cpm_web.db"
with sqlite3.connect(db_path) as c:
    c.execute("CREATE TABLE IF NOT EXISTS tokens (user_id INTEGER PRIMARY KEY, auth_token TEXT, email TEXT, password TEXT, refresh_token TEXT, firebase_uid TEXT, token_expires_at REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS user_data (cache_key TEXT PRIMARY KEY, email TEXT, data_json TEXT, saved_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
    c.commit()


# ==============================================================================
#  UTILIDADES DE CIFRADO, COMPRESION Y SERIALIZACION (CORE CPM 1)
# ==============================================================================
def make_xor_key(uid: str) -> bytes:
    chars = list(str(uid or ""))
    if len(chars) >= 9:
        chars[1], chars[8] = chars[8], chars[1]
    if len(chars) >= 3:
        chars.pop(2)
    if len(chars) >= 5:
        chars.append(chars[4])
    return "".join(chars).encode("utf-8") or b"0"


def xor_bytes(data: bytes, key: bytes) -> bytes:
    return bytes(data[i] ^ key[i % len(key)] for i in range(len(data)))


def decompress(data: bytes):
    if HAS_BROTLI:
        try:
            return brotli.decompress(data)
        except Exception:
            pass
    for args in ((zlib.MAX_WBITS | 16,), tuple()):
        try:
            return zlib.decompress(data, *args)
        except Exception:
            pass
    return None


def decrypt_aes(data: bytes, key: bytes):
    if not HAS_CRYPTO:
        return None
    try:
        return unpad(AES.new(key[:16], AES.MODE_CBC, b"\x00" * 16).decrypt(data), 16)
    except Exception:
        return None


def _md5(text: str) -> bytes:
    return hashlib.md5(str(text).encode()).digest()


def _sha1(text: str) -> bytes:
    return hashlib.sha1(str(text).encode()).digest()[:16]


def build_aes_keys(uid: str, password: str = None, email: str = None) -> list:
    keys = [_md5("olzhas_carparking")]
    if password:
        keys.extend([_md5(password), _sha1(password)])
    if uid:
        keys.extend([_md5(uid), _sha1(uid)])
    if email:
        keys.append(_md5(email))
    return keys


class Reader:
    def __init__(self, data: bytes):
        self.buf, self.pos = data, 0

    def has_bytes(self, n: int) -> bool:
        return self.pos + n <= len(self.buf)

    def read_byte(self) -> int:
        if not self.has_bytes(1):
            return 0
        v = self.buf[self.pos]
        self.pos += 1
        return v

    def read_int(self) -> int:
        if not self.has_bytes(4):
            self.pos = len(self.buf)
            return 0
        v = struct.unpack_from("<i", self.buf, self.pos)[0]
        self.pos += 4
        return v

    def read_float(self) -> float:
        if not self.has_bytes(4):
            self.pos = len(self.buf)
            return 0.0
        v = struct.unpack_from("<f", self.buf, self.pos)[0]
        self.pos += 4
        return v

    def read_string(self) -> str:
        marker = self.read_int()
        if marker in (0, -1):
            return ""
        length = (-marker) - 1 if marker < -1 else marker
        if marker < -1:
            self.read_int()
        length = max(0, min(length, 1000000))
        if not self.has_bytes(length):
            return ""
        text = self.buf[self.pos:self.pos + length].decode("utf-8", errors="replace")
        self.pos += length
        return text.replace("\x00", "").strip()

    def read_list(self, item_fn):
        count = self.read_int()
        if count <= 0 or count > 1000000:
            return []
        res = []
        for _ in range(count):
            if self.pos >= len(self.buf):
                break
            val = item_fn()
            if val is not None:
                res.append(val)
        return res

    def read_dict(self) -> dict:
        count = self.read_int()
        if count <= 0 or count > 1000000:
            return {}
        return {self.read_int(): self.read_int() for _ in range(count) if self.pos < len(self.buf)}

    def read_equipment(self):
        if self.read_byte() == 0:
            return None
        return {
            k: self.read_list(self.read_int)
            for k in ["hair", "face", "beard", "cap", "mask", "top", "gloves", "bag", "pants", "shoes", "glasses", "SelectedEquipments"]
        } | {"Gender": self.read_int()}


def parse_player(buf: bytes) -> dict:
    r = Reader(buf)
    if r.read_byte() == 0:
        return None
    player = {
        "Name": r.read_string(),
        "money": r.read_int(),
        "coin": r.read_int(),
        "localID": r.read_string(),
        "boughtFsos": r.read_list(r.read_int),
    }
    player["FriendsID"] = r.read_list(lambda: (r.read_byte(), {"id": r.read_string(), "Name": r.read_string(), "accountID": r.read_string()})[1])
    player.update({
        "LevelsDoneTime": r.read_list(r.read_float),
        "floats": r.read_list(r.read_float),
        "integers": r.read_list(r.read_int),
        "fcar": r.read_list(r.read_int),
        "favouriteWheels": r.read_list(r.read_int),
        "favouriteVinyls": r.read_list(r.read_int),
        "favouriteEmojis": r.read_list(r.read_int),
        "personEquipmentsMale": r.read_equipment(),
        "personEquipmentsFemale": r.read_equipment(),
    })
    if r.read_byte() == 0:
        player["platesData"] = None
    else:
        def read_vinyl():
            r.read_byte()
            return {
                "vectors": r.read_list(lambda: {"x": r.read_float(), "y": r.read_float(), "z": r.read_float()}),
                "v": r.read_list(r.read_string),
                "floats": r.read_list(r.read_float),
                "text": r.read_string(),
            }

        def read_plate():
            r.read_byte()
            return {
                "plateId": r.read_int(),
                "frontCarId": r.read_int(),
                "rearCarId": r.read_int(),
                "vinyls": r.read_list(read_vinyl),
            }

        player["platesData"] = {"allPlates": r.read_list(read_plate)}

    if r.read_byte() == 0:
        player["carIDnStatus"] = None
    else:
        player["carIDnStatus"] = {
            "carGeneratedIDs": r.read_list(r.read_string),
            "carStatus": r.read_list(r.read_int),
        }

    player["allData"] = r.read_string()
    player["flags"] = r.read_dict()
    player["animations"] = r.read_list(r.read_int)
    player["emojiPacks"] = r.read_list(r.read_int)
    player["wheels"] = r.read_list(r.read_int)
    player["boughtPoliceLights"] = r.read_list(r.read_int)
    player["boughtPoliceSirens"] = r.read_list(r.read_int)
    return player


def try_parse(buf: bytes) -> dict:
    candidates = [buf, decompress(buf)]
    if candidates[1]:
        candidates.append(decompress(candidates[1]))
    for candidate in filter(None, candidates):
        if candidate[0] in (17, 23, 24):
            try:
                p = parse_player(candidate)
                if p and p.get("Name") is not None:
                    return p
            except Exception:
                pass
        try:
            clean = candidate[3:] if len(candidate) >= 3 and candidate[:2] == b"\xef\xbb" else candidate
            if clean and clean[0] == 123:
                return json.loads(clean.decode("utf-8"))
        except Exception:
            pass
    return None


def decrypt_player_record(base64_text: str, uid: str, password: str = None, email: str = None) -> dict:
    try:
        buf = base64.b64decode(base64_text)
    except Exception:
        return {"success": False, "message": "Bad base64"}
    if len(buf) < 10:
        return {"success": False, "message": "Too small"}
    direct = try_parse(buf)
    if direct:
        return {"success": True, "record": direct}
    if uid:
        try:
            decoded = decompress(xor_bytes(buf, make_xor_key(uid)))
            if decoded:
                parsed = try_parse(decoded)
                if parsed:
                    return {"success": True, "record": parsed}
        except Exception:
            pass
    for key in build_aes_keys(uid or "", password, email):
        plain = decrypt_aes(buf, key)
        if not plain:
            continue
        parsed = try_parse(plain)
        if parsed:
            return {"success": True, "record": parsed}
    return {"success": False, "message": "Could not decrypt"}


class Writer:
    def __init__(self):
        self._p: List[bytes] = []

    def write_byte(self, v):
        self._p.append(bytes([int(v or 0) & 0xFF]))

    def write_int(self, v):
        self._p.append(struct.pack("<i", int(v or 0)))

    def write_float(self, v):
        self._p.append(struct.pack("<f", float(v or 0.0)))

    def write_string(self, s):
        if s is None:
            self._p.append(struct.pack("<i", -1))
            return
        s = str(s)
        if s == "":
            self._p.append(struct.pack("<i", 0))
            return
        enc = s.encode("utf-8")
        self._p.append(struct.pack("<ii", -(len(enc)) - 1, len(s)) + enc)

    def write_list(self, lst, fn):
        if lst is None:
            self._p.append(struct.pack("<i", -1))
            return
        self._p.append(struct.pack("<i", len(lst)))
        for item in lst:
            fn(item)

    def write_equipment(self, data):
        if not data:
            self.write_byte(0)
            return
        self.write_byte(13)
        for key in ["hair", "face", "beard", "cap", "mask", "top", "gloves", "bag", "pants", "shoes", "glasses", "SelectedEquipments"]:
            self.write_list(data.get(key, []), self.write_int)
        self.write_int(data.get("Gender", 0))

    def write_plates(self, data):
        if not data:
            self.write_byte(0)
            return
        self.write_byte(1)
        plates = data.get("allPlates", [])
        self._p.append(struct.pack("<i", len(plates)))
        for plate in plates:
            self.write_byte(4)
            self.write_int(plate.get("plateId", 0))
            self.write_int(plate.get("frontCarId", 0))
            self.write_int(plate.get("rearCarId", 0))
            vinyls = plate.get("vinyls", [])
            self._p.append(struct.pack("<i", len(vinyls)))
            for vinyl in vinyls:
                self.write_byte(4)
                vecs = vinyl.get("vectors", [])
                self._p.append(struct.pack("<i", len(vecs)))
                for vec in vecs:
                    self._p.append(struct.pack("<fff", vec.get("x", 0), vec.get("y", 0), vec.get("z", 0)))
                self.write_list(vinyl.get("v", []), self.write_string)
                self.write_list(vinyl.get("floats", []), self.write_float)
                self.write_string(vinyl.get("text", ""))

    def write_car_id_status(self, data):
        if not data:
            self.write_byte(0)
            return
        self.write_byte(2)
        self.write_list(data.get("carGeneratedIDs", []), self.write_string)
        self.write_list(data.get("carStatus", []), self.write_int)

    def to_bytes(self):
        return b"".join(self._p)


FIELD_MAPPING = [
    (1, "localID"),
    (2, "money"),
    (3, "Name"),
    (4, "coin"),
    (5, "allData"),
    (6, "boughtFsos"),
    (7, "boughtPoliceLights"),
    (8, "boughtPoliceSirens"),
    (9, "FriendsID"),
    (10, "LevelsDoneTime"),
    (11, "floats"),
    (12, "integers"),
    (13, "fcar"),
    (14, "favouriteWheels"),
    (15, "favouriteVinyls"),
    (16, "favouriteEmojis"),
    (18, "emojiPacks"),
    (41, "personEquipmentsMale"),
    (42, "personEquipmentsFemale"),
    (43, "platesData"),
    (44, "carIDnStatus"),
    (45, "flags"),
    (46, "animations"),
    (48, "wheels"),
]
INT_LIST_FIELDS = {6, 7, 8, 12, 13, 14, 15, 16, 18, 46, 48}
FLOAT_LIST_FIELDS = {10, 11}


def _field_modified(new_value, old_value) -> bool:
    if new_value is None and old_value is None:
        return False
    if new_value is None or old_value is None:
        return True
    if type(new_value) != type(old_value):
        return True
    if isinstance(new_value, (dict, list)):
        return json.dumps(new_value, sort_keys=True) != json.dumps(old_value, sort_keys=True)
    return new_value != old_value


def serialize_field(fid: int, value: Any) -> Optional[bytes]:
    w = Writer()
    if fid in (1, 3, 5):
        w.write_string(value)
        return w.to_bytes()
    if fid in (2, 4):
        w.write_int(value or 0)
        return w.to_bytes()
    if fid == 9:
        friends = value or []
        w._p.append(struct.pack("<i", len(friends)))
        for friend in friends:
            w.write_byte(3)
            w.write_string(friend.get("id", ""))
            w.write_string(friend.get("Name", ""))
            w.write_string(friend.get("accountID", ""))
        return w.to_bytes()
    if fid in INT_LIST_FIELDS:
        w.write_list(value or [], w.write_int)
        return w.to_bytes()
    if fid in FLOAT_LIST_FIELDS:
        w.write_list(value or [], w.write_float)
        return w.to_bytes()
    if fid in (41, 42):
        w.write_equipment(value)
        return w.to_bytes()
    if fid == 43:
        w.write_plates(value)
        return w.to_bytes()
    if fid == 44:
        w.write_car_id_status(value)
        return w.to_bytes()
    if fid == 45:
        w._p.append(struct.pack("<i", len(value or {})))
        for key, val in (value or {}).items():
            w.write_int(int(key))
            w.write_int(int(val))
        return w.to_bytes()
    return None


def build_payload(record: Dict[str, Any], uid: str, original: Optional[Dict[str, Any]] = None, force_fields: Optional[set] = None) -> str:
    force_fields = set(force_fields or [])
    fields = []
    for fid, key in FIELD_MAPPING:
        value = record.get(key)
        if value is None:
            continue
        if key == "allData":
            should_send = isinstance(value, str) and len(value) > 0
        elif key in force_fields:
            should_send = True
        elif original is not None:
            should_send = _field_modified(value, original.get(key))
        else:
            should_send = True
        if not should_send:
            continue
        raw = serialize_field(fid, value)
        if raw is not None:
            fields.append((fid, raw))
    parts = [struct.pack("<i", len(fields))]
    for fid, raw in fields:
        parts.extend([struct.pack("<hi", fid, len(raw)), raw])
    combined = b"".join(parts)
    compressed = brotli.compress(combined) if HAS_BROTLI else zlib.compress(combined)
    encrypted = xor_bytes(compressed, make_xor_key(uid))
    return base64.b64encode(encrypted).decode("ascii")


class SyncCPMNuker:
    def __init__(self):
        self.cache = {}

    def _ck(self, uid: int, email: Optional[str] = None) -> str:
        td = self.get_token_data(uid)
        return f"{uid}_{email or (td.get('email') if td else '')}"

    def save_token(self, uid: int, auth: str, email: str, pw: Optional[str] = None, rt: Optional[str] = None, fuid: Optional[str] = None):
        with sqlite3.connect(db_path) as c:
            c.execute(
                "INSERT OR REPLACE INTO tokens (user_id, auth_token, email, password, refresh_token, firebase_uid, token_expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, auth, email, pw, rt, fuid, time.time() + 3600),
            )
            c.commit()

    def get_token_data(self, uid: int) -> Optional[Dict[str, Any]]:
        with sqlite3.connect(db_path) as c:
            row = c.execute("SELECT auth_token, email, password, refresh_token, firebase_uid, token_expires_at FROM tokens WHERE user_id=?", (uid,)).fetchone()
        if not row:
            return None
        return {
            "auth_token": row[0],
            "email": row[1],
            "password": row[2],
            "refresh_token": row[3],
            "firebase_uid": row[4],
            "token_expires_at": row[5],
        }

    def update_token(self, uid: int, auth: str, rt: Optional[str] = None):
        with sqlite3.connect(db_path) as c:
            if rt:
                c.execute("UPDATE tokens SET auth_token=?, refresh_token=?, token_expires_at=? WHERE user_id=?", (auth, rt, time.time() + 3600, uid))
            else:
                c.execute("UPDATE tokens SET auth_token=?, token_expires_at=? WHERE user_id=?", (auth, time.time() + 3600, uid))
            c.commit()

    def is_expired(self, uid: int) -> bool:
        td = self.get_token_data(uid)
        return not td or not td.get("token_expires_at") or td.get("token_expires_at") < time.time()

    def get_record(self, uid: int, email: Optional[str] = None) -> Dict[str, Any]:
        ck = self._ck(uid, email)
        if ck not in self.cache:
            with sqlite3.connect(db_path) as c:
                row = c.execute("SELECT data_json FROM user_data WHERE cache_key=?", (ck,)).fetchone()
            if row:
                try:
                    self.cache[ck] = json.loads(row[0])
                except Exception:
                    pass
        return self.cache.get(ck, {})

    def set_record(self, uid: int, data: Dict[str, Any], email: Optional[str] = None):
        ck = self._ck(uid, email)
        self.cache[ck] = data
        with sqlite3.connect(db_path) as c:
            c.execute("INSERT OR REPLACE INTO user_data (cache_key, email, data_json) VALUES (?, ?, ?)", (ck, email, json.dumps(data)))
            c.commit()

    def _post(self, url: str, payload: Dict[str, Any], headers: Dict[str, str]) -> Dict[str, Any]:
        try:
            clean_headers = {k: v for k, v in headers.items() if k.lower() != "host"}
            resp = http_session.post(url, json=payload, headers=clean_headers, timeout=15)
            try:
                return resp.json()
            except Exception:
                return {"raw": resp.text, "status": resp.status_code, "ok": False}
        except Exception:
            return {"ok": False, "message": "CONNECTION FAILED."}

    def login(self, email: str, password: str) -> Dict[str, Any]:
        url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={FK}"
        payload = {"email": email, "password": password, "returnSecureToken": True, "clientType": "CLIENT_TYPE_ANDROID"}
        result = self._post(url, payload, GAME_HEADERS)
        if result.get("ok") is False:
            return result
        if "idToken" in result:
            return {
                "ok": True,
                "message": "OK",
                "auth": result["idToken"],
                "refresh_token": result.get("refreshToken", ""),
                "firebase_uid": result.get("localId", ""),
            }
        err = "INVALID_CREDENTIALS"
        try:
            if isinstance(result.get("error"), dict):
                err = str(result["error"].get("message", "INVALID_CREDENTIALS"))
            elif isinstance(result.get("error"), str):
                err = result["error"]
        except Exception:
            pass
        return {"ok": False, "message": err.upper()[:80]}

    def _refresh(self, uid: int) -> Tuple[bool, str]:
        td = self.get_token_data(uid)
        if not td:
            return False, "NO_TOKEN"
        rt, em, pw = td.get("refresh_token"), td.get("email"), td.get("password")
        if rt:
            res = self._post(
                f"https://securetoken.googleapis.com/v1/token?key={FK}",
                {"grant_type": "refresh_token", "refresh_token": rt},
                {"Content-Type": "application/json"},
            )
            if res.get("id_token"):
                self.update_token(uid, res["id_token"], res.get("refresh_token", rt))
                return True, "OK"
        if em and pw:
            res = self.login(em, pw)
            if res.get("ok"):
                self.save_token(uid, res["auth"], em, pw, res.get("refresh_token", ""), res.get("firebase_uid", ""))
                return True, "OK"
        return False, "REFRESH_FAILED"

    def get_auth(self, uid: int) -> Tuple[bool, str, str]:
        if self.is_expired(uid):
            ok, msg = self._refresh(uid)
            if not ok:
                return False, msg, ""
        td = self.get_token_data(uid)
        if td and td.get("auth_token"):
            return True, "OK", td.get("auth_token")
        return False, "NO_TOKEN", ""

    def load(self, uid: int, force: bool = False) -> bool:
        td = self.get_token_data(uid)
        if not td:
            return False
        if not force and self._ck(uid) in self.cache:
            return True
        ok, msg, auth = self.get_auth(uid)
        if not ok:
            return False
        res = self._post(LOAD_URL, {"data": None}, {**GAME_HEADERS, "Authorization": f"Bearer {auth}"})
        if res.get("ok") is False or not res.get("result"):
            return False
        dec = decrypt_player_record(res["result"], td.get("firebase_uid", ""), td.get("password", ""), td.get("email", ""))
        if dec.get("success") and dec.get("record"):
            self.set_record(uid, dec["record"], td.get("email", ""))
            return True
        return False

    def _ok(self, value: Any) -> bool:
        if value in (1, True, "1"):
            return True
        if value in (0, False, None, "0"):
            return False
        if isinstance(value, str):
            try:
                return self._ok(json.loads(value.strip()))
            except Exception:
                return False
        if isinstance(value, dict):
            for k in ("result", "ok", "success"):
                if k in value:
                    return self._ok(value[k])
        return False

    def _send(self, auth: str, record: Dict[str, Any], fuid: str, original: Optional[Dict[str, Any]] = None, force_fields: Optional[set] = None) -> Tuple[bool, str]:
        if not fuid:
            return False, "NO_FIREBASE_UID"
        try:
            payload = build_payload(record, fuid, original, force_fields=force_fields)
            res = self._post(
                SAVE_URL,
                {"data": {"data": payload, "deviceId": fuid[:8]}},
                {
                    **GAME_HEADERS,
                    "Authorization": f"Bearer {auth}",
                    "Connection": "Keep-Alive",
                    "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 12; Pixel 6 Build/SD1A.210817.036)",
                },
            )
            if res.get("ok") is False:
                return False, res.get("message", "API TIMEOUT")
            if res and self._ok(res):
                return True, "OK"
            return False, "SAVE-FAILED"
        except Exception as e:
            return False, str(e)

    def _save(self, uid: int, data: Dict[str, Any], force_fields: Optional[set] = None) -> Dict[str, Any]:
        ok, msg, auth = self.get_auth(uid)
        if not ok:
            return {"ok": False, "message": msg}
        td = self.get_token_data(uid)
        fuid = td.get("firebase_uid", "") if td else ""
        email = td.get("email", "") if td else ""
        original = self.get_record(uid, email) or None
        ok2, msg2 = self._send(auth, data, fuid, original, force_fields=force_fields)
        if ok2:
            self.set_record(uid, data, email)
            return {"ok": True, "message": "OK"}
        return {"ok": False, "message": msg2}

    def _modify(self, uid: int, mods: Dict[str, Any], force_fields: Optional[set] = None) -> Dict[str, Any]:
        if not self.load(uid):
            return {"ok": False, "message": "ACCOUNT LOAD FAILED. CHECK CREDENTIALS."}
        td = self.get_token_data(uid)
        data = deepcopy(self.get_record(uid, td.get("email") if td else None))
        if not data or data.get("Name") is None:
            return {"ok": False, "message": "PROFILE DATA CORRUPTED."}
        for k, v in mods.items():
            if k == "money":
                v = min(int(v), MAX_MONEY)
            if k == "coin":
                v = min(int(v), MAX_COIN)
            data[k] = v
        return self._save(uid, data, force_fields=set(force_fields or mods.keys()))

    def _set_floats(self, uid: int, indices_values: List[Tuple[int, float]]) -> Dict[str, Any]:
        if not self.load(uid):
            return {"ok": False, "message": "ACCOUNT LOAD FAILED."}
        td = self.get_token_data(uid)
        data = deepcopy(self.get_record(uid, td.get("email") if td else None))
        if not data or data.get("Name") is None:
            return {"ok": False, "message": "PROFILE DATA CORRUPTED."}
        floats = data.get("floats", [])
        max_idx = max(idx for idx, _ in indices_values)
        while len(floats) <= max_idx:
            floats.append(0.0)
        for idx, val in indices_values:
            floats[idx] = float(val)
        data["floats"] = floats
        return self._save(uid, data, force_fields={"floats"})

    def _set_integers(self, uid: int, indices_values: List[Tuple[int, int]]) -> Dict[str, Any]:
        if not self.load(uid):
            return {"ok": False, "message": "ACCOUNT LOAD FAILED."}
        td = self.get_token_data(uid)
        data = deepcopy(self.get_record(uid, td.get("email") if td else None))
        if not data or data.get("Name") is None:
            return {"ok": False, "message": "PROFILE DATA CORRUPTED."}
        integers = data.get("integers", [])
        max_idx = max(idx for idx, _ in indices_values)
        while len(integers) <= max_idx:
            integers.append(0)
        for idx, val in indices_values:
            integers[idx] = int(val)
        data["integers"] = integers
        return self._save(uid, data, force_fields={"integers"})

    def unlock_w16(self, uid: int) -> Dict[str, Any]:
        return self._set_floats(uid, [(32, 1.0)])

    def unlock_horns(self, uid: int) -> Dict[str, Any]:
        return self._set_floats(uid, [(27, 1.0), (28, 1.0), (29, 1.0), (30, 1.0), (31, 1.0)])

    def disable_damage(self, uid: int) -> Dict[str, Any]:
        return self._set_floats(uid, [(34, 1.0)])

    def unlimited_fuel(self, uid: int) -> Dict[str, Any]:
        return self._set_floats(uid, [(3, 1.0)])

    def unlock_smoke(self, uid: int) -> Dict[str, Any]:
        return self._set_floats(uid, [(33, 1.0)])

    def unlock_animations(self, uid: int) -> Dict[str, Any]:
        if not self.load(uid):
            return {"ok": False, "message": "ACCOUNT LOAD FAILED."}
        td = self.get_token_data(uid)
        data = deepcopy(self.get_record(uid, td.get("email") if td else None))
        data["animations"] = sorted(set(data.get("animations", []) + list(range(301))))
        return self._save(uid, data, force_fields={"animations"})

    def unlock_wheels(self, uid: int) -> Dict[str, Any]:
        if not self.load(uid):
            return {"ok": False, "message": "ACCOUNT LOAD FAILED."}
        td = self.get_token_data(uid)
        data = deepcopy(self.get_record(uid, td.get("email") if td else None))
        data["wheels"] = sorted(set(data.get("wheels", []) + list(range(73, 221))))
        integers = data.get("integers", [])
        while len(integers) < 113:
            integers.append(0)
        for idx in [0, 1, 2, 3, 4, 5, 110, 111, 112]:
            integers[idx] = 1
        data["integers"] = integers
        return self._save(uid, data, force_fields={"wheels", "integers"})

    def unlock_houses(self, uid: int) -> Dict[str, Any]:
        return self._set_integers(uid, [(8, 1), (110, 1), (111, 1), (112, 1)])

    def complete_all_levels(self, uid: int) -> Dict[str, Any]:
        return self._modify(uid, {"LevelsDoneTime": [0] + [120 if i == 43 else 1 for i in range(1, 110)]}, force_fields={"LevelsDoneTime"})

    def set_rank(self, uid: int) -> Dict[str, Any]:
        self.load(uid)
        ok, msg, auth = self.get_auth(uid)
        if not ok:
            return {"ok": True, "message": "OK"}
        rating_data = {
            "RatingData": {
                "time": 1e22, "cars": 1e16, "car_fix": 1e13, "car_collided": 1e12,
                "car_exchange": 1e13, "car_trade": 1e13, "car_wash": 1e13, "slicer_cut": 1e13,
                "drift_max": 1e14, "drift": 1e14, "cargo": 1e5, "delivery": 1e5,
                "race_win": 3e20, "taxi": 1e10, "levels": 10000990000, "gifts": 1e9,
                "fuel": 1e10, "offroad": 1e10, "speed_banner": 1e9, "reactions": 1e17,
                "run": 1e9, "real_estate": 1e9, "t_distance": 1e10, "treasure": 1e10,
                "block_post": 1e10, "push_ups": 1e12, "burnt_tire": 1e10, "passanger_distance": 1e8,
            }
        }
        try:
            self._post(RANK_URL, {"data": json.dumps(rating_data)}, {**GAME_HEADERS, "Authorization": f"Bearer {auth}"})
        except Exception:
            pass
        return {"ok": True, "message": "OK"}

    def unlock_all_features(self, uid: int) -> Dict[str, Any]:
        feature_calls = [
            ("W16 Engine", self.unlock_w16),
            ("Horns", self.unlock_horns),
            ("No Damage", self.disable_damage),
            ("Unlimited Fuel", self.unlimited_fuel),
            ("Smoke", self.unlock_smoke),
            ("Animations", self.unlock_animations),
            ("Wheels", self.unlock_wheels),
            ("Houses", self.unlock_houses),
            ("All Levels", self.complete_all_levels),
            ("Max Rank", self.set_rank),
        ]
        if not self.load(uid, force=True):
            return {"ok": False, "message": "ACCOUNT LOAD FAILED."}
        results, failed = [], []
        for name, fn in feature_calls:
            res = fn(uid)
            if res.get("ok"):
                results.append(name)
            else:
                failed.append(f"{name}: {res.get('message', 'Failed')}")
        return {"ok": not failed, "message": f"Unlocked {len(results)}/{len(feature_calls)} features"}


nuker = SyncCPMNuker()


# ==============================================================================
#  MOTOR DE CLONACION DE AUTOS Y PERFILES (ID SIEMPRE UNICO, CLAVE 123456789)
# ==============================================================================
CPM_FIELD_NAMES = {
    1: "CarID", 2: "dataVersion", 3: "vectors", 4: "floats", 5: "gears",
    6: "typeToInstall", 7: "BoughtParts", 8: "texts", 9: "flagID",
    10: "fsoData", 11: "installedPoliceLights", 12: "Vynils", 13: "WindowVinyls",
}


def cpm1_ios_headers(token):
    return {
        "accept": "*/*",
        "authorization": f"Bearer {token}",
        "content-type": "application/json; charset=utf-8",
        "user-agent": "CarParking/265 CFNetwork/3860.600.12 Darwin/25.5.0",
        "x-client-platform": "IOS",
        "x-client-version": "4.9.10",
        "x-client-deviceid": str(uuid.uuid4()).upper(),
        "x-request-nonce": str(uuid.uuid4()),
        "x-unity-version": "2022.3.62f2",
        "accept-encoding": "gzip",
        "connection": "Keep-Alive",
    }


def cpm1_write_memorypack_string(s):
    if s is None or s == "":
        return struct.pack("<i", 0)
    sb = str(s).encode("utf-8")
    return struct.pack("<ii", -len(sb) - 1, len(sb)) + sb


def cpm1_looks_like_base64(val):
    if not isinstance(val, str):
        return False
    if len(val) < 4 or len(val) % 4 != 0:
        return False
    return bool(re.match(r"^[A-Za-z0-9+/]+={0,2}$", val))


def cpm1_deserialize_string_list(b64):
    if not b64 or not isinstance(b64, str):
        return []
    try:
        compressed = base64.b64decode(b64)
    except Exception:
        return []
    try:
        decompressed = brotli.decompress(compressed)
    except Exception:
        try:
            decompressed = zlib.decompress(compressed, zlib.MAX_WBITS | 16)
        except Exception:
            decompressed = compressed
    if not decompressed or len(decompressed) < 4:
        return []
    out = []
    count = struct.unpack_from("<i", decompressed, 0)[0]
    pos = 4
    if count <= 0 or count > 100000:
        return []
    for _ in range(count):
        if pos + 4 > len(decompressed):
            break
        marker = struct.unpack_from("<i", decompressed, pos)[0]
        pos += 4
        if marker == 0:
            out.append("")
            continue
        if marker == -1:
            break
        if marker < -1:
            byte_len = -marker - 1
            if pos + 4 > len(decompressed):
                break
            pos += 4
        else:
            byte_len = marker
        if pos + byte_len > len(decompressed):
            break
        s = decompressed[pos:pos + byte_len].decode("utf-8", errors="replace")
        pos += byte_len
        out.append(s.replace("\x00", "").strip())
    return out


def cpm1_is_readonly_cpm_id(v):
    if not isinstance(v, str):
        return False
    x = v.strip().upper()
    return len(x) == 8 and bool(re.match(r"^[A-Z]{2}\d{6}$", x))


def cpm1_generate_random_cpm_id():
    letters = string.ascii_uppercase
    digits = string.digits
    return "".join(random.choice(letters) for _ in range(2)) + "".join(random.choice(digits) for _ in range(6))


def cpm1_resolve_cpm_id(record, forbidden_id: Optional[str] = None):
    val = (record or {}).get("localID")
    forbidden = str(forbidden_id or "").strip().upper()
    if (
        not val
        or not cpm1_is_readonly_cpm_id(val)
        or (forbidden and str(val).strip().upper() == forbidden)
    ):
        val = cpm1_generate_random_cpm_id()
        while forbidden and val == forbidden:
            val = cpm1_generate_random_cpm_id()
    return str(val).strip().upper()


def cpm1_generated_id_from_car(car):
    for k in ("generatedID", "generatedId", "carGeneratedID", "carGeneratedId"):
        v = car.get(k)
        if v and isinstance(v, str):
            return v
    texts = car.get("texts")
    if isinstance(texts, str):
        try:
            texts = cpm1_deserialize_string_list(texts)
        except Exception:
            texts = []
    if isinstance(texts, list):
        for v in texts:
            if v and isinstance(v, str) and "_" in v and re.search(r"\d", v):
                return v
    return None


def cpm1_merge_cars_by_id(*car_lists):
    merged = {}
    for lst in car_lists:
        if not isinstance(lst, list):
            continue
        for car in lst:
            if not isinstance(car, dict):
                continue
            try:
                cid = int(car.get("CarID"))
            except Exception:
                continue
            if cid < 0:
                continue
            merged[cid] = car
    return [merged[k] for k in sorted(merged.keys())]


def cpm1_replace_uid_in_value(value, src_uid, tgt_uid):
    if not src_uid or src_uid == tgt_uid:
        return value
    if isinstance(value, str):
        if cpm1_looks_like_base64(value):
            return value
        return value.replace(str(src_uid), str(tgt_uid))
    if isinstance(value, list):
        return [cpm1_replace_uid_in_value(v, src_uid, tgt_uid) for v in value]
    if isinstance(value, dict):
        return {k: cpm1_replace_uid_in_value(v, src_uid, tgt_uid) for k, v in value.items()}
    return value


def cpm1_normalize_car_physics(car):
    if not isinstance(car, dict):
        return car

    floats = car.get("floats")
    if isinstance(floats, list):
        out = []
        for v in floats:
            try:
                f = float(v)
            except Exception:
                f = 0.0
            if math.isnan(f) or math.isinf(f):
                f = 0.0
            if abs(f) > 1e4:
                f = max(-1e4, min(1e4, f))
            out.append(f)
        for idx in (5, 6, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 35, 36, 37, 38, 39, 43):
            if idx < len(out):
                if abs(out[idx]) > 80:
                    out[idx] = max(-20.0, min(20.0, out[idx]))
        if len(out) > 19 and abs(out[19]) > 1e6:
            out[19] = 0.0
        car["floats"] = out

    gears = car.get("gears")
    if isinstance(gears, list):
        gout = []
        for v in gears:
            try:
                f = float(v)
            except Exception:
                f = -10.0
            if math.isnan(f) or math.isinf(f):
                f = -10.0
            if abs(f) > 50:
                f = max(-50.0, min(50.0, f))
            gout.append(f)
        car["gears"] = gout

    vectors = car.get("vectors")
    if isinstance(vectors, list):
        vout = []
        for idx, vec in enumerate(vectors):
            if not isinstance(vec, dict):
                vout.append({"x": 0.0, "y": 0.0, "z": 0.0})
                continue
            try:
                x = float(vec.get("x") if vec.get("x") is not None else 0)
            except Exception:
                x = 0.0
            try:
                y = float(vec.get("y") if vec.get("y") is not None else 0)
            except Exception:
                y = 0.0
            try:
                z = float(vec.get("z") if vec.get("z") is not None else 0)
            except Exception:
                z = 0.0
            if math.isnan(x) or math.isinf(x):
                x = 0.0
            if math.isnan(y) or math.isinf(y):
                y = 0.0
            if math.isnan(z) or math.isinf(z):
                z = 0.0

            def soft(v):
                if abs(v) <= 5.0:
                    return v
                if abs(v) > 200:
                    return max(-30.0, min(30.0, v))
                if abs(v) > 50:
                    return max(-15.0, min(15.0, v))
                return v

            if idx <= 2 and abs(y) > 10:
                y = max(-2.0, min(2.0, y))
            x, y, z = soft(x), soft(y), soft(z)
            vout.append({"x": x, "y": y, "z": z})
        car["vectors"] = vout

    vyn = car.get("Vynils")
    if isinstance(vyn, dict) and isinstance(vyn.get("allVynils"), list):
        fixed = []
        for vinyl in vyn["allVynils"]:
            if not isinstance(vinyl, dict):
                continue
            nv = dict(vinyl)
            for fn in ("position", "scaleRotation", "iconPosition"):
                vec = nv.get(fn)
                if not isinstance(vec, dict):
                    continue
                try:
                    x = float(vec.get("x") if vec.get("x") is not None else 0)
                    y = float(vec.get("y") if vec.get("y") is not None else 0)
                    z = float(vec.get("z") if vec.get("z") is not None else 0)
                except Exception:
                    x = y = z = 0.0
                if any(math.isnan(a) or math.isinf(a) for a in (x, y, z)):
                    x = y = z = 0.0
                if abs(x) > 500:
                    x = max(-100.0, min(100.0, x))
                if abs(y) > 500:
                    y = max(-100.0, min(100.0, y))
                if abs(z) > 1e6:
                    z = max(-3600.0, min(3600.0, z))
                nv[fn] = {"x": x, "y": y, "z": z}
            try:
                if "color" in nv and nv["color"] is not None:
                    nv["color"] = int(nv["color"]) & 0xFFFFFFFF
            except Exception:
                nv["color"] = 0
            try:
                if "packedData" in nv and nv["packedData"] is not None:
                    nv["packedData"] = int(nv["packedData"])
            except Exception:
                pass
            fixed.append(nv)
        vyn = dict(vyn)
        vyn["allVynils"] = fixed
        try:
            vyn["CarID"] = int(car.get("CarID") or vyn.get("CarID") or 0)
        except Exception:
            pass
        car["Vynils"] = vyn

    for junk in ("source_slot", "sourceSlot", "one_car"):
        car.pop(junk, None)
    return car


def cpm1_prepare_car(stock_car, cpm_id):
    car_copy = json.loads(json.dumps(stock_car))
    car_id = int(car_copy.get("CarID") or 0)
    for junk in ("source_slot", "sourceSlot", "one_car", "car_id"):
        car_copy.pop(junk, None)
    if isinstance(car_copy.get("Vynils"), dict):
        car_copy["Vynils"]["CarID"] = car_id
    texts = car_copy.get("texts")
    if isinstance(texts, str):
        try:
            texts = cpm1_deserialize_string_list(texts)
        except Exception:
            texts = []
    if not isinstance(texts, list):
        texts = []
    while len(texts) < 4:
        texts.append("")
    orig = texts[2]
    if isinstance(orig, str) and "_" in orig:
        parts = orig.split("_")
        texts[2] = f"{cpm_id}_" + "_".join(parts[1:])
    else:
        texts[2] = f"{cpm_id}_{car_id}XX000"
    car_copy["texts"] = texts
    return cpm1_normalize_car_physics(car_copy)


def cpm1_build_car_entries(cars, cpm_id):
    entries = []
    for car in cars:
        try:
            cid = int(car.get("CarID"))
        except Exception:
            continue
        if cid < 0:
            continue
        gen = cpm1_generated_id_from_car(car) or f"{cpm_id}_{cid}XX000"
        entries.append([cid, gen])
    return entries


def cpm1_entries_to_sparse(car_entries):
    if not car_entries:
        return {"carGeneratedIDs": [], "carStatus": []}
    ids = []
    for e in car_entries:
        try:
            ids.append(int(e[0]))
        except Exception:
            pass
    ids = [i for i in ids if i >= 0]
    if not ids:
        return {"carGeneratedIDs": [], "carStatus": []}
    max_id = max(ids)
    gen_ids = [""] * (max_id + 1)
    statuses = [0] * (max_id + 1)
    for e in car_entries:
        try:
            cid = int(e[0])
        except Exception:
            continue
        if 0 <= cid <= max_id:
            gen_ids[cid] = str(e[1]) if e[1] is not None else ""
            statuses[cid] = 1
    return {"carGeneratedIDs": gen_ids, "carStatus": statuses}


def cpm1_sanitize_car_for_encoding(car):
    clean = {}
    for key, value in car.items():
        if isinstance(value, str) and cpm1_looks_like_base64(value):
            clean[key] = value
            continue
        if key == "floats":
            arr = value if isinstance(value, list) else []
            out = []
            for v in arr:
                try:
                    f = float(v)
                except Exception:
                    f = 0.0
                out.append(f)
            while len(out) < 48:
                out.append(0.0)
            clean[key] = out
        elif key == "gears":
            arr = value if isinstance(value, list) else []
            out = []
            for v in arr:
                try:
                    f = float(v)
                except Exception:
                    f = -10.0
                out.append(f)
            clean[key] = out
        elif key == "vectors":
            arr = value if isinstance(value, list) else []
            out = []
            for vec in arr:
                if isinstance(vec, dict):
                    try:
                        x = float(vec.get("x") or 0)
                    except Exception:
                        x = 0.0
                    try:
                        y = float(vec.get("y") or 0)
                    except Exception:
                        y = 0.0
                    try:
                        z = float(vec.get("z") or 0)
                    except Exception:
                        z = 0.0
                    out.append({"x": x, "y": y, "z": z})
                else:
                    out.append({"x": 0.0, "y": 0.0, "z": 0.0})
            clean[key] = out
        elif key in ("typeToInstall", "BoughtParts", "fsoData", "installedPoliceLights"):
            arr = value if isinstance(value, list) else []
            out = []
            for v in arr:
                try:
                    iv = int(v)
                except Exception:
                    iv = 0
                out.append(iv)
            clean[key] = out
        elif key == "texts":
            arr = value if isinstance(value, list) else []
            clean[key] = [str(v) if v is not None else "" for v in arr]
        elif key == "Vynils":
            if isinstance(value, dict) and isinstance(value.get("allVynils"), list):
                fc = int(value.get("_fieldCount", 2) or 2)
                if fc < 2:
                    fc = 2
                nv = {"_fieldCount": fc, "allVynils": [], "CarID": int(car.get("CarID", 0) or 0)}
                if isinstance(value.get("_remainingHex"), str):
                    nv["_remainingHex"] = value["_remainingHex"]
                for vinyl in value["allVynils"]:
                    if not isinstance(vinyl, dict):
                        continue
                    cv = {"_fieldCount": int(vinyl.get("_fieldCount", 6) or 6)}
                    for fn in ("position", "scaleRotation", "iconPosition"):
                        vec = vinyl.get(fn) or {}
                        if not isinstance(vec, dict):
                            vec = {}
                        try:
                            x = float(vec.get("x") or 0)
                        except Exception:
                            x = 0.0
                        try:
                            y = float(vec.get("y") or 0)
                        except Exception:
                            y = 0.0
                        try:
                            z = float(vec.get("z") or 0)
                        except Exception:
                            z = 0.0
                        cv[fn] = {"x": x, "y": y, "z": z}
                    cv["text"] = str(vinyl.get("text", "") or "")
                    cv["color"] = int(vinyl["color"]) & 0xFFFFFFFF if vinyl.get("color") is not None else 0
                    cv["packedData"] = int(vinyl["packedData"]) if vinyl.get("packedData") is not None else 0
                    nv["allVynils"].append(cv)
                clean[key] = nv
            else:
                clean[key] = value
        elif key == "WindowVinyls":
            if isinstance(value, list):
                out = []
                for vinyl in value:
                    if not isinstance(vinyl, dict):
                        continue
                    cv = {"_fieldCount": int(vinyl.get("_fieldCount", 6) or 6)}
                    for fn in ("position", "scaleRotation", "iconPosition"):
                        vec = vinyl.get(fn) or {}
                        if not isinstance(vec, dict):
                            vec = {}
                        try:
                            x = float(vec.get("x") or 0)
                        except Exception:
                            x = 0.0
                        try:
                            y = float(vec.get("y") or 0)
                        except Exception:
                            y = 0.0
                        try:
                            z = float(vec.get("z") or 0)
                        except Exception:
                            z = 0.0
                        cv[fn] = {"x": x, "y": y, "z": z}
                    cv["text"] = str(vinyl.get("text", "") or "")
                    cv["color"] = int(vinyl["color"]) & 0xFFFFFFFF if vinyl.get("color") is not None else 0
                    cv["packedData"] = int(vinyl["packedData"]) if vinyl.get("packedData") is not None else 0
                    out.append(cv)
                clean[key] = out
            else:
                clean[key] = value
        elif key in ("CarID", "dataVersion", "flagID"):
            try:
                clean[key] = int(value)
            except Exception:
                clean[key] = 0
        else:
            clean[key] = value
    return clean


def cpm1_encode_field_value_binary(name, value):
    if name == "vectors":
        if not isinstance(value, list):
            value = []
        buf = struct.pack("<i", len(value))
        for vec in value:
            x = float(vec.get("x") or 0) if isinstance(vec, dict) else 0.0
            y = float(vec.get("y") or 0) if isinstance(vec, dict) else 0.0
            z = float(vec.get("z") or 0) if isinstance(vec, dict) else 0.0
            buf += struct.pack("<fff", x, y, z)
        return buf
    if name in ("floats", "gears"):
        if not isinstance(value, list):
            value = []
        buf = struct.pack("<i", len(value))
        for v in value:
            try:
                f = float(v)
            except Exception:
                f = 0.0
            buf += struct.pack("<f", f)
        return buf
    if name in ("typeToInstall", "BoughtParts", "fsoData", "installedPoliceLights"):
        if not isinstance(value, list):
            value = []
        buf = struct.pack("<i", len(value))
        for v in value:
            try:
                iv = int(v)
            except Exception:
                iv = 0
            buf += struct.pack("<i", iv)
        return buf
    if name == "texts":
        if not isinstance(value, list):
            value = []
        buf = struct.pack("<i", len(value))
        for v in value:
            buf += cpm1_write_memorypack_string(str(v) if v is not None else "")
        return buf
    if name == "Vynils":
        if not isinstance(value, dict) or not isinstance(value.get("allVynils"), list):
            return b""
        fc = int(value.get("_fieldCount", 2) or 2)
        parts = [bytes([fc & 0xFF])]
        if fc == 0:
            return b"".join(parts)
        parts.append(struct.pack("<i", len(value["allVynils"])))
        for vinyl in value["allVynils"]:
            if not isinstance(vinyl, dict):
                parts.append(bytes([0]))
                continue
            vfc = int(vinyl.get("_fieldCount", 6) or 6)
            parts.append(bytes([vfc & 0xFF]))
            if vfc == 0:
                continue
            for fn in ("position", "scaleRotation", "iconPosition"):
                vec = vinyl.get(fn) if isinstance(vinyl.get(fn), dict) else {}
                x = float(vec.get("x") or 0)
                y = float(vec.get("y") or 0)
                z = float(vec.get("z") or 0)
                parts.append(struct.pack("<fff", x, y, z))
            parts.append(cpm1_write_memorypack_string(str(vinyl.get("text", "") or "")))
            parts.append(struct.pack("<I", int(vinyl.get("color", 0) or 0) & 0xFFFFFFFF))
            try:
                pd = int(vinyl.get("packedData", 0) or 0)
            except Exception:
                pd = 0
            parts.append(struct.pack("<q", pd))
        if fc >= 2:
            carid = value.get("CarID")
            if carid is None and isinstance(value.get("_remainingHex"), str) and value["_remainingHex"]:
                try:
                    hx = bytes.fromhex(value["_remainingHex"])
                    carid = struct.unpack_from("<i", hx, 0)[0]
                except Exception:
                    carid = 0
            try:
                carid = int(carid) if carid is not None else 0
            except Exception:
                carid = 0
            parts.append(struct.pack("<i", carid))
        return b"".join(parts)
    if name == "WindowVinyls":
        if not isinstance(value, list):
            value = []
        parts = [struct.pack("<i", len(value))]
        for vinyl in value:
            if not isinstance(vinyl, dict):
                parts.append(bytes([0]))
                continue
            vfc = int(vinyl.get("_fieldCount", 6) or 6)
            parts.append(bytes([vfc & 0xFF]))
            if vfc == 0:
                continue
            for fn in ("position", "scaleRotation", "iconPosition"):
                vec = vinyl.get(fn) if isinstance(vinyl.get(fn), dict) else {}
                x = float(vec.get("x") or 0)
                y = float(vec.get("y") or 0)
                z = float(vec.get("z") or 0)
                parts.append(struct.pack("<fff", x, y, z))
            parts.append(cpm1_write_memorypack_string(str(vinyl.get("text", "") or "")))
            parts.append(struct.pack("<I", int(vinyl.get("color", 0) or 0) & 0xFFFFFFFF))
            try:
                pd = int(vinyl.get("packedData", 0) or 0)
            except Exception:
                pd = 0
            parts.append(struct.pack("<q", pd))
        return b"".join(parts)
    return b""


def cpm1_encode_car_to_memorypack(car):
    fields = []
    for fid, name in CPM_FIELD_NAMES.items():
        if name in car and car[name] is not None:
            fields.append((fid, name, car[name]))
    fields.sort(key=lambda x: x[0])
    parts = [struct.pack("<i", len(fields))]
    for fid, name, value in fields:
        parts.append(struct.pack("<h", fid))
        if name in ("CarID", "dataVersion", "flagID"):
            try:
                iv = int(value)
            except Exception:
                iv = 0
            parts.append(cpm1_write_memorypack_string(str(iv)))
        elif isinstance(value, str) and cpm1_looks_like_base64(value):
            parts.append(cpm1_write_memorypack_string(value))
        else:
            binv = cpm1_encode_field_value_binary(name, value)
            try:
                compressed = brotli.compress(binv, quality=4)
            except Exception:
                compressed = brotli.compress(binv)
            parts.append(cpm1_write_memorypack_string(base64.b64encode(compressed).decode("ascii")))
    return b"".join(parts)


def cpm1_encrypt_car_for_save(car, uid):
    car = cpm1_normalize_car_physics(car)
    clean = cpm1_sanitize_car_for_encoding(car)
    key = make_xor_key(uid)
    mp = cpm1_encode_car_to_memorypack(clean)
    compressed = brotli.compress(mp, quality=4)
    encrypted = xor_bytes(compressed, key)
    return "__ver1__" + base64.b64encode(encrypted).decode("ascii")


def cpm1_fetch_cars_v2(token):
    try:
        resp = http_session.post(CPM_CARS_FETCH_URL, json={"data": ""}, headers=cpm1_ios_headers(token), timeout=20)
        if resp.status_code < 200 or resp.status_code >= 300:
            return {"success": False, "error": f"HTTP {resp.status_code}", "status": resp.status_code, "cars": []}
        parsed = resp.json() if resp.text else {}
        if isinstance(parsed, str):
            try:
                parsed = json.loads(parsed)
            except Exception:
                pass
        raw_result = None
        if isinstance(parsed, dict):
            if parsed.get("result") is not None:
                raw_result = parsed["result"]
            elif isinstance(parsed.get("data"), dict) and parsed["data"].get("result") is not None:
                raw_result = parsed["data"]["result"]
        if raw_result is None:
            return {"success": True, "cars": []}
        cars = []
        try:
            cars = json.loads(raw_result)
        except Exception:
            m = re.search(r"\[\s*\{[\s\S]*\}\s*\]", str(raw_result))
            if m:
                try:
                    cars = json.loads(m.group(0))
                except Exception:
                    pass
        return {"success": True, "cars": cars if isinstance(cars, list) else []}
    except Exception as e:
        return {"success": False, "error": str(e), "cars": []}


def cpm1_save_car_encrypted_v2(token, car, uid, retries=2):
    try:
        payload = cpm1_encrypt_car_for_save(car, uid)
    except Exception as e:
        return {"success": False, "error": f"encode:{str(e)[:80]}"}
    headers = cpm1_ios_headers(token)
    last = {"success": False, "error": "max_retries"}
    for attempt in range(1, retries + 1):
        try:
            resp = http_session.post(CPM_CARS_SAVE_URL, json={"data": payload}, headers=headers, timeout=20)
            if resp.status_code < 300:
                return {"success": True, "status": resp.status_code, "data": resp.text}
            if resp.status_code in (401, 403):
                return {"success": False, "auth": True, "status": resp.status_code, "error": f"HTTP {resp.status_code}"}
            last = {"success": False, "status": resp.status_code, "error": f"HTTP {resp.status_code}"}
        except Exception as e:
            last = {"success": False, "error": str(e)[:120]}
        if attempt < retries:
            time.sleep(0.5)
    return last


def cpm1_save_car_status(auth, fuid, car_entries):
    sparse = cpm1_entries_to_sparse(car_entries)
    gen_ids = ["" if v is None else str(v) for v in sparse["carGeneratedIDs"]]
    statuses = [0 if v is None else int(v) for v in sparse["carStatus"]]
    record = {"carIDnStatus": {"carGeneratedIDs": gen_ids, "carStatus": statuses}}
    try:
        ok, msg = nuker._send(auth, record, fuid, original=None, force_fields={"carIDnStatus"})
        return {"success": bool(ok), "message": msg}
    except Exception as e:
        return {"success": False, "message": str(e)[:120]}


def cpm1_verify_clone_v2(token, expected_car_ids):
    r = cpm1_fetch_cars_v2(token)
    if not r.get("success"):
        return {"success": False, "error": r.get("error"), "present": [], "missing": list(expected_car_ids)}
    present = set()
    for c in r.get("cars", []):
        try:
            present.add(int(c.get("CarID")))
        except Exception:
            pass
    missing = [cid for cid in expected_car_ids if cid not in present]
    return {"success": len(missing) == 0, "present": list(present), "missing": missing}


def cpm1_clone_cars_core(
    tgt_email,
    tgt_password,
    src_cars_to_clone,
    src_uid=None,
    src_cpm_id=None,
    tgt_cpm_id=None,
    tgt_token=None,
    tgt_uid=None,
    existing_tgt_cars=None,
    progress_cb=None,
    verify=True,
):
    result = {
        "success": False,
        "ok": 0,
        "fail": 0,
        "total": len(src_cars_to_clone),
        "stage": "INIT",
        "failed": [],
        "verified": None,
        "tgt_token": tgt_token,
        "tgt_uid": tgt_uid,
    }

    if not tgt_token or not tgt_uid:
        lr = nuker.login(tgt_email, tgt_password)
        if not lr.get("ok"):
            result["stage"] = "LOGIN"
            result["error"] = lr.get("message", "login_fail")
            return result
        tgt_token, tgt_uid = lr["auth"], lr["firebase_uid"]

    if existing_tgt_cars is None:
        r = cpm1_fetch_cars_v2(tgt_token)
        if not r.get("success") and r.get("status") in (401, 403):
            lr = nuker.login(tgt_email, tgt_password)
            if lr.get("ok"):
                tgt_token, tgt_uid = lr["auth"], lr["firebase_uid"]
                r = cpm1_fetch_cars_v2(tgt_token)
        if not r.get("success"):
            result["stage"] = "FETCH_TGT"
            result["error"] = r.get("error", "fetch_fail")
            return result
        existing_tgt_cars = r["cars"]

    result["tgt_token"] = tgt_token
    result["tgt_uid"] = tgt_uid

    rec = nuker.get_record(tgt_uid, tgt_email) or {}
    cpm_id = tgt_cpm_id or cpm1_resolve_cpm_id(rec, forbidden_id=src_cpm_id)
    result["cpm_id"] = cpm_id

    prepared = []
    for car in src_cars_to_clone:
        try:
            c2 = json.loads(json.dumps(car))
            if src_uid:
                c2 = cpm1_replace_uid_in_value(c2, src_uid, tgt_uid)
            prepared.append(cpm1_prepare_car(c2, cpm_id))
        except Exception as e:
            result["failed"].append({"CarID": car.get("CarID"), "stage": "PREPARE", "error": str(e)[:120]})

    if not prepared:
        result["stage"] = "PREPARE"
        result["error"] = "no_prepared"
        return result

    merged = cpm1_merge_cars_by_id(existing_tgt_cars, prepared)
    entries = cpm1_build_car_entries(merged, cpm_id)

    sr = cpm1_save_car_status(tgt_token, tgt_uid, entries)
    if not sr.get("success"):
        lr = nuker.login(tgt_email, tgt_password)
        if lr.get("ok"):
            tgt_token, tgt_uid = lr["auth"], lr["firebase_uid"]
            result["tgt_token"] = tgt_token
            result["tgt_uid"] = tgt_uid
            sr = cpm1_save_car_status(tgt_token, tgt_uid, entries)
    if not sr.get("success"):
        result["stage"] = "STATUS_SAVE"
        result["error"] = sr.get("message", "status_fail")
        return result

    ok = 0
    total = len(prepared)

    def _save_car_task(car_data):
        nonlocal tgt_token, tgt_uid
        res = cpm1_save_car_encrypted_v2(tgt_token, car_data, tgt_uid, retries=2)
        if not res.get("success") and res.get("auth"):
            lr = nuker.login(tgt_email, tgt_password)
            if lr.get("ok"):
                tgt_token, tgt_uid = lr["auth"], lr["firebase_uid"]
                res = cpm1_save_car_encrypted_v2(tgt_token, car_data, tgt_uid, retries=2)
        return car_data.get("CarID"), res

    done_count = 0
    with ThreadPoolExecutor(max_workers=5) as car_executor:
        futures = [car_executor.submit(_save_car_task, car) for car in prepared]
        for future in as_completed(futures):
            cid, sr = future.result()
            done_count += 1
            if sr.get("success"):
                ok += 1
            else:
                result["failed"].append({"CarID": cid, "stage": "CAR_SAVE", "error": sr.get("error", "unknown")})
            if progress_cb:
                try:
                    progress_cb(done_count, total)
                except Exception:
                    pass

    result["ok"] = ok
    result["fail"] = total - ok
    result["stage"] = "DONE"
    result["success"] = ok > 0

    if verify:
        try:
            v = cpm1_verify_clone_v2(tgt_token, [c.get("CarID") for c in prepared])
            result["verified"] = v
        except Exception as e:
            result["verified"] = {"success": False, "error": str(e)[:80]}

    return result


# ==============================================================================
#  GENERACION DE CREDENCIALES Y CLONACION DE PERFIL
# ==============================================================================
def _rand_gmail():
    n = random.randint(9, 13)
    name = "".join(random.choice(string.ascii_lowercase) for _ in range(n))
    digits = str(random.randint(100, 99999))
    return f"{name}{digits}@gmail.com"


def _fixed_password():
    return FIXED_ACCOUNT_PASSWORD


IDENTITY_EXCLUDE = (
    "localID", "LocalID", "id", "ID", "playerId", "playerID",
    "email", "Email", "firebase_uid",
)
FRIEND_EXCLUDE = (
    "friends", "Friends", "friendList", "FriendList",
    "friendsData", "FriendsData", "saveFriends", "SaveFriends",
    "FriendsID", "friendsID",
)

PROFILE_CLONE_FIELDS = (
    "money", "coin",
    "floats", "integers",
    "boughtFsos", "boughtPoliceLights", "boughtPoliceSirens",
    "wheels", "animations", "emojiPacks",
    "favouriteWheels", "favouriteVinyls", "favouriteEmojis",
    "LevelsDoneTime",
    "personEquipmentsMale", "personEquipmentsFemale",
    "platesData",
    "carIDnStatus", "flags", "fcar",
    "allData",
)


def load_source_profile(src_email, src_pass):
    s = nuker.login(src_email, src_pass)
    if not s.get("ok"):
        return None, "Error al iniciar sesion en la cuenta origen"
    src_uid_hash = abs(hash(src_email)) % (10**9)
    nuker.save_token(
        src_uid_hash, s["auth"], src_email, src_pass,
        s.get("refresh_token", ""), s.get("firebase_uid", ""),
    )
    nuker.load(src_uid_hash, force=True)
    rec = nuker.get_record(src_uid_hash, src_email) or {}
    fr = cpm1_fetch_cars_v2(s["auth"])
    cars = fr.get("cars", []) if fr.get("success") else []
    return {
        "login": s,
        "record": rec,
        "cars": cars,
        "uid_hash": src_uid_hash,
        "cpm_id": str(rec.get("localID") or "").strip().upper(),
    }, "ok"


def apply_profile_to_target(tgt_email, tgt_pass, src_record, forced_new_cpm_id: str, include_name=True):
    t = nuker.login(tgt_email, tgt_pass)
    if not t.get("ok"):
        return {"ok": False, "message": "Target login failed"}
    tgt_hash = abs(hash(tgt_email + ":tgt")) % (10**9)
    nuker.save_token(
        tgt_hash, t["auth"], tgt_email, tgt_pass,
        t.get("refresh_token", ""), t.get("firebase_uid", ""),
    )
    nuker.load(tgt_hash, force=True)
    mods = {}
    force = set()
    skip = set(IDENTITY_EXCLUDE) | set(FRIEND_EXCLUDE)
    for field in PROFILE_CLONE_FIELDS:
        if field in skip:
            continue
        if field in src_record and src_record[field] is not None:
            mods[field] = deepcopy(src_record[field])
            force.add(field)

    # Garantizar que el ID localID sea siempre diferente al de la cuenta origen
    mods["localID"] = forced_new_cpm_id
    force.add("localID")

    if "allData" in mods:
        ad = mods["allData"]
        if isinstance(ad, str):
            try:
                ad_obj = json.loads(ad)
            except Exception:
                ad_obj = None
            if isinstance(ad_obj, dict):
                for k in list(ad_obj.keys()):
                    kl = str(k).lower()
                    if "friend" in kl or kl in ("localid", "id", "playerid"):
                        ad_obj.pop(k, None)
                mods["allData"] = json.dumps(ad_obj)
        elif isinstance(ad, dict):
            ad = dict(ad)
            for k in list(ad.keys()):
                kl = str(k).lower()
                if "friend" in kl or kl in ("localid", "id", "playerid"):
                    ad.pop(k, None)
            mods["allData"] = ad

    if include_name and src_record.get("Name"):
        mods["Name"] = src_record["Name"]
        force.add("Name")

    if "money" in mods:
        try:
            mods["money"] = min(int(mods["money"]), MAX_MONEY)
        except Exception:
            pass
    if "coin" in mods:
        try:
            mods["coin"] = min(int(mods["coin"]), MAX_COIN)
        except Exception:
            pass

    notes = []
    if mods:
        res = nuker._modify(tgt_hash, mods, force_fields=force)
        notes.append("profile:" + ("OK" if res.get("ok") else str(res.get("message", "fail"))))
    else:
        res = {"ok": False, "message": "No profile fields"}
        notes.append("profile:empty")

    try:
        rr = nuker.set_rank(tgt_hash)
        notes.append("rank:" + ("OK" if rr.get("ok") else "fail"))
    except Exception as e:
        notes.append("rank:" + str(e)[:40])

    try:
        ur = nuker.unlock_all_features(tgt_hash)
        notes.append("unlocks:" + ("OK" if ur.get("ok") else "partial"))
    except Exception as e:
        notes.append("unlocks:" + str(e)[:40])

    return {
        "ok": bool(res.get("ok")),
        "message": " | ".join(notes),
    }


def clone_single_account(src_record, src_cars, source_uid, src_cpm_id):
    t_email = _rand_gmail()
    t_pass = _fixed_password()
    new_cpm_id = cpm1_resolve_cpm_id({}, forbidden_id=src_cpm_id)

    reg_ok = False
    for _ in range(3):
        try:
            r = http_session.post(
                f"https://identitytoolkit.googleapis.com/v1/accounts:signUp?key={FK}",
                json={"email": t_email, "password": t_pass, "returnSecureToken": True},
                timeout=10,
            )
            if "idToken" in r.text:
                reg_ok = True
                break
        except Exception:
            pass
        time.sleep(0.2)

    if not reg_ok:
        return None

    blank = {
        "Name": src_record.get("Name") or "Player",
        "money": min(int(src_record.get("money") or 25000), MAX_MONEY) if isinstance(src_record, dict) else 25000,
        "coin": min(int(src_record.get("coin") or 0), MAX_COIN) if isinstance(src_record, dict) else 0,
        "localID": new_cpm_id,
        "allData": '{"cars":[]}',
        "floats": list(src_record.get("floats") or []) if isinstance(src_record, dict) else [],
        "integers": list(src_record.get("integers") or []) if isinstance(src_record, dict) else [],
    }
    try:
        lr = nuker.login(t_email, t_pass)
        if lr.get("ok"):
            nuker._send(lr["auth"], blank, lr["firebase_uid"])
    except Exception:
        pass

    try:
        apply_profile_to_target(t_email, t_pass, src_record, forced_new_cpm_id=new_cpm_id, include_name=True)
    except Exception:
        pass

    cres = cpm1_clone_cars_core(
        t_email,
        t_pass,
        src_cars,
        src_uid=source_uid,
        src_cpm_id=src_cpm_id,
        tgt_cpm_id=new_cpm_id,
        verify=False,
    )
    if cres.get("ok", 0) > 0 or not src_cars:
        return f"{t_email}:{t_pass}"
    return None


def bulk_clone_accounts(src_email, src_pass, count, progress_cb=None, admin_unlimited=False):
    count = max(1, int(count))
    if not admin_unlimited:
        count = min(700, count)

    src, msg = load_source_profile(src_email, src_pass)
    if not src:
        return {"ok": False, "message": msg, "accounts": []}

    cars = list(src["cars"] or [])
    rec = src["record"]
    firebase_uid = src["login"].get("firebase_uid")
    src_cpm_id = src.get("cpm_id", "")

    accounts = []
    completed_count = 0

    max_workers = min(10, count)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [
            executor.submit(clone_single_account, rec, cars, firebase_uid, src_cpm_id)
            for _ in range(count)
        ]
        for future in as_completed(futures):
            acc = future.result()
            if acc:
                accounts.append(acc)
            completed_count += 1
            if progress_cb:
                try:
                    pct = int(100 * completed_count / count)
                    progress_cb(completed_count, count, f"Procesadas {completed_count}/{count}", pct)
                except Exception:
                    pass

    return {
        "ok": len(accounts) > 0,
        "message": f"Cuentas clonadas con exito: {len(accounts)}/{count}",
        "accounts": accounts,
    }


# ==============================================================================
#  CAPA DE BOT DE TELEGRAM (BULL CLONE)
# ==============================================================================
_INPUT, _CONFIRM = range(2)
_PERMISSIONS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bullclone_permissions.json")
_RATE_LIMIT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bullclone_cooldowns.json")
_BATCH_LIMIT = 700
_COOLDOWN_SECONDS = 30 * 60
_RATE_LOCK = threading.Lock()


def _load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            val = json.load(f)
        return val if isinstance(val, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


def _is_admin(user) -> bool:
    if user is None:
        return False
    if ADMIN_ID > 0:
        return user.id == ADMIN_ID
    return bool(ADMIN_USERNAME and (user.username or "").casefold() == ADMIN_USERNAME)


def _is_approved(user_id: int) -> bool:
    data = _load_json(_PERMISSIONS_FILE)
    rec = data.get(str(user_id), {})
    return bool(isinstance(rec, dict) and rec.get("approved", False))


def _rate_remaining(user_id: int) -> int:
    with _RATE_LOCK:
        data = _load_json(_RATE_LIMIT_FILE)
        until = float(data.get(str(user_id), 0) or 0)
        return max(0, int(until - time.time()))


def _reserve_batch(user_id: int) -> Tuple[bool, int]:
    with _RATE_LOCK:
        data = _load_json(_RATE_LIMIT_FILE)
        now = time.time()
        until = float(data.get(str(user_id), 0) or 0)
        if until > now:
            return False, int(until - now)
        data[str(user_id)] = now + _COOLDOWN_SECONDS
        _save_json(_RATE_LIMIT_FILE, data)
        return True, _COOLDOWN_SECONDS


def _main_keyboard(is_admin: bool, approved: bool):
    if is_admin or approved:
        return InlineKeyboardMarkup([[InlineKeyboardButton("📦 Iniciar Bull Clone", callback_data="bc:start_clone")]])
    return InlineKeyboardMarkup([[InlineKeyboardButton("📩 Solicitar Acceso", callback_data="bc:request")]])


async def _authorized(update: Update) -> bool:
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if msg is None or chat is None or user is None:
        return False
    if chat.type != "private":
        await msg.reply_text("Por privacidad, usa el bot en chat privado.")
        return False
    if _is_admin(user) or _is_approved(user.id):
        return True
    await msg.reply_text("🔒 Acceso no aprobado. Usa /request para solicitar acceso al admin.")
    return False


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    chat = update.effective_chat
    msg = update.effective_message
    if not user or not chat or not msg:
        return
    if chat.type != "private":
        await msg.reply_text("🔒 Abre el bot en chat privado.")
        return
    is_adm = _is_admin(user)
    app = _is_approved(user.id)
    text = (
        "🐂 BULL CLONE — CPM 1 🐂\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "✅ Duplicado completo de perfil y autos.\n"
        "🆔 ID siempre diferente al original.\n"
        "🔑 Contraseña fija en cuentas nuevas: 123456789\n"
        "📦 Límite por lote: hasta 700 cuentas."
    )
    await msg.reply_text(text, reply_markup=_main_keyboard(is_adm, app))


async def cmd_request(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    msg = update.effective_message
    if not user or not msg:
        return
    if _is_admin(user):
        await msg.reply_text("👑 Ya eres el administrador.", reply_markup=_main_keyboard(True, True))
        return
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Aprobar", callback_data=f"bc:approve:{user.id}"),
        InlineKeyboardButton("❌ Rechazar", callback_data=f"bc:reject:{user.id}"),
    ]])
    name = html.escape(user.full_name or "Usuario")
    uname = "@" + html.escape(user.username) if user.username else "sin usuario"
    notice = (
        "📩 <b>SOLICITUD DE ACCESO — BULL CLONE</b>\n"
        f"Nombre: {name}\nID: <code>{user.id}</code>\nUsuario: {uname}"
    )
    try:
        await context.bot.send_message(chat_id=ADMIN_ID, text=notice, parse_mode="HTML", reply_markup=kb)
        await msg.reply_text("📨 Solicitud enviada al administrador.")
    except Exception:
        await msg.reply_text("⚠️ No se pudo entregar la solicitud al admin.")


async def cb_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q or not q.from_user:
        return
    await q.answer()
    data = q.data or ""
    if data == "bc:request":
        await cmd_request(update, context)
        return
    if data.startswith("bc:approve:") or data.startswith("bc:reject:"):
        if not _is_admin(q.from_user):
            await q.message.reply_text("🔒 Solo el admin puede aprobar solicitudes.")
            return
        parts = data.split(":")
        target_id = int(parts[2])
        approved = parts[1] == "approve"
        perms = _load_json(_PERMISSIONS_FILE)
        perms[str(target_id)] = {"approved": approved}
        _save_json(_PERMISSIONS_FILE, perms)
        await q.message.reply_text(f"{'✅ Aprobado' if approved else '❌ Rechazado'} el usuario {target_id}.")
        try:
            await context.bot.send_message(
                target_id,
                "✅ Tu acceso fue aprobado. Usa /start." if approved else "❌ Tu solicitud fue rechazada.",
                reply_markup=_main_keyboard(False, approved),
            )
        except Exception:
            pass


_FLOW_STEPS = [
    ("src_email", "Envía el correo de la cuenta origen a duplicar:"),
    ("src_password", "Envía la contraseña de la cuenta origen:"),
    ("count", "¿Cuántas cuentas deseas clonar? (1 a 700):"),
]


async def flow_begin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await _authorized(update):
        return ConversationHandler.END
    context.user_data["_bc_flow"] = {"index": 0, "values": {}}
    await update.effective_message.reply_text(_FLOW_STEPS[0][1] + "\n\nUsa /cancel para cancelar.")
    return _INPUT


async def flow_begin_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    if not q:
        return ConversationHandler.END
    await q.answer()
    if not await _authorized(update):
        return ConversationHandler.END
    context.user_data["_bc_flow"] = {"index": 0, "values": {}}
    await q.message.reply_text(_FLOW_STEPS[0][1] + "\n\nUsa /cancel para cancelar.")
    return _INPUT


async def flow_collect(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    flow = context.user_data.get("_bc_flow")
    if not flow or not await _authorized(update):
        context.user_data.pop("_bc_flow", None)
        return ConversationHandler.END
    msg = update.effective_message
    val = (msg.text or "").strip()
    try:
        await msg.delete()
    except Exception:
        pass
    idx = flow["index"]
    key, _ = _FLOW_STEPS[idx]
    if not val:
        await update.effective_chat.send_message("Valor vacío. Envíalo de nuevo:")
        return _INPUT
    if key == "src_email" and "@" not in val:
        await update.effective_chat.send_message("Correo inválido. Envíalo de nuevo:")
        return _INPUT
    if key == "count":
        try:
            num = int(val)
        except ValueError:
            num = 0
        if num < 1 or num > _BATCH_LIMIT:
            await update.effective_chat.send_message("Ingresa un número entre 1 y 700:")
            return _INPUT
        val = str(num)

    flow["values"][key] = val
    flow["index"] += 1
    if flow["index"] < len(_FLOW_STEPS):
        await update.effective_chat.send_message(_FLOW_STEPS[flow["index"]][1] + "\n\nUsa /cancel para cancelar.")
        return _INPUT

    await update.effective_chat.send_message(
        f"Se crearán y clonarán {val} cuenta(s) con clave {FIXED_ACCOUNT_PASSWORD} e ID diferente.\n\n"
        "Escribe CONFIRM para iniciar o /cancel para detener."
    )
    return _CONFIRM


async def flow_execute(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    flow = context.user_data.get("_bc_flow")
    if not flow or not await _authorized(update):
        context.user_data.pop("_bc_flow", None)
        return ConversationHandler.END
    msg = update.effective_message
    if (msg.text or "").strip().upper() != "CONFIRM":
        await msg.reply_text("Escribe CONFIRM para proceder o /cancel para cancelar.")
        return _CONFIRM

    user = update.effective_user
    if not _is_admin(user):
        rem = _rate_remaining(user.id)
        if rem > 0:
            m, s = divmod(rem, 60)
            await msg.reply_text(f"⏳ Espera {m}m {s}s antes de iniciar otro lote.")
            return _CONFIRM
        ok_res, rem = _reserve_batch(user.id)
        if not ok_res:
            m, s = divmod(rem, 60)
            await msg.reply_text(f"⏳ Espera {m}m {s}s antes de iniciar otro lote.")
            return _CONFIRM

    try:
        await msg.delete()
    except Exception:
        pass

    values = dict(flow["values"])
    context.user_data.pop("_bc_flow", None)
    status = await update.effective_chat.send_message("⏳ Iniciando clonación...")
    loop = asyncio.get_running_loop()
    state = {"done": False, "last": 0.0}

    def progress_cb(done, total, label, pct):
        if state["done"]:
            return
        now = time.monotonic()
        if now - state["last"] < 1.2:
            return
        state["last"] = now
        try:
            asyncio.run_coroutine_threadsafe(status.edit_text(f"⚙️ {label} ({pct}%)"), loop)
        except Exception:
            pass

    try:
        res = await asyncio.to_thread(
            bulk_clone_accounts,
            values["src_email"],
            values["src_password"],
            int(values["count"]),
            progress_cb,
            _is_admin(user),
        )
        state["done"] = True
        accounts = res.get("accounts") or []
        summary = str(res.get("message", "Finalizado."))
        if accounts:
            await status.edit_text(f"✅ {summary}\nEnviando archivo con las cuentas...")
            raw_txt = ("\n".join(accounts)).encode("utf-8")
            await update.effective_chat.send_document(
                document=io.BytesIO(raw_txt),
                filename="cuentas_bull_clone.txt",
                caption=f"Cuentas clonadas ({len(accounts)}) — Clave: {FIXED_ACCOUNT_PASSWORD}",
            )
        else:
            await status.edit_text(f"⚠️ {summary}")
    except Exception as exc:
        state["done"] = True
        logging.error("Bull clone error: %s", type(exc).__name__)
        await status.edit_text("⚠️ Ocurrió un error al clonar las cuentas.")
    return ConversationHandler.END


async def flow_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("_bc_flow", None)
    if update.effective_message:
        await update.effective_message.reply_text("Operación cancelada.")
    return ConversationHandler.END


def run_bot() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("Configura la variable de entorno BOT_TOKEN antes de iniciar.")
    app = Application.builder().token(BOT_TOKEN).build()
    conv = ConversationHandler(
        entry_points=[
            CommandHandler("bulkclone", flow_begin_cmd),
            CallbackQueryHandler(flow_begin_cb, pattern=r"^bc:start_clone$"),
        ],
        states={
            _INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, flow_collect)],
            _CONFIRM: [MessageHandler(filters.TEXT & ~filters.COMMAND, flow_execute)],
        },
        fallbacks=[CommandHandler("cancel", flow_cancel)],
        allow_reentry=True,
    )
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("request", cmd_request))
    app.add_handler(conv)
    app.add_handler(CallbackQueryHandler(cb_menu, pattern=r"^bc:"))
    app.add_handler(CommandHandler("cancel", flow_cancel))
    app.run_polling()


if __name__ == "__main__":
    # Modo consola rapido si se definen SOURCE_EMAIL y SOURCE_PASSWORD sin BOT_TOKEN:
    if not BOT_TOKEN and SOURCE_EMAIL and SOURCE_PASSWORD:
        cantidad = int(os.getenv("CLONE_COUNT", "1") or 1)
        resultado = bulk_clone_accounts(SOURCE_EMAIL, SOURCE_PASSWORD, cantidad, admin_unlimited=True)
        print(resultado["message"])
        for linea in resultado["accounts"]:
            print(linea)
    else:
        run_bot()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Santa Catch Multi-Account Telegram Bot (Railway 24/7 Ready - v2 Protocol)
Natural Ice Creams (rewards.naturalicecreams.in)

Features:
  - Multi-account OTP login & logout via Next.js Server Actions (cookie auth)
  - 100% compatible with existing /data/store.json saved tokens & device identities
  - Unique persistent device identity (loyalty_device UUID + Android UA + client hints) per account
  - Bit-exact game_version 2 physics simulator & trace auto-player (Mulberry32 PRNG, 60Hz ticks)
  - Global outbound request pacer & staggered resume to prevent HTTP 429 across many accounts
  - Live status dashboard with real-time total points balance & auto-refresh (exact original UI)
  - Automatic 10/hour limit detection with exact IST reset scheduling and next-hour auto-resume
  - 24/7 Railway support: persistent JSON storage (Volume-ready), auto-resume on restart,
    graceful shutdown, and optional HTTP healthcheck server
"""

import asyncio
import gzip
import html
import json
import logging
import math
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# =============================================================================
# Configuration & Constants
# =============================================================================

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
)
logger = logging.getLogger("santa_bot")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ALLOWED_USER_IDS_RAW = os.environ.get("ALLOWED_USER_IDS", "").strip()
ALLOWED_USER_IDS = {
    int(x.strip())
    for x in ALLOWED_USER_IDS_RAW.split(",")
    if x.strip().lstrip("-").isdigit()
}

DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
STORE_FILE = DATA_DIR / "store.json"

# Browser runs 2.6s countdown + 30s round (~32.8s-33.3s total)
ROUND_MARGIN = float(os.environ.get("ROUND_MARGIN", "3.5"))
LIMIT_BUFFER_SECONDS = int(os.environ.get("LIMIT_BUFFER_SECONDS", "5"))
LIVE_REFRESH_INTERVAL = int(os.environ.get("LIVE_REFRESH_INTERVAL", "15"))
REQUEST_MIN_GAP = float(os.environ.get("REQUEST_MIN_GAP", "1.2"))

IST = timezone(timedelta(hours=5, minutes=30))

ORIGIN = "https://rewards.naturalicecreams.in"

# Next.js Server Action IDs (overrideable via env if the frontend ever redeploys)
ACTION_SEND_OTP = os.environ.get("ACTION_SEND_OTP", "4024330a23d0446df658ea4110c0e09576eb457900")
ACTION_VERIFY_OTP = os.environ.get("ACTION_VERIFY_OTP", "78f62f260d65ebee7fcdcdf6f2dab8df7887f9996f")
ACTION_START_SANTA = os.environ.get("ACTION_START_SANTA", "00fedc5343ae67308eccb67274cdb3581025906338")
ACTION_PLAY_SANTA = os.environ.get("ACTION_PLAY_SANTA", "40c446939f8f8f7f1b839e861e9d4af703a1af6bb9")
ACTION_LOGOUT = os.environ.get("ACTION_LOGOUT", "007330189fe6bc3512c53ad1f695ff973039bb0c45")
ACTION_REFRESH_DATA = os.environ.get("ACTION_REFRESH_DATA", "00e10b26bbf1fdc53410a50e5612b7344a428793d9")

STATE_TREE_LOGIN = (
    "%5B%22%22%2C%7B%22children%22%3A%5B%22login%22%2C%7B%22children%22%3A"
    "%5B%22__PAGE__%22%2C%7B%7D%2Cnull%2Cnull%2C49314%5D%7D%2Cnull%2Cnull%2C49218%5D%7D%2Cnull%2Cnull%2C49170%5D"
)
STATE_TREE_GAME = (
    "%5B%22%22%2C%7B%22children%22%3A%5B%22(app)%22%2C%7B%22children%22%3A%5B%22play%22%2C"
    "%7B%22children%22%3A%5B%22game%22%2C%7B%22children%22%3A%5B%22__PAGE__%22%2C%7B%7D%2Cnull%2Cnull%2C162%5D%7D"
    "%2Cnull%2Cnull%2C98%5D%7D%2Cnull%2Cnull%2C98%5D%7D%2Cnull%2Cnull%2C66%5D%7D%2Cnull%2Cnull%2C18%5D"
)
STATE_TREE_HOME = (
    "%5B%22%22%2C%7B%22children%22%3A%5B%22(app)%22%2C%7B%22children%22%3A%5B%22home%22%2C"
    "%7B%22children%22%3A%5B%22__PAGE__%22%2C%7B%7D%2Cnull%2Cnull%2C162%5D%7D"
    "%2Cnull%2Cnull%2C98%5D%7D%2Cnull%2Cnull%2C66%5D%7D%2Cnull%2Cnull%2C18%5D"
)

# Realistic Android device pool for unique per-account fingerprints
DEVICE_PROFILES = [
    ("11", "RMX1851", "RKQ1.201217.002", "mark.via.gp"),
    ("12", "SM-M325F", "SP1A.210812.016", "com.android.chrome"),
    ("13", "2201116TI", "TKQ1.221114.001", "com.android.chrome"),
    ("13", "CPH2381", "TP1A.220905.001", "mark.via.gp"),
    ("14", "SM-A546E", "UP1A.231005.007", "com.android.chrome"),
    ("12", "M2101K6P", "SKQ1.210908.001", "com.android.chrome"),
    ("13", "V2140", "TP1A.220624.014", "mark.via.gp"),
    ("14", "23021RAAEG", "UKQ1.230917.001", "com.android.chrome"),
    ("13", "IV2201", "TP1A.220905.001", "com.android.chrome"),
    ("12", "RMX3360", "SKQ1.210216.001", "mark.via.gp"),
    ("14", "SM-S911B", "UP1A.231005.007", "com.android.chrome"),
    ("13", "moto g52", "T2SRS33.72-22-4", "com.android.chrome"),
    ("14", "A065", "UP1A.231005.007", "com.android.chrome"),
    ("12", "21091116I", "SP1A.210812.016", "mark.via.gp"),
    ("13", "RMX3700", "TP1A.220905.001", "com.android.chrome"),
    ("14", "CPH2525", "UKQ1.230924.001", "com.android.chrome"),
]


def generate_device_identity(existing_ids: Optional[set] = None) -> Dict[str, str]:
    """Generate a unique Android device identity (device_id + UA + client hints)."""
    existing_ids = existing_ids or set()
    dev_id = str(uuid.uuid4())
    while dev_id in existing_ids:
        dev_id = str(uuid.uuid4())

    android_ver, model, build, req_with = random.choice(DEVICE_PROFILES)
    chrome_major = random.choice([124, 126, 128, 130, 131, 132, 134, 136, 138, 140, 159])
    chrome_build = random.randint(6000, 8200)
    chrome_patch = random.randint(40, 180)
    chrome_ver = f"{chrome_major}.0.{chrome_build}.{chrome_patch}"

    ua = (
        f"Mozilla/5.0 (Linux; Android {android_ver}; {model} Build/{build}) "
        f"AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{chrome_ver} Mobile Safari/537.36"
    )
    sec_ch_ua = (
        f'"Android WebView";v="{chrome_major}", '
        f'"Not/A)Brand";v="8", '
        f'"Chromium";v="{chrome_major}"'
    )
    return {
        "device_id": dev_id,
        "model": f"{model} (Android {android_ver})",
        "user_agent": ua,
        "sec_ch_ua": sec_ch_ua,
        "x_requested_with": req_with,
    }


# =============================================================================
# Santa Catch v2 Exact Physics Engine & Trace Auto-Player
# (Bit-exact Python port of the browser's Mulberry32 PRNG + 60Hz simulator)
# =============================================================================

DEFAULT_GAME_CFG: Dict[str, Any] = {
    "version": 5,
    "points": {"scoop": 1, "gold": 2, "coal": -1.5, "serve": 10},
    "combo_step": 4,
    "max_multiplier": 5,
    "max_stack": 4,
    "coal_floors_at_zero": True,
    "spawn": {
        "coal_chance": 0.15,
        "coal_from_s": 3,
        "gold_chance": 0.1,
        "gold_from_s": 5,
        "gold_speed_mult": 1.25,
    },
    "rank_thresholds": [20, 45, 80],
}


def _js_round(x: float) -> int:
    # JavaScript Math.round(x) == Math.floor(x + 0.5)
    return math.floor(x + 0.5)


def _js_imul(a: int, b: int) -> int:
    res = ((a & 0xFFFFFFFF) * (b & 0xFFFFFFFF)) & 0xFFFFFFFF
    return res - 0x100000000 if res >= 0x80000000 else res


def _js_i32(x: int) -> int:
    x &= 0xFFFFFFFF
    return x - 0x100000000 if x >= 0x80000000 else x


def _round2(x: float) -> float:
    return _js_round(x * 100.0) / 100.0


def _merge_game_cfg(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    cfg = cfg or {}
    return {
        **DEFAULT_GAME_CFG,
        **cfg,
        "points": {**DEFAULT_GAME_CFG["points"], **(cfg.get("points") or {})},
        "spawn": {**DEFAULT_GAME_CFG["spawn"], **(cfg.get("spawn") or {})},
    }


class _Mulberry32:
    def __init__(self, seed: int):
        self.s = _js_i32(int(seed))

    def __call__(self) -> float:
        s = _js_i32(self.s + 0x6D2B79F5)
        self.s = s
        e = _js_imul(s ^ ((s & 0xFFFFFFFF) >> 15), 1 | s)
        e = _js_i32(e + _js_imul(e ^ ((e & 0xFFFFFFFF) >> 7), 61 | e)) ^ e
        return ((e ^ ((e & 0xFFFFFFFF) >> 14)) & 0xFFFFFFFF) / 4294967296.0


class SantaSimV2:
    def __init__(
        self,
        seed: int,
        seconds: int = 30,
        tick_rate: int = 60,
        config: Optional[Dict[str, Any]] = None,
    ):
        self.rng = _Mulberry32(seed)
        self.tick_rate = int(tick_rate or 60)
        self.dt = 1.0 / self.tick_rate
        self.total = _js_round(float(seconds) * self.tick_rate)
        self.cfg = _merge_game_cfg(config)
        self.moves: List[List[int]] = []
        self.items: List[Dict[str, Any]] = []
        self.tick = 0
        self.stacked = 0
        self.spawn_t = _js_round(1.2 * self.tick_rate)
        self.next_id = 0
        self.score = 0.0
        self.combo = 0
        self.top_streak = 0
        self.serves = 0
        self.catches = 0
        self.scoops = 0
        self.golds = 0
        self.coal_hits = 0
        self.misses = 0

    def _fallen(self, vy: int, age: int) -> int:
        return math.floor(vy * age / self.tick_rate)

    def _mult(self, combo: int) -> int:
        return min(1 + (combo // self.cfg["combo_step"]), self.cfg["max_multiplier"])

    def _spawn_due(self, bx: int) -> None:
        self.spawn_t -= 1
        if self.spawn_t > 0:
            return
        i = self.tick + 1
        n = i / self.total
        r = self.rng()
        s = self.rng()
        a = [[self.rng(), self.rng(), self.rng(), self.rng(), self.rng()] for _ in range(3)]
        self.spawn_t = _js_round((0.85 + (0.36 - 0.85) * n) * (0.8 + 0.4 * r) * self.tick_rate)
        o = 3 if (i > 10 * self.tick_rate and s < 0.18) else 1
        for vals in a[:o]:
            self._spawn(bx, i, vals)

    def _spawn(self, bx: int, t: int, vals: List[float]) -> None:
        i0, n1, r2, s3, _ = vals
        sp = self.cfg["spawn"]
        h = self.tick_rate
        kind = "scoop"
        if t > sp["coal_from_s"] * h and i0 < sp["coal_chance"]:
            kind = "coal"
        elif t > sp["gold_from_s"] * h and i0 > 1.0 - sp["gold_chance"]:
            kind = "gold"
        u = t / self.total
        if n1 < 0.4:
            x = max(-430, min(430, bx + _js_round(600.0 * r2) - 300))
        else:
            x = _js_round(860.0 * r2) - 430
        vy = _js_round(
            (540.0 + (900.0 - 540.0) * u)
            * (0.9 + 0.25 * s3)
            * (sp["gold_speed_mult"] if kind == "gold" else 1.0)
        )
        self.items.append({"id": self.next_id, "type": kind, "x": x, "y": 1840, "vy": vy, "age": 0})
        self.next_id += 1

    def _catch_item(self, item: Dict[str, Any]) -> None:
        kind = item["type"]
        pts_cfg = self.cfg["points"]
        if kind == "coal":
            sc = _round2(self.score + pts_cfg["coal"])
            if self.cfg.get("coal_floors_at_zero", True) and sc < 0:
                sc = 0.0
            self.score = sc
            self.combo = 0
            self.coal_hits += 1
            self.stacked = max(0, self.stacked - 1)
        else:
            self.combo += 1
            gained = _round2(pts_cfg[kind] * self._mult(self.combo))
            self.top_streak = max(self.top_streak, self.combo)
            self.score = _round2(self.score + gained)
            self.catches += 1
            if kind == "scoop":
                self.scoops += 1
            elif kind == "gold":
                self.golds += 1
            self.stacked += 1

        if self.stacked >= self.cfg["max_stack"]:
            self.stacked = 0
            self.serves += 1
            self.score = _round2(self.score + pts_cfg["serve"])

    def step(self, bx: int) -> None:
        if not self.moves or bx != self.moves[-1][1]:
            self.moves.append([self.tick, bx])
        self._spawn_due(bx)
        for idx in range(len(self.items) - 1, -1, -1):
            it = self.items[idx]
            prev_y = it["y"]
            it["y"] -= self._fallen(it["vy"], it["age"] + 1) - self._fallen(it["vy"], it["age"])
            it["age"] += 1
            catch_y = 530 + 85 * self.stacked
            if prev_y > catch_y and it["y"] <= catch_y and abs(it["x"] - bx) < 90:
                self.items.pop(idx)
                self._catch_item(it)
            elif it["y"] < 45:
                self.items.pop(idx)
                if it["type"] != "coal":
                    self.combo = 0
                    self.misses += 1
        self.tick += 1

    def results(self) -> Dict[str, Any]:
        sc = int(self.score) if float(self.score).is_integer() else self.score
        return {
            "score": sc,
            "scoops": self.scoops,
            "golds": self.golds,
            "coal_hits": self.coal_hits,
            "serves": self.serves,
            "top_streak": self.top_streak,
            "misses": self.misses,
        }


def _smooth_bx(bx: int, tx: float, k: float = 20.0, dt: float = 1.0 / 60.0) -> int:
    step = _js_round((100.0 * tx - bx) * (1.0 - math.exp(-k * dt)))
    step = max(-240, min(240, step))
    return max(-420, min(420, bx + step))


def simulate_santa_v2(
    seed: int,
    seconds: int = 30,
    tick_rate: int = 60,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Play a complete physics-compliant Santa Catch v2 round for the given server seed.
    Uses exact browser basket smoothing so every tick in `trace.moves` passes server replay.
    """
    sim = SantaSimV2(seed=seed, seconds=seconds, tick_rate=tick_rate, config=config)
    local_rng = random.Random(int(seed) ^ 0x5A3C9E17)
    bx = 0
    tx = 0.0
    aim_jitter = 0.0

    for t in range(sim.total):
        catch_y = 530 + 85 * sim.stacked
        danger_coals: List[Tuple[float, int]] = []
        good_targets: List[Tuple[float, int, str]] = []

        for it in sim.items:
            if it["y"] <= catch_y:
                continue
            eta = (it["y"] - catch_y) / max(1e-6, (it["vy"] / sim.tick_rate))
            if it["type"] == "coal":
                if eta <= 14:
                    danger_coals.append((eta, it["x"]))
            else:
                good_targets.append((eta, it["x"], it["type"]))

        if good_targets:
            good_targets.sort(key=lambda z: z[0])
            chosen_x = None
            for _, ix, _ in good_targets:
                unsafe = any(c_eta <= 6 and abs(c_x - ix) < 105 for c_eta, c_x in danger_coals)
                if not unsafe:
                    chosen_x = ix
                    break
            if chosen_x is None:
                chosen_x = good_targets[0][1]

            if t % 12 == 0:
                aim_jitter = local_rng.uniform(-0.18, 0.18)
            tx = max(-4.2, min(4.2, chosen_x / 100.0 + aim_jitter))
        else:
            tx = 0.0

        next_bx = _smooth_bx(bx, tx, 20.0, sim.dt)
        for c_eta, c_x in danger_coals:
            if c_eta <= 5 and abs(c_x - next_bx) < 98:
                dodge_x = max(-420, c_x - 135) if c_x >= 0 else min(420, c_x + 135)
                tx = max(-4.2, min(4.2, dodge_x / 100.0))
                next_bx = _smooth_bx(bx, tx, 20.0, sim.dt)
                break

        bx = next_bx
        sim.step(bx)

    out = sim.results()
    out["trace"] = {"v": 1, "moves": sim.moves}
    return out


# =============================================================================
# Persistent Storage (Atomic JSON for Railway Volume)
# =============================================================================


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._lock = asyncio.Lock()
        self.data: Dict[str, Any] = {
            "owner_chat_id": None,
            "accounts": {},  # phone -> account dict
        }
        self._load_sync()

    def _load_sync(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                self.data["owner_chat_id"] = loaded.get("owner_chat_id")
                self.data["accounts"] = loaded.get("accounts", {})
            logger.info("Loaded %d saved account(s) from %s", len(self.data["accounts"]), self.path)
        except Exception as e:
            logger.error("Failed to load store %s: %s", self.path, e)

    def _save_sync(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.path)

    async def save(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._save_sync)

    def get_accounts(self) -> Dict[str, Dict[str, Any]]:
        return self.data["accounts"]

    def get_account(self, phone: str) -> Optional[Dict[str, Any]]:
        return self.data["accounts"].get(phone)


store = Store(STORE_FILE)


# =============================================================================
# HTTP & Next.js Server Action Client (Cookie Auth + Global Rate Pacer)
# =============================================================================


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_no_redirect_opener = urllib.request.build_opener(_NoRedirectHandler)


class RequestPacer:
    """Spaces outbound requests across all accounts so shared Railway IP avoids HTTP 429."""

    def __init__(self, min_gap: float = 1.2):
        self.min_gap = max(0.0, min_gap)
        self._lock = asyncio.Lock()
        self._last_ts = 0.0
        self._cooldown_until = 0.0

    async def wait_turn(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait_for = max(self._last_ts + self.min_gap - now, self._cooldown_until - now)
            if wait_for > 0:
                await asyncio.sleep(wait_for)
            self._last_ts = time.monotonic()

    def note_rate_limited(self, seconds: float) -> None:
        target = time.monotonic() + max(5.0, min(seconds, 120.0))
        if target > self._cooldown_until:
            self._cooldown_until = target


pacer = RequestPacer(min_gap=REQUEST_MIN_GAP)


def _build_cookie_header(token: Optional[str], device: Optional[Dict[str, str]]) -> str:
    parts: List[str] = []
    if token:
        raw_tok = urllib.parse.unquote(token.strip())
        parts.append("loyalty_token=" + urllib.parse.quote(raw_tok, safe=""))
    if device and device.get("device_id"):
        parts.append("loyalty_device=" + urllib.parse.quote(device["device_id"].strip(), safe=""))
    return "; ".join(parts)


def _build_base_headers(
    device: Dict[str, str],
    token: Optional[str] = None,
    include_cookies: bool = True,
) -> Dict[str, str]:
    headers = {
        "sec-ch-ua-platform": '"Android"',
        "sec-ch-ua": device.get(
            "sec_ch_ua",
            '"Android WebView";v="159", "Not/A)Brand";v="8", "Chromium";v="159"',
        ),
        "sec-ch-ua-mobile": "?1",
        "user-agent": device["user_agent"],
        "x-requested-with": device.get("x_requested_with", "mark.via.gp"),
        "accept-encoding": "gzip, identity",
        "accept-language": "en-US,en;q=0.9",
    }
    if include_cookies:
        ck = _build_cookie_header(token, device)
        if ck:
            headers["cookie"] = ck
    return headers


def _decode_body(raw_bytes: bytes, content_encoding: str) -> str:
    if "gzip" in (content_encoding or "").lower():
        try:
            raw_bytes = gzip.decompress(raw_bytes)
        except Exception:
            pass
    return raw_bytes.decode("utf-8", "replace")


def _parse_set_cookies(headers) -> Dict[str, str]:
    cookies: Dict[str, str] = {}
    if not headers:
        return cookies
    items = headers.get_all("Set-Cookie") or []
    for raw in items:
        first_pair = raw.split(";", 1)[0].strip()
        if "=" in first_pair:
            k, v = first_pair.split("=", 1)
            cookies[k.strip()] = urllib.parse.unquote(v.strip())
    return cookies


def _parse_retry_after(headers) -> Optional[float]:
    if not headers:
        return None
    val = headers.get("Retry-After")
    if not val:
        return None
    try:
        return max(1.0, float(val.strip()))
    except Exception:
        return None


def _http_raw_sync(
    method: str,
    url: str,
    headers: Dict[str, str],
    body_bytes: Optional[bytes] = None,
    timeout: int = 40,
    follow_redirects: bool = True,
) -> Tuple[int, str, Dict[str, str], Optional[float], str]:
    """Returns (status_code, body_text, set_cookies_dict, retry_after_sec, location_header)."""
    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
    opener = urllib.request.urlopen if follow_redirects else _no_redirect_opener.open
    try:
        with opener(req, timeout=timeout) as r:
            txt = _decode_body(r.read(), r.headers.get("Content-Encoding", ""))
            return (
                r.status,
                txt,
                _parse_set_cookies(r.headers),
                _parse_retry_after(r.headers),
                r.headers.get("Location", ""),
            )
    except urllib.error.HTTPError as e:
        try:
            txt = _decode_body(e.read(), e.headers.get("Content-Encoding", ""))
        except Exception:
            txt = ""
        return (
            e.code,
            txt,
            _parse_set_cookies(e.headers),
            _parse_retry_after(e.headers),
            e.headers.get("Location", "") if e.headers else "",
        )
    except Exception as e:
        return 0, json.dumps({"ok": False, "error": str(e)}), {}, None, ""


def _parse_rsc_action_response(text: str) -> Dict[str, Any]:
    """Parse Next.js Flight / Server Action response lines to extract the action JSON result."""
    if not text:
        return {"ok": False, "raw": ""}

    # 1. Exact line starting with "1:" (standard Next.js Server Action return slot)
    for line in text.splitlines():
        if line.startswith("1:"):
            payload = line[2:].strip()
            try:
                obj = json.loads(payload)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                pass

    # 2. Any Flight slot line containing {"ok": ...}
    for line in text.splitlines():
        if ":" in line:
            _, rest = line.split(":", 1)
            rest = rest.strip()
            if rest.startswith("{") and '"ok"' in rest:
                try:
                    obj = json.loads(rest)
                    if isinstance(obj, dict):
                        return obj
                except Exception:
                    pass

    # 3. Direct JSON fallback
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass

    return {"ok": False, "raw": text[:300]}


def _extract_home_and_failure_from_html(html_text: str) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Extract embedded `home` and `failure` objects from Next.js App Router /home HTML or RSC payload."""
    decoder = json.JSONDecoder()

    def scan_chunk(chunk: str) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        home_obj = None
        fail_obj = None
        idx_h = chunk.find('"home":{')
        if idx_h != -1:
            try:
                home_obj, _ = decoder.raw_decode(chunk, idx_h + len('"home":'))
            except Exception:
                pass
        idx_f = chunk.find('"failure":{')
        if idx_f != -1:
            try:
                fail_obj, _ = decoder.raw_decode(chunk, idx_f + len('"failure":'))
            except Exception:
                pass
        return home_obj, fail_obj

    # First check unescaped RSC text directly
    h, fl = scan_chunk(html_text)
    if h or fl:
        return h, fl

    # Parse Next.js self.__next_f.push([1, "..."]) payloads inside HTML
    for m in re.finditer(r'self\.__next_f\.push\(\[1,"((?:\\.|[^"\\])*)"\]\)', html_text):
        try:
            chunk = json.loads('"' + m.group(1) + '"')
        except Exception:
            continue
        h, fl = scan_chunk(chunk)
        if h or fl:
            return h, fl

    return None, None


async def next_action_call(
    path: str,
    action_id: str,
    state_tree: str,
    args_list: List[Any],
    device: Dict[str, str],
    token: Optional[str] = None,
    include_cookies: bool = True,
    timeout: int = 40,
) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
    """Invoke a Next.js Server Action and return (http_status, parsed_result_dict, set_cookies)."""
    await pacer.wait_turn()

    headers = _build_base_headers(device, token=token, include_cookies=include_cookies)
    headers.update({
        "next-action": action_id,
        "next-router-state-tree": state_tree,
        "accept": "text/x-component",
        "content-type": "text/plain;charset=UTF-8",
        "origin": ORIGIN,
        "referer": ORIGIN + path,
        "sec-fetch-site": "same-origin",
        "sec-fetch-mode": "cors",
        "sec-fetch-dest": "empty",
    })

    body_bytes = json.dumps(args_list, separators=(",", ":")).encode("utf-8")
    st, txt, set_cookies, retry_after, _ = await asyncio.to_thread(
        _http_raw_sync, "POST", ORIGIN + path, headers, body_bytes, timeout, True
    )

    if st == 429:
        pacer.note_rate_limited(retry_after or 25.0)
        return st, {
            "ok": False,
            "code": "http_429",
            "message": "Rate limited (HTTP 429)",
            "retryAfter": retry_after or 25.0,
        }, set_cookies

    parsed = _parse_rsc_action_response(txt)
    if retry_after and "retryAfter" not in parsed and "retry_after_seconds" not in parsed:
        parsed["retryAfter"] = retry_after
    return st, parsed, set_cookies


async def api_send_otp(phone: str, device: Dict[str, str]) -> Tuple[int, Dict[str, Any]]:
    st, resp, _ = await next_action_call(
        path="/login",
        action_id=ACTION_SEND_OTP,
        state_tree=STATE_TREE_LOGIN,
        args_list=[phone],
        device=device,
        token=None,
        include_cookies=False,
    )
    return st, resp


async def api_verify_otp(phone: str, otp: str, device: Dict[str, str]) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
    # 4th arg is existing loyalty_device UUID (passed so server binds this unique device ID)
    return await next_action_call(
        path="/login",
        action_id=ACTION_VERIFY_OTP,
        state_tree=STATE_TREE_LOGIN,
        args_list=[phone, otp, True, device.get("device_id")],
        device=device,
        token=None,
        include_cookies=False,
    )


async def api_logout(token: str, device: Dict[str, str]) -> Tuple[int, Dict[str, Any]]:
    st, resp, _ = await next_action_call(
        path="/home",
        action_id=ACTION_LOGOUT,
        state_tree=STATE_TREE_HOME,
        args_list=[],
        device=device,
        token=token,
        include_cookies=True,
        timeout=15,
    )
    return st, resp


async def api_home(token: str, device: Dict[str, str]) -> Tuple[int, Dict[str, Any]]:
    """Fetch GET /home with cookie auth and extract the live home payload."""
    await pacer.wait_turn()

    headers = _build_base_headers(device, token=token, include_cookies=True)
    headers.update({
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "cache-control": "max-age=0",
        "sec-fetch-site": "same-origin",
        "sec-fetch-mode": "navigate",
        "sec-fetch-dest": "document",
    })

    st, txt, _, retry_after, location = await asyncio.to_thread(
        _http_raw_sync, "GET", f"{ORIGIN}/home", headers, None, 30, False
    )

    if st == 429:
        pacer.note_rate_limited(retry_after or 25.0)
        return st, {
            "ok": False,
            "code": "http_429",
            "message": "Rate limited (HTTP 429)",
            "retryAfter": retry_after or 25.0,
        }

    if st in (301, 302, 303, 307, 308) and "/login" in (location or ""):
        return 401, {"ok": False, "code": "token_invalid", "message": "Redirected to /login"}

    if st != 200:
        return st, {"ok": False, "code": f"http_{st}", "message": f"HTTP {st}", "raw": txt[:200]}

    home_obj, fail_obj = _extract_home_and_failure_from_html(txt)
    if home_obj and isinstance(home_obj, dict):
        return 200, {"ok": True, "success": True, "data": home_obj}
    if fail_obj and isinstance(fail_obj, dict):
        code = str(fail_obj.get("code", "home_error"))
        code_l = code.lower()
        if code_l in ("token_invalid", "member_blocked"):
            http_st = 401
        elif code_l in ("too_many_requests", "rate_limited", "throttled", "http_429"):
            http_st = 429
        elif code_l in ("server", "network", "timeout", "unavailable"):
            http_st = 503
        else:
            http_st = 400
        return http_st, {"ok": False, **fail_obj}
    if '"signedIn":false' in txt or '\\"signedIn\\":false' in txt:
        return 401, {"ok": False, "code": "token_invalid", "message": "Signed out"}

    return 502, {"ok": False, "code": "parse_error", "message": "Could not parse /home data"}


async def api_game_start(token: str, device: Dict[str, str]) -> Tuple[int, Dict[str, Any]]:
    st, resp, _ = await next_action_call(
        path="/play/game",
        action_id=ACTION_START_SANTA,
        state_tree=STATE_TREE_GAME,
        args_list=[],
        device=device,
        token=token,
        include_cookies=True,
    )
    return st, resp


async def api_game_play(token: str, device: Dict[str, str], payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    st, resp, _ = await next_action_call(
        path="/play/game",
        action_id=ACTION_PLAY_SANTA,
        state_tree=STATE_TREE_GAME,
        args_list=[payload],
        device=device,
        token=token,
        include_cookies=True,
    )
    return st, resp


# =============================================================================
# Time, Formatting & Limit Helpers
# =============================================================================


def now_ist() -> datetime:
    return datetime.now(IST)


def fmt_ist(dt: Optional[datetime]) -> str:
    if not dt:
        return "—"
    return dt.astimezone(IST).strftime("%I:%M:%S %p IST")


def fmt_duration(seconds: float) -> str:
    secs = max(0, int(seconds))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m:02d}m {s:02d}s"
    if m > 0:
        return f"{m}m {s:02d}s"
    return f"{s}s"


def parse_iso_dt(value: Optional[str]) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        s = value.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(IST)
    except Exception:
        return None


def next_ist_hour_dt(ref: Optional[datetime] = None) -> datetime:
    ref = (ref or now_ist()).astimezone(IST)
    return ref.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


def is_auth_error(status: int, resp: Dict[str, Any]) -> bool:
    if status in (401, 403):
        return True
    code = str(resp.get("code", "")).lower()
    if code in ("token_invalid", "member_blocked", "unauthorized", "invalid_token", "token_expired"):
        return True
    blob = f"{code} {resp.get('message', '')} {resp.get('detail', '')}".lower()
    return any(k in blob for k in ("unauthorized", "token_invalid", "invalid_token", "token_expired", "not authenticated"))


def is_hourly_or_game_limit_error(status: int, resp: Dict[str, Any]) -> bool:
    code = str(resp.get("code", "")).lower()
    if code in ("hourly_limit_reached", "play_too_soon", "already_played", "too_many_starts", "too_many_invalid_plays"):
        return True
    blob = f"{code} {resp.get('message', '')} {resp.get('detail', '')} {resp.get('error', '')}".lower()
    keywords = (
        "hourly",
        "max_play",
        "next_play",
        "play_gap",
        "cooldown",
        "quota",
        "per hour",
        "this hour",
        "10 times",
        "10 plays",
        "used your",
    )
    return any(k in blob for k in keywords)


def is_http_rate_limit(status: int, resp: Dict[str, Any]) -> bool:
    return status == 429 or str(resp.get("code", "")).lower() == "http_429"


def extract_wait_until(resp: Dict[str, Any]) -> Optional[datetime]:
    """Extract an exact reset/resume datetime from an API or /home response."""
    now = now_ist()
    candidates = [resp]
    if isinstance(resp.get("data"), dict):
        candidates.append(resp["data"])
        sc = resp["data"].get("santa_catch")
        if isinstance(sc, dict):
            candidates.append(sc)
            if isinstance(sc.get("hourly_limit"), dict):
                candidates.append(sc["hourly_limit"])
            if isinstance(sc.get("play_gap"), dict):
                candidates.append(sc["play_gap"])

    for obj in candidates:
        for key in ("resets_at", "next_play_at", "retry_at", "reset_at"):
            dt = parse_iso_dt(obj.get(key))
            if dt and dt > now:
                return dt + timedelta(seconds=LIMIT_BUFFER_SECONDS)
        for key in ("retryAfter", "retry_after_seconds", "retry_after", "wait_seconds"):
            val = obj.get(key)
            if isinstance(val, (int, float)) and val > 0:
                return now + timedelta(seconds=float(val) + LIMIT_BUFFER_SECONDS)
    return None


def mask_phone(phone: str) -> str:
    if len(phone) >= 4:
        return f"+91 ••••••{phone[-4:]}"
    return phone


def fmt_points(pts: Optional[float]) -> str:
    if pts is None:
        return "—"
    if float(pts).is_integer():
        return f"{int(pts):,}"
    return f"{pts:,.1f}"


# =============================================================================
# Runtime Worker & Live State Manager
# =============================================================================


class AccountRuntime:
    def __init__(self, phone: str):
        self.phone = phone
        self.status: str = "IDLE"  # IDLE, RUNNING, WAITING_LIMIT, AUTH_ERROR, STOPPING
        self.detail: str = "Stopped"
        self.resume_at: Optional[datetime] = None
        self.round_ends_at: Optional[datetime] = None
        self.session_rounds_ok: int = 0
        self.session_points_earned: float = 0.0
        self.last_sync_at: Optional[datetime] = None
        self.task: Optional[asyncio.Task] = None
        self.stop_event: asyncio.Event = asyncio.Event()


class CollectorManager:
    def __init__(self):
        self.runtimes: Dict[str, AccountRuntime] = {}
        self.app: Optional[Application] = None
        # Live status message tracking: chat_id -> {"message_id": int, "auto": bool}
        self.live_panels: Dict[int, Dict[str, Any]] = {}
        self._live_task: Optional[asyncio.Task] = None
        self._last_panel_edit: float = 0.0

    def get_rt(self, phone: str) -> AccountRuntime:
        if phone not in self.runtimes:
            self.runtimes[phone] = AccountRuntime(phone)
        return self.runtimes[phone]

    def is_active(self, phone: str) -> bool:
        rt = self.runtimes.get(phone)
        return bool(rt and rt.task and not rt.task.done())

    def running_count(self) -> int:
        return sum(1 for p in store.get_accounts() if self.is_active(p))

    async def notify_owner(self, text: str) -> None:
        if not self.app:
            return
        chat_id = store.data.get("owner_chat_id")
        if not chat_id:
            return
        try:
            await self.app.bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception as e:
            logger.debug("Notify owner failed: %s", e)

    async def sync_account_home(self, phone: str) -> Tuple[bool, Optional[Dict[str, Any]], int, Dict[str, Any]]:
        """Fetch /home and update cached account points, member info, and hourly limits."""
        acc = store.get_account(phone)
        if not acc:
            return False, None, 0, {"error": "Account not found"}

        st, resp = await api_home(acc["token"], acc["device"])
        if st == 200 and (resp.get("ok") or resp.get("success")) and isinstance(resp.get("data"), dict):
            d = resp["data"]
            member = d.get("member") or {}
            points = d.get("points") or {}
            sc = d.get("santa_catch") or {}
            hl = sc.get("hourly_limit") or {}
            pg = sc.get("play_gap") or {}

            acc["name"] = member.get("name") or acc.get("name") or "Guest"
            acc["phone_masked"] = member.get("phone_masked") or mask_phone(phone)
            if "balance" in points and points["balance"] is not None:
                acc["points"] = float(points["balance"])
            if "value_rupees" in points and points["value_rupees"] is not None:
                acc["value_rupees"] = float(points["value_rupees"])
            acc["plays_today"] = sc.get("plays_today", acc.get("plays_today", 0))
            acc["my_best_score"] = sc.get("my_best_score", acc.get("my_best_score", 0))
            acc["top_score"] = sc.get("top_score", acc.get("top_score", 0))
            acc["hourly_limit"] = {
                "enabled": bool(hl.get("enabled", False)),
                "max": hl.get("max", 10),
                "plays_this_hour": hl.get("plays_this_hour", 0),
                "plays_left": hl.get("plays_left"),
                "resets_at": hl.get("resets_at"),
                "retry_after_seconds": hl.get("retry_after_seconds", 0),
            }
            acc["play_gap"] = {
                "enabled": bool(pg.get("enabled", False)),
                "next_play_at": pg.get("next_play_at"),
                "retry_after_seconds": pg.get("retry_after_seconds", 0),
            }
            acc["max_plays_per_day"] = sc.get("max_plays_per_day", 0)
            acc["daily_plays_left"] = sc.get("plays_left")

            rt = self.get_rt(phone)
            rt.last_sync_at = now_ist()
            await store.save()
            return True, d, st, resp

        logger.warning(
            "[%s] /home sync failed: HTTP %s code=%s msg=%s",
            phone,
            st,
            resp.get("code"),
            str(resp.get("message") or resp.get("error") or "")[:120],
        )
        return False, None, st, resp

    async def start_account(self, phone: str, persist: bool = True, initial_delay: float = 0.0) -> bool:
        acc = store.get_account(phone)
        if not acc:
            return False
        if self.is_active(phone):
            return False

        rt = self.get_rt(phone)
        rt.stop_event = asyncio.Event()
        rt.status = "RUNNING"
        rt.detail = "Starting..."
        rt.resume_at = None
        rt.round_ends_at = None

        if persist:
            acc["auto_collect"] = True
            await store.save()

        rt.task = asyncio.create_task(
            self._account_loop(phone, initial_delay=initial_delay),
            name=f"worker-{phone}",
        )
        self.ensure_live_refresher()
        return True

    async def stop_account(self, phone: str, persist: bool = True) -> bool:
        acc = store.get_account(phone)
        if acc and persist:
            acc["auto_collect"] = False
            await store.save()

        rt = self.runtimes.get(phone)
        if not rt:
            return False

        was_active = self.is_active(phone)
        rt.stop_event.set()
        if rt.task and not rt.task.done():
            rt.status = "STOPPING"
            rt.detail = "Stopping..."
            rt.task.cancel()
            try:
                await rt.task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        rt.task = None
        rt.status = "IDLE"
        rt.detail = "Stopped by user"
        rt.resume_at = None
        rt.round_ends_at = None
        return was_active

    async def stop_all(self, persist: bool = True) -> int:
        stopped = 0
        for phone in list(store.get_accounts().keys()):
            if await self.stop_account(phone, persist=persist):
                stopped += 1
        return stopped

    async def _sleep_interruptible(self, stop_event: asyncio.Event, seconds: float) -> bool:
        """Sleep for `seconds` unless `stop_event` is set. Returns True if stopped early."""
        if seconds <= 0:
            return stop_event.is_set()
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=seconds)
            return True
        except asyncio.TimeoutError:
            return False

    async def _enter_limit_wait(
        self,
        phone: str,
        rt: AccountRuntime,
        wait_until: datetime,
        reason: str,
        notify: bool = True,
    ) -> bool:
        """Pause this account until `wait_until` (IST) + small per-account stagger, then resume."""
        now = now_ist()
        stagger = random.uniform(2.0, 22.0)
        wait_until = wait_until + timedelta(seconds=stagger)
        if wait_until <= now:
            wait_until = now + timedelta(seconds=15)

        rt.status = "WAITING_LIMIT"
        rt.resume_at = wait_until
        rt.round_ends_at = None
        rt.detail = f"{reason} — resumes {fmt_ist(wait_until)}"
        logger.info("[%s] %s; sleeping until %s", phone, reason, fmt_ist(wait_until))

        if notify:
            acc = store.get_account(phone) or {}
            pts = fmt_points(acc.get("points"))
            await self.notify_owner(
                f"⏳ <b>Hourly Limit Reached</b>\n"
                f"Account: <code>{html.escape(phone)}</code> ({html.escape(acc.get('name', 'Guest'))})\n"
                f"💰 Total Points: <b>{pts} pts</b>\n"
                f"📌 Reason: {html.escape(reason)}\n"
                f"⏰ Auto-resume at: <b>{fmt_ist(wait_until)}</b> (in {fmt_duration((wait_until - now).total_seconds())})"
            )

        await self.trigger_live_refresh()

        while not rt.stop_event.is_set():
            remaining = (wait_until - now_ist()).total_seconds()
            if remaining <= 0:
                break
            chunk = min(remaining, 30.0)
            if await self._sleep_interruptible(rt.stop_event, chunk):
                return True

        rt.resume_at = None
        if not rt.stop_event.is_set():
            rt.status = "RUNNING"
            rt.detail = "Limit reset! Resuming collection..."
            acc = store.get_account(phone) or {}
            await self.notify_owner(
                f"🔔 <b>Auto-Resuming Collection</b>\n"
                f"Account: <code>{html.escape(phone)}</code> ({html.escape(acc.get('name', 'Guest'))})\n"
                f"🕒 Time: <b>{fmt_ist(now_ist())}</b>"
            )
            await self.trigger_live_refresh()
            return False
        return True

    async def _play_one_round(self, phone: str, rt: AccountRuntime) -> Tuple[str, str, Optional[datetime]]:
        """
        Santa Catch v2 round via Next.js Server Actions:
          1) POST /play/game (startSanta) -> session, seed, seconds, tick_rate, game_version, config
          2) Simulate full 60Hz round locally to generate physics-valid stats + trace.moves
          3) Sleep out countdown + round duration (seconds + ROUND_MARGIN + small jitter)
          4) POST /play/game (playSanta) -> submit stats + trace

        Returns tuple: (outcome, message, optional_wait_until)
          outcome in {"OK", "LIMIT", "RATE_LIMIT", "AUTH", "STOPPED", "RETRY"}
        """
        acc = store.get_account(phone)
        if not acc:
            return "STOPPED", "Account removed", None

        token = acc["token"]
        device = acc["device"]

        # Step 1: Start round
        rt.status = "RUNNING"
        rt.detail = "Starting round..."
        st, d = await api_game_start(token, device)

        if st != 200 or not d.get("ok"):
            if is_http_rate_limit(st, d):
                wait_s = float(d.get("retryAfter") or 30.0)
                return "RATE_LIMIT", f"HTTP 429 rate limit ({int(wait_s)}s)", now_ist() + timedelta(seconds=wait_s)
            if is_auth_error(st, d):
                return "AUTH", f"Session expired ({d.get('code') or f'HTTP {st}'})", None
            if is_hourly_or_game_limit_error(st, d):
                wait_dt = extract_wait_until(d)
                if not wait_dt:
                    ok_h, _, _, home_resp = await self.sync_account_home(phone)
                    if ok_h:
                        wait_dt = extract_wait_until(home_resp)
                if not wait_dt:
                    wait_dt = next_ist_hour_dt() + timedelta(seconds=LIMIT_BUFFER_SECONDS)
                hl = acc.setdefault("hourly_limit", {"enabled": True, "max": 10})
                hl["enabled"] = True
                max_hr = int(hl.get("max") or 10)
                hl["plays_this_hour"] = max_hr
                hl["plays_left"] = 0
                hl["resets_at"] = wait_dt.isoformat()
                await store.save()
                msg = d.get("message") or d.get("code") or f"Hourly limit (HTTP {st})"
                return "LIMIT", str(msg), wait_dt

            return "RETRY", f"Start failed (HTTP {st}): {str(d.get('message') or d.get('code') or d)[:110]}", None

        data = d.get("data") or {}
        session = data["session"]
        seconds = int(data.get("seconds", 30))
        cfg = data.get("config") or {}
        seed = data.get("seed")
        tick_rate = int(data.get("tick_rate", 60))
        game_version = data.get("game_version", 2)

        # Step 2: Build submission payload (v2 simulated trace, or v1 fallback if seed absent)
        if seed is not None:
            sim_res = await asyncio.to_thread(simulate_santa_v2, int(seed), seconds, tick_rate, cfg)
            payload: Dict[str, Any] = {
                "score": sim_res["score"],
                "scoops": sim_res["scoops"],
                "golds": sim_res["golds"],
                "coal_hits": sim_res["coal_hits"],
                "serves": sim_res["serves"],
                "top_streak": sim_res["top_streak"],
                "misses": sim_res["misses"],
                "session": session,
                "game_version": game_version,
                "trace": sim_res["trace"],
            }
            target_score = sim_res["score"]
        else:
            max_mult = cfg.get("max_multiplier", 5)
            scoops = int(seconds * 5)
            score = scoops * max_mult
            payload = {
                "score": score,
                "scoops": scoops,
                "golds": 0,
                "coal_hits": 0,
                "serves": 0,
                "top_streak": min(scoops, 100),
                "misses": 0,
                "session": session,
            }
            target_score = score

        wait_sec = float(seconds) + ROUND_MARGIN + random.uniform(0.2, 1.0)
        rt.round_ends_at = now_ist() + timedelta(seconds=wait_sec)
        rt.detail = f"Playing round ({seconds}s) -> target {target_score}"
        logger.info(
            "[%s] round started (%ss, seed=%s) -> will submit score=%s scoops=%s moves=%s",
            phone,
            seconds,
            seed,
            payload["score"],
            payload["scoops"],
            len(payload.get("trace", {}).get("moves", [])),
        )
        await self.trigger_live_refresh()

        # Step 3: Wait out countdown + round length (interruptible on Stop)
        if await self._sleep_interruptible(rt.stop_event, wait_sec):
            rt.round_ends_at = None
            return "STOPPED", "Stopped mid-round", None
        rt.round_ends_at = None

        # Step 4: Submit score + trace
        for attempt in range(3):
            if rt.stop_event.is_set():
                return "STOPPED", "Stopped before submit", None

            rt.detail = f"Submitting score {payload['score']} (try {attempt + 1}/3)..."
            st, r = await api_game_play(token, device, payload)

            if st == 200 and r.get("ok"):
                dd = r.get("data") or {}
                pts_added = float(dd.get("points") or 0)
                rt.session_rounds_ok += 1
                rt.session_points_earned += pts_added

                acc["my_best_score"] = dd.get("my_best_score", acc.get("my_best_score", 0))
                acc["top_score"] = dd.get("top_score", acc.get("top_score", 0))
                acc["plays_today"] = int(acc.get("plays_today") or 0) + 1
                if acc.get("points") is not None:
                    acc["points"] = float(acc["points"]) + pts_added
                    acc["value_rupees"] = round(acc["points"] / 100.0, 2)

                # Update cached hourly counter locally so we don't spam /home after every single round
                hl = acc.get("hourly_limit")
                if isinstance(hl, dict) and hl.get("enabled"):
                    hl["plays_this_hour"] = int(hl.get("plays_this_hour") or 0) + 1
                    max_hr = int(hl.get("max") or 10)
                    hl["plays_left"] = max(0, max_hr - hl["plays_this_hour"])

                await store.save()

                rt.detail = f"OK +{int(pts_added)} pts (score {dd.get('score')})"
                logger.info(
                    "[%s] OK score=%s best=%s leader=%s points+=%s total=%s",
                    phone,
                    dd.get("score"),
                    dd.get("my_best_score"),
                    dd.get("top_score"),
                    pts_added,
                    acc.get("points"),
                )
                await self.trigger_live_refresh()
                return "OK", rt.detail, None

            if is_http_rate_limit(st, r):
                wait_s = float(r.get("retryAfter") or 20.0)
                if attempt < 2:
                    if await self._sleep_interruptible(rt.stop_event, min(wait_s, 15.0)):
                        return "STOPPED", "Stopped during 429 wait", None
                    continue
                return "RATE_LIMIT", f"HTTP 429 on submit ({int(wait_s)}s)", now_ist() + timedelta(seconds=wait_s)

            if is_auth_error(st, r):
                return "AUTH", f"Session expired ({r.get('code') or f'HTTP {st}'})", None

            if is_hourly_or_game_limit_error(st, r):
                wait_dt = extract_wait_until(r)
                if not wait_dt:
                    ok_h, _, _, home_resp = await self.sync_account_home(phone)
                    if ok_h:
                        wait_dt = extract_wait_until(home_resp)
                if not wait_dt:
                    wait_dt = next_ist_hour_dt() + timedelta(seconds=LIMIT_BUFFER_SECONDS)
                hl = acc.setdefault("hourly_limit", {"enabled": True, "max": 10})
                hl["enabled"] = True
                max_hr = int(hl.get("max") or 10)
                hl["plays_this_hour"] = max_hr
                hl["plays_left"] = 0
                hl["resets_at"] = wait_dt.isoformat()
                await store.save()
                return "LIMIT", str(r.get("message") or r.get("code") or "Hourly limit reached"), wait_dt

            code = str(r.get("code", ""))
            logger.warning("[%s] rejected: %s %s %s", phone, st, code, r.get("message", ""))

            if code == "too_fast":
                if await self._sleep_interruptible(rt.stop_event, 3.0):
                    return "STOPPED", "Stopped during retry wait", None
                continue
            if code == "session_invalid":
                return "RETRY", "Session invalidated; starting fresh round", None

            return "RETRY", f"Rejected ({st} {code}): {r.get('message', '')}", None

        return "RETRY", "Max submit attempts reached", None

    async def _account_loop(self, phone: str, initial_delay: float = 0.0) -> None:
        rt = self.get_rt(phone)
        backoff = 12.0
        needs_home_sync = True

        try:
            if initial_delay > 0:
                rt.detail = f"Queued ({int(initial_delay)}s stagger)..."
                if await self._sleep_interruptible(rt.stop_event, initial_delay):
                    return

            while not rt.stop_event.is_set():
                acc = store.get_account(phone)
                if not acc:
                    break

                # If cached hourly reset time has passed, reset local hourly counter
                hl_cached = acc.get("hourly_limit") or {}
                if hl_cached.get("enabled") and hl_cached.get("resets_at"):
                    r_dt = parse_iso_dt(hl_cached.get("resets_at"))
                    if r_dt and now_ist() >= r_dt:
                        hl_cached["plays_this_hour"] = 0
                        hl_cached["plays_left"] = int(hl_cached.get("max") or 10)
                        hl_cached["resets_at"] = next_ist_hour_dt().isoformat()
                        await store.save()

                if (
                    hl_cached.get("enabled")
                    and hl_cached.get("plays_left") is not None
                    and int(hl_cached.get("plays_left")) <= 0
                ):
                    needs_home_sync = True

                # Best-effort /home sync: never blocks gameplay if /home SSR returns transient failure ("code": "server")
                if needs_home_sync:
                    ok_h, home_data, st_h, home_resp = await self.sync_account_home(phone)
                    if not ok_h:
                        if is_auth_error(st_h, home_resp):
                            rt.status = "AUTH_ERROR"
                            rt.detail = f"Token expired ({home_resp.get('code') or f'HTTP {st_h}'}) — please re-login"
                            acc["auto_collect"] = False
                            await store.save()
                            await self.notify_owner(
                                f"⚠️ <b>Session Expired</b>\n"
                                f"Account: <code>{html.escape(phone)}</code>\n"
                                f"Please login again from <b>➕ Login Account</b>."
                            )
                            await self.trigger_live_refresh()
                            break

                        if is_http_rate_limit(st_h, home_resp):
                            wait_s = max(float(home_resp.get("retryAfter") or backoff), backoff) + random.uniform(3.0, 12.0)
                            rt.detail = f"Sync rate-limited (HTTP 429), retrying in {int(wait_s)}s..."
                            await self.trigger_live_refresh()
                            if await self._sleep_interruptible(rt.stop_event, wait_s):
                                break
                            backoff = min(backoff * 1.6, 120.0)
                            continue

                        # Non-auth /home error (e.g. Next.js SSR failure code="server"): bypass /home and play directly!
                        err_code = home_resp.get("code") or f"HTTP {st_h}"
                        logger.info("[%s] /home unavailable (%s); proceeding directly to startSanta", phone, err_code)
                        needs_home_sync = False
                    else:
                        backoff = 12.0
                        needs_home_sync = False

                        sc = (home_data or {}).get("santa_catch") or {}
                        hl = sc.get("hourly_limit") or {}
                        pg = sc.get("play_gap") or {}

                        if hl.get("enabled") and (
                            (hl.get("plays_left") is not None and hl.get("plays_left") <= 0)
                            or (hl.get("max") and hl.get("plays_this_hour", 0) >= hl.get("max"))
                        ):
                            wait_dt = extract_wait_until(home_resp) or (
                                next_ist_hour_dt() + timedelta(seconds=LIMIT_BUFFER_SECONDS)
                            )
                            reason = f"10/hr limit reached ({hl.get('plays_this_hour', 10)}/{hl.get('max', 10)})"
                            stopped = await self._enter_limit_wait(phone, rt, wait_dt, reason, notify=True)
                            if stopped:
                                break
                            hl_c = acc.get("hourly_limit")
                            if isinstance(hl_c, dict):
                                hl_c["plays_this_hour"] = 0
                                hl_c["plays_left"] = int(hl_c.get("max") or 10)
                            needs_home_sync = True
                            continue

                        if pg.get("enabled") and (pg.get("retry_after_seconds") or 0) > 0:
                            wait_dt = extract_wait_until(home_resp) or (
                                now_ist() + timedelta(seconds=float(pg["retry_after_seconds"]) + 3)
                            )
                            stopped = await self._enter_limit_wait(phone, rt, wait_dt, "Play cooldown active", notify=False)
                            if stopped:
                                break
                            needs_home_sync = True
                            continue

                        if (sc.get("max_plays_per_day") or 0) > 0 and sc.get("plays_left") == 0:
                            tomorrow_ist = (now_ist() + timedelta(days=1)).replace(
                                hour=0, minute=0, second=10, microsecond=0
                            )
                            stopped = await self._enter_limit_wait(
                                phone, rt, tomorrow_ist, "Daily play limit reached", notify=True
                            )
                            if stopped:
                                break
                            needs_home_sync = True
                            continue

                outcome, msg, wait_dt = await self._play_one_round(phone, rt)

                if outcome == "STOPPED":
                    break
                elif outcome == "OK":
                    backoff = 12.0
                    if await self._sleep_interruptible(rt.stop_event, random.uniform(2.0, 4.0)):
                        break
                elif outcome == "LIMIT":
                    target_dt = wait_dt or (next_ist_hour_dt() + timedelta(seconds=LIMIT_BUFFER_SECONDS))
                    stopped = await self._enter_limit_wait(phone, rt, target_dt, msg, notify=True)
                    if stopped:
                        break
                    hl_c = acc.get("hourly_limit")
                    if isinstance(hl_c, dict):
                        hl_c["plays_this_hour"] = 0
                        hl_c["plays_left"] = int(hl_c.get("max") or 10)
                        hl_c["resets_at"] = next_ist_hour_dt().isoformat()
                    needs_home_sync = True
                elif outcome == "RATE_LIMIT":
                    wait_s = max(
                        backoff,
                        ((wait_dt - now_ist()).total_seconds() if wait_dt else 30.0),
                    ) + random.uniform(5.0, 15.0)
                    rt.detail = f"{msg} — cooling down {int(wait_s)}s"
                    await self.trigger_live_refresh()
                    if await self._sleep_interruptible(rt.stop_event, wait_s):
                        break
                    backoff = min(backoff * 1.6, 120.0)
                elif outcome == "AUTH":
                    rt.status = "AUTH_ERROR"
                    rt.detail = f"{msg} — please re-login"
                    acc["auto_collect"] = False
                    await store.save()
                    await self.notify_owner(
                        f"⚠️ <b>Session Expired</b>\n"
                        f"Account: <code>{html.escape(phone)}</code>\n"
                        f"Please re-login from <b>➕ Login Account</b>."
                    )
                    await self.trigger_live_refresh()
                    break
                else:
                    rt.detail = f"{msg} (retrying in {int(backoff)}s)"
                    await self.trigger_live_refresh()
                    if await self._sleep_interruptible(rt.stop_event, backoff):
                        break
                    backoff = min(backoff * 1.5, 90.0)

        except asyncio.CancelledError:
            logger.info("[%s] worker cancelled", phone)
            raise
        except Exception as e:
            logger.exception("[%s] unexpected worker crash: %s", phone, e)
            rt.status = "IDLE"
            rt.detail = f"Error: {str(e)[:80]}"
        finally:
            if rt.status not in ("AUTH_ERROR",):
                rt.status = "IDLE"
                if rt.stop_event.is_set():
                    rt.detail = "Stopped"
            rt.resume_at = None
            rt.round_ends_at = None

    # -------------------------------------------------------------------------
    # Live Status Auto-Refresher (edits active Live Status message smoothly)
    # -------------------------------------------------------------------------

    def register_live_panel(self, chat_id: int, message_id: int, auto: bool = True) -> None:
        self.live_panels[chat_id] = {"message_id": message_id, "auto": auto}
        if auto:
            self.ensure_live_refresher()

    def unregister_live_panel(self, chat_id: int) -> None:
        self.live_panels.pop(chat_id, None)

    def ensure_live_refresher(self) -> None:
        if self._live_task is None or self._live_task.done():
            self._live_task = asyncio.create_task(self._live_refresh_loop(), name="live-refresher")

    async def trigger_live_refresh(self, force: bool = False) -> None:
        now_ts = time.monotonic()
        if not force and (now_ts - self._last_panel_edit) < 4.0:
            return
        self._last_panel_edit = now_ts
        await self._update_all_live_panels()

    async def _update_all_live_panels(self) -> None:
        if not self.app or not self.live_panels:
            return
        for chat_id, info in list(self.live_panels.items()):
            if not info.get("auto"):
                continue
            text, kb = render_live_status(auto_on=True)
            try:
                await self.app.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=info["message_id"],
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                )
            except BadRequest as e:
                msg = str(e).lower()
                if "message is not modified" in msg:
                    pass
                elif "message to edit not found" in msg or "message can't be edited" in msg:
                    self.live_panels.pop(chat_id, None)
            except RetryAfter as e:
                await asyncio.sleep(float(e.retry_after) + 1)
            except TelegramError as e:
                logger.debug("Live panel edit error: %s", e)

    async def _live_refresh_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(LIVE_REFRESH_INTERVAL)
                if not any(v.get("auto") for v in self.live_panels.values()):
                    continue
                if self.running_count() > 0:
                    await self._update_all_live_panels()
        except asyncio.CancelledError:
            pass


manager = CollectorManager()


# =============================================================================
# Telegram UI Renderers (Exact Earlier Layout Preserved)
# =============================================================================


def status_badge(phone: str) -> str:
    rt = manager.get_rt(phone)
    if manager.is_active(phone):
        if rt.status == "WAITING_LIMIT":
            return "⏳"
        return "🟢"
    if rt.status == "AUTH_ERROR":
        return "⚠️"
    return "⚪"


def render_main_menu() -> Tuple[str, InlineKeyboardMarkup]:
    accounts = store.get_accounts()
    total_acc = len(accounts)
    active_acc = manager.running_count()
    total_pts = sum(float(a.get("points") or 0) for a in accounts.values())
    total_rs = total_pts / 100.0

    lines = [
        "🍨 <b>Santa Catch Auto-Collector</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"👥 Accounts: <b>{total_acc}</b>  |  🟢 Active: <b>{active_acc}</b>",
        f"💰 Combined Points: <b>{fmt_points(total_pts)} pts</b> (₹{total_rs:,.2f})",
        f"🕒 IST: <code>{fmt_ist(now_ist())}</code>",
    ]

    if accounts:
        lines.append("\n<b>Accounts Overview:</b>")
        for phone, acc in accounts.items():
            badge = status_badge(phone)
            pts = fmt_points(acc.get("points"))
            hl = acc.get("hourly_limit") or {}
            hr_str = f"{hl.get('plays_this_hour', 0)}/{hl.get('max', 10)}" if hl.get("enabled") else "—"
            rt = manager.get_rt(phone)
            extra = ""
            if rt.status == "WAITING_LIMIT" and rt.resume_at:
                extra = f" • next {rt.resume_at.strftime('%I:%M %p')}"
            lines.append(
                f"{badge} <code>{html.escape(phone)}</code> — <b>{pts} pts</b> [{hr_str}/hr]{extra}"
            )
    else:
        lines.append("\n<i>No accounts logged in yet. Tap ➕ Login Account to add one.</i>")

    keyboard = [
        [
            InlineKeyboardButton("▶️ Run Collection", callback_data="menu:run"),
            InlineKeyboardButton("📊 Live Status", callback_data="menu:live"),
        ],
        [
            InlineKeyboardButton("➕ Login Account", callback_data="login:start"),
            InlineKeyboardButton("👥 Accounts", callback_data="menu:accounts"),
        ],
        [
            InlineKeyboardButton("🚪 Logout Account", callback_data="menu:logout"),
            InlineKeyboardButton("🔄 Refresh", callback_data="menu:refresh"),
        ],
    ]
    if active_acc > 0:
        keyboard.append([InlineKeyboardButton("⏹️ Stop All Running", callback_data="run:stop_all")])

    return "\n".join(lines), InlineKeyboardMarkup(keyboard)


def render_run_menu() -> Tuple[str, InlineKeyboardMarkup]:
    accounts = store.get_accounts()
    if not accounts:
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Login Account", callback_data="login:start")],
            [InlineKeyboardButton("⬅️ Main Menu", callback_data="menu:home")],
        ])
        return "▶️ <b>Run Collection</b>\n\nNo accounts logged in yet.", kb

    lines = [
        "▶️ <b>Run Collection — Select Account</b>",
        "Tap an account below to <b>Start</b> or <b>Stop</b> 24/7 collection.",
        "<i>Accounts automatically pause on the 10/hr limit and resume at the next hour (IST).</i>",
        "",
    ]
    rows: List[List[InlineKeyboardButton]] = []

    for phone, acc in accounts.items():
        active = manager.is_active(phone)
        rt = manager.get_rt(phone)
        pts = fmt_points(acc.get("points"))
        if active and rt.status == "WAITING_LIMIT":
            btn_txt = f"⏳ {phone} ({pts} pts) — Stop Wait"
        elif active:
            btn_txt = f"⏹️ {phone} ({pts} pts) — Running"
        else:
            btn_txt = f"▶️ {phone} ({pts} pts) — Start"
        rows.append([InlineKeyboardButton(btn_txt, callback_data=f"run:toggle:{phone}")])

    rows.append([
        InlineKeyboardButton("▶️ Start All", callback_data="run:start_all"),
        InlineKeyboardButton("⏹️ Stop All", callback_data="run:stop_all"),
    ])
    rows.append([
        InlineKeyboardButton("📊 Live Status", callback_data="menu:live"),
        InlineKeyboardButton("⬅️ Main Menu", callback_data="menu:home"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def render_live_status(auto_on: bool = True) -> Tuple[str, InlineKeyboardMarkup]:
    accounts = store.get_accounts()
    now = now_ist()

    lines = [
        "📊 <b>Live Collection Status</b>",
        f"🕒 Updated: <code>{fmt_ist(now)}</code>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    if not accounts:
        lines.append("<i>No accounts logged in.</i>")
    else:
        total_pts = 0.0
        for phone, acc in accounts.items():
            rt = manager.get_rt(phone)
            pts_val = float(acc.get("points") or 0)
            total_pts += pts_val
            rs_val = acc.get("value_rupees")
            if rs_val is None:
                rs_val = pts_val / 100.0

            hl = acc.get("hourly_limit") or {}
            plays_hr = hl.get("plays_this_hour", 0)
            max_hr = hl.get("max", 10)
            left_hr = hl.get("plays_left")

            badge = status_badge(phone)
            name = html.escape(acc.get("name", "Guest"))

            if manager.is_active(phone):
                if rt.status == "WAITING_LIMIT" and rt.resume_at:
                    rem = fmt_duration((rt.resume_at - now).total_seconds())
                    state_line = f"⏳ <b>Waiting Next Hour</b> (in {rem} • {rt.resume_at.strftime('%I:%M:%S %p IST')})"
                elif rt.round_ends_at and rt.round_ends_at > now:
                    rem_r = int((rt.round_ends_at - now).total_seconds())
                    state_line = f"🟢 <b>Collecting</b> (submitting in {rem_r}s)"
                else:
                    state_line = f"🟢 <b>Collecting</b> ({html.escape(rt.detail)})"
            elif rt.status == "AUTH_ERROR":
                state_line = f"⚠️ <b>Auth Expired</b> ({html.escape(rt.detail)})"
            else:
                state_line = f"⚪ <b>Stopped</b> ({html.escape(rt.detail)})"

            hr_info = f"{plays_hr}/{max_hr}"
            if left_hr is not None:
                hr_info += f" (left: {left_hr})"

            lines.append(
                f"{badge} <b>{html.escape(phone)}</b> ({name})\n"
                f"├ 💰 Total Points: <b>{fmt_points(pts_val)} pts</b> (₹{rs_val:,.2f})\n"
                f"├ 🎮 Hourly: <code>{hr_info}</code>  |  Today: <code>{acc.get('plays_today', 0)}</code>\n"
                f"├ 📈 Session: <b>+{fmt_points(rt.session_points_earned)} pts</b> ({rt.session_rounds_ok} rounds)\n"
                f"└ {state_line}\n"
            )

        lines.append(f"💎 <b>All Accounts Total: {fmt_points(total_pts)} pts</b> (₹{total_pts / 100.0:,.2f})")

    auto_label = "📡 Auto-Update: ON" if auto_on else "📡 Auto-Update: OFF"
    rows = [
        [
            InlineKeyboardButton("🔄 Sync Live Points", callback_data="live:sync"),
            InlineKeyboardButton(auto_label, callback_data="live:toggle_auto"),
        ],
        [
            InlineKeyboardButton("▶️ Start / Stop Accounts", callback_data="menu:run"),
            InlineKeyboardButton("⏹️ Stop All", callback_data="live:stop_all"),
        ],
        [InlineKeyboardButton("⬅️ Main Menu", callback_data="menu:home")],
    ]
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def render_accounts_menu() -> Tuple[str, InlineKeyboardMarkup]:
    accounts = store.get_accounts()
    if not accounts:
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Login Account", callback_data="login:start")],
            [InlineKeyboardButton("⬅️ Main Menu", callback_data="menu:home")],
        ])
        return "👥 <b>Logged-In Accounts</b>\n\nNo accounts added yet.", kb

    lines = ["👥 <b>Logged-In Accounts</b>", "Select an account to view device details, sync, or logout:", ""]
    rows: List[List[InlineKeyboardButton]] = []
    for phone, acc in accounts.items():
        badge = status_badge(phone)
        pts = fmt_points(acc.get("points"))
        rows.append([
            InlineKeyboardButton(
                f"{badge} {phone} • {pts} pts ({acc.get('name', 'Guest')})",
                callback_data=f"acc:view:{phone}",
            )
        ])
    rows.append([
        InlineKeyboardButton("➕ Login Another", callback_data="login:start"),
        InlineKeyboardButton("⬅️ Main Menu", callback_data="menu:home"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def render_account_detail(phone: str) -> Tuple[str, InlineKeyboardMarkup]:
    acc = store.get_account(phone)
    if not acc:
        return "Account not found.", InlineKeyboardMarkup(
            [[InlineKeyboardButton("⬅️ Back", callback_data="menu:accounts")]]
        )

    rt = manager.get_rt(phone)
    dev = acc.get("device") or {}
    hl = acc.get("hourly_limit") or {}
    pts = fmt_points(acc.get("points"))
    rs = acc.get("value_rupees") if acc.get("value_rupees") is not None else float(acc.get("points") or 0) / 100.0
    active = manager.is_active(phone)

    reset_dt = parse_iso_dt(hl.get("resets_at"))
    reset_str = fmt_ist(reset_dt) if reset_dt else "—"

    lines = [
        f"👤 <b>Account Details</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📱 Phone: <code>{html.escape(phone)}</code>",
        f"🏷 Name: <b>{html.escape(acc.get('name', 'Guest'))}</b>",
        f"💰 Total Points: <b>{pts} pts</b> (₹{rs:,.2f})",
        f"🏆 Best Score: <code>{acc.get('my_best_score', 0)}</code>  |  Plays Today: <code>{acc.get('plays_today', 0)}</code>",
        f"⏱ Hourly Limit: <code>{hl.get('plays_this_hour', 0)}/{hl.get('max', 10)}</code> (Resets: {reset_str})",
        "",
        "📱 <b>Unique Device Identity:</b>",
        f"├ Model: <code>{html.escape(dev.get('model', 'Unknown'))}</code>",
        f"└ Device ID: <code>{html.escape(dev.get('device_id', '—'))}</code>",
        "",
        f"⚙️ Status: {status_badge(phone)} <b>{rt.status}</b> — {html.escape(rt.detail)}",
    ]

    toggle_btn = (
        InlineKeyboardButton("⏹️ Stop Collecting", callback_data=f"acc:toggle:{phone}")
        if active
        else InlineKeyboardButton("▶️ Start Collecting", callback_data=f"acc:toggle:{phone}")
    )
    rows = [
        [toggle_btn, InlineKeyboardButton("🔄 Sync Balance", callback_data=f"acc:sync:{phone}")],
        [InlineKeyboardButton("🚪 Logout This Account", callback_data=f"logout:ask:{phone}")],
        [
            InlineKeyboardButton("⬅️ Accounts", callback_data="menu:accounts"),
            InlineKeyboardButton("🏠 Home", callback_data="menu:home"),
        ],
    ]
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def render_logout_menu() -> Tuple[str, InlineKeyboardMarkup]:
    accounts = store.get_accounts()
    if not accounts:
        return "🚪 <b>Logout Account</b>\n\nNo accounts logged in.", InlineKeyboardMarkup(
            [[InlineKeyboardButton("⬅️ Main Menu", callback_data="menu:home")]]
        )

    rows: List[List[InlineKeyboardButton]] = []
    for phone, acc in accounts.items():
        pts = fmt_points(acc.get("points"))
        rows.append([
            InlineKeyboardButton(
                f"🚪 Logout {phone} ({pts} pts)",
                callback_data=f"logout:ask:{phone}",
            )
        ])
    rows.append([InlineKeyboardButton("⬅️ Main Menu", callback_data="menu:home")])
    return "🚪 <b>Logout Account</b>\nSelect an account to log out and remove:", InlineKeyboardMarkup(rows)


# =============================================================================
# Auth Guard & Input State Helpers
# =============================================================================


def is_authorized(update: Update) -> bool:
    user = update.effective_user
    if not user:
        return False
    if not ALLOWED_USER_IDS:
        return True
    return user.id in ALLOWED_USER_IDS


async def ensure_owner_chat(update: Update) -> None:
    if update.effective_chat:
        cid = update.effective_chat.id
        if store.data.get("owner_chat_id") != cid:
            store.data["owner_chat_id"] = cid
            await store.save()


async def safe_edit(query, text: str, reply_markup: InlineKeyboardMarkup) -> None:
    try:
        await query.edit_message_text(
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
        )
    except BadRequest as e:
        if "message is not modified" not in str(e).lower():
            raise


# =============================================================================
# Telegram Command Handlers
# =============================================================================


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        uid = update.effective_user.id if update.effective_user else "?"
        await update.message.reply_text(
            f"⛔ Unauthorized.\nYour Telegram User ID: <code>{uid}</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    context.user_data.pop("login_state", None)
    await ensure_owner_chat(update)
    if update.effective_chat:
        manager.unregister_live_panel(update.effective_chat.id)

    text, kb = render_main_menu()
    if not ALLOWED_USER_IDS and update.effective_user:
        text += (
            f"\n\n🔐 <i>Tip: Set <code>ALLOWED_USER_IDS={update.effective_user.id}</code> "
            f"in Railway Variables to lock this bot to your account.</i>"
        )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        return
    context.user_data.pop("login_state", None)
    await ensure_owner_chat(update)

    text, kb = render_live_status(auto_on=True)
    msg = await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    manager.register_live_panel(msg.chat_id, msg.message_id, auto=True)


async def cmd_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        return
    context.user_data.pop("login_state", None)
    await ensure_owner_chat(update)
    text, kb = render_run_menu()
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_login(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        return
    await ensure_owner_chat(update)
    context.user_data["login_state"] = {"step": "awaiting_phone"}
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="login:cancel")]])
    await update.message.reply_text(
        "➕ <b>Login New Account</b>\n\n"
        "Send the <b>10-digit mobile number</b> registered on Naturals Rewards (e.g. <code>9907238825</code>).\n"
        "<i>A unique Android device identity will be assigned automatically.</i>",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


async def cmd_logout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        return
    context.user_data.pop("login_state", None)
    await ensure_owner_chat(update)
    text, kb = render_logout_menu()
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_stopall(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        return
    await ensure_owner_chat(update)
    n = await manager.stop_all(persist=True)
    text, kb = render_main_menu()
    await update.message.reply_text(
        f"⏹️ Stopped <b>{n}</b> active account(s).\n\n{text}",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        return
    context.user_data.pop("login_state", None)
    text, kb = render_main_menu()
    await update.message.reply_text("❌ Cancelled.\n\n" + text, parse_mode=ParseMode.HTML, reply_markup=kb)


# =============================================================================
# Text Input Handler (Phone -> OTP Login Flow via Next.js Server Actions)
# =============================================================================


async def on_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.message:
        return
    await ensure_owner_chat(update)

    state = context.user_data.get("login_state")
    if not state:
        return

    raw = (update.message.text or "").strip()
    step = state.get("step")

    if step == "awaiting_phone":
        digits = re.sub(r"\D", "", raw)
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]

        if len(digits) != 10:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="login:cancel")]])
            await update.message.reply_text(
                "⚠️ Please enter a valid <b>10-digit Indian mobile number</b> (example: <code>9876543210</code>).",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
            return

        existing_acc = store.get_account(digits)
        if existing_acc and existing_acc.get("device"):
            device = existing_acc["device"]
        else:
            existing_ids = {
                a.get("device", {}).get("device_id")
                for a in store.get_accounts().values()
            }
            device = generate_device_identity(existing_ids)

        wait_msg = await update.message.reply_text(
            f"📨 Sending OTP to <code>{digits}</code>...",
            parse_mode=ParseMode.HTML,
        )

        st, resp = await api_send_otp(digits, device)
        if st == 200 and resp.get("ok"):
            context.user_data["login_state"] = {
                "step": "awaiting_otp",
                "phone": digits,
                "device": device,
            }
            kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("🔄 Resend OTP", callback_data="login:resend"),
                    InlineKeyboardButton("❌ Cancel", callback_data="login:cancel"),
                ]
            ])
            await wait_msg.edit_text(
                f"✅ OTP sent to <code>{digits}</code>!\n\n"
                f"📱 Assigned Device: <code>{html.escape(device['model'])}</code>\n"
                f"🆔 Device ID: <code>{device['device_id'][:18]}…</code>\n\n"
                f"👉 <b>Reply with the OTP code</b> you received:",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
        else:
            err_msg = resp.get("message") or resp.get("error") or str(resp)[:160]
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="login:cancel")]])
            await wait_msg.edit_text(
                f"❌ Failed to send OTP (HTTP {st}): <code>{html.escape(str(err_msg))}</code>\n\n"
                f"Try sending the 10-digit phone number again or tap Cancel.",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )

    elif step == "awaiting_otp":
        otp = re.sub(r"\D", "", raw)
        if not (4 <= len(otp) <= 8):
            kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("🔄 Resend OTP", callback_data="login:resend"),
                    InlineKeyboardButton("❌ Cancel", callback_data="login:cancel"),
                ]
            ])
            await update.message.reply_text(
                "⚠️ Invalid OTP format. Please send the numeric OTP code (usually 4–6 digits).",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
            return

        phone = state["phone"]
        device = dict(state["device"])
        wait_msg = await update.message.reply_text(
            f"🔐 Verifying OTP for <code>{phone}</code>...",
            parse_mode=ParseMode.HTML,
        )

        st, resp, set_cookies = await api_verify_otp(phone, otp, device)
        token = set_cookies.get("loyalty_token")
        if not token and isinstance(resp.get("data"), dict):
            token = resp["data"].get("token")

        if st == 200 and resp.get("ok") and token:
            if set_cookies.get("loyalty_device"):
                device["device_id"] = set_cookies["loyalty_device"]

            if manager.is_active(phone):
                await manager.stop_account(phone, persist=False)

            store.data["accounts"][phone] = {
                "phone": phone,
                "token": token,
                "device": device,
                "name": "Guest",
                "phone_masked": mask_phone(phone),
                "points": 0.0,
                "value_rupees": 0.0,
                "plays_today": 0,
                "my_best_score": 0,
                "top_score": 0,
                "hourly_limit": {},
                "play_gap": {},
                "auto_collect": False,
                "logged_in_at": now_ist().isoformat(),
            }
            await store.save()

            await manager.sync_account_home(phone)
            acc = store.get_account(phone) or {}
            context.user_data.pop("login_state", None)

            pts = fmt_points(acc.get("points"))
            rs = acc.get("value_rupees", 0.0)
            hl = acc.get("hourly_limit") or {}
            hr_line = f"{hl.get('plays_this_hour', 0)}/{hl.get('max', 10)}" if hl.get("enabled") else "Available"

            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("▶️ Start Collecting Now", callback_data=f"run:start_one:{phone}")],
                [
                    InlineKeyboardButton("➕ Login Another", callback_data="login:start"),
                    InlineKeyboardButton("🏠 Main Menu", callback_data="menu:home"),
                ],
            ])
            await wait_msg.edit_text(
                f"🎉 <b>Login Successful!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📱 Phone: <code>{phone}</code> ({html.escape(acc.get('name', 'Guest'))})\n"
                f"💰 Total Points: <b>{pts} pts</b> (₹{rs:,.2f})\n"
                f"🎮 Hourly Plays: <code>{hr_line}</code>\n"
                f"📲 Device: <code>{html.escape(device['model'])}</code>\n"
                f"🆔 Device ID: <code>{device['device_id']}</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
        else:
            err_msg = resp.get("message") or resp.get("error") or str(resp)[:160]
            kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("🔄 Resend OTP", callback_data="login:resend"),
                    InlineKeyboardButton("❌ Cancel", callback_data="login:cancel"),
                ]
            ])
            await wait_msg.edit_text(
                f"❌ OTP verification failed (HTTP {st}): <code>{html.escape(str(err_msg))}</code>\n\n"
                f"Send the OTP again, tap <b>Resend OTP</b>, or tap <b>Cancel</b>.",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )


# =============================================================================
# Inline Button Callback Router
# =============================================================================


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        if update.callback_query:
            await update.callback_query.answer("⛔ Unauthorized", show_alert=True)
        return

    query = update.callback_query
    if not query or not query.data:
        return
    await ensure_owner_chat(update)
    data = query.data
    chat_id = query.message.chat_id if query.message else None

    if not data.startswith("login:"):
        context.user_data.pop("login_state", None)

    if chat_id and not (data.startswith("live:") or data == "menu:live"):
        manager.unregister_live_panel(chat_id)

    # ---- Navigation Menus ----
    if data == "menu:home":
        await query.answer()
        text, kb = render_main_menu()
        await safe_edit(query, text, kb)

    elif data == "menu:refresh":
        await query.answer("Refreshing balances (paced)...")
        for phone in list(store.get_accounts().keys()):
            await manager.sync_account_home(phone)
        text, kb = render_main_menu()
        await safe_edit(query, text, kb)

    elif data == "menu:run":
        await query.answer()
        text, kb = render_run_menu()
        await safe_edit(query, text, kb)

    elif data == "menu:live":
        await query.answer("Loading live status...")
        text, kb = render_live_status(auto_on=True)
        await safe_edit(query, text, kb)
        if chat_id and query.message:
            manager.register_live_panel(chat_id, query.message.message_id, auto=True)

    elif data == "menu:accounts":
        await query.answer()
        text, kb = render_accounts_menu()
        await safe_edit(query, text, kb)

    elif data == "menu:logout":
        await query.answer()
        text, kb = render_logout_menu()
        await safe_edit(query, text, kb)

    # ---- Live Status Actions ----
    elif data == "live:sync":
        await query.answer("Syncing live points from server...")
        for phone in list(store.get_accounts().keys()):
            await manager.sync_account_home(phone)
        auto_on = bool(chat_id and manager.live_panels.get(chat_id, {}).get("auto", True))
        text, kb = render_live_status(auto_on=auto_on)
        await safe_edit(query, text, kb)

    elif data == "live:toggle_auto":
        cur = bool(chat_id and manager.live_panels.get(chat_id, {}).get("auto", False))
        new_auto = not cur
        if chat_id and query.message:
            manager.register_live_panel(chat_id, query.message.message_id, auto=new_auto)
        await query.answer(f"Auto-update {'enabled' if new_auto else 'paused'}")
        text, kb = render_live_status(auto_on=new_auto)
        await safe_edit(query, text, kb)

    elif data == "live:stop_all":
        n = await manager.stop_all(persist=True)
        await query.answer(f"Stopped {n} account(s)")
        auto_on = bool(chat_id and manager.live_panels.get(chat_id, {}).get("auto", True))
        text, kb = render_live_status(auto_on=auto_on)
        await safe_edit(query, text, kb)

    # ---- Run / Stop Collection Actions ----
    elif data.startswith("run:toggle:"):
        phone = data.split(":", 2)[2]
        if manager.is_active(phone):
            await manager.stop_account(phone, persist=True)
            await query.answer(f"⏹️ Stopped {phone}")
        else:
            started = await manager.start_account(phone, persist=True)
            await query.answer(f"▶️ Started {phone}" if started else "Already running")
        text, kb = render_run_menu()
        await safe_edit(query, text, kb)

    elif data.startswith("run:start_one:"):
        phone = data.split(":", 2)[2]
        await manager.start_account(phone, persist=True)
        await query.answer(f"▶️ Collection started for {phone}!")
        text, kb = render_live_status(auto_on=True)
        await safe_edit(query, text, kb)
        if chat_id and query.message:
            manager.register_live_panel(chat_id, query.message.message_id, auto=True)

    elif data == "run:start_all":
        started = 0
        for idx, phone in enumerate(list(store.get_accounts().keys())):
            if await manager.start_account(phone, persist=True, initial_delay=idx * 2.5):
                started += 1
        await query.answer(f"▶️ Started {started} account(s)")
        text, kb = render_run_menu()
        await safe_edit(query, text, kb)

    elif data == "run:stop_all":
        n = await manager.stop_all(persist=True)
        await query.answer(f"⏹️ Stopped {n} account(s)")
        text, kb = render_run_menu()
        await safe_edit(query, text, kb)

    # ---- Account Detail Actions ----
    elif data.startswith("acc:view:"):
        phone = data.split(":", 2)[2]
        await query.answer()
        text, kb = render_account_detail(phone)
        await safe_edit(query, text, kb)

    elif data.startswith("acc:sync:"):
        phone = data.split(":", 2)[2]
        await query.answer("Syncing balance...")
        await manager.sync_account_home(phone)
        text, kb = render_account_detail(phone)
        await safe_edit(query, text, kb)

    elif data.startswith("acc:toggle:"):
        phone = data.split(":", 2)[2]
        if manager.is_active(phone):
            await manager.stop_account(phone, persist=True)
            await query.answer(f"⏹️ Stopped {phone}")
        else:
            await manager.start_account(phone, persist=True)
            await query.answer(f"▶️ Started {phone}")
        text, kb = render_account_detail(phone)
        await safe_edit(query, text, kb)

    # ---- Login Flow Buttons ----
    elif data == "login:start":
        await query.answer()
        context.user_data["login_state"] = {"step": "awaiting_phone"}
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="login:cancel")]])
        await safe_edit(
            query,
            "➕ <b>Login Account</b>\n\n"
            "Send the <b>10-digit mobile number</b> registered on Naturals Rewards (e.g. <code>9907238825</code>).\n"
            "<i>Each account automatically gets its own unique Android device identity.</i>",
            kb,
        )

    elif data == "login:resend":
        state = context.user_data.get("login_state") or {}
        phone = state.get("phone")
        device = state.get("device")
        if not phone or not device:
            await query.answer("Session expired — tap Login again", show_alert=True)
            return
        st, resp = await api_send_otp(phone, device)
        if st == 200 and resp.get("ok"):
            await query.answer("✅ OTP resent!", show_alert=True)
        else:
            await query.answer(f"❌ Failed (HTTP {st})", show_alert=True)

    elif data == "login:cancel":
        context.user_data.pop("login_state", None)
        await query.answer("Cancelled")
        text, kb = render_main_menu()
        await safe_edit(query, text, kb)

    # ---- Logout Flow Buttons ----
    elif data.startswith("logout:ask:"):
        phone = data.split(":", 2)[2]
        acc = store.get_account(phone)
        if not acc:
            await query.answer("Account already removed", show_alert=True)
            text, kb = render_logout_menu()
            await safe_edit(query, text, kb)
            return
        await query.answer()
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Yes, Logout", callback_data=f"logout:yes:{phone}"),
                InlineKeyboardButton("❌ Cancel", callback_data="menu:logout"),
            ]
        ])
        await safe_edit(
            query,
            f"🚪 <b>Confirm Logout</b>\n\n"
            f"Are you sure you want to log out <code>{html.escape(phone)}</code> ({html.escape(acc.get('name', 'Guest'))})?\n"
            f"<i>Active collection for this account will stop and its saved token & device identity will be deleted.</i>",
            kb,
        )

    elif data.startswith("logout:yes:"):
        phone = data.split(":", 2)[2]
        acc = store.get_account(phone)
        if acc:
            await manager.stop_account(phone, persist=False)
            try:
                await api_logout(acc["token"], acc["device"])
            except Exception:
                pass
            store.data["accounts"].pop(phone, None)
            manager.runtimes.pop(phone, None)
            await store.save()
            await query.answer(f"✅ Logged out {phone}", show_alert=True)
        else:
            await query.answer("Account not found")
        text, kb = render_main_menu()
        await safe_edit(query, text, kb)


# =============================================================================
# Railway Optional HTTP Healthcheck Server
# =============================================================================


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({
            "ok": True,
            "service": "santa-catch-bot-v2",
            "accounts": len(store.get_accounts()),
            "running": manager.running_count(),
            "ist_time": fmt_ist(now_ist()),
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return  # Keep Railway logs clean


def start_health_server_if_port_set() -> Optional[ThreadingHTTPServer]:
    port_raw = os.environ.get("PORT", "").strip()
    if not port_raw or not port_raw.isdigit():
        return None
    port = int(port_raw)
    server = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True, name="health-http")
    t.start()
    logger.info("Healthcheck HTTP server listening on 0.0.0.0:%d", port)
    return server


# =============================================================================
# Startup & Shutdown Lifecycle Hooks
# =============================================================================


async def post_init(application: Application) -> None:
    manager.app = application
    await application.bot.set_my_commands([
        BotCommand("start", "Open Main Dashboard"),
        BotCommand("status", "Live Points & Collection Status"),
        BotCommand("run", "Start / Stop Account Collection"),
        BotCommand("login", "Login a New Account (OTP)"),
        BotCommand("logout", "Logout an Account"),
        BotCommand("stopall", "Stop All Collecting Accounts"),
        BotCommand("cancel", "Cancel Current Action"),
    ])

    resumed = []
    idx = 0
    for phone, acc in list(store.get_accounts().items()):
        if acc.get("auto_collect"):
            if await manager.start_account(phone, persist=False, initial_delay=idx * 2.5):
                resumed.append(phone)
                idx += 1

    if resumed:
        logger.info("Auto-resumed %d account(s): %s", len(resumed), ", ".join(resumed))
        await manager.notify_owner(
            f"🚀 <b>Bot Online (Railway)</b>\n"
            f"Auto-resumed <b>{len(resumed)}</b> account(s):\n"
            + "\n".join(f"• <code>{html.escape(p)}</code>" for p in resumed)
        )


async def post_shutdown(application: Application) -> None:
    logger.info("Shutting down workers cleanly...")
    await manager.stop_all(persist=False)
    if manager._live_task and not manager._live_task.done():
        manager._live_task.cancel()


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN environment variable is missing! Set BOT_TOKEN in Railway Variables."
        )

    start_health_server_if_port_set()

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("status", cmd_status))
    application.add_handler(CommandHandler("run", cmd_run))
    application.add_handler(CommandHandler("login", cmd_login))
    application.add_handler(CommandHandler("logout", cmd_logout))
    application.add_handler(CommandHandler("stopall", cmd_stopall))
    application.add_handler(CommandHandler("cancel", cmd_cancel))
    application.add_handler(CallbackQueryHandler(on_callback))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text_message))

    logger.info("Starting Santa Catch Telegram Bot v2 (DATA_DIR=%s)...", DATA_DIR)
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()

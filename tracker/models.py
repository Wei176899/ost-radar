from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone, timedelta

TW = timezone(timedelta(hours=8))
TODAY = datetime.now(TW).date()

# 狀態
PRE, STOCK, OUT, UNKNOWN = "預購", "現貨", "缺貨", "待確認"
ORDER = "可訂購"   # 可下單但通路需向海外／廠商調貨（不是現貨，也不是新品預購）
STATUSES = (PRE, STOCK, ORDER, UNKNOWN, OUT)

SOURCE_META = {
    "books": {"name": "博客來", "type": "書店電商", "home": "https://www.books.com.tw/"},
    "eslite": {"name": "誠品線上", "type": "書店電商", "home": "https://www.eslite.com/"},
    "gmusic": {"name": "玫瑰大眾", "type": "唱片行", "home": "https://www.g-music.com.tw/"},
    "candlelight": {"name": "燭光唱片", "type": "唱片行", "home": "https://www.candlelightrecords.tw/"},
    "shs": {"name": "山海山唱片行", "type": "唱片行", "home": "https://www.shsmusic.tw/"},
    "ccr": {"name": "佳佳唱片行", "type": "唱片行", "home": "https://www.ccr.com.tw/"},
    "wwr": {"name": "小白兔唱片", "type": "唱片行", "home": "https://wwr.com.tw/"},
    "fivemusic": {"name": "五大唱片", "type": "唱片行", "home": "https://www.5music.com.tw/"},
    "rottenblues": {"name": "爛調唱片", "type": "唱片行", "home": "https://www.rottenblues.com/"},
    "tht": {"name": "THT 唱片", "type": "唱片行", "home": "https://www.thtrecords.com/"},
    "cosmic": {"name": "宇宙唱片", "type": "唱片行", "home": "https://www.cosmicmusicrecord.com/"},
    "vinylrecords": {"name": "大韜黑膠", "type": "唱片行", "home": "https://vinylrecords.com.tw/"},
    "fortissimo": {"name": "Fortissimo", "type": "唱片行", "home": "https://www.fortissimorecords.com.tw/"},
    "animate": {"name": "animate 台灣", "type": "書店電商", "home": "https://www.animate-onlineshop.com.tw/"},
    "ruten": {"name": "露天拍賣", "type": "拍賣", "home": "https://www.ruten.com.tw/"},
    "yahoo": {"name": "Yahoo 拍賣", "type": "拍賣", "home": "https://tw.bid.yahoo.com/"},
    "myacg": {"name": "買動漫", "type": "拍賣", "home": "https://www.myacg.com.tw/"},
}


@dataclass
class Item:
    source: str
    pid: str
    title: str
    url: str
    price: int | None = None
    status: str = UNKNOWN
    release: str = ""
    image: str = ""
    note: str = ""
    seller: str = ""
    fmt_hint: str | None = None
    is_ost: bool = False
    extra: str = ""            # 描述文字（只用於判斷，不輸出）
    verified: bool = False     # 是否已用商品頁 / 庫存 API 複查
    stock: int | None = None
    sold: int | None = None    # 已售出數量（通路有提供時）
    deadline: str = ""         # 預購截止日 YYYY-MM-DD
    barcode: str = ""          # 國際條碼（比價用）
    queries: list[str] = field(default_factory=list)
    # 分類（classify 後填入）
    fmt: str = ""
    discs: str = ""
    kind: str = ""
    sub: str = ""
    tags: list[str] = field(default_factory=list)
    franchise: str = ""
    jp: bool = False
    # 歷史
    first_seen: str = ""
    flags: list[str] = field(default_factory=list)
    prices: list = field(default_factory=list)  # 價格變動 [[YYYY-MM-DD, 價格], …]
    checked: str = ""          # 狀態最後確認日 YYYY-MM-DD

    @property
    def key(self) -> str:
        return f"{self.source}:{self.pid}"


def clean(s) -> str:
    s = html.unescape(str(s or ""))
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def to_int(v) -> int | None:
    try:
        return int(float(str(v).replace(",", "").replace("$", "").strip()))
    except (TypeError, ValueError):
        return None


def norm_date(s) -> str:
    """2026/10/28、10/28/2026、2026-10-28T..、2027/01、Unix 時間戳 → 2026-10-28（只有年月時用 01 日）。"""
    if not s:
        return ""
    if isinstance(s, (int, float)) or (isinstance(s, str) and s.isdigit() and len(s) >= 9):
        try:
            return datetime.fromtimestamp(int(s), TW).date().isoformat()
        except (ValueError, OSError):
            return ""
    s = str(s)
    m = re.search(r"(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})", s)
    if m:
        y, mo, d = m.groups()
    else:
        m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
        if m:
            mo, d, y = m.groups()
        else:
            m = re.search(r"(\d{4})\s*[/.年-]\s*(\d{1,2})", s)
            if not m:
                return ""
            (y, mo), d = m.groups(), 1
    if not 1950 <= int(y) <= TODAY.year + 3:  # 通路資料偶有打錯的年份（例如 2323）
        return ""
    try:
        return date(int(y), int(mo), int(d)).isoformat()
    except ValueError:
        return ""


def last_day(iso: str) -> str:
    """只有年月的日期（2027-01）以月底計，才能和完整日期比較。"""
    return iso + "-31" if len(iso) == 7 else iso


def is_future(iso: str) -> bool:
    return bool(iso) and last_day(iso) > TODAY.isoformat()


PREORDER_RE = re.compile(r"預購|預定|預約|予約|代訂|預計.{0,8}(?:出貨|發售|到貨)|Pre-?order", re.I)


def title_says_preorder(t: str) -> bool:
    return bool(PREORDER_RE.search(t))


def norm_barcode(s) -> str:
    """取出 8～14 碼的商品條碼（例如佳佳的 A8800365015228 → 8800365015228）。"""
    m = re.search(r"(\d{8,14})", str(s or ""))
    return m.group(1).lstrip("0") if m else ""


def month_day(s: str, ref: date | None = None) -> str:
    """「11/18」這類沒有年份的日期，推算成最近的未來日期。"""
    m = re.search(r"(\d{1,2})/(\d{1,2})", s or "")
    if not m:
        return ""
    ref = ref or TODAY
    mo, d = int(m.group(1)), int(m.group(2))
    for y in (ref.year, ref.year + 1):
        try:
            dt = date(y, mo, d)
        except ValueError:
            return ""
        if dt >= ref - timedelta(days=30):
            return dt.isoformat()
    return ""


def dump_lines(obj) -> str:
    """一筆資料一行的 JSON：仍是合法 JSON，但 git 只會記錄有變動的那幾行，repo 成長慢很多。"""
    one = lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":"))  # noqa: E731
    nl = "\n"
    if isinstance(obj, list):
        return "[" + nl + ("," + nl).join(one(v) for v in obj) + nl + "]" + nl
    if isinstance(obj, dict):
        parts = []
        for k, v in obj.items():
            if isinstance(v, dict) and len(v) > 20:  # 大型對照表（例如 state 的 items）逐筆換行
                inner = ("," + nl).join(one(kk) + ":" + one(vv) for kk, vv in v.items())
                parts.append(one(k) + ":{" + nl + inner + nl + "}")
            else:
                parts.append(one(k) + ":" + one(v))
        return "{" + nl + ("," + nl).join(parts) + nl + "}" + nl
    return one(obj) + nl

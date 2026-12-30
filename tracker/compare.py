"""比價：把不同通路的同一商品歸成一組，標出可購買的最低價。

配對順序：
1. 國際條碼與格式相同 → 同一商品（品名寫法不同也算）；兩邊都有條碼但不同 → 不同商品
2. 品名正規化後的關鍵詞相似（Jaccard），且格式、張數、版本（彩膠 / 一般）不衝突；
   最相似的先配，且合併後整組仍不可有互相衝突的成員（A≈B、B≈C 不代表 A≈C）
"""
from __future__ import annotations

import hashlib
import unicodedata
from datetime import date, timedelta
import re
from collections import Counter, defaultdict

from .classify import is_western

# 店家裝飾與促銷字眼：比對時忽略
NOISE_RE = re.compile(
    r"【[^】]*】|\[[^\]]*(?:代購|預購|現貨|全新|免運)[^\]]*\]|"
    r"代購|代訂|預購|預訂|預約|現貨|全新|未拆|免運|限時|熱銷|正版|官方|進口|日版|日本|台壓|"
    r"黑膠唱片|黑膠|唱片|LP盤|アナログ盤|アナログ|レコード|vinyl|lp|cd|原聲帶|原聲|サウンドトラック|"
    r"soundtrack|original|o\.s\.t\.?|ost|限定盤|限定|初回|完全生産|完全生產|生産|生產|盤|版", re.I)
COLOR_RE = re.compile(r"彩膠|畫膠|colou?r|clear|splatter|marble|透明|picture|translucent", re.I)
BLACK_RE = re.compile(r"黑膠(?!唱片)|black vinyl", re.I)
DISCS_RE = re.compile(r"(\d)\s?(?:LP|CD)", re.I)
TOKEN_RE = re.compile(r"[a-z0-9]+|[぀-ヿ一-鿿]+")


def tokens(title: str) -> set[str]:
    t = NOISE_RE.sub(" ", title.lower())
    out: set[str] = set()
    for w in TOKEN_RE.findall(t):
        if w.isascii():
            if len(w) >= 2 and not w.isdigit():
                out.add(w)
            elif w.isdigit() and len(w) <= 2:  # 作品編號，例如 FF「15」、Vol.「2」
                out.add("#" + w)
        else:
            out.update(w[i:i + 2] for i in range(len(w) - 1)) if len(w) > 1 else out.add(w)
    return out


def edition(title: str) -> str:
    if COLOR_RE.search(title):
        return "color"
    if BLACK_RE.search(title):
        return "black"
    return ""


LIMITED_RE = re.compile(r"初回|限定|limited|deluxe|豪華|box", re.I)
NORMAL_RE = re.compile(r"通常盤|一般版|standard", re.I)
NUM_STRIP_RE = re.compile(r"\d+\s?(?:rpm|轉|g\b|克)|\d\s?(?:LP|CD|吋|寸|inch|\")|\b(?:19|20)\d{2}\b|\d{3,}|[A-Z]{2,}-?\d+", re.I)


# 單一字母 I / V / X 多半不是續作編號，不收
ROMAN = {r: str(n) for n, r in enumerate("II III IV V VI VII VIII IX X XI XII XIII XIV XV XVI".split(), 2) if len(r) > 1}
ROMAN_RE = re.compile(r"(?<![A-Za-z])(" + "|".join(sorted(ROMAN, key=len, reverse=True)) + r")(?![A-Za-z])", re.I)
# 「魯邦三世」是角色名、「VI【」是賣場編號，都不是續作編號
NOT_SEQUEL_RE = re.compile(r"(?:lupin|ルパン|魯邦)(?: the)?\s?(?:III|3(?:rd)?|三世)|VI(?=【)|(?<![A-Za-z])(?-i:Vi)$", re.I)
# 只認明確的改編字眼；Cover、Concert、Orchestra 常出現在原聲帶品名裡
REWORK_RE = re.compile(r"交響|組曲|Symphonic (?:Suite|Poem|Experience)|Piano|鋼琴|ピアノ|Jazz|爵士", re.I)
SEQUEL_RE = re.compile(r"(?<![A-Za-z])Re\s?[:：]")


def numbers(title: str) -> frozenset[str]:
    """作品編號 / 集數（例如 FF「15」、Vol.「2」、第「3」集），去掉張數、年份、型號後的 1～2 位數字。"""
    t = NUM_STRIP_RE.sub(" ", NOT_SEQUEL_RE.sub(" ", unicodedata.normalize("NFKC", title)))
    arabic = {str(int(x)) for x in re.findall(r"(?<!\d)(?<!\d\.)(\d{1,2})(?!\d)(?!\.\d)", t)}
    return frozenset(arabic | {ROMAN[x.upper()] for x in ROMAN_RE.findall(t)})


def edition_tier(title: str) -> str:
    if NORMAL_RE.search(title):
        return "normal"
    if LIMITED_RE.search(title):
        return "limited"
    return ""


def traits(r: dict) -> dict[str, set]:
    """整組必須一致的特徵；空集合表示品名沒寫，不算衝突。"""
    one = lambda v: {v} if v else set()  # noqa: E731
    m = DISCS_RE.search(r["t"])
    return {"bc": one(r["bc"] if len(r.get("bc") or "") >= 11 else ""), "discs": one(m and m.group(1)),
            "edition": one(edition(r["t"])), "tier": one(edition_tier(r["t"])), "fr": one(r.get("fr")),
            "shop": one(r["s"] if r["s"] not in MARKETS else "")}


def clash(a: dict[str, set], b: dict[str, set]) -> bool:
    return bool(a["shop"] & b["shop"]) or any(a[k] and b[k] and not a[k] & b[k] for k in a if k != "shop")


MARKETS: set[str] = set()  # 拍賣通路：同一商品常有多位賣家，可在同通路內合併


def compatible(a: dict, b: dict) -> bool:
    if a["f"] != b["f"]:
        return False
    if len(a.get("bc") or "") >= 11 and len(b.get("bc") or "") >= 11 and a["bc"] != b["bc"]:
        return False
    if a["s"] == b["s"] and a["s"] not in MARKETS and not (a.get("bc") and a.get("bc") == b.get("bc")):
        return False  # 同一家商店不會重複上架同一商品
    da, db = DISCS_RE.search(a["t"]), DISCS_RE.search(b["t"])
    if da and db and da.group(1) != db.group(1):
        return False
    ea, eb = edition(a["t"]), edition(b["t"])
    if ea and eb and ea != eb:
        return False
    if a.get("fr") and b.get("fr") and a["fr"] != b["fr"]:
        return False
    if numbers(a["t"]) != numbers(b["t"]):  # 不同集數 / 續作
        return False
    if bool(SEQUEL_RE.search(a["t"])) != bool(SEQUEL_RE.search(b["t"])):
        return False
    if bool(REWORK_RE.search(a["t"])) != bool(REWORK_RE.search(b["t"])):  # 原聲帶與改編盤是不同唱片
        return False
    ta, tb = edition_tier(a["t"]), edition_tier(b["t"])
    if ta and tb and ta != tb:  # 通常盤 vs 初回限定盤
        return False
    return True


def fresh(row: dict, days: int = 3) -> bool:
    ck = row.get("ck") or ""
    return not ck or ck >= (date.today() - timedelta(days=days)).isoformat()


def group(rows: list[dict], threshold: float = 0.62, markets: set[str] | None = None) -> None:
    """就地寫入 g（組別 id）、gn（組內筆數）、best（是否為組內可購買最低價）。"""
    MARKETS.clear()
    MARKETS.update(markets or ())
    n = len(rows)
    parent = list(range(n))
    group_traits = [traits(r) for r in rows]

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
            group_traits[ra] = {k: v | group_traits[rb][k] for k, v in group_traits[ra].items()}

    # 1) 條碼
    by_code: dict[tuple[str, str], int] = {}
    for i, r in enumerate(rows):
        if r.get("bc"):
            union(by_code.setdefault((r["bc"], r["f"]), i), i)

    # 2) 品名相似：倒排索引找候選，只比較共用少見關鍵詞的組合
    toks = [tokens(r["t"]) for r in rows]
    index: dict[str, list[int]] = defaultdict(list)
    for i, ts in enumerate(toks):
        for t in ts:
            index[t].append(i)
    pairs = []
    for i, ts in enumerate(toks):
        if len(ts) < 3:
            continue
        cand: dict[int, int] = defaultdict(int)
        for t in ts:
            post = index[t]
            if len(post) > 80:  # 太常見的詞不拿來配對
                continue
            for j in post:
                if j > i:
                    cand[j] += 1
        for j, shared in cand.items():
            if shared < 2 or not compatible(rows[i], rows[j]):
                continue
            tj = toks[j]
            sim = len(ts & tj) / len(ts | tj)
            if sim >= threshold:
                pairs.append((-sim, i, j))
    for _, i, j in sorted(pairs):
        if not clash(group_traits[find(i)], group_traits[find(j)]):
            union(i, j)

    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)
    for members in groups.values():
        gid = hashlib.sha1(min(rows[i]["id"] for i in members).encode()).hexdigest()[:10]
        # 可購買且價格合理（拍賣常有 1 元、外幣或誘餌價，低於 250 元不列入最低價）
        # 超過 3 天沒確認的價格可能已變動，不參與比價
        buyable = [i for i in members if rows[i]["st"] in ("現貨", "預購", "可訂購", "待確認")
                   and (rows[i].get("p") or 0) >= 250 and fresh(rows[i])]
        rank = {"現貨": 0, "預購": 1, "可訂購": 2}
        best = min(buyable, key=lambda i: (rank.get(rows[i]["st"], 3), rows[i]["p"]), default=None) if buyable else None
        low = min((rows[i]["p"] for i in buyable), default=None)
        kinds = Counter(rows[i]["k"] for i in members if rows[i]["k"] != "other").most_common(2)
        jp = any(rows[i]["jp"] and rows[i].get("fr") for i in members)  # 只有追蹤中的作品才夠可靠，能推及整組
        for i in members:
            rows[i].pop("pick", None)
            rows[i]["jp"] = rows[i]["jp"] or (jp and not is_western(rows[i]["t"]))  # 同一商品的分類應一致
            if rows[i]["k"] == "other" and kinds and (len(kinds) == 1 or kinds[0][1] > kinds[1][1]):
                rows[i]["k"] = kinds[0][0]
            rows[i]["g"] = gid
            rows[i]["gn"] = len(members)
            rows[i]["best"] = bool(len(members) > 1 and low is not None and i in buyable and rows[i]["p"] == low)
        if best is not None and len(members) > 1:
            rows[best]["pick"] = True  # 組內推薦：有現貨優先，其次價格

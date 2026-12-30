"""各通路：搜尋 + 庫存複查。

每個通路實作：
    search(query) -> list[Item]     依關鍵字搜尋（有些通路改用 crawl）
    crawl() -> list[Item]           直接走分類頁（燭光唱片）
    verify(items, state, limit)     到商品頁 / 庫存 API 再確認狀態
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

from .classify import MOVIE_RE, is_western
from .models import (ORDER, OUT, PRE, STOCK, UNKNOWN, Item, clean, is_future, month_day, norm_barcode, norm_date,
                     title_says_preorder, to_int)

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept-Language": "zh-TW,zh;q=0.9,ja;q=0.8,en;q=0.7",
}
MARKET_PRE_RE = re.compile(r"代購|代訂|日本代|空運|海運")
MARKET_SOLD_RE = re.compile(r"售罄|已售完|已售出|完售")


def market_fix(it):
    """拍賣賣家常把已賣完的商品留著，標題寫「售罄」或把價格改成 99999 之類的佔位數字。"""
    if MARKET_SOLD_RE.search(it.title):
        it.status = OUT
    p = it.price
    if p and (p >= 100000 or re.fullmatch(r"(\d)\1{4,}", str(p))):
        it.price = None
        it.note = "標價非實際售價，請向賣家確認"
    return it


PAGE_CODE_RE = re.compile(r'"(?:gtin\d*|sku)"\s*:\s*"#?(\d{12,14})"')


MUSIC_TYPE_RE = re.compile(r"(?<!V)CD|黑膠")


class SourceDown(Exception):
    """通路被判定無法連線或已超過時間上限，後續請求直接略過。"""


class Source:
    key = ""
    generic_only = False     # 只跑一般關鍵字
    marketplace = False      # 拍賣：作品關鍵字只跑黑膠 / 卡帶
    catalog = False          # 不用關鍵字，直接爬分類頁
    bare_franchise = False   # 作品關鍵字不加「黑膠」「原聲帶 CD」等後綴
    tentative = False        # 列表頁的狀態只是暫定，近期的複查結果優先
    page_barcode = False     # 列表沒有條碼，需從商品頁補

    timeout = 20                # 每個請求的逾時秒數
    MAX_CONSECUTIVE_FAILS = 6   # 連續失敗這麼多次就判定此通路擋連線，停止嘗試

    def __init__(self, cfg: dict, log):
        self.cfg = cfg
        self.log = log
        self.s = requests.Session()
        self.s.headers.update(UA)
        self.delay = float(cfg.get("request_delay_sec", 0.7))
        self.limit = int(cfg.get("results_per_query", 40))
        self.fails = 0
        self.down = ""            # 非空字串 = 已停止此通路的原因
        self.partial = False      # 分類頁中途失敗：本次結果不完整，缺少的商品沿用上次資料
        self.complete = False     # 已逐筆回查：沒出現的就是真的下架，不必保留
        self.deadline = float("inf")

    def set_budget(self, minutes: float) -> None:
        """設定這個階段（搜尋或複查）最多可花的時間。"""
        self.deadline = time.monotonic() + minutes * 60

    def _req(self, method, url, retries=2, **kw):
        if self.down:
            raise SourceDown(self.down)
        if time.monotonic() > self.deadline:
            raise SourceDown("超過時間上限")
        last = None
        for attempt in range(retries):
            time.sleep(self.delay * (1 + attempt * 3))
            try:
                r = self.s.request(method, url, timeout=self.timeout, **kw)
                if r.status_code in (429, 502, 503) and attempt < retries - 1:
                    time.sleep(6)
                    last = r
                    continue
                r.raise_for_status()
                if "maintenance" in r.url:  # 平台維護頁（例如 WACA 的 maintenance.waca.ec）
                    self.down = "網站維護中"
                    raise SourceDown(self.down)
                self.fails = 0
                return r
            except requests.HTTPError:
                self._failed()
                raise
            except (requests.ConnectionError, requests.Timeout) as e:
                last = e
                if attempt == retries - 1:
                    self._failed()
                    raise
        self._failed()
        if isinstance(last, requests.Response):
            last.raise_for_status()
        raise RuntimeError(f"request failed: {url}")

    def _failed(self) -> None:
        self.fails += 1
        if self.fails >= self.MAX_CONSECUTIVE_FAILS and not self.down:
            self.down = f"連續 {self.fails} 次連線失敗（可能封鎖海外連線）"

    def get(self, url, **kw):
        return self._req("GET", url, **kw)

    def post(self, url, **kw):
        return self._req("POST", url, **kw)

    def search(self, q: str) -> list[Item]:
        return []

    def crawl(self) -> list[Item]:
        return []

    def recheck(self, ids: list[str]) -> list[Item]:
        """直接以編號查詢沒出現在搜尋結果的舊商品（搜尋只涵蓋最新的一部分）。"""
        return []

    def fetch_barcodes(self, items: list[Item], codes: dict[str, str], limit: int) -> None:
        """列表沒有條碼的通路：從商品頁的結構化資料（JSON-LD）補一次，結果記在 codes，之後不再重抓。"""
        for it in [i for i in items if not i.barcode and i.key not in codes][:limit]:
            if time.monotonic() > self.deadline:
                break
            try:
                t = self.get(it.url).text
            except SourceDown:
                break
            except Exception as e:  # noqa: BLE001
                self.log(f"  [{self.key}] 條碼查詢失敗 {it.pid}: {e}")
                continue
            m = PAGE_CODE_RE.search(t)
            codes[it.key] = norm_barcode(m.group(1)) if m else ""

    def verify(self, items: list[Item], state: dict, limit: int) -> None:
        pass


# ======================================================================= 博客來
class Books(Source):
    key = "books"

    def search(self, q):
        r = self.get(f"https://search.books.com.tw/search/query/key/{quote(q)}/cat/all/sort/5")
        r.encoding = "utf-8"
        soup = BeautifulSoup(r.text, "html.parser")
        out = []
        for td in soup.select(".table-td[id^=prod-itemlist-]")[: self.limit]:
            pid = td["id"].rsplit("-", 1)[-1]
            a = td.select_one("h4 a")
            if not a:
                continue
            ptype = clean(td.select_one(".type p").get_text()) if td.select_one(".type p") else ""
            if ptype and ptype not in ("CD", "DVD", "黑膠", "LP"):
                continue  # 書籍、3C 等
            title = clean(a.get("title") or a.get_text())
            price_b = td.select(".price b")
            img = td.select_one("img")
            image = (img.get("data-src") or img.get("src", "")) if img else ""
            out.append(Item("books", pid, title, f"https://www.books.com.tw/products/{pid}",
                            to_int(price_b[-1].get_text()) if price_b else None,
                            PRE if title_says_preorder(title) else UNKNOWN, image=image))
        return out

    def verify(self, items, state, limit):
        """發行日期取自商品頁（有快取）；購物車區塊有防機器人驗證，不做庫存查詢。"""
        cache = state.setdefault("books_release", {})
        budget = int(self.cfg.get("books_detail_limit", 80))
        self.delay = max(self.delay, 1.5)
        fails = 0
        for it in items:
            if it.pid not in cache and budget > 0 and fails < 3:
                budget -= 1
                try:
                    r = self.get(it.url)
                    r.encoding = "utf-8"
                    m = re.search(r"發行日期[：:]\s*([\d/]+)", r.text)
                    cache[it.pid] = norm_date(m.group(1)) if m else ""
                except Exception as e:  # noqa: BLE001
                    fails += 1
                    self.log(f"  [博客來] 商品頁失敗 {it.pid}: {e}")
            it.release = cache.get(it.pid, "")
            if is_future(it.release):
                it.status = PRE
        # 博客來的購物車區塊由瀏覽器端載入且有防機器人驗證，不做自動化庫存查詢
        for it in items:
            if it.status == UNKNOWN:
                it.note = "可訂購（博客來未提供庫存查詢）"


# ======================================================================= 誠品
class Eslite(Source):
    key = "eslite"

    def search(self, q):
        url = (f"https://athena.eslite.com/api/v2/search?q={quote(q)}"
               f"&size={self.limit}&start=0&sort=manufacturer_date+desc")
        data = self.get(url).json()
        out = []
        for h in data.get("hits", {}).get("hit", []):
            f = h.get("fields", {})
            cats = f.get("categories") or []
            mch = f.get("mch", "")
            if not mch.startswith("311") or mch.startswith("311XX"):
                continue  # 非音樂商品
            title = clean(f.get("name"))
            release = norm_date(f.get("manufacturer_date", ""))
            stock = to_int(f.get("stock")) or 0
            st = f.get("status", "")
            if st == "can_not_buy" or st == "not_add_to_notice":
                status = OUT
            elif is_future(release) or title_says_preorder(title):
                status = PRE
            elif st == "add_to_shopping_cart":
                status = STOCK if stock > 0 else ORDER
            else:
                status = UNKNOWN
            photo = f.get("product_photo_url", "")
            it = Item("eslite", str(h.get("id")), title,
                      f.get("url") or f"https://www.eslite.com/product/{h.get('id')}",
                      to_int(f.get("final_price")), status, release,
                      photo if photo.startswith("http") else (f"https://s.eslite.com{photo}" if photo else ""),
                      seller=" / ".join(f.get("author", [])[:2]))
            it.stock = stock
            it.extra = clean(f.get("description", ""))[:500]
            it.barcode = norm_barcode(f.get("ean"))
            it.fmt_hint = "vinyl" if "15442" in cats else "cd"
            it.is_ost = "15454" in cats
            out.append(it)
        return out

    def verify(self, items, state, limit):
        n = 0
        for it in items[:limit]:
            try:
                d = self.get(f"https://athena.eslite.com/api/v1/products/{it.pid}").json()
            except Exception as e:  # noqa: BLE001
                self.log(f"  [誠品] 複查失敗 {it.pid}: {e}")
                continue
            n += 1
            it.verified = True
            it.stock = to_int(d.get("stock"))
            it.release = norm_date(d.get("manufacturer_date", "")) or it.release
            it.price = to_int(d.get("final_price")) or it.price
            btn = d.get("product_button_status") or ""
            mode = (d.get("sale_mode_text") or d.get("sale_mode") or "") or ""
            lv3 = d.get("level3_name") or ""
            if "原聲" in lv3 or "配樂" in lv3:
                it.is_ost = True
            it.barcode = norm_barcode(d.get("ean")) or it.barcode
            if "預購" in str(mode) or (is_future(it.release) and btn == "add_to_shopping_cart"):
                it.status = PRE
                it.deadline = norm_date(d.get("sale_mode_end_date") or "")
            elif btn == "add_to_shopping_cart":
                it.status = STOCK if (it.stock or 0) > 0 else ORDER
                if not it.stock:
                    it.note = "需調貨"
            else:
                it.status = OUT
        self.log(f"  [誠品] 已複查 {n} 筆")


# ======================================================================= 玫瑰大眾
class GMusic(Source):
    key = "gmusic"
    page_barcode = True
    bare_franchise = True  # 站內搜尋是 AND 比對，只用作品名搜尋才找得到

    def search(self, q):
        out = []
        for page in (1, 2, 3, 4):
            d = self.post("https://www.g-music.com.tw/search/search.json", json={"q": q, "page": page},
                          headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}).json()
            prods = d.get("products", {})
            for p in prods.get("result", []):
                title = clean(p.get("title"))
                v = (p.get("variants") or [{}])[0]
                qty = to_int(v.get("inventory_quantity"))
                release = norm_date(p.get("slogan") or "")
                img = (p.get("featured_image") or {}).get("large") or ""
                if p.get("in_stock") and is_future(release):
                    status = PRE
                elif p.get("in_stock"):
                    status = STOCK
                else:
                    status = OUT
                if title_says_preorder(title) and p.get("in_stock"):
                    status = PRE
                it = Item("gmusic", str(p["id"]), title,
                          f"https://www.g-music.com.tw/products/{quote(p.get('handle') or str(p['id']))}",
                          to_int(v.get("price")), status, release,
                          ("https:" + img) if img.startswith("//") else img,
                          seller=clean(p.get("vendor")))
                it.stock = qty
                it.sold = to_int(p.get("total_sold")) or None
                it.verified = True  # 搜尋 API 直接回傳即時庫存
                it.extra = clean(p.get("brief"))
                it.fmt_hint = "cd"
                it.is_ost = bool(re.search(r"原聲|OST|Soundtrack", f"{title} {it.extra}", re.I))
                out.append(it)
            if page >= (prods.get("total_pages") or 1) or len(out) >= self.limit:
                break
        return out


# ======================================================================= 燭光唱片
CANDLE_CATS = {
    # 分類 id: (格式提示, 是否原聲帶分類, 額外標籤)
    "163410": ("vinyl", True, ""), "163553": ("vinyl", True, ""), "163860": ("7inch", True, ""),
    "163456": ("cd", True, ""), "163718": ("cassette", True, ""), "159866": (None, False, "pre"),
    "163406": ("vinyl", False, ""), "176775": ("7inch", False, ""), "163736": ("cd", False, ""),
}


class Candlelight(Source):
    key = "candlelight"
    catalog = True

    def crawl(self):
        out: dict[str, Item] = {}
        for cat, (hint, ost, extra) in CANDLE_CATS.items():
            prev_ids: set[str] = set()
            for page in range(1, 40):
                try:
                    r = self.get(f"https://www.candlelightrecords.tw/category/{cat}?page={page}")
                except Exception as e:  # noqa: BLE001
                    self.log(f"  [燭光] 分類 {cat} 第 {page} 頁失敗: {e}")
                    self.partial = True
                    break
                soup = BeautifulSoup(r.text, "html.parser")
                lis = soup.select("ul.js_product_block > li")
                ids = {a["href"].rstrip("/").rsplit("/", 1)[-1] for a in soup.select("a.pt_items_block")}
                if not lis or ids <= prev_ids:
                    break  # 沒有下一頁（超過最後一頁會重複顯示）
                prev_ids = ids
                for li in lis:
                    a = li.select_one("a.pt_items_block")
                    if not a:
                        continue
                    pid = a["href"].rstrip("/").rsplit("/", 1)[-1]
                    if pid in out:
                        if extra == "pre":
                            out[pid].status = PRE
                        continue
                    ph = li.select_one(".pt_photo")
                    title = clean(ph.get("title") if ph else a.get_text())
                    img = ""
                    if ph and ph.get("style"):
                        m = re.search(r"url\(([^)]+)\)", ph["style"])
                        img = m.group(1).strip("'\"") if m else ""
                    txt = li.get_text(" ", strip=True)
                    m = re.search(r"\$\s?([\d,]+)", txt)
                    status = OUT if "已售完" in txt else (PRE if extra == "pre" else STOCK)
                    href = a["href"].replace("/en/", "/")
                    if href.startswith("/"):
                        href = "https://www.candlelightrecords.tw" + href
                    it = Item("candlelight", pid, title, href,
                              to_int(m.group(1)) if m else None, status, image=img)
                    it.fmt_hint, it.is_ost = hint, ost
                    out[pid] = it
        return list(out.values())

    def verify(self, items, state, limit):
        n = 0
        for it in items[:limit]:
            try:
                txt = BeautifulSoup(self.get(it.url).text, "html.parser").get_text(" ", strip=True)
            except Exception as e:  # noqa: BLE001
                self.log(f"  [燭光] 複查失敗 {it.pid}: {e}")
                continue
            n += 1
            it.verified = True
            m = re.search(r"預計[：:]\s*(\d{4}/\d{1,2}(?:/\d{1,2})?)\s*出貨", txt)
            if m or "我要預購" in txt:
                it.status = PRE
                if m:
                    parts = m.group(1).split("/")
                    it.release = (norm_date(m.group(1)) if len(parts) == 3
                                  else f"{parts[0]}-{int(parts[1]):02d}")  # 只有年月就保留年月
                    it.note = f"預計 {m.group(1)} 出貨"
            elif re.search(r"選擇規格\s*-已售完", txt):
                it.status = OUT
            elif "立即購買" in txt or "加入購物車" in txt:
                it.status = STOCK
        self.log(f"  [燭光] 已複查 {n} 筆")


# ======================================================================= 露天
class Ruten(Source):
    key = "ruten"
    marketplace = True

    def search(self, q):
        rows = self.get(f"https://rtapi.ruten.com.tw/api/search/v3/index.php/core/prod?q={quote(q)}"
                        f"&type=direct&sort=new/dc&offset=1&limit={self.limit}").json().get("Rows", [])
        return self.details([r["Id"] for r in rows])

    def recheck(self, ids):
        # shortcut: 每次最多回查 4500 筆（約 3 分鐘），超過的只有 grace_days 寬限；在售商品超過此數時改為分日輪替
        out, failed = [], len(ids) > 4500
        for i in range(0, min(len(ids), 4500), 30):
            try:
                out += self.details(ids[i:i + 30])
            except SourceDown:
                failed = True
                break
            except Exception as e:  # noqa: BLE001  一批失敗不影響其他批
                failed = True
                self.log(f"  [露天] 回查失敗: {e}")
        self.complete = not failed
        return out

    def details(self, ids: list[str]) -> list[Item]:
        out = []
        for i in range(0, len(ids), 30):
            detail = self.get("https://rtapi.ruten.com.tw/api/prod/v2/index.php/prod?id="
                              + ",".join(ids[i:i + 30])).json()
            for d in detail:
                if d.get("Currency", "TWD") != "TWD":  # 跨境賣場標外幣且另計國際運費，無法比價
                    continue
                title = clean(d.get("ProdName"))
                qty = to_int(d.get("StockQty")) or 0
                ship = to_int(d.get("PreOrderShipDate"))
                if title_says_preorder(title) or MARKET_PRE_RE.search(title) or ship:
                    status = PRE
                else:
                    status = STOCK if qty > 0 else OUT
                img = d.get("Image") or ""
                it = Item("ruten", d["ProdId"], title, f"https://www.ruten.com.tw/item/show?{d['ProdId']}",
                          to_int((d.get("PriceRange") or [None])[0]), status, "", ruten_image(img))
                it.stock, it.verified = qty, True
                it.sold = to_int(d.get("SoldQty")) or None
                if ship and ship < 1000:
                    it.note = f"下單後約 {ship} 天出貨"
                out.append(market_fix(it))
        return out


def ruten_image(path: str) -> str:
    """露天圖片分兩個主機：/c… 在 a.rimg.com.tw，/g… 在 gcs.rimg.com.tw（放錯會回傳佔位圖）。"""
    if not path:
        return ""
    host = "a.rimg.com.tw" if path.startswith("/c") else "gcs.rimg.com.tw"
    return f"https://{host}{path}"


# ======================================================================= Yahoo 拍賣
class Yahoo(Source):
    key = "yahoo"
    marketplace = True

    def search(self, q):
        r = self.get(f"https://tw.bid.yahoo.com/search/auction/product?p={quote(q)}&sort=-ptime")
        t = r.text
        i = t.find('"hits"')
        if i < 0:
            return []
        try:
            hits, _ = json.JSONDecoder().raw_decode(t[t.find("[", i):])
        except ValueError:
            return []
        out = []
        for h in hits[: self.limit]:
            title = clean(h.get("ec_title"))
            stock_ok = str(h.get("ec_stock_status", "1")) != "0"
            if title_says_preorder(title) or MARKET_PRE_RE.search(title):
                status = PRE
            else:
                status = STOCK if stock_ok else OUT
            pid = str(h.get("ec_productid"))
            url = h.get("ec_item_url") or ""
            if not url.startswith("http"):  # 同款合併的結果只給站內相對路徑（/search/auction/dedup?…）
                url = f"https://tw.bid.yahoo.com/item/{pid}"
            it = Item("yahoo", pid, title, url,
                      to_int(h.get("ec_buyprice") or h.get("ec_price")), status, "",
                      h.get("ec_img_uri") or h.get("ec_image") or "", seller=clean(h.get("ec_storename")))
            it.verified = True
            it.sold = to_int(h.get("ec_buy_count")) or None
            it.extra = " ".join(x.get("item", "") for x in h.get("ec_hashtags") or [])
            out.append(market_fix(it))
        return out


# ======================================================================= 山海山唱片行
SHS_KINDS = {"189": "vinyl", "187": "vinyl", "53": "vinyl", "58": "cd"}  # 動畫卡通、日韓影視、黑膠原聲、CD 原聲


class Shs(Source):
    key = "shs"
    catalog = True

    def crawl(self):
        out: dict[str, Item] = {}
        for kind, hint in SHS_KINDS.items():
            for page in range(1, 30):
                try:
                    r = self.get(f"https://www.shsmusic.tw/tw/product/index.php?kind={kind}&page={page}")
                except Exception as e:  # noqa: BLE001
                    self.log(f"  [山海山] 分類 {kind} 第 {page} 頁失敗: {e}")
                    self.partial = True
                    break
                soup = BeautifulSoup(r.text, "html.parser")
                cards = soup.select(".pro-list .item[data-num]")
                fresh = [c for c in cards if c["data-num"] not in out]
                if not fresh:
                    break
                for c in fresh:
                    pid = c["data-num"]
                    tw = clean(c.select_one(".txt-tw").get_text()) if c.select_one(".txt-tw") else ""
                    en = clean(c.select_one(".txt-en").get_text()) if c.select_one(".txt-en") else ""
                    artist = clean(c.select_one(".author .txt-tw").get_text()) if c.select_one(".author .txt-tw") else ""
                    mark = clean(c.select_one(".CDmark").get_text()) if c.select_one(".CDmark") else ""
                    price = c.select_one(".price b")
                    img = c.select_one("a.pic img")
                    src = img.get("src", "") if img else ""
                    m = re.search(r"path=([^&]+)", src)
                    title = " ".join(x for x in (mark, tw, en) if x)
                    it = Item("shs", pid, title, f"https://www.shsmusic.tw/tw/product/show.php?num={pid}",
                              to_int(price.get_text()) if price else None, UNKNOWN,
                              image=(f"https://www.shsmusic.tw/module/smallimg3.php?path={m.group(1)}&w=600&h=600"
                                     if m else ""), seller=artist)
                    it.fmt_hint = "7inch" if "7" in mark else ("cd" if "CD" in mark.upper() else hint)
                    it.is_ost = True
                    it.extra = "動畫" if kind == "189" else ""
                    out[pid] = it
        return list(out.values())

    def verify(self, items, state, limit):
        n = 0
        for it in items[:limit]:
            try:
                txt = BeautifulSoup(self.get(it.url).text, "html.parser").get_text(" ", strip=True)
            except SourceDown:
                break
            except Exception as e:  # noqa: BLE001
                self.log(f"  [山海山] 複查失敗 {it.pid}: {e}")
                continue
            n += 1
            it.verified = True
            m = re.search(r"發行日期\s*(\d{4}-\d{2}-\d{2})", txt)
            if m:
                it.release = norm_date(m.group(1))
            m = re.search(r"國際條碼\s*(\d{8,14})", txt)
            if m:
                it.barcode = norm_barcode(m.group(1))
            m = re.search(r"商品狀態\s*(有現貨|需調貨|需預購|已售完|絕版)", txt)
            state_txt = m.group(1) if m else ""
            if state_txt == "有現貨":
                it.status = STOCK
            elif is_future(it.release):
                it.status = PRE
            elif state_txt == "需預購":  # 已發行但需向海外訂購，不算新品預購
                it.status, it.note = ORDER, "海外調貨約一個月"
            elif state_txt == "需調貨":
                it.status, it.note = ORDER, "需調貨"
            elif state_txt in ("已售完", "絕版"):
                it.status = OUT
        self.log(f"  [山海山] 已複查 {n} 筆")


# ======================================================================= 買動漫
class MyAcg(Source):
    key = "myacg"
    marketplace = True
    generic_only = True  # 站內搜尋每次約 30 秒，只跑一般關鍵字
    timeout = 45

    def search(self, q):
        r = self.get(f"https://www.myacg.com.tw/goods_list_show_005.php?keyword_body={quote(q)}",
                     headers={"Referer": "https://www.myacg.com.tw/goods_list.php"})
        soup = BeautifulSoup(r.text, "html.parser")
        out = []
        for li in soup.select("#Goods_list_block > li[title]")[: self.limit]:
            a = li.select_one('a[href*="goods_detail.php?gid="]')
            if not a:
                continue
            gid = re.search(r"gid=(\d+)", a["href"]).group(1)
            title = clean(li.get("title"))
            price = li.select_one(".t_price")
            img = li.select_one(".pic img")
            sold_out = "已售完" in li.get_text() or "補貨中" in li.get_text()
            if title_says_preorder(title) or MARKET_PRE_RE.search(title):
                status = PRE
            else:
                status = OUT if sold_out else STOCK
            it = Item("myacg", gid, title, f"https://www.myacg.com.tw/goods_detail.php?gid={gid}",
                      to_int(price.get_text()) if price else None, status, "", img.get("src", "") if img else "")
            it.verified = True  # 列表即賣場即時狀態
            m = re.search(r"銷量[:：]\s*(\d+)", li.get_text(" ", strip=True))
            it.sold = int(m.group(1)) if m and int(m.group(1)) > 0 else None
            out.append(it)
        return out


# ======================================================================= 佳佳唱片行
# 分類頁以 /block/goods.php 分頁載入（每頁 20 筆，新到舊），價格與庫存由 /block/PriceStock.php 批次回傳
CCR_LISTS = {"65": "cd", "34": "vinyl", "31": "vinyl"}  # CD 日本原聲帶、黑膠原聲帶、黑膠日本
CCR_PRE = [("PreGoods.php", "4"), ("PreGoods.php", "LP")]     # 預購：日文 / 黑膠
CCR_PRICE_RE = re.compile(r"\.article_(\d+) \.item_price'\)\.html\('([^']*)'\)")
CCR_CART_RE = re.compile(r"\.article_(\d+) \.item_shop button\.cart'\)\.show")


class Ccr(Source):
    key = "ccr"
    page_barcode = True
    catalog = True
    host = "https://www.ccr.com.tw"

    def _parse(self, html_text: str, out: dict, hint: str | None, pre: bool, ost: bool = False) -> int:
        fresh = 0
        for tb in BeautifulSoup(html_text, "html.parser").select("[data-id]"):
            pid = tb["data-id"]
            if not pid.isdigit():
                continue
            if pid in out:
                if pre:
                    out[pid].status = PRE
                continue
            one = lambda sel: clean(tb.select_one(sel).get_text()) if tb.select_one(sel) else ""  # noqa: E731
            a = tb.select_one(".item_article")
            title = clean(a.get("title") or a.get_text()) if a else one("a[title]")
            if not title and tb.select_one("a[title]"):
                title = clean(tb.select_one("a[title]")["title"])
            artist, spec = one(".item_artist"), one(".item_spec")
            box = tb.select_one(".item_img")
            m = re.search(r"url\(([^)]+)\)", box.get("style", "")) if box else None
            img = m.group(1).strip("'\"") if m else ""
            it = Item("ccr", pid, f"{artist} {title} {spec}".strip(), f"{self.host}/goods/{pid}", None,
                      PRE if pre else UNKNOWN, norm_date(one(".item_publish")),
                      (self.host + img.replace("/thumb/200_", "/")) if img.startswith("/") else img,
                      seller=artist)
            it.fmt_hint = ("vinyl" if "黑膠" in spec or "LP" in spec.upper() or "アナログ" in title
                           else "cd" if "CD" in spec.upper() else hint)
            it.note = one(".item_place")
            it.is_ost = ost
            out[pid] = it
            fresh += 1
        return fresh

    def crawl(self):
        out: dict[str, Item] = {}
        pages = int(self.cfg.get("ccr_pages", 12))
        for lid, hint in CCR_LISTS.items():
            for page in range(1, pages + 1):
                try:
                    r = self.post(f"{self.host}/block/goods.php", data={"I": lid, "P": page, "PageType": "P"},
                                  headers={"Referer": f"{self.host}/List/{lid}"})
                except SourceDown:
                    break
                except Exception as e:  # noqa: BLE001
                    self.log(f"  [佳佳] 分類 {lid} 第 {page} 頁失敗: {e}")
                    self.partial = True
                    break
                if not self._parse(r.text, out, hint, False, ost=lid != "31"):
                    break
        for page, s in CCR_PRE:
            try:
                r = self.get(f"{self.host}/{page}?S={s}")
            except Exception as e:  # noqa: BLE001
                self.log(f"  [佳佳] {page}?S={s} 失敗: {e}")
                self.partial = True
                continue
            self._parse(r.text, out, "vinyl" if s == "LP" else None, True)
        self._price_stock(list(out.values()))
        return list(out.values())

    def _price_stock(self, items: list[Item]) -> None:
        """列表頁的價格／庫存：『NT. 1,199』且顯示購物車 = 可購買；『無庫存』= 缺貨。"""
        for i in range(0, len(items), 40):
            chunk = items[i:i + 40]
            try:
                js = self.post(f"{self.host}/block/PriceStock.php", data={"I": ",".join(x.pid for x in chunk)},
                               headers={"Referer": f"{self.host}/List/65"}).text
            except Exception as e:  # noqa: BLE001
                self.log(f"  [佳佳] 價格庫存失敗: {e}")
                continue
            price = dict(CCR_PRICE_RE.findall(js))
            cart = set(CCR_CART_RE.findall(js))
            for it in chunk:
                txt = price.get(it.pid)
                if txt is None:
                    continue
                it.verified = True
                it.price = to_int(re.sub(r"[^\d]", "", txt)) or it.price
                if it.pid in cart:
                    it.status = PRE if (it.status == PRE or is_future(it.release)) else STOCK
                elif "無庫存" in txt:
                    it.status = PRE if is_future(it.release) and it.status == PRE else OUT

    def verify(self, items, state, limit):
        n = 0
        for it in items[:limit]:
            try:
                t = self.get(it.url).text
            except SourceDown:
                break
            except Exception as e:  # noqa: BLE001
                self.log(f"  [佳佳] 複查失敗 {it.pid}: {e}")
                continue
            n += 1
            it.verified = True
            txt = BeautifulSoup(t, "html.parser").get_text(" ", strip=True)
            m = re.search(r"產品條碼\s*:\s*(\w+)", txt)
            if m:
                it.barcode = norm_barcode(m.group(1))
            m = re.search(r"網路價\s*NT\$\s*:\s*([\d,]+)", txt)
            if m:
                it.price = to_int(m.group(1))
            m = re.search(r'og:image" content="([^"]+)"', t)
            if m:
                it.image = m.group(1)
            m = re.search(r"發行日期\s*:\s*([\d/]+)", txt)
            if m:
                it.release = norm_date(m.group(1)) or it.release
            if "無庫存" in txt or "已售完" in txt:
                it.status = OUT
            elif "預購商品" in txt or is_future(it.release):
                it.status = PRE
            elif "放入購物車" in txt:
                it.status = STOCK
            if "庫存少量" in txt:
                it.note = (it.note + "・庫存少量").strip("・")
        self.log(f"  [佳佳] 已複查 {n} 筆")


# ======================================================================= 小白兔唱片
# 搜尋頁內嵌 Next.js 資料：每個商品是 "/productList/<id>":{...} 物件（欄位順序不固定，逐一以 JSON 解析）
WWR_KEY_RE = re.compile(r'"/productList/[0-9A-Z]+":\{')


class Wwr(Source):
    key = "wwr"
    bare_franchise = True

    def search(self, q):
        t = self.get(f"https://wwr.com.tw/search?q={quote(q)}").text.replace('\\"', '"')
        dec = json.JSONDecoder()
        out, seen = [], set()
        for m in WWR_KEY_RE.finditer(t):
            try:
                p, _ = dec.raw_decode(t, m.end() - 1)
            except ValueError:
                continue
            slug = p.get("slug")
            if p.get("type") != "album" or not slug or slug in seen:
                continue
            seen.add(slug)
            title = clean(p.get("name"))
            qty = to_int(p.get("stockQuantity")) or 0
            year = str((p.get("tags") or {}).get("releaseYear") or "")
            status = PRE if title_says_preorder(title) else (STOCK if qty > 0 else OUT)
            imgs = p.get("images") or []
            it = Item("wwr", slug, title, f"https://wwr.com.tw/albums/{slug}", to_int(p.get("price")), status,
                      image=f"https://fs.wwr.com.tw/img/{imgs[0]}" if imgs else "")
            it.stock, it.verified = max(qty, 0), True  # 搜尋頁即含即時庫存
            it.fmt_hint = ("vinyl" if re.search(r"\[(?:Vinyl|LP)", title, re.I) else
                           "cassette" if re.search(r"\[(?:Cassette|MC)\]|卡帶", title, re.I) else
                           "cd" if "[CD]" in title else None)
            it.is_ost = bool(re.search(r"原聲|Soundtrack|O\.?S\.?T", title, re.I))
            it.extra = year
            out.append(it)
            if len(out) >= self.limit * 3:
                break
        return out


# ======================================================================= 五大唱片
class FiveMusic(Source):
    key = "fivemusic"
    bare_franchise = True

    def search(self, q):
        r = self.post("https://www.5music.com.tw/search.asp", data={"sclass": "1", "stxt": q},
                      headers={"Referer": "https://www.5music.com.tw/product_cat11.asp"})
        r.encoding = "utf-8"
        out = []
        for box in BeautifulSoup(r.text, "html.parser").select(".record-box")[: self.limit]:
            a = box.select_one('a[href*="cdno="]')
            if not a:
                continue
            cdno = re.search(r"cdno=(\d+)", a["href"]).group(1)
            artist = clean(box.select_one("h4").get_text()) if box.select_one("h4") else ""
            title = clean(box.select_one(".des").get_text()) if box.select_one(".des") else ""
            img = box.select_one("img")
            src = (img.get("data-src") or img.get("src") or "") if img else ""
            m = re.search(r"預購至\s*([\d/]+)", title)
            it = Item("fivemusic", cdno, f"{artist} {title}".strip(), f"https://www.5music.com.tw/CDList-C.asp?cdno={cdno}",
                      None, PRE if m or title_says_preorder(title) else UNKNOWN,
                      image=f"https://www.5music.com.tw/{src.lstrip('/')}" if src else "", seller=artist)
            it.fmt_hint = "cd"  # 五大的品名通常只有黑膠會註明格式
            if m:
                it.deadline = month_day(m.group(1))
            out.append(it)
        return out

    def verify(self, items, state, limit):
        n = 0
        for it in items[:limit]:
            try:
                r = self.get(it.url)
            except SourceDown:
                break
            except Exception as e:  # noqa: BLE001
                self.log(f"  [五大] 複查失敗 {it.pid}: {e}")
                continue
            r.encoding = "utf-8"
            txt = BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True)
            n += 1
            it.verified = True
            m = re.search(r"發行日期\s*([\d/]+)", txt)
            if m:
                it.release = norm_date(m.group(1))
            m = re.search(r"條碼\s*(\d{8,14})", txt)
            if m:
                it.barcode = norm_barcode(m.group(1))
            m = re.search(r"音樂類型\s*(.*?)\s*唱片公司", txt)
            kind = m.group(1) if m else ""
            if kind and not MUSIC_TYPE_RE.search(kind):
                it.fmt = ""  # 影碟、周邊：不收
                continue
            if "黑膠" in kind and it.fmt == "cd":
                it.fmt = "vinyl"
            m = re.search(r"特價\s*\$\s*([\d,]+)", txt)
            it.price = to_int(m.group(1)) if m else None
            if "目前無現貨" in txt:
                it.status = PRE if is_future(it.release) else OUT
            elif is_future(it.release):
                it.status = PRE
            elif "目前有現貨" in txt or "現貨供應" in txt:
                it.status = STOCK
            elif "放入購物車" in txt:
                it.status, it.note = ORDER, "可下單，是否有現貨以商品頁為準"
            if it.status != PRE:
                it.deadline = ""
        self.log(f"  [五大] 已複查 {n} 筆")


# ======================================================================= 爛調唱片（Shopify）
class RottenBlues(Source):
    key = "rottenblues"
    catalog = True
    host = "https://www.rottenblues.com"

    def crawl(self):
        out = []
        for page in range(1, 60):
            prods = self.get(f"{self.host}/products.json?limit=250&page={page}").json().get("products", [])
            if not prods:
                break
            for p in prods:
                tags = p.get("tags") or []
                ptype = p.get("product_type") or ""
                title = clean(p.get("title"))
                variants = p.get("variants") or [{}]
                available = any(v.get("available") for v in variants)
                pre = any("預購" in t or "Pre-order" in t for t in tags) or title_says_preorder(title)
                status = (PRE if available else OUT) if pre else (STOCK if available else OUT)
                img = (p.get("images") or [{}])[0].get("src", "") if p.get("images") else ""
                it = Item("rottenblues", str(p["id"]), title, f"{self.host}/products/{quote(p.get('handle', ''))}",
                          to_int(variants[0].get("price")), status, image=img, seller=clean(p.get("vendor")))
                it.verified = True  # 商品資料即時含是否可購買
                it.extra = f"{ptype} {' '.join(tags)}"
                it.is_ost = any("Soundtrack" in t or "Anime" in t for t in tags)
                it.fmt_hint = ("vinyl" if re.search(r"黑膠|Vinyl|LP", ptype, re.I)
                               else "cassette" if re.search(r"卡帶|Cassette", ptype, re.I)
                               else "cd" if "CD" in ptype.upper() else None)
                out.append(it)
        return out


# ======================================================================= THT 唱片（EasyStore）
THT_COLLECTIONS = ["o-s-t-v-a", "japanese"]


class Tht(Source):
    key = "tht"
    catalog = True
    host = "https://www.thtrecords.com"

    def crawl(self):
        out: dict[str, Item] = {}
        for col in THT_COLLECTIONS:
            for page in range(1, 40):
                try:
                    r = self.get(f"{self.host}/collections/{col}?page={page}")
                except SourceDown:
                    return list(out.values())
                except Exception as e:  # noqa: BLE001
                    self.log(f"  [THT] {col} 第 {page} 頁失敗: {e}")
                    self.partial = True
                    break
                cards = BeautifulSoup(r.text, "html.parser").select("#main-collection-product-grid > li")
                fresh = 0
                for li in cards:
                    badge = li.select_one("[data-product-id]")
                    a = li.select_one('a[href*="/products/"]')
                    if not badge or not a:
                        continue
                    pid = badge["data-product-id"]
                    if pid in out:
                        continue
                    fresh += 1
                    title = clean(li.select_one(".card__heading, h3").get_text()) if li.select_one(".card__heading, h3")                         else clean(a.get_text())
                    title = re.sub(r"\s*(Regular price|Sale price|Unit price).*$", "", title)
                    title = re.sub(r"^(售完|Sold out)\s*", "", title, flags=re.I).strip()
                    img = li.select_one("img")
                    src = (img.get("src") or img.get("data-src") or "") if img else ""
                    available = badge.get("data-product-available") == "1"
                    m = re.search(r"(\d{4}/\d{1,2}(?:/\d{1,2})?)\s*發行", title)
                    release = norm_date(m.group(1)) if m and m.group(1).count("/") == 2 else (
                        f"{m.group(1).split('/')[0]}-{int(m.group(1).split('/')[1]):02d}" if m else "")
                    if not release:
                        m2 = re.search(r"(\d{1,2}/\d{1,2})\s*發行", title)
                        release = month_day(m2.group(1)) if m2 else ""
                    pre = bool(re.search(r"預訂|預購", title))
                    status = (PRE if pre else STOCK) if available else OUT
                    href = a["href"].split("?")[0]
                    product_path = "/products/" + href.split("/products/", 1)[1]
                    it = Item("tht", pid, title, f"{self.host}{product_path}",
                              to_int(badge.get("data-product-price")), status, release,
                              src.split("?")[0] + "?width=600" if src else "")
                    it.verified = True  # 列表即含可否購買
                    it.is_ost = col == "o-s-t-v-a"
                    it.extra = "日本" if col == "japanese" else ""
                    out[pid] = it
                if not fresh:
                    break
        return list(out.values())


# ======================================================================= 宇宙唱片（EasyStore）
# 分類 → 輔助判斷作品類型的描述。依序抓取，同一商品以先出現的分類為準：
# 遊戲、動畫分類在前；後面的電影配樂分類剩下的多半是歐美電影原聲（品名本身有動畫／遊戲字樣仍以品名為準）
COSMIC_COLLECTIONS = {
    "遊戲配樂-1": "遊戲原聲帶", "遊戲配樂": "遊戲原聲帶",
    "動畫音樂-1": "動畫原聲帶", "動畫音樂": "動畫原聲帶", "吉卜力系列": "", "新海誠": "",
    "原聲帶-ost-1": "電影原聲帶", "電影配樂-1": "電影原聲帶", "電影配樂": "電影原聲帶",
    "hans-zimmer-大師配樂專區": "電影原聲帶", "netflix-原聲帶": "影視原聲",
}
COSMIC_RELEASE_RE = re.compile(r"發行日\s*[:：]\s*(?:<[^>]+>\s*)*(\d{4}[/.-]\d{1,2}(?:[/.-]\d{1,2})?)")


class Cosmic(Source):
    """列表頁只標示能否購買；商品頁的規格分「現貨」「預購」兩種，並含發行日與條碼。"""
    key = "cosmic"
    catalog = True
    tentative = True
    timeout = 90   # 動態頁面產生很慢（數十秒），靜態檔案則正常
    host = "https://www.cosmicmusicrecord.com"

    def crawl(self):
        self.set_budget(float(self.cfg.get("cosmic_crawl_budget_min", 40)))
        out: dict[str, Item] = {}
        for col in COSMIC_COLLECTIONS:
            for page in range(1, 40):
                try:
                    r = self.get(f"{self.host}/collections/{quote(col)}?limit=50&page={page}")
                except SourceDown:
                    return list(out.values())
                except Exception as e:  # noqa: BLE001
                    self.log(f"  [宇宙] {col} 第 {page} 頁失敗: {e}")
                    self.partial = True
                    break
                cards = BeautifulSoup(r.text, "html.parser").select("#main-collection-product-grid > li")
                fresh = 0
                for li in cards:
                    extra = COSMIC_COLLECTIONS[col]
                    badge = li.select_one("[data-product-id]")
                    a = li.select_one('a[href*="/products/"]')
                    name = li.select_one(".card-information__text")
                    if not badge or not a or not name:
                        continue
                    pid = badge["data-product-id"]
                    if pid in out:
                        continue
                    fresh += 1
                    title = clean(name.get_text())
                    img = li.select_one("img")
                    src = (img.get("src") or "").split("?")[0] if img else ""
                    available = badge.get("data-product-available") == "1"
                    # 列表只標示能否下單：現貨或預購調貨要到商品頁才分得出來（複查），先暫定「可訂購」
                    it = Item("cosmic", pid, title, f"{self.host}/products/{a['href'].split('/products/', 1)[1]}",
                              to_int(badge.get("data-product-price")), ORDER if available else OUT,
                              image=f"{src}?width=600" if src else "")
                    it.note = "可下單，現貨或預購調貨以商品頁為準" if available else ""
                    it.verified = not available
                    if extra == "動畫原聲帶" and MOVIE_RE.search(title):
                        extra = ""  # 「動畫／電影音樂」混合分類：品名寫明是電影的不當動畫
                    it.is_ost, it.extra = True, extra
                    out[pid] = it
                if not fresh or len(cards) < 50:
                    break
        return list(out.values())

    def verify(self, items, state, limit):
        n = 0
        for it in items[:limit]:
            try:
                html_ = self.get(it.url).text
            except SourceDown:
                break
            except Exception as e:  # noqa: BLE001
                self.log(f"  [宇宙] 複查失敗 {it.pid}: {e}")
                continue
            m = re.search(r'"variants"\s*:\s*(\[)', html_)
            try:
                variants = json.JSONDecoder().raw_decode(html_, m.start(1))[0] if m else []
            except ValueError:
                variants = []
            if not variants:
                continue
            n += 1
            it.verified, it.note = True, ""
            m = COSMIC_RELEASE_RE.search(html_)
            if m:
                d = m.group(1).replace(".", "/").replace("-", "/")
                parts = d.split("/")
                it.release = norm_date(d) if len(parts) == 3 else f"{parts[0]}-{int(parts[1]):02d}"
            it.barcode = next((norm_barcode(v.get("barcode")) for v in variants if norm_barcode(v.get("barcode"))), "")
            on = [v for v in variants if v.get("available") and v.get("is_enabled", True)]
            stock = [v for v in on if "預購" not in (v.get("option1") or v.get("title") or "")]
            if stock:
                it.status = STOCK
                qty = sum(int(v.get("inventory_quantity") or 0) for v in stock)
                it.stock = qty if qty > 0 and not any(v.get("infinite_stock") for v in stock) else None
                it.price = to_int((stock[0].get("price") or 0) / 100) or it.price
            elif on:
                it.price = to_int((on[0].get("price") or 0) / 100) or it.price
                if is_future(it.release):
                    it.status = PRE
                else:
                    it.status, it.note = ORDER, "預購調貨，約 10–35 天到貨"
            else:
                it.status = OUT
        self.log(f"  [宇宙] 已複查 {n} 筆")


# ======================================================================= WooCommerce 店家（公開 Store API）
class WooShop(Source):
    catalog = True
    host = ""
    categories: tuple[int, ...] = ()
    hint = ""                # 整店同一性質時，給分類用的描述

    def crawl(self):
        out: dict[str, Item] = {}
        for cat in self.categories:
            for page in range(1, 40):
                try:
                    rows = self.get(f"{self.host}/wp-json/wc/store/v1/products?category={cat}"
                                    f"&per_page=100&page={page}").json()
                except SourceDown:
                    self.partial = True
                    return list(out.values())
                except Exception as e:  # noqa: BLE001
                    self.log(f"  [{self.key}] 分類 {cat} 第 {page} 頁失敗: {e}")
                    self.partial = True
                    break
                for p in rows:
                    it = self.parse(p)
                    if it:
                        out[it.pid] = it
                if len(rows) < 100:
                    break
        return list(out.values())

    def parse(self, p: dict) -> Item | None:
        title = clean(p.get("name"))
        prices = p.get("prices") or {}
        cats = " ".join(clean(c.get("name")) for c in p.get("categories") or [])
        price = to_int(prices.get("price"))
        if price:
            price //= 10 ** int(prices.get("currency_minor_unit") or 0)
        if not p.get("is_in_stock"):
            status = OUT
        elif "預購" in cats or title_says_preorder(title):
            status = PRE
        else:
            status = ORDER if p.get("is_on_backorder") else STOCK
        img = (p.get("images") or [{}])[0]
        it = Item(self.key, str(p.get("id")), title, p.get("permalink") or self.host, price or None, status,
                  image=img.get("thumbnail") or img.get("src") or "")
        it.barcode = norm_barcode(p.get("sku"))
        it.fmt_hint = "cd" if "CD" in cats and "黑膠" not in cats else "vinyl"
        it.is_ost = "原聲" in cats
        if price and price >= 100000:  # 缺貨品的佔位價
            it.price = None
        anime = "動漫" in cats and not is_western(title) and not MOVIE_RE.search(title)
        it.extra = "動畫" if anime else self.hint
        it.verified = True  # API 直接回傳庫存狀態
        return it


class VinylRecords(WooShop):
    key = "vinylrecords"
    host = "https://vinylrecords.com.tw"
    categories = (74, 276)  # 原聲帶黑膠、動漫黑膠


class Fortissimo(WooShop):
    key = "fortissimo"
    host = "https://www.fortissimorecords.com.tw"
    categories = (75,)  # 電影原聲帶
    hint = "電影原聲"


# ======================================================================= animate 台灣
class Animate(Source):
    key = "animate"
    catalog = True
    host = "https://www.animate-onlineshop.com.tw"
    # 影音分類：一般、預購
    sections = (("001vid", False), ("002vid", True))

    def crawl(self):
        out: dict[str, Item] = {}
        for cat, preorder in self.sections:
            for page in range(1, 30):
                try:
                    r = self.get(f"{self.host}/Form/Product/ProductList.aspx?shop=0&cat={cat}"
                                 f"&dpcnt=50&img=2&sort=07&udns=0&fpfl=0&sfl=0&pno={page}")
                except SourceDown:
                    self.partial = True
                    return list(out.values())
                except Exception as e:  # noqa: BLE001
                    self.log(f"  [animate] {cat} 第 {page} 頁失敗: {e}")
                    self.partial = True
                    break
                fresh = 0
                for box in BeautifulSoup(r.text, "html.parser").select("div.rankingLists"):
                    a = box.select_one("li.name a[href*='pid=']")
                    if not a:
                        continue
                    pid = a["href"].split("pid=", 1)[1].split("&")[0]
                    if pid in out:
                        continue
                    fresh += 1
                    title = clean(a.get_text())
                    if re.search(r"PLAVE|ALIEN STAGE", title):
                        continue  # 韓國虛擬團體，非日本動畫遊戲原聲
                    price = box.select_one("li.price .specialOffer")
                    state = box.select_one("li.infoRanking span")
                    state = clean(state.get_text()) if state else ""
                    img = box.select_one("li.thumb img")
                    src = img.get("src", "") if img else ""
                    if re.search(r"完|缺|停", state):
                        status = OUT
                    elif preorder or "預" in state:
                        status = PRE
                    else:
                        status = STOCK if "現貨" in state else UNKNOWN
                    it = Item("animate", pid, title,
                              f"{self.host}/Form/Product/ProductDetail.aspx?shop=0&pid={pid}",
                              to_int(price.get_text()) if price else None, status,
                              image=self.host + src if src.startswith("/") else src)
                    it.barcode = norm_barcode(pid)
                    it.is_ost = "黑膠" in title
                    it.fmt_hint = "vinyl" if it.is_ost else "cd" if "【CD】" in title else None
                    it.extra = "動畫"
                    it.verified = True
                    out[pid] = it
                if not fresh:
                    break
        return list(out.values())


SOURCES = {c.key: c for c in (Books, Eslite, GMusic, Candlelight, Shs, Ccr, Wwr, FiveMusic,
                              RottenBlues, Tht, Cosmic, VinylRecords, Fortissimo, Animate,
                              Ruten, Yahoo, MyAcg)}

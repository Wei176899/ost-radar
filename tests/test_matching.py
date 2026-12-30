"""python -m tests.test_matching：作品名補標與同款分組的基本檢查（不連網）。"""
import datetime

from tracker.__main__ import apply_checks, carry_forward, remember_checks
from tracker.check_fresh import problems
from tracker.classify import Franchises, detect_format, is_japanese, is_relevant
from tracker.compare import group
from tracker.keep_newer import merge
from tracker.models import ORDER, OUT, STOCK, Item, is_future
from tracker.sources import MUSIC_TYPE_RE, Ruten
from tracker.works import Works, label

FR = Franchises.from_config({"franchises": {"鋼彈": {"aliases": ["鋼彈", "ガンダム"]}}})
W = Works([
    {"lang": "ja", "title": "ダンダダン", "titleTranslate": {"zh-Hant": ["膽大黨"], "en": ["DAN DA DAN"]}},
    {"lang": "ja", "title": "ダンダダン 第2期", "titleTranslate": {"zh-Hant": ["膽大黨 第二季"]}},
    {"lang": "ja", "title": "orange", "titleTranslate": {"zh-Hant": ["橘色奇蹟"]}},
    {"lang": "ja", "title": "機動戦士ガンダム", "titleTranslate": {"zh-Hant": ["機動戰士"]}},
    {"lang": "ja", "title": "BLADE", "titleTranslate": {"zh-Hant": ["刀鋒戰士"]}},
], FR)


def row(id, t, **kw):
    return {"id": id, "s": id.split(":")[0], "t": t, "f": "vinyl", "fr": "", "k": "other", "jp": False,
            "st": "現貨", "p": 1000, "bc": "", "ck": "", **kw}


def test_works():
    assert W.match("ダンダダン: Original Soundtrack (2CD)") == "膽大黨"
    assert W.match("Kensuke Ushio - Dan Da Dan LP") == "膽大黨"
    assert W.match("動畫 膽大黨 第二季 原聲帶") == "膽大黨"
    assert W.match("機動戦士ガンダム BGM集") == "鋼彈"          # 沿用追蹤清單的名稱
    assert W.match("EPiC (Clear Orange Vinyl)") == ""             # 單字英文片名不收
    assert W.match("刀鋒戰士 電影原聲帶") == ""                   # 同名西洋電影
    rows = [row("a:1", "膽大黨 ダンダダン 原聲帶"), row("a:2", "膽大黨 原聲帶", fr="鋼彈")]
    assert label(rows, W, []) == 1 and rows[0]["k"] == "anime" and rows[1]["fr"] == "鋼彈"
    kept = [row("a:1", "x")]
    label(kept, None, [row("a:1", "x", fr="膽大黨")])            # 資料庫取不到：沿用上次
    assert kept[0]["fr"] == "膽大黨"


def test_barcode_groups():
    a = row("a:1", "魷魚遊戲 Squid Game 原聲帶 3D 立體內頁", bc="8719262039414")
    b = row("b:1", "Squid Game/180g/MOVATM436", bc="8719262039414")
    c = row("c:1", "魷魚遊戲 Squid Game 原聲帶 3D 立體內頁", bc="8719262000000")
    d = row("d:1", "Squid Game CD", bc="8719262039414", f="cd")
    group([a, b, c, d])
    assert a["g"] == b["g"] and len({a["g"], c["g"], d["g"]}) == 3


def test_reused_price():
    it = Item("cosmic", "1", "x", "u", 540, ORDER)  # 列表價是 CD，商品頁確認的是 LP
    d = datetime.date.today().isoformat()
    apply_checks([it], {"checks": {"cosmic:1": {"d": d, "st": ORDER, "p": 850}}}, 7)
    assert it.price == 850


def test_no_chained_groups():
    a = row("a:1", "沉默之丘 Silent Hill 2 原聲帶 2LP")
    b = row("b:1", "沉默之丘 Silent Hill 2 原聲帶")
    c = row("a:2", "沉默之丘 Silent Hill 2 原聲帶 6LP 盒裝", pick=True)
    group([a, b, c])
    assert a["g"] != c["g"]                                 # A≈B、B≈C，但 A 與 C 是同店的兩款
    assert "pick" not in c or c["gn"] > 1


def test_classify():
    assert detect_format("吉卜力第二集電影原聲帶LP") == "vinyl"
    assert is_relevant("進撃の巨人 Original Soundtrack (3CD+BD)", "", FR)
    assert not is_relevant("惡靈古堡 遊戲改編 (UHD+BD雙碟)", "", FR, is_ost=True, fmt_hint="cd")
    assert is_japanese("Cyberpunk: Edgerunners OST LP", None) and not is_japanese("OST Cyberpunk 2077 LP", None)
    assert [bool(MUSIC_TYPE_RE.search(t)) for t in ("DVD DVD卡通", "VCD VCD", "DVD CD+DVD卡通", "黑膠唱片 LP")] == [False, False, True, True]
    year = datetime.date.today().year
    assert is_future(f"{year}-12") and not is_future(f"{year - 1}-12")


def test_ruten_currency():
    src = Ruten({"request_delay_sec": 0}, print)
    prods = [{"ProdId": "1", "ProdName": "A LP", "StockQty": 1, "PriceRange": [900], "Currency": "TWD"},
             {"ProdId": "2", "ProdName": "B LP", "StockQty": 1, "PriceRange": [69], "Currency": "USD"}]
    src.get = lambda url: type("R", (), {"json": lambda self: prods})()
    assert [i.pid for i in src.recheck(["1", "2"])] == ["1"] and src.complete


def test_keep_info_and_rows():
    today = datetime.date.today()
    ago = lambda n: (today - datetime.timedelta(days=n)).isoformat()  # noqa: E731
    state = {"checks": {"cosmic:1": {"d": ago(1), "st": STOCK, "r": "2025-01-01", "bc": "4988000000000"}}}
    it = Item("cosmic", "1", "x", "u", 540, OUT)            # 售完：列表沒有條碼，沿用先前查到的
    it.verified, it.checked = True, today.isoformat()
    remember_checks([it], state, it.checked)
    apply_checks([it], state, 7)
    assert it.barcode == "4988000000000" and it.release == "2025-01-01"
    prev = [row("cosmic:2", "y", ck=ago(4)), row("cosmic:3", "z", ck=ago(4))]
    seen = {"items": {"cosmic:2": {"last_seen": ago(1)}, "cosmic:3": {"last_seen": ago(4)}}}
    kept = carry_forward([], prev, seen, {}, {}, down=set(), ran={"cosmic"}, flaky={"cosmic"})
    assert [r["id"] for r in kept] == ["cosmic:2"]          # 昨天還在列表上的先保留


def test_update_safety():
    new = ([row("m:1", "x", ck="2026-01-01"), row("a:1", "y", ck="2026-01-02")],
           {"sources": [{"key": "m", "down": "x"}, {"key": "a", "down": ""}]}, {"items": {"m:1": {"n": 1}, "a:1": {"n": 1}}})
    cur = ([row("m:1", "x", ck="2026-01-02"), row("a:1", "y", ck="2026-01-01")],
           {"sources": [{"key": "m", "down": ""}, {"key": "a", "down": ""}]}, {"items": {"m:1": {"n": 2}, "a:1": {"n": 2}}})
    assert merge(new, cur) == ["m"]                         # 本機較新的通路保留，其餘用雲端的
    assert [r["ck"] for r in new[0]] == ["2026-01-02"] * 2 and new[2]["items"] == {"m:1": {"n": 2}, "a:1": {"n": 1}}
    srcs = [{"key": "m", "name": "M"}, {"key": "a", "name": "A"}, {"key": "z", "name": "Z"}]
    assert len(problems([row("m:1", "x", ck="2026-01-05"), row("a:1", "y", ck="2026-01-01")], srcs, datetime.date(2026, 1, 5))) == 2


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")

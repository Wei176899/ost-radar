"""python -m tests.test_matching：作品名補標與同款分組的基本檢查（不連網）。"""
import datetime

from tracker.__main__ import apply_checks
from tracker.classify import Franchises
from tracker.compare import group
from tracker.models import ORDER, Item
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


if __name__ == "__main__":
    test_works()
    test_barcode_groups()
    test_reused_price()
    print("ok")

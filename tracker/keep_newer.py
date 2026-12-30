"""雲端提交前：某個通路在 repo 裡的資料比雲端這次的新（抓取期間本機剛補抓並推送），就保留 repo 的。

    python tracker/keep_newer.py <雲端資料夾>      # 就地修改雲端資料夾；只用標準函式庫

shortcut: items.csv 與同款分組沿用雲端結果，下一次更新會重算
"""
import json
import sys
from pathlib import Path

FILES = ("site/data/items.json", "site/data/meta.json", "data/state.json")


def merge(new: tuple, cur: tuple) -> list[str]:
    """new / cur = (items, meta, state)；就地把 cur 較新的通路搬進 new，回傳通路代碼。"""
    (rows, meta, state), (crows, cmeta, cstate) = new, cur
    newest = lambda rs, s: max((r.get("ck") or "" for r in rs if r["s"] == s), default="")  # noqa: E731
    keep = [s["key"] for s in meta["sources"] if newest(crows, s["key"]) > newest(rows, s["key"])]
    if not keep:
        return []
    rows[:] = sorted([r for r in rows if r["s"] not in keep] + [r for r in crows if r["s"] in keep], key=lambda r: r["id"])
    for table in ("items", "checks", "barcodes"):
        t = state.setdefault(table, {})
        t.update({k: v for k, v in cstate.get(table, {}).items() if k.split(":", 1)[0] in keep})
    old = {s["key"]: s for s in cmeta["sources"]}
    meta["sources"] = [old.get(s["key"], s) if s["key"] in keep else s for s in meta["sources"]]
    meta["total"] = len(rows)
    return keep


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tracker.models import dump_lines
    root = Path(sys.argv[1])
    load = lambda base: tuple(json.loads((base / f).read_text(encoding="utf-8")) for f in FILES)  # noqa: E731
    new = load(root)
    kept = merge(new, load(Path(".")))
    if kept:
        for f, v in zip(FILES, new):
            text = json.dumps(v, ensure_ascii=False, indent=1) if f.endswith("meta.json") else dump_lines(v)
            (root / f).write_text(text, encoding="utf-8")
    print("保留 repo 較新的通路：" + ("、".join(kept) or "無"))

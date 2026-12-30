"""更新後的檢查：有通路連續多天沒有新資料時以失敗結束，讓 GitHub 寄出通知。

    python -m tracker.check_fresh

看的是「最近一次確認到商品的日期」，所以雲端抓不到、店家改版、本機補抓沒執行，都會被發現。
"""
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

MAX_DAYS = 3  # 偶爾一兩天連不上屬正常，不通知
DATA = Path(__file__).resolve().parent.parent / "site" / "data"


def problems(rows: list[dict], sources: list[dict], today: date) -> list[str]:
    out = []
    for s in sources:
        last = max((r.get("ck") or "" for r in rows if r["s"] == s["key"]), default="")
        days = (today - date.fromisoformat(last)).days if last else None
        if days is None or days >= MAX_DAYS:
            out.append(f"{s['name']}：" + (f"已 {days} 天沒有更新（最後 {last}）" if last else "沒有任何商品"))
    return out


if __name__ == "__main__":
    read = lambda n: json.loads((DATA / n).read_text(encoding="utf-8"))  # noqa: E731
    bad = problems(read("items.json"), read("meta.json")["sources"], datetime.now(timezone(timedelta(hours=8))).date())
    print("\n".join(f"::error::{b}" for b in bad) or "所有通路都有近期資料")
    sys.exit(bool(bad))

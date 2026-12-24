"""作品名對照：config.json 的作品清單沒涵蓋到的動畫，用 bangumi-data（CC BY 4.0）的多語片名補上。"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

import requests

from .classify import Franchises, is_western

URL = "https://unpkg.com/bangumi-data@0.3/dist/data.json"
SEASON_RE = re.compile(r"\s*(?:第[\d一二三四五六七八九十]+[季期部]|(?:Season|Part)\s?\d+|(?:\d(?:st|nd|rd|th)|Final) Season|最終季|[（(].*?[）)])\s*", re.I)
# 與動畫片名相同的西洋電影、韓劇等
NOT_WORK_RE = re.compile(r"刀鋒戰士|綠野仙蹤|直播風暴|華麗的挑戰|金賢重|忍者神龜|Ninja Turtles|My Little Pony|彩虹小馬|"
                         r"Bomberman|踊る大捜査線|老夫子", re.I)
LIVE_RE = re.compile(r"日劇|電視劇|影集|真人|漫畫|ドラマ|実写|TV SOUNDTRACK", re.I)


def squash(s: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s).lower())


def words(s: str) -> str:
    return " " + re.sub(r"[\W_]+", " ", unicodedata.normalize("NFKC", s).lower()).strip() + " "


class Works:
    def __init__(self, items: list[dict], fr: Franchises, to_tw=lambda s: s):
        self.cjk: dict[str, str] = {}                       # 去空白標點的中日文片名 → 顯示名稱
        self.latin: dict[str, list[str]] = defaultdict(list)  # 英文片名依第一個字索引
        self.latin_name: dict[str, str] = {}
        entries = []
        for it in items:
            if it.get("lang") != "ja" or not it.get("title"):
                continue
            tr = it.get("titleTranslate") or {}
            zh = [*tr.get("zh-Hant", []), *(to_tw(x) for x in tr.get("zh-Hans", []))]
            show = SEASON_RE.sub(" ", (zh or [it["title"]])[0]).strip(" 【】「」") or it["title"]
            entries.append((show, [it["title"], *zh, *tr.get("en", [])]))
        shows = {s for s, _ in entries}
        for show, names in entries:
            head = re.split(r"[：:\s]", show, maxsplit=1)[0]
            if head in shows and len(head) >= 4:            # 「聖鬥士星矢：黃道十二宮戰士」歸到「聖鬥士星矢」
                show = head
            show = next((f for n in names if (f := fr.match(n))), show)  # 已在追蹤清單的作品沿用原名稱
            for n in names:
                k = squash(n)
                if not k.isascii():
                    if len(k) >= 4:
                        self.cjk.setdefault(k, show)
                elif (c := (w := words(n)).count(" ") - 1) >= 3 or (c == 2 and len(k) >= 9):  # 單字片名（orange、Another）太常見，不收
                    if w not in self.latin_name:
                        self.latin_name[w] = show
                        self.latin[w.split()[0]].append(w)
        self.lengths = sorted({len(k) for k in self.cjk}, reverse=True)

    def match(self, title: str) -> str:
        if is_western(title) or NOT_WORK_RE.search(title):
            return ""
        t = squash(title)
        for n in self.lengths:                              # 最長的片名優先
            for i in range(len(t) - n + 1):
                if t[i:i + n] in self.cjk:
                    return self.cjk[t[i:i + n]]
        w = words(title)
        hits = [x for first in set(w.split()) for x in self.latin.get(first, ()) if x in w]
        return self.latin_name[max(hits, key=len)] if hits else ""


def load(fr: Franchises, log) -> Works | None:
    try:
        from opencc import OpenCC
        r = requests.get(URL, timeout=60)
        r.raise_for_status()
        return Works(r.json()["items"], fr, OpenCC("s2twp").convert)
    except Exception as e:  # noqa: BLE001  作品名只是輔助資料，取不到時沿用上次的結果
        log(f"⚠ 作品名資料庫無法取得，沿用上次結果：{e}")
        return None


def label(rows: list[dict], works: Works | None, prev_rows: list[dict]) -> int:
    """就地補上 fr（作品）；已有作品名的不動。回傳補上的筆數。"""
    prev = {r["id"]: r.get("fr", "") for r in prev_rows} if works is None else {}
    n = 0
    for r in rows:
        if r.get("fr"):
            continue
        r["fr"] = works.match(r["t"]) if works else prev.get(r["id"], "")
        if r["fr"]:
            n += 1
            r["jp"] = True
            if r["k"] == "other" and not LIVE_RE.search(r["t"]):
                r["k"] = "anime"
    return n

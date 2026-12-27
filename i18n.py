"""介面語言。程式裡寫的是中文原文，lang/en.json 是英文對照表；要加別的語言就多放一份 json。"""
import ctypes
import json
import os
import re
import sys

LANGS = {"zh-TW": "繁體中文", "en": "English"}
_lang = "zh-TW"
_table = {}
_CJK = re.compile(r"[\u3400-\u9fff]")


def _path(lang):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "lang", lang + ".json")


def system_lang():
    """照 Windows 的顯示語言決定預設：中文就用中文，其他一律英文。"""
    try:
        lid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        return "zh-TW" if lid & 0x3FF == 0x04 else "en"
    except Exception:
        return "zh-TW"


def set_lang(lang):
    global _lang, _table
    lang = lang if lang in LANGS else system_lang()
    if lang == "zh-TW":
        table = {}
    else:
        with open(_path(lang), encoding="utf-8") as f:
            table = json.load(f)
    _lang, _table = lang, table


def get_lang():
    return _lang


def tr(text, *args):
    """翻譯一句。有參數時用 {0}、{1} 代入，所以英文可以調換順序。"""
    t = _table.get(text, text) if isinstance(text, str) else text
    return t.format(*args) if args else t


def tr_all(v):
    """翻譯程式裡寫死的表格（設定項目、遊戲規則…）。不要拿來翻使用者輸入的東西。"""
    if isinstance(v, str):
        return tr(v)
    if isinstance(v, (list, tuple)):
        return type(v)(tr_all(x) for x in v)
    if isinstance(v, dict):
        return {k: tr_all(x) for k, x in v.items()}
    return v


# ---------------------------------------------------------------- 網頁
# 一段文字 = 夾在 HTML 標籤、引號、換行之間的內容；${變數} 跟著文字一起翻，所以可以調換位置
_COMMENT = re.compile(r"<!--.*?-->|/\*.*?\*/|(?m:^\s*//[^\n]*$)|(?<=[;{}),])\s*// [^\n]*", re.S)
_SEG = re.compile(r"(?:\$\{[^{}<>'\"`\n]*\}|\\n|[^<>'\"`\n{}\\]|\{(?!\w+:)|(?<!\$)\})+")


def html_units(src):
    """回傳 [(開始, 結束, 原文)]"""
    skip = [m.span() for m in _COMMENT.finditer(src)]
    out, k = [], 0
    for m in _SEG.finditer(src):
        s = m.group()
        if not re.search(r"[\u3000-\u9fff\uff00-\uffef]", s):
            continue
        while k < len(skip) and skip[k][1] <= m.start():
            k += 1
        if k < len(skip) and skip[k][0] <= m.start() < skip[k][1]:
            continue
        a = m.start() + len(s) - len(s.lstrip())
        b = m.end() - (len(s) - len(s.rstrip()))
        out.append((a, b, src[a:b]))
    return out


def localize_html(src):
    if _lang == "zh-TW":
        return src
    out, pos = [], 0
    for a, b, s in html_units(src):
        out += [src[pos:a], _table.get(s, s)]
        pos = b
    return "".join(out + [src[pos:]]).replace('<html lang="zh-Hant">', f'<html lang="{_lang}">').replace('<html lang="zh-TW">', f'<html lang="{_lang}">')

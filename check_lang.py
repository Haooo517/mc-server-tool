"""確認每一句中文都有翻譯，而且 {0}、${變數} 沒有漏掉。打包前會自動跑；新增文字後先跑這個，看缺哪幾句。"""
import ast
import json
import re
import sys
from collections import Counter

import i18n

sys.stdout.reconfigure(encoding="utf-8")
CJK = re.compile(r"[\u3000-\u9fff\uff00-\uffef]")
SAME_ON_PURPOSE = {"MC開服工具.lnk", "舊版備份.exe", ").,;，。、"}    # 檔名和網址用的符號，不是給人看的文字


def py_texts():
    for f in ("backend.py", "extras.py", "app.py"):
        tree = ast.parse(open(f, encoding="utf-8").read())
        skip = set()
        for n in ast.walk(tree):
            b = getattr(n, "body", None)
            if isinstance(b, list) and b and isinstance(b[0], ast.Expr) and isinstance(b[0].value, ast.Constant):
                skip.add(id(b[0].value))
            if isinstance(n, ast.JoinedStr) and any(isinstance(v, ast.Constant) and CJK.search(v.value) for v in n.values):
                print(f"{f}:{n.lineno} 有中文的 f-string 請改成 tr(\"…{{0}}…\", 變數)")
                yield None, None
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip and CJK.search(n.value):
                if n.value not in SAME_ON_PURPOSE and not n.value.startswith("https?:"):
                    yield f"{f}:{n.lineno}", n.value


def ui_texts():
    for f in ("index", "remote", "info"):
        for _, _, t in i18n.html_units(open(f"ui/{f}.html", encoding="utf-8").read()):
            yield f"ui/{f}.html", t


def main():
    bad = 0
    used = set()
    py, ui = list(py_texts()), list(ui_texts())
    for lang in (x for x in i18n.LANGS if x != "zh-TW"):
        table = json.load(open(f"lang/{lang}.json", encoding="utf-8"))
        for where, t in py + ui:
            if t is None:
                bad += 1
                continue
            used.add(t)
            if t not in table:
                print(f"[{lang}] {where} 沒有翻譯：{t}")
                bad += 1
        for k, v in table.items():
            for rx in (r"(?<!\$)\{\d+\}", r"\$\{[^{}]*\}?"):
                if Counter(re.findall(rx, k)) != Counter(re.findall(rx, v)):
                    print(f"[{lang}] 變數不一致：{k}  ->  {v}")
                    bad += 1
        for _, t in ui:
            if re.search(r"['\"<>`\\]", table.get(t or "", "")):
                print(f"[{lang}] 介面文字不能用 ' \" < > ` \\，請用 ’ “ ”：{table[t]}")
                bad += 1
        for k in table.keys() - used:
            print(f"[{lang}] 用不到的翻譯：{k}")
    print("OK" if not bad else f"{bad} 個問題")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

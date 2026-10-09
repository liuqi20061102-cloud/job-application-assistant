# -*- coding: utf-8 -*-
"""校验 resume_blocks.json 里每个 text 都能在 DOCX 里精确匹配到（且匹配到两处 Choice+Fallback）。"""
import zipfile
import json
from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
SRC = r"C:\Users\liu13\Documents\xwechat_files\wxid_87eo2s9e6rkt22_fe40\temp\RWTemp\2026-10\082bb2d28f56002ce4324cdea0d45122\中文正式简历_第一模板版.docx"
BLOCKS = r"D:\代码\job-application-assistant\resume\resume_blocks.json"


def main():
    z = zipfile.ZipFile(SRC)
    root = etree.fromstring(z.read("word/document.xml"))
    all_paras = [p for p in root.iter(W + "p")]
    def ptext(p):
        return "".join(t.text or "" for t in p.iter(W + "t"))

    texts = [ptext(p) for p in all_paras]
    blocks = json.load(open(BLOCKS, encoding="utf-8"))["blocks"]

    ok = True
    for b in blocks:
        cnt = texts.count(b["text"])
        status = "OK(2)" if cnt == 2 else f"MISMATCH(count={cnt})"
        if cnt != 2:
            ok = False
        print(f"{b['id']:16s} -> {status}")
    print("ALL_OK" if ok else "HAS_MISMATCH")


if __name__ == "__main__":
    main()
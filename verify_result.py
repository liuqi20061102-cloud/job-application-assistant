# -*- coding: utf-8 -*-
"""回读写回后的 DOCX，确认每条 revised 落地（应各出现 2 处）、original 被替换（应 0 处）。"""
import json
import sys
import zipfile
from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def para_texts(docx):
    z = zipfile.ZipFile(docx)
    root = etree.fromstring(z.read("word/document.xml"))
    out = []
    for p in root.iter(W + "p"):
        parts = []
        for node in p.iter():
            if node.tag == W + "t":
                parts.append(node.text or "")
            elif node.tag == W + "br":
                parts.append("\n")
        out.append("".join(parts))
    z.close()
    return out


def main():
    result_json = sys.argv[1] if len(sys.argv) > 1 else "result.json"
    out_docx = sys.argv[2] if len(sys.argv) > 2 else "resume/resume_已微调.docx"
    data = json.load(open(result_json, encoding="utf-8"))
    changes = data["resume_diff"]["changes"]
    texts = para_texts(out_docx)

    all_ok = True
    for ch in changes:
        orig = texts.count(ch["original"])
        new = texts.count(ch["revised"])
        flag = "OK" if (orig == 0 and new == 2) else "FAIL"
        if flag == "FAIL":
            all_ok = False
        print(f"{ch['block_id']:14s} original剩{orig}处 revised现{new}处 -> {flag}")
    print("ALL_LANDED" if all_ok else "SOME_FAILED")


if __name__ == "__main__":
    main()
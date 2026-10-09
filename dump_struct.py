# -*- coding: utf-8 -*-
"""查文本框尺寸/自动调整设置，以及关键段落 run 结构。"""
import zipfile
from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
WPS = "{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
SRC = r"D:\代码\job-application-assistant\resume\resume_template.docx"
NEW = r"D:\代码\job-application-assistant\resume\resume_畅捷通_已微调.docx"


def load(path):
    z = zipfile.ZipFile(path)
    root = etree.fromstring(z.read("word/document.xml"))
    z.close()
    return root


def ptext(p):
    return "".join(t.text or "" for t in p.iter(W + "t"))


def main():
    root = load(SRC)

    # 1. 每个 DrawingML 文本框的 extent 尺寸 + bodyPr 自动调整
    print("=== 文本框尺寸(bodyPr autofit / extent) ===")
    for i, txbx in enumerate(root.iter(WPS + "txbx")):
        bp = txbx.find(".//" + A + "bodyPr")
        ext = txbx.find(".//" + A + "ext")
        bodyPr_attr = bp.attrib if bp is not None else {}
        has_noautofit = "noAutofit" in bodyPr_attr
        has_spautofit = "spAutoFit" in bodyPr_attr
        ext_str = f"cx={ext.get('cx')} cy={ext.get('cy')}" if ext is not None else "?"
        # 首段文本片段
        para = txbx.find(".//" + W + "p")
        head = ptext(para)[:16] if para is not None else "?"
        print(f"txbx#{i+1}: bodyPr={bodyPr_attr} ext=({ext_str}) head='{head}'")

    print("\n=== 关键段落 run 结构（原模板） ===")
    targets = ["工程化能力：熟悉 Git、Docker Compose", "LLM应用：具备 RAG、NL2SQL"]
    seen = set()
    for p in root.iter(W + "p"):
        t = ptext(p)
        if not any(t.startswith(x) for x in targets) or t in seen:
            continue
        seen.add(t)
        print(f"\n段落文本: {t[:20]}...")
        print(f"  共 {len(list(p.findall('.//' + W + 'r')))} 个 run, {len(list(p.iter(W + 't')))} 个 w:t, {len(list(p.iter(W + 'br')))} 个 w:br")
        for j, r in enumerate(p.findall(W + "r")):
            rt = "".join(x.text or "" for x in r.iter(W + "t"))
            rpr = r.find(W + "rPr")
            sz = "?"
            if rpr is not None:
                szel = rpr.find(W + "sz")
                if szel is not None:
                    sz = szel.get(W + "val") or szel.get("val")
            print(f"    run#{j}: sz={sz} text='{rt[:24]}'")


if __name__ == "__main__":
    main()
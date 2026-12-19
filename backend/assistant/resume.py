from pathlib import Path
from xml.sax.saxutils import escape
import os


def render_pdf(profile,blocks,target):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, KeepTogether
    from pypdf import PdfReader

    # Embed outlines: unembedded CID fonts can extract text yet render completely blank.
    candidates=[os.getenv('BOSS_RESUME_FONT',''),
        '/System/Library/Fonts/Supplemental/Arial Unicode.ttf',
        '/System/Library/Fonts/STHeiti Light.ttc',
        'C:/Windows/Fonts/simsun.ttc',
        '/usr/share/fonts/truetype/arphic/uming.ttc']
    font=None
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            try:
                font=TTFont('BossResume',candidate,subfontIndex=0)
                break
            except Exception:
                continue
    if font is None:
        raise ValueError('没有可嵌入的中文字体，请设置 BOSS_RESUME_FONT 指向中文 TTF/TTC；未生成发送附件')
    text=profile['name']+profile['headline']+profile.get('contact','')+''.join(b['section']+b['text'] for b in blocks)
    if any(ord(c) not in font.face.charToGlyph for c in text if not c.isspace()):
        raise ValueError('当前字体缺少简历中的字符，请移除特殊符号或配置其他中文字体')
    pdfmetrics.registerFont(font)
    styles={
        'name':ParagraphStyle('name',fontName='BossResume',fontSize=21,leading=28,alignment=TA_CENTER,spaceAfter=5),
        'meta':ParagraphStyle('meta',fontName='BossResume',fontSize=10,leading=16,alignment=TA_CENTER,spaceAfter=3),
        'heading':ParagraphStyle('heading',fontName='BossResume',fontSize=12,leading=18,spaceBefore=13,spaceAfter=7,textColor=colors.black),
        'body':ParagraphStyle('body',fontName='BossResume',fontSize=10.5,leading=17,spaceAfter=7,wordWrap='CJK'),
    }
    def para(text,kind='body'):
        return Paragraph(escape(text).replace('\n','<br/>'),styles[kind])
    story=[para(profile['name'],'name'),para(profile['headline'],'meta')]
    if profile.get('contact'):story.append(para(profile['contact'],'meta'))
    story.append(Spacer(1,7))
    from itertools import groupby
    for section,items in groupby(blocks,key=lambda b:b['section']):
        group=list(items)
        content=[para(section,'heading'),*[para(b['text']) for b in group]]
        if '项目' in section:
            # Keep a project together when it fits one page, rather than orphaning its last bullet.
            story.append(KeepTogether(content))
        else:
            story.append(KeepTogether(content[:2]));story.extend(content[2:])
    target=Path(target)
    SimpleDocTemplate(str(target),pagesize=A4,rightMargin=45,leftMargin=45,topMargin=35,bottomMargin=35,
                      title=profile['name']+' 简历',author=profile['name']).build(story)
    pages=PdfReader(str(target)).pages
    if not pages or len(pages)>2:
        raise ValueError('简历超过两页，请精简基础资料；未进入发送队列')
    return target

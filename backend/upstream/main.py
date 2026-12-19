"""从仓库根目录 main.py 提取的离线校验、提示词与数据模型。"""
import re
import unicodedata
from pydantic import BaseModel


def blocks_to_prompt(blocks: list[dict]) -> str:
    """把区块清单渲染成给模型看的文本：只给 id + 原文（不给 location，避免诱导）。"""
    lines = []
    for b in blocks:
        lines.append(f"[{b['id']}]\n{b['text']}")
    return "\n\n".join(lines)


_TECH_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_./-]*")


_INFLATE_WORDS = ["主导", "精通", "生产级", "高可用", "全覆盖", "全面覆盖", "所有核心", "零失误", "零缺陷", "业内领先"]


def _ungrounded_new_tokens(original: str, revised: str, grounded: set[str]) -> list[str]:
    """revised 新增的英文技术词里，素材依据集合中查不到的（= 无中生有，拦截）。"""
    return sorted(_tech_tokens(revised) - _tech_tokens(original) - grounded)


def _tech_tokens(text: str) -> set[str]:
    return {t for t in _TECH_TOKEN_RE.findall(text or "") if len(t) > 1}


def _lost_tokens(original: str, revised: str) -> list[str]:
    """original 里的英文技术词，revised 里丢失的（事实保值）。"""
    return sorted(_tech_tokens(original) - _tech_tokens(revised))


def _new_inflate_words(original: str, revised: str) -> list[str]:
    """original 没有、revised 新增的高置信拔高词。"""
    return [w for w in _INFLATE_WORDS if w in revised and w not in original]


def _display_width(s: str) -> int:
    w = 0
    for c in s:
        if c == "\n":
            continue
        w += 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
    return w


def _width_overflow(original: str, revised: str) -> int:
    """revised 比 original 多出的显示宽度（>0 即可能换行重叠）。"""
    return _display_width(revised) - _display_width(original)


def _label_of(s: str) -> str:
    """提取段落开头标签：'XX：'（中英文冒号）或 'N. '（序号）。无则空串。"""
    m = re.match(r"^([A-Za-z\u4e00-\u9fff]+)：", s)
    if m:
        return m.group(0)
    m2 = re.match(r"^(\d+\.\s*)", s)
    if m2:
        return m2.group(1)
    return ""


def _label_lost(original: str, revised: str) -> str | None:
    """original 有开头标签而 revised 丢失/改写时，返回该标签。"""
    lab = _label_of(original)
    if lab and not revised.startswith(lab):
        return lab
    return None


class JDParsed(BaseModel):
    title: str
    hard_requirements: list[str]
    nice_to_have: list[str]
    keywords: list[str]
    one_line: str


class MatchItem(BaseModel):
    requirement: str
    evidence: str
    strength: str


class MatchResult(BaseModel):
    items: list[MatchItem]
    strongest: list[str]


class ResumeChange(BaseModel):
    block_id: str          # 必须是区块清单里的 id
    revised: str           # 改后全文（整段替换该区块）
    basis: str


class ResumeDiff(BaseModel):
    changes: list[ResumeChange]
    missing: list[str]


JD_PARSE_PROMPT = """你是资深技术招聘顾问。阅读下面的岗位 JD，用中文结构化提炼岗位需求。
只输出 JSON，字段：
- title: 岗位名称
- hard_requirements: 硬性要求列表（学历/年限/方向/必须会）
- nice_to_have: 加分项列表
- keywords: 关键技能/技术栈关键词列表
- one_line: 一句话概括这个岗在招什么人

<JD>
{jd}
</JD>"""


MATCH_PROMPT = """你是简历匹配分析师。对照【简历素材】逐条评估它能否命中【岗位需求】。
诚实原则：素材里没有的，一律标"缺失"，绝不编造。

严格只输出 JSON，字段：
- items: 列表，每项 {{"requirement": 岗位要求, "evidence": 简历素材里的证据或"无", "strength": "强"|"弱"|"缺失"}}
- strongest: 数组，列出 2-4 个最强命中点的简短描述（用作招呼语钩子）

<岗位需求>
{jd_parsed}
</岗位需求>

<简历素材>
{assets}
</简历素材>"""


_RESUME_RULES_B = """7. 【版式硬约束】revised 的显示宽度必须 ≤ 原文（中文全角≈2、英文数字≈1；微调是"重述"不是"扩写"）。要体现 JD 关键词就用同义替换或精简原文，绝不加宽——模板用固定文本框 + 绝对定位分隔线，任何多出的换行都会让文字叠到分隔线上。
8. 保留段落开头的标签/序号（如 "1. "、"Agent："、"后端："、"技术实现"、"参与项目描述："），不得删除或改写它们，只动它们后面的内容。
9. 等宽替换是唯一允许的做法。示例：
   - "熟悉 Python" → "掌握 Python"（JD 用"掌握"，等宽）
   - "能够组织业务上下文" → "组织业务上下文"（精简）
   - "串联模型调用" → "编排模型调用"（等宽换 JD 词"编排"）
   禁止任何加宽：不得把 "NL2SQL" 扩写成 "Text-to-SQL"、把 "熟悉 Git" 扩成 "掌握 Git 基础操作"、不得在句尾追加"含单元测试""识别AI幻觉"等短语。
10. 若某区块找不到等宽或更窄的同义替换，就**跳过它、不产出这条改动**，把"想加但会叠线"的点（如 Text-to-SQL、单元测试、AI 幻觉识别）写进 missing 里。宁缺毋滥：宁可 changes 很少，也不产出一条会叠线的改动。
11. 原文里的换行符 \\n 表示简历中的手动换行，**必须原样保留、一处都不得增删或移动**——只改每一行内部的文字，不碰换行位置。revised 里的 \\n 数量和位置必须与 original 完全一致。"""


RESUME_PROMPT = """你是简历改写师。根据【岗位需求】和【最佳匹配点】，对【可写区块】做"只重述、只强调"的微调。

【硬规则，违反即作废】
1. 每条改动只填 block_id（必须是区块清单里的 id），revised 是该区块改后的完整文字。
2. 一个 block_id 只能出现一次，不允许对同一区块改两遍。
3. revised 必须保留原文里的客观事实（技术栈、项目名、职责），只能调整措辞、突出顺序、用词向 JD 靠拢。
4. 严禁新增经历、技能、数据、公司名、年限、奖项；严禁加入"主导/负责/精通/高可用/生产级/全面/深度"这类原文没有的拔高词。
5. JD 要求了但简历没有的，一律不写进任何 revised，单独列到 missing。
6. 某个 JD 关键词（如"Vibe Coding""RAG""Text-to-SQL"）最多在 2 个区块里显式出现，其余区块改用同义表述或不写，避免全篇堆砌同一个词。
{rules}

严格只输出 JSON，字段：
- changes: 列表，每项 {{"block_id": 区块id, "revised": 改后完整文字, "basis": 依据(JD哪条+原文哪条事实)}}
- missing: 字符串列表，诚实地写明简历缺失的岗位要求

<岗位需求>
{jd_parsed}
</岗位需求>

<最佳匹配点>
{strongest}
</最佳匹配点>

<可写区块（id + 原文）>
{blocks_prompt}
</可写区块>

<参考背景（只用于判断事实，text 不是可改原文）>
{assets}
</参考背景>"""

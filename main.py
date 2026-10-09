# -*- coding: utf-8 -*-
"""
job-application-assistant 主流程
输入：一段岗位 JD 文本（或文件路径 / 网页链接）
输出：招呼语 + 简历改动对照（结构化 dict）

依赖：langchain-openai 的 ChatOpenAI（OpenAI 兼容接口，默认接阿里云百炼通义千问）
环境变量（默认从技能包目录下的 .env 加载，也可直接注入进程环境）：
    QWEN_API_KEY     必填（阿里云百炼 key）
    OPENAI_BASE_URL  可选，默认 https://dashscope.aliyuncs.com/compatible-mode/v1
    OPENAI_MODEL     可选，默认 qwen-plus
用法：
    python main.py "<JD文本或路径>"
或：
    from main import run
    result = run(jd_text)
"""
import json
import os
import re
import sys
import unicodedata

from langchain_openai import ChatOpenAI
from pydantic import BaseModel

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_PATH = os.path.join(_BASE_DIR, "resume", "resume_assets.md")
BLOCKS_PATH = os.path.join(_BASE_DIR, "resume", "resume_blocks.json")


def _load_env() -> None:
    """从技能包目录下的 .env 读取配置（不覆盖已存在的环境变量）。"""
    env_file = os.path.join(_BASE_DIR, ".env")
    if not os.path.exists(env_file):
        return
    for line in open(env_file, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def _load_assets() -> str:
    with open(ASSETS_PATH, encoding="utf-8") as f:
        return f.read()


def load_blocks() -> list[dict]:
    """读取可写回区块清单（id + location + 逐字原文）。"""
    with open(BLOCKS_PATH, encoding="utf-8") as f:
        return json.load(f)["blocks"]


def blocks_to_prompt(blocks: list[dict]) -> str:
    """把区块清单渲染成给模型看的文本：只给 id + 原文（不给 location，避免诱导）。"""
    lines = []
    for b in blocks:
        lines.append(f"[{b['id']}]\n{b['text']}")
    return "\n\n".join(lines)


# ---- 写回前的事实校验（确定性护栏，不依赖模型自觉）----
_TECH_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_./-]*")
# 高置信拔高词：正常简历几乎不会主动用这些词，出现即视为越界
_INFLATE_WORDS = ["主导", "精通", "生产级", "高可用", "全覆盖", "全面覆盖", "所有核心", "零失误", "零缺陷", "业内领先"]

# 可声明事实（素材库确认过的）：招呼语与新增技术词的合法依据范围
_CLAIMS = (
    "身份事实：2028 届毕业、软件工程本科、可实习 6 个月、随时到岗。\n"
    "有完整代码的 AI 项目（可支撑「写过该项目/该项目由本人实现」），但不得声称所有代码都托管开源、不得声称「完整测试」或「生产级」。\n"
    "项目一：电商问数 = NL2SQL/Text-to-SQL 问数系统，含元数据检索、SQL 生成与 EXPLAIN 校验纠错。\n"
    "项目二：深度研搜 = DeepAgents 多智能体研究系统，含任务拆解、多源检索、报告生成。\n"
    "技术栈：Python、FastAPI、asyncio、MySQL、LangGraph、LangChain、DeepAgents、RAG、Qdrant、Elasticsearch、RAGFlow、Git。\n"
    "单元测试：深度研搜 tests/ 目录的单元测试由本人编写。\n"
    "以下不得声明：Dify/Coze 经验、Issue/PR 提交、技术评测写作、ERP/财税云经验。"
)

# 显式登记的同义术语（素材已确认等同，允许作为新增技术词出现）
_SANCTIONED_SYNONYMS = {"Text-to-SQL"}


def _grounded_tokens() -> set[str]:
    """新增技术词的合法来源：素材库 + 可声明事实 + 显式登记的同义术语。"""
    try:
        assets = _load_assets()
    except Exception:
        assets = ""
    return _tech_tokens(assets) | _tech_tokens(_CLAIMS) | _SANCTIONED_SYNONYMS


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


# 模板排版：固定高度大文本框 + 绝对定位分隔线（两套独立坐标）。
# 任意一段多换一行，会导致后续内容整体下移、与分隔线错位重叠。
# 用"显示宽度"判断（中文全角≈2、英文/数字≈1），改写不得比原文更宽。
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


def _make_llm():
    _load_env()
    api_key = os.environ.get("QWEN_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "未找到 QWEN_API_KEY：请编辑技能包目录下的 .env，"
            "去掉 QWEN_API_KEY 那行开头的 #，填入阿里云百炼的 API-KEY（sk- 开头）。"
        )
    if "xxxxxxxx" in api_key or len(api_key) < 16:
        raise RuntimeError(
            "QWEN_API_KEY 还是占位符或长度不对：请在 .env 里填入真实的百炼 API-KEY（sk- 开头）。"
        )
    return ChatOpenAI(
        model=os.environ.get("OPENAI_MODEL", "qwen-plus"),
        api_key=api_key,
        base_url=os.environ.get("OPENAI_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        temperature=0.3,
    )


# ----------------- 结构化输出 -----------------

class JDParsed(BaseModel):
    title: str
    hard_requirements: list[str]
    nice_to_have: list[str]
    keywords: list[str]
    one_line: str


class MatchItem(BaseModel):
    requirement: str
    evidence: str
    strength: str  # 强 / 弱 / 缺失


class MatchResult(BaseModel):
    items: list[MatchItem]
    strongest: list[str]  # 最强命中点，供招呼语做钩子


class Greeting(BaseModel):
    text: str
    hook: str
    reason: str


class ResumeChange(BaseModel):
    block_id: str          # 必须是区块清单里的 id
    revised: str           # 改后全文（整段替换该区块）
    basis: str             # 依据：JD 哪条 + 简历哪条真实素材


class ResumeDiff(BaseModel):
    changes: list[ResumeChange]
    missing: list[str]  # JD 要求但简历缺失的点，诚实标注


# ----------------- 各步骤 -----------------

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


GREETING_PROMPT = """你是求职者本人，要给招聘方 HR 发一条招呼语。固定格式（D 型短钩子、严格三段、≤80 字、只出一版）：

【① 门槛句】开头用"您好，我是 2028 届软件工程在校生，可实习 6 个月、随时到岗。"这类格式——先亮身份 + 最硬的入职条件（届别/可实习时长/到岗时间），直接命中 HR 最关心的"能不能来、干多久"。
【② 钩子句】紧接着一句，用【可声明事实】里最贴这条 JD 的项目 + 一个真实能力亮点，证明你就是这个岗要找的人。
【③ 引导句】固定结尾："方便发您简历吗？"

硬性要求：
- 全篇 ≤ 80 字，纯文本，无表情、无格式符、不吹捧公司、不撒谎。
- 三段连成一句自然连贯的招呼语，只输出 text 一版，不要给多个候选。
- 结尾必须且只能是"方便发您简历吗？"，不要换成别的问法。

【诚实红线，最高优先级】
- 只能用下面【可声明事实】清单里能支撑的内容，清单之外的一律不得出现。
- 禁止出现"所有代码都托管/所有项目都开源""完整测试""生产级""主导/负责""精通"这类夸大或清单里没有的说法。
- 拿不准的事实宁可不写。

严格只输出 JSON，字段：
- text: 完整招呼语文本
- hook: 你用的钩子点
- reason: 为什么这样写（一句话）

<最强匹配点（用作钩子）>
{strongest}
</最强匹配点>

<可声明事实清单>
{claims}
</可声明事实清单>

<岗位需求摘要>
{jd_parsed}
</岗位需求摘要>"""


GREETING_RETRY_SUFFIX = "\n\n===\n你上一次生成的招呼语太长了（{n} 字，超出 80 字上限）。请重新压缩到 80 字以内，务必保留：门槛身份句、一个真实匹配点、结尾“方便发您简历吗？”，其余删掉。仍严格只输出一版 JSON。"


_RESUME_RULES_B = """7. 【版式硬约束】revised 的显示宽度必须 ≤ 原文（中文全角≈2、英文数字≈1；微调是"重述"不是"扩写"）。要体现 JD 关键词就用同义替换或精简原文，绝不加宽——模板用固定文本框 + 绝对定位分隔线，任何多出的换行都会让文字叠到分隔线上。
8. 保留段落开头的标签/序号（如 "1. "、"Agent："、"后端："、"技术实现"、"参与项目描述："），不得删除或改写它们，只动它们后面的内容。
9. 等宽替换是唯一允许的做法。示例：
   - "熟悉 Python" → "掌握 Python"（JD 用"掌握"，等宽）
   - "能够组织业务上下文" → "组织业务上下文"（精简）
   - "串联模型调用" → "编排模型调用"（等宽换 JD 词"编排"）
   禁止任何加宽：不得把 "NL2SQL" 扩写成 "Text-to-SQL"、把 "熟悉 Git" 扩成 "掌握 Git 基础操作"、不得在句尾追加"含单元测试""识别AI幻觉"等短语。
10. 若某区块找不到等宽或更窄的同义替换，就**跳过它、不产出这条改动**，把"想加但会叠线"的点（如 Text-to-SQL、单元测试、AI 幻觉识别）写进 missing 里。宁缺毋滥：宁可 changes 很少，也不产出一条会叠线的改动。
11. 原文里的换行符 \\n 表示简历中的手动换行，**必须原样保留、一处都不得增删或移动**——只改每一行内部的文字，不碰换行位置。revised 里的 \\n 数量和位置必须与 original 完全一致。"""

_RESUME_RULES_A = """7. 【流式排版，鼓励加关键词】模板是普通流式段落：文字可以增删、自然折行，无需顾虑宽度。改写核心目标是让 JD 关键词进入简历——同义术语标注（如 "NL2SQL" → "NL2SQL（Text-to-SQL）"）以及【参考背景】素材确认过、但简历原文没写的真实事实（如 "tests/ 目录单元测试由本人编写"）都应写入。
8. 保留段落开头的标签/序号（如 "1. "、"Agent："、"后端："、"技术实现"、"参与项目描述："），不得删除或改写它们，只动它们后面的内容。
9. 关键词优先于润色：可把原文措辞替换成 JD 术语（如 "接入"→"调用"），也可在句中/句尾追加 JD 术语；唯一允许的"新增"是【参考背景】素材里能找到依据的事实，拿不准的一律不写、列进 missing。
10. 扩写适度：每个区块新增文字不超过 20 字、全篇合计不超过 80 字，保证简历仍为一页；revised 输出连贯段落文字，不要带换行符。
11. JD 要求了但素材里确实没有的（如影刀 RPA、Java/Go），不要硬凑，列进 missing。"""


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


def run(jd_text: str, mode: str = "B") -> dict:
    """主流程：JD 文本 → 全套产物。
    mode="B"：固定版式模板（等宽微调，宽度/换行护栏全开）。
    mode="A"：流式模板（可加 JD 关键词，只守诚实红线）。"""
    llm = _make_llm()
    assets = _load_assets()
    blocks = load_blocks()
    if mode == "B":
        # B 模板没有流式专属区块（如 AI 编程工具行），自动忽略
        blocks = [b for b in blocks if not b.get("flow_only")]
    if mode == "A":
        # 流式模板：原文按无换行符的连贯段落呈现
        blocks_prompt = blocks_to_prompt([
            {"id": b["id"], "location": b["location"], "text": b["text"].replace("\n", "")}
            for b in blocks
        ])
    else:
        blocks_prompt = blocks_to_prompt(blocks)
    block_by_id = {b["id"]: b for b in blocks}

    def _structured(prompt: str, schema):
        return llm.with_structured_output(schema).invoke(prompt)

    jd_parsed: JDParsed = _structured(JD_PARSE_PROMPT.format(jd=jd_text), JDParsed)
    match: MatchResult = _structured(
        MATCH_PROMPT.format(jd_parsed=jd_parsed.model_dump_json(), assets=assets),
        MatchResult,
    )

    # 招呼语的可声明事实：最强匹配点 + 身份/实习硬事实（来自素材库，可支撑）
    claims = _CLAIMS
    greeting: Greeting = _structured(
        GREETING_PROMPT.format(
            strongest="\n".join(match.strongest),
            claims=claims,
            jd_parsed=jd_parsed.model_dump_json(),
        ),
        Greeting,
    )
    # 超长（>80 字）则压缩重试，最多 2 次
    greeting_retried = False
    for _ in range(2):
        if len(greeting.text) <= 80:
            break
        retry_prompt = GREETING_PROMPT.format(
            strongest="\n".join(match.strongest),
            claims=claims,
            jd_parsed=jd_parsed.model_dump_json(),
        ) + GREETING_RETRY_SUFFIX.format(n=len(greeting.text))
        greeting = _structured(retry_prompt, Greeting)
        greeting_retried = True

    diff: ResumeDiff = _structured(
        RESUME_PROMPT.format(
            rules=_RESUME_RULES_B if mode == "B" else _RESUME_RULES_A,
            jd_parsed=jd_parsed.model_dump_json(),
            strongest="\n".join(match.strongest),
            blocks_prompt=blocks_prompt,
            assets=assets,
        ),
        ResumeDiff,
    )

    # ---- 后置校验：只保留合法且不重复的 block_id，补回 original 与 location ----
    grounded = _grounded_tokens()
    seen: set[str] = set()
    clean_changes: list[dict] = []
    dropped: list[dict] = []
    for ch in diff.changes:
        bid = ch.block_id.strip() if isinstance(ch.block_id, str) else ""
        if bid not in block_by_id:
            dropped.append({"block_id": bid, "reason": "非法 block_id"})
            continue
        if bid in seen:
            dropped.append({"block_id": bid, "reason": "同一区块重复改动"})
            continue
        seen.add(bid)
        blk = block_by_id[bid]
        # A 模式的流式模板没有手动换行，原文按连贯段落比对
        original = blk["text"] if mode == "B" else blk["text"].replace("\n", "")
        revised = ch.revised
        # 护栏 -1：无实际改动（revised 与原文相同）
        if revised.strip() == original.strip():
            dropped.append({"block_id": bid, "reason": "无实际改动（revised 与原文相同）"})
            continue
        # 护栏 -0.5 / 0：版式守恒（仅 B 模式——固定文本框靠手动 br 分行 + 绝对定位分隔线）
        if mode == "B":
            if revised.count("\n") != original.count("\n"):
                dropped.append({"block_id": bid, "reason": "换行数变化，会破坏手动分行"})
                continue
            overflow = _width_overflow(original, revised)
            if overflow > 0:
                dropped.append({"block_id": bid, "reason": f"revised 显示宽度比原文多 {overflow}，会换行叠到分隔线"})
                continue
        # 护栏 0.5：开头标签保值
        lost_label = _label_lost(original, revised)
        if lost_label:
            dropped.append({"block_id": bid, "reason": f"丢失/改写开头标签: {lost_label}"})
            continue
        # 护栏 1：技术名词保值
        lost = _lost_tokens(original, revised)
        if lost:
            dropped.append({"block_id": bid, "reason": f"丢失原文技术词: {', '.join(lost)}"})
            continue
        # 护栏 1.5：新增技术词必须素材可查（防把 JD 词无中生有写进简历，A/B 通用）
        new_toks = _ungrounded_new_tokens(original, revised, grounded)
        if new_toks:
            dropped.append({"block_id": bid, "reason": f"新增技术词无素材依据: {', '.join(new_toks)}"})
            continue
        # 护栏 2：拔高词拦截
        inflate = _new_inflate_words(original, revised)
        if inflate:
            dropped.append({"block_id": bid, "reason": f"新增拔高词: {', '.join(inflate)}"})
            continue
        clean_changes.append({
            "block_id": bid,
            "location": blk["location"],
            "original": original,
            "revised": revised,
            "basis": ch.basis,
        })

    greeting_out = greeting.model_dump()
    greeting_out["length"] = len(greeting.text)
    greeting_out["retried"] = greeting_retried
    return {
        "jd_parsed": jd_parsed.model_dump(),
        "match": match.model_dump(),
        "greeting": greeting_out,
        "resume_diff": {
            "changes": clean_changes,
            "missing": diff.missing,
            "dropped": dropped,
        },
    }


def _resolve_input(arg: str) -> str:
    """JD 可以是文本、文件路径或 http 链接。"""
    s = arg.strip()
    if s.startswith("http://") or s.startswith("https://"):
        import urllib.request
        return urllib.request.urlopen(s, timeout=30).read().decode("utf-8", "ignore")
    if os.path.exists(s):
        with open(s, encoding="utf-8", errors="ignore") as f:
            return f.read()
    return s


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python main.py \"<JD文本|文件路径|链接>\"")
        sys.exit(1)
    text = _resolve_input(sys.argv[1])
    import json
    result = run(text)
    print(json.dumps(result, ensure_ascii=False, indent=2))
"""Check attribution within each cited fragment, without semantic entailment claims."""
import re

from upstream import main as core


class GreetingRejected(ValueError):
    pass


def tech_terms(text):
    terms = (part.rstrip('.') for token in sorted(core._tech_tokens(text))
             for part in token.split('/'))
    return {term.casefold(): term for term in terms if len(term) > 1}


def numbers(text):
    return set(re.findall(r'\d+(?:\.\d+)?', text))


def project_labels(blocks):
    """Use explicit sections and leading labels only; do not infer project identity."""
    generic = {'技能', '技术能力', '技术栈', '后端', '前端', '项目', '项目经历',
               '教育经历', '个人信息', '专业技能', '工程实践', 'AI 应用'}
    labels = {}
    for block in blocks:
        heading = re.match(r'([^\n：:]{2,40})[：:]', block['text'])
        names = [block['section']]
        if heading:
            names.append(heading[1])
        for name in names:
            name = name.strip()
            if 2 <= len(name) <= 40 and name not in generic:
                labels.setdefault(name, set()).add(block['id'])
    return labels


def check_evidence(result, blocks, filter_claims, has_next_step):
    """Legacy single-source output is scoped to that block. Multi-source needs spans."""
    by_id = {block['id']: block for block in blocks}
    ids = set(result['evidence_ids'])
    text = result['text'].strip()
    units = result.get('evidence_claims')
    legacy = units is None
    if legacy:
        if len(ids) != 1:
            raise GreetingRejected('多段经历必须提供逐条声明与证据片段，不能只列编号')
        ident = next(iter(ids))
        units = [{'text': filter_claims(text), 'evidence_id': ident,
                  'source_quote': by_id[ident]['text']}]
    if not isinstance(units, list) or not 1 <= len(units) <= 8:
        raise GreetingRejected('经历声明映射格式不正确')

    labels = project_labels(blocks)
    used = set()
    spans = []
    checked = []
    for unit in units:
        if not isinstance(unit, dict):
            raise GreetingRejected('每条声明需要正文、单个经历编号和原文片段')
        body, ident, quote = (unit.get(key) for key in
                              ('text', 'evidence_id', 'source_quote'))
        if not isinstance(ident, str) or ident not in ids or ident not in by_id:
            raise GreetingRejected('声明引用的经历编号不在已选来源中')
        if not isinstance(body, str) or not body.strip():
            raise GreetingRejected('经历声明不能为空')
        if (not isinstance(quote, str) or not quote.strip()
                or quote not in by_id[ident]['text']):
            raise GreetingRejected('证据原文片段不在对应经历中')
        if not legacy:
            if text.count(body) != 1:
                raise GreetingRejected('声明必须唯一对应招呼语中的原文片段')
            start = text.index(body)
            end = start + len(body)
            if any(start < right and end > left for left, right in spans):
                raise GreetingRejected('经历声明片段不能重叠')
            spans.append((start, end))
        for label, owners in labels.items():
            if label in body and ident not in owners:
                raise GreetingRejected('声明中的项目名称与引用经历不一致')
        claims = filter_claims(body)
        scope = tech_terms(quote)
        unknown = [term for key, term in tech_terms(claims).items() if key not in scope]
        if unknown:
            raise GreetingRejected('声明技术词缺少对应证据依据（' + '、'.join(unknown[:4]) + '）')
        if numbers(claims) - numbers(quote):
            raise GreetingRejected('声明数字缺少对应证据依据')
        inflated = core._new_inflate_words(quote, claims.replace('提高可用性', '改善可用性'))
        if inflated:
            raise GreetingRejected('声明能力表述缺少对应证据依据')
        checked.append({'text': body, 'evidence_id': ident, 'source_quote': quote})
        used.add(ident)
    if used != ids:
        raise GreetingRejected('存在没有对应声明的经历编号')

    if not legacy:
        remaining = list(text)
        for start, end in spans:
            remaining[start:end] = ' ' * (end - start)
        rest = filter_claims(''.join(remaining))
        if tech_terms(rest) or numbers(rest) or any(label in rest for label in labels):
            raise GreetingRejected('存在未绑定证据的技术词、数字或项目名称')
        for clause in rest.split('\n'):
            if (re.search(r'本人|我|曾经|做过|用过|熟悉|掌握|实现过|负责过', clause)
                    and not has_next_step(clause)):
                raise GreetingRejected('存在未绑定证据的个人经历声明')
    return checked

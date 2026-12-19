"""Explainable local job filtering. Scores are ranking rules, not hiring probabilities."""
from __future__ import annotations

import re
import unicodedata

DEFAULTS = {
    'enabled': False, 'cities': [], 'nationwide': False, 'prefer_remote': True,
    'min_score': 75, 'daily_limit': 150, 'related_limit': 15,
    'weekly_days': None, 'internship_months': None,
}


def preferences(data=None):
    if data is None:
        data = {}
    if not isinstance(data, dict) or set(data) - set(DEFAULTS):
        raise ValueError('筛选设置字段不正确')
    result = {**DEFAULTS, **data}
    for key in ('enabled', 'nationwide', 'prefer_remote'):
        if not isinstance(result[key], bool):
            raise ValueError(key + ' 必须为开关')
    cities = result['cities']
    if not isinstance(cities, list) or len(cities) > 30 or any(not isinstance(c, str) or not c.strip() or len(c) > 30 for c in cities):
        raise ValueError('城市必须为城市名称列表')
    result['cities'] = list(dict.fromkeys(c.strip() for c in cities))
    for key, low, high in [('min_score', 50, 100), ('daily_limit', 1, 150), ('related_limit', 0, 15)]:
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError(f'{key} 必须在 {low} 到 {high} 之间')
    if result['related_limit'] > result['daily_limit']:
        raise ValueError('相关岗位上限不能超过每日上限')
    for key, high in [('weekly_days', 7), ('internship_months', 24)]:
        if result[key] is not None and (type(result[key]) is not int or not 1 <= result[key] <= high):
            raise ValueError(key + ' 格式不正确')
    if result['enabled'] and not result['nationwide'] and not cities:
        raise ValueError('启用自动筛选前，请填写城市或选择全国')
    return result


def assess(job, profile, config=None):
    config = preferences(config)
    title = unicodedata.normalize('NFKC', str(job.get('title', ''))).lower()
    jd = re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', str(job.get('jd', '')))).lower()
    meta = job.get('meta', {})
    text = title + '\n' + jd + '\n' + str(meta.get('requirements', ''))
    facts = str(profile.get('facts', '')) + '\n' + '\n'.join(str(b.get('text', '')) for b in profile.get('blocks', []))
    reasons, gaps, blocked = [], [], []
    app = bool(re.search(r'ai\s*应用|人工智能应用|大模型应用|智能体|(?<![a-z])(?:agent|rag|llm)(?![a-z])', title))
    python = bool(re.search(r'(?<![a-z])python(?![a-z])', title))
    related = not (app or python) and bool(re.search(r'后端|全栈|软件开发|应用开发', title)) and 'python' in jd
    category = 'AI应用' if app else 'Python' if python else '相关开发' if related else '其他'
    score = 45 if app or python else 30 if related else 0
    if score:
        reasons.append('方向：' + category)
    else:
        blocked.append('岗位方向不属于 Python／AI 应用或相关开发')
    if re.search(r'销售|招生|客服|运营|标注|讲师|老师|培训|文职|录入', title):
        blocked.append('岗位主要工作不属于目标开发方向')
    if re.search(r'高级|资深|架构师|负责人|总监|专家', title):
        blocked.append('岗位职级高于当前实习／初级求职定位')
    if re.search(r'(?<![\d\-~至])(?:[3-9]|1\d)\s*(?:[-~至]\s*\d+)?\s*年', str(meta.get('requirements', ''))):
        blocked.append('岗位经验栏要求至少三年经验')
    for match in re.finditer(r'(?<![\d\-~至])(?:[3-9]|1\d)\s*(?:[-~至]\s*\d+)?\s*年(?:以上)?(?:的)?(?:相关)?(?:工作|开发|项目)?经验', jd):
        if not re.match(r'\s*(?:优先|加分|非必须)', jd[match.end():]):
            blocked.append('JD 明确要求至少三年经验')
            break
    if re.search(r'(?:硕士|博士|研究生)(?:及以上|学历|学位)', jd) or re.search(r'硕士|博士|研究生',str(meta.get('requirements',''))):
        education = str(profile.get('identity', {}).get('degree', '')) + '\n' + '\n'.join(str(b.get('text','')) for b in profile.get('blocks',[]) if '教育' in str(b.get('section','')))
        if not re.search(r'硕士|博士|研究生', education):
            blocked.append('学历硬要求与已确认资料不符')
    if re.search(
        r'不(?:接受|考虑|招收|招聘|接收|招)\s*(?:在校生|在读学生|在读生|在读本科生|实习生|实习岗位|实习)(?!生|岗位|转正|留用)'
        r'|(?:仅限|仅|只)(?:接受|招收|招聘|招)?\s*(?:全职(?:员工|人员|岗位)|全职(?=[，。；、,.;\n]|$)|已毕业(?:生|者|人员)?)'
        r'|非实习岗位', text
    ):
        blocked.append('岗位明确不接受在读实习或仅招正式全职')
    elif re.search(r'应届|校招|实习|在校|在读|接受学生|兼职', text):
        score += 20
        reasons.append('岗位提及实习／校招／在读或兼职')
    elif re.search(r'经验\s*不限|(?:不限|不要求|无需)(?:工作|相关|开发)?经验|无(?:工作|相关|开发)?经验要求', text):
        score += 10
        reasons.append('经验不限，可沟通确认是否接受在读实习')
    else:
        gaps.append('未明确是否接受在读实习生')
    cohort=re.search(r'(20\d{2})\s*届',text)
    if cohort:
        year=profile.get('identity',{}).get('graduation_year')
        if year is None:gaps.append('岗位限定毕业届别，用户毕业年份尚未确认')
        elif str(year)!=cohort[1]:blocked.append('岗位毕业届别与已确认毕业年份不符')
    skill_patterns = [('Python', r'(?<![a-z])python(?![a-z])'), ('FastAPI', r'(?<![a-z])fastapi(?![a-z])'), ('RAG', r'(?<![a-z])rag(?![a-z])'),
                      ('Agent', r'agent|智能体'), ('LangGraph', r'langgraph'), ('LangChain', r'langchain'),
                      ('SQL', r'(?<![a-z])sql(?![a-z])|mysql|postgresql|sqlite'), ('React', r'(?<![a-z])react(?![a-z])')]
    hits = [label for label, pattern in skill_patterns if re.search(pattern, jd, re.I) and re.search(pattern, facts, re.I)]
    score += min(25, len(hits) * 5)
    if hits:
        reasons.append('已有经历支持：' + '、'.join(hits))
    if re.search(r'深度学习算法|模型预训练|计算机视觉算法|推荐算法', title) and not app:
        blocked.append('岗位偏模型训练／算法研究，非优先的 AI 应用方向')
    if config['nationwide']:
        reasons.append('城市范围：全国')
        score += 10
    elif config['cities']:
        # Use explicit location metadata; company descriptions may mention many cities.
        location = str(meta.get('location', job.get('location', '')))
        if not location:
            gaps.append('尚未读取工作城市，需核对')
        elif not any(city.removesuffix('市') in location for city in config['cities']):
            blocked.append('工作城市不在目标范围')
        else:
            reasons.append('工作城市符合设置')
            score += 10
    else:
        gaps.append('尚未设置城市范围')
    days = re.search(r'(?:每周|一周)[^\d\n]{0,8}([1-7])\s*天', jd)
    months = re.search(r'(?:至少|不少于|实习)[^\d\n]{0,5}(\d{1,2})\s*个月', jd)
    requirements = unicodedata.normalize('NFKC', str(meta.get('requirements', '')))
    banner = re.search(r'(?<!\d)([1-7])\s*天\s*/\s*周\s+(\d{1,2})\s*个月', requirements)
    required_days = max(int(days[1]) if days else 0, int(banner[1]) if banner else 0)
    required_months = max(int(months[1]) if months else 0, int(banner[2]) if banner else 0)
    for required, key, label in [(required_days, 'weekly_days', '每周到岗天数'), (required_months, 'internship_months', '实习月数')]:
        if required:
            if config[key] is None:
                gaps.append(f'需确认{label}至少 {required}')
            elif config[key] < required:
                blocked.append(f'{label}少于岗位要求 {required}')
    score = min(100, score)
    if blocked:
        score = min(score, 49)
    remote = bool(re.search(r'远程办公|远程实习|居家办公|\bremote\b|work from home', text + '\n' + str(meta.get('location', job.get('location', ''))))) and not re.search(r'不(?:支持|接受|提供)远程|非远程', text)
    if remote:
        reasons.append('岗位明确支持远程')
    return {'score': score, 'priority': score + (15 if remote and config['prefer_remote'] else 0),
            'remote': bool(remote), 'category': category, 'related': related, 'reasons': reasons,
            'gaps': gaps, 'blocked': blocked,
            'eligible': not blocked and not gaps and score >= config['min_score']}

"""Evidence attribution must not borrow facts from other projects."""
import copy
import tempfile
import unittest
from unittest.mock import patch

from assistant.pipeline import (GreetingRejected, ModelUnavailable, Pipeline,
                                grounded_greetings, guard_changes)


PROFILE = {
    'name': '示例同学', 'headline': 'Python 后端',
    'facts': '项目A使用 Python，完成 2 项接口。项目B使用 SQLite，完成 9 项记录处理。',
    'blocks': [
        {'id': 'a', 'section': '项目A', 'text': '项目A：使用 Python 开发接口，完成 2 项接口，并补充使用说明与异常排查记录。'},
        {'id': 'b', 'section': '项目B', 'text': '项目B：使用 SQLite 保存数据，完成 9 项记录处理。'}
    ]
}
JOB = {'title': '后端实习', 'jd': '使用 Python 开发接口，使用 SQLite 保存数据。'}
FIT = {'eligible': False, 'score': 60, 'reasons': [], 'gaps': []}


def draft(text, ids=('a',), **changes):
    return {'text': text, 'jd_focus': '开发接口', 'evidence_ids': list(ids), **changes}


def claim(text, ident, quote=None):
    source = next(b for b in PROFILE['blocks'] if b['id'] == ident)
    return {'text': text, 'evidence_id': ident,
            'source_quote': source['text'] if quote is None else quote}


class EvidenceTests(unittest.TestCase):
    def generate(self, response):
        self.prompts = []
        def model(prompt):
            self.prompts.append(prompt)
            return copy.deepcopy(response)
        with tempfile.TemporaryDirectory() as root:
            return Pipeline(root, model=model).greeting(JOB, copy.deepcopy(PROFILE), FIT)

    def test_unreferenced_project_cannot_supply_tech_word(self):
        with self.assertRaises(GreetingRejected):
            self.generate(draft('您好，我在项目A使用 Python 和 SQLite，方便发您简历吗？'))
        self.assertEqual(len(self.prompts), 2)

    def test_unreferenced_project_cannot_supply_number(self):
        with self.assertRaises(GreetingRejected):
            self.generate(draft('您好，我在项目A用 Python 完成 9 项接口，方便发您简历吗？'))

    def test_listing_every_id_does_not_replace_claim_mapping(self):
        with self.assertRaises(GreetingRejected):
            self.generate(draft('您好，我在项目A使用 Python 和 SQLite，方便发您简历吗？', ('a', 'b')))

    def test_claim_validation_does_not_pool_two_projects(self):
        body = '我在项目A使用 Python 和 SQLite'
        second = '在项目B用 SQLite 保存数据'
        with self.assertRaises(GreetingRejected):
            self.generate(draft('您好，' + body + '，' + second + '，方便发您简历吗？', ('a', 'b'),
                                evidence_claims=[claim(body, 'a'), claim(second, 'b')]))

    def test_project_label_must_match_claim_source(self):
        body = '我在项目A使用 SQLite'
        with self.assertRaises(GreetingRejected):
            self.generate(draft('您好，' + body + '，方便发您简历吗？', ('b',),
                                evidence_claims=[claim(body, 'b')]))

    def test_source_quote_must_exist_in_referenced_block(self):
        body = '我在项目A用 Python 开发接口'
        with self.assertRaises(GreetingRejected):
            self.generate(draft('您好，' + body + '，方便发您简历吗？',
                                evidence_claims=[claim(body, 'a', '项目A：使用 SQLite 开发接口。')]))

    def test_quoted_fragment_cannot_borrow_from_rest_of_block(self):
        body = '我用 Python 完成 2 项接口'
        with self.assertRaises(GreetingRejected):
            self.generate(draft('您好，' + body + '，方便发您简历吗？',
                                evidence_claims=[claim(body, 'a', '使用 Python 开发接口')]))

    def test_unmapped_technical_statement_is_rejected(self):
        body = '我用 Python 开发接口'
        with self.assertRaises(GreetingRejected):
            self.generate(draft('您好，' + body + '，也用 SQLite 存数据，方便发您简历吗？', ('a', 'b'),
                                evidence_claims=[claim(body, 'a')]))

    def test_misleading_second_project_name_is_rejected(self):
        body = '我在项目A使用 Python'
        with self.assertRaises(GreetingRejected):
            self.generate(draft('您好，' + body + '，项目B也用过，方便发您简历吗？', ('a',),
                                evidence_claims=[claim(body, 'a')]))

    def test_separate_claims_remain_bound_to_their_sources(self):
        first, second = '我在项目A用 Python 开发接口', '在项目B用 SQLite 保存数据'
        mapping = [claim(first, 'a'), claim(second, 'b')]
        result = self.generate(draft('您好，' + first + '，' + second + '，方便发您简历吗？',
                                     ('a', 'b'), evidence_claims=mapping))
        self.assertEqual(result['analysis']['evidence_claims'], mapping)
        self.assertEqual(len(self.prompts), 1)

    def test_single_source_legacy_draft_is_still_accepted(self):
        result = self.generate(draft('您好，我在项目A用 Python 开发 2 项接口，方便发您简历吗？'))
        self.assertEqual(result['analysis']['evidence_ids'], ['a'])

    @patch('assistant.pipeline.time.sleep')
    def test_local_multi_source_fallback_keeps_practices_separate(self, sleep):
        profile = copy.deepcopy(PROFILE)
        profile['blocks'] = [
            {'id': 'a', 'section': '项目A', 'text': '项目A：有 Python 后端开发实践。'},
            {'id': 'b', 'section': '项目B', 'text': '项目B：用 FastAPI 做过异步接口开发实践。'}]
        item = {'title': '后端实习', 'jd': '参与 Python 后端开发和 FastAPI 异步接口。'}
        singles = {d['text'] for d in grounded_greetings(item, profile['blocks'])
                   if len(d['evidence_ids']) == 1}
        self.assertEqual(len(singles), 2)
        def unavailable(prompt):
            raise ModelUnavailable('模拟模型故障')
        with tempfile.TemporaryDirectory() as root:
            result = Pipeline(root, model=unavailable).greeting(
                item, profile, {**FIT, 'eligible': True}, is_used=singles.__contains__)
        self.assertEqual(result['analysis']['greeting_source'], 'local_evidence')
        self.assertEqual(set(result['analysis']['evidence_ids']), {'a', 'b'})
        for unit in result['analysis']['evidence_claims']:
            expected = next(b['text'] for b in profile['blocks'] if b['id'] == unit['evidence_id'])
            self.assertEqual(unit['source_quote'], expected)

    def test_resume_edit_cannot_move_a_tech_word_to_another_project(self):
        accepted, dropped = guard_changes(PROFILE['blocks'], [{
            'block_id': 'a', 'revised': '项目A：使用 Python、SQLite 开发 2 项接口。',
            'basis': '强调接口开发'
        }], PROFILE['facts'])
        self.assertFalse(accepted)
        self.assertIn('依据', dropped[0]['reason'])


if __name__ == '__main__':
    unittest.main()

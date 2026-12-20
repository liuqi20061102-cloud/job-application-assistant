import concurrent.futures
import tempfile
import unittest
from unittest.mock import patch

from assistant.targeting import assess, preferences
from assistant.pipeline import DEMO_PROFILE, Pipeline, GreetingRejected, ModelUnavailable
from assistant.store import Store, Conflict
from assistant.server import Application


CONFIG={'enabled':True,'nationwide':True,'daily_limit':150,'related_limit':15}


def candidate(title='Python开发实习生', **updates):
    return {'title':title,'jd':'接受本科在校生实习，使用Python和FastAPI开发接口，处理SQL数据及React应用，有实际项目实践优先。',**updates}


class MatchingTests(unittest.TestCase):
    @patch('assistant.pipeline.time.sleep')
    def test_local_greeting_requires_two_failures_for_this_job(self,sleep):
        item=candidate(company='测试公司')
        profile={**DEMO_PROFILE,'blocks':[*DEMO_PROFILE['blocks'],
            {'id':'practice','section':'技术栈','text':'使用 Python 和 FastAPI，具备后端异步接口开发实践。'}]}
        fit=assess(item,profile,CONFIG)
        calls=[]
        def unavailable(prompt):
            calls.append(prompt)
            raise ModelUnavailable('模型连接失败')
        with tempfile.TemporaryDirectory() as root:
            pipeline=Pipeline(root,model=unavailable)
            first=pipeline.greeting(item,profile,assessment=fit)
            self.assertEqual(first['analysis']['greeting_source'],'local_evidence')
            self.assertEqual(first['analysis']['evidence_ids'],['practice'])
            self.assertIn('FastAPI 做过异步接口',first['greeting'])
            self.assertEqual(len(calls),2)
            other={**item,'jd':item['jd']+'参与 Python 后端开发。'}
            second=pipeline.greeting(other,profile,assessment=fit,is_used=lambda text:text==first['greeting'])
            self.assertNotEqual(first['greeting'],second['greeting'])
            self.assertEqual(len(calls),4,'即使上一岗位模型失败，下一岗位仍先调用模型')
            self.assertIn('Python 后端',second['analysis']['jd_focus'])
            with self.assertRaisesRegex(ModelUnavailable,'待重试'):
                pipeline.greeting(item,DEMO_PROFILE,assessment=fit)

    def test_internship_banner_checks_days_and_months_against_availability(self):
        item=candidate(meta={'requirements':'石家庄\n５天/周 ８个月\n大专'})
        fit=assess(item,DEMO_PROFILE,{**CONFIG,'weekly_days':5,'internship_months':6})
        self.assertFalse(fit['eligible'])
        self.assertEqual(fit['blocked'],['实习月数少于岗位要求 8'])
        fit=assess(item,DEMO_PROFILE,{**CONFIG,'weekly_days':4,'internship_months':8})
        self.assertEqual(fit['blocked'],['每周到岗天数少于岗位要求 5'])
        fit=assess(item,DEMO_PROFILE,{**CONFIG,'weekly_days':5,'internship_months':8})
        self.assertTrue(fit['eligible'])

    def test_unfounded_greeting_is_rewritten_once_then_rejected_if_still_invalid(self):
        item=candidate(); fit=assess(item,DEMO_PROFILE,CONFIG)
        bad={'text':'您好，我精通 Kubernetes 集群运维，方便发您简历吗？','evidence_ids':['skills']}
        good={'text':'您好，我用 Python 和 FastAPI 开发接口，方便发您简历吗？','jd_focus':'开发接口','evidence_ids':['skills']}
        with tempfile.TemporaryDirectory() as root:
            attempts=iter([bad,good])
            result=Pipeline(root,model=lambda _: next(attempts)).greeting(item,DEMO_PROFILE,assessment=fit)
            self.assertEqual(result['greeting'],good['text'])
            attempts=iter([bad,bad])
            with self.assertRaisesRegex(GreetingRejected,'资料中未找到的术语（Kubernetes）'):
                Pipeline(root,model=lambda _: next(attempts)).greeting(item,DEMO_PROFILE,assessment=fit)

    def test_greeting_token_normalization_and_distinct_rejection_reasons(self):
        item=candidate(); fit=assess(item,DEMO_PROFILE,CONFIG)
        with tempfile.TemporaryDirectory() as root:
            draft='您好，我用 python/FASTAPI 开发接口，希望协助提高可用性。方便发您简历吗？'
            pipeline=Pipeline(root,model=lambda _: {'text':draft,'jd_focus':'开发接口','evidence_ids':['skills']})
            self.assertEqual(pipeline.greeting(item,DEMO_PROFILE,assessment=fit)['greeting'],draft)
            draft='您好，我用 Python 主导过生产级接口开发。方便发您简历吗？'
            with self.assertRaisesRegex(GreetingRejected,'需核对的能力表述（主导、生产级）'):
                pipeline.greeting(item,DEMO_PROFILE,assessment=fit)
    def test_legacy_draft_is_regenerated_with_a_distinct_grounded_greeting(self):
        duplicate='您好，我用Python开发接口，方便发您简历吗？'
        responses=iter([duplicate,'您好，我用FastAPI开发接口，也做过SQLite文档检索，方便发您简历吗？'])
        with tempfile.TemporaryDirectory() as root:
            app=Application(root,model=lambda _: {'text':next(responses),'jd_focus':'开发接口','evidence_ids':['skills']})
            self.addCleanup(app.store.db.close)
            app.store.save_setting('profile',DEMO_PROFILE)
            app.store.save_setting('targeting',CONFIG)
            for index,text in enumerate(('您好，可立即到岗，方便发您简历吗？',duplicate)):
                record=app.store.upsert({'job_id':str(index),'hr_id':'hr-'+str(index),'company':'测试公司',
                    'url':f'https://www.zhipin.com/job_detail/{index}.html',**candidate()})
                app.store.update(record['id'],status='待沟通',greeting=text)
                action=app.store.action(record['id'],'greeting',{'text':text,'job_id':str(index),'hr_id':'hr-'+str(index)})
                if index==0: first_id,action_id=record['id'],action['id']
            result=app.generate_greeting(first_id)
            self.assertEqual(result['action']['id'],action_id)
            self.assertEqual(result['action']['state'],'pending')
            self.assertIn('SQLite文档检索',result['action']['payload']['text'])
            self.assertEqual(result['job']['greeting'],result['action']['payload']['text'])

    def test_local_filtering_needs_only_one_greeting_model_call(self):
        item=candidate();calls=[]
        def model(prompt):
            calls.append(prompt)
            return {'text':'您好，我用Python和FastAPI开发接口，方便发您简历吗？','jd_focus':'开发接口','evidence_ids':['skills']}
        with tempfile.TemporaryDirectory() as root:
            result=Pipeline(root,model=model).greeting(item,DEMO_PROFILE,assessment=assess(item,DEMO_PROFILE,CONFIG))
        self.assertEqual(len(calls),1);self.assertIn(item['jd'],calls[0]);self.assertIn('FastAPI',result['greeting'])
        self.assertEqual(result['analysis']['jd_focus'],['开发接口'])

    def test_generic_draft_is_retried_with_a_task_from_the_current_jd(self):
        item=candidate(jd='参与 Python 后端开发，主要负责异常输入测试和接口文档，面向本科在读学生开放。')
        fit=assess(item,DEMO_PROFILE,CONFIG)
        drafts=iter([
            {'text':'您好，我用 Python 开发接口，方便发您简历吗？','jd_focus':'开发接口','evidence_ids':['skills']},
            {'text':'看到岗位重视异常输入测试，我用 Python 开发过接口，也写过异常输入测试。期待进一步交流。',
             'jd_focus':'异常输入测试','evidence_ids':['skills','project'],
             'evidence_claims':[
                 {'text':'我用 Python 开发过接口','evidence_id':'skills','source_quote':DEMO_PROFILE['blocks'][1]['text']},
                 {'text':'也写过异常输入测试','evidence_id':'project','source_quote':DEMO_PROFILE['blocks'][2]['text']}]},
        ])
        with tempfile.TemporaryDirectory() as root:
            result=Pipeline(root,model=lambda _:next(drafts)).greeting(item,DEMO_PROFILE,fit)
        self.assertEqual(result['analysis']['greeting_source'],'model')
        self.assertEqual(result['analysis']['jd_focus'],['异常输入测试'])
        self.assertTrue(result['greeting'].endswith('期待进一步交流。'))

    def test_greeting_requires_a_real_next_step(self):
        item=candidate()
        fit=assess(item,DEMO_PROFILE,CONFIG)
        draft={'text':'您好，我用 Python 和 FastAPI 开发接口。','jd_focus':'开发接口','evidence_ids':['skills']}
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(GreetingRejected,'缺少便于 HR 回复的下一步'):
                Pipeline(root,model=lambda _:draft).greeting(item,DEMO_PROFILE,fit)
            draft['text']+='如果合适，我可以把简历发给您。'
            result=Pipeline(root,model=lambda _:draft).greeting(item,DEMO_PROFILE,fit)
            self.assertEqual(result['greeting'],draft['text'])

    def test_greeting_allows_natural_paraphrase_and_jd_skill_as_interest(self):
        item=candidate(jd=candidate()['jd']+'参与容器化上线与 Kubernetes 部署。')
        fit=assess(item,DEMO_PROFILE,CONFIG)
        draft=('您好，我用 Python 和 FastAPI 做过接口和异常输入测试，也做过本地数据管理。'
               '希望参与 Kubernetes 部署，愿意把后端开发经验用到容器交付中，方便发您简历吗？')
        calls=[]
        def model(prompt):
            calls.append(prompt)
            return {'text':draft,'jd_focus':'容器化上线','evidence_ids':['skills','project'],
                    'evidence_claims':[
                        {'text':'我用 Python 和 FastAPI 做过接口','evidence_id':'skills',
                         'source_quote':DEMO_PROFILE['blocks'][1]['text']},
                        {'text':'和异常输入测试','evidence_id':'project',
                         'source_quote':DEMO_PROFILE['blocks'][2]['text']},
                        {'text':'也做过本地数据管理','evidence_id':'skills',
                         'source_quote':DEMO_PROFILE['blocks'][1]['text']}]}
        self.assertGreater(len(draft),80)
        with tempfile.TemporaryDirectory() as root:
            pipeline=Pipeline(root,model=model)
            self.assertEqual(pipeline.greeting(item,DEMO_PROFILE,fit)['greeting'],draft)
            self.assertEqual(len(calls),1)
            draft=draft.replace('愿意把后端开发经验用到容器交付中','熟悉 Kubernetes 运维')
            with self.assertRaisesRegex(GreetingRejected,'资料中未找到的术语（Kubernetes）'):
                pipeline.greeting(item,DEMO_PROFILE,fit)
            draft='您好，我做过 Python 接口，想学习 Docker 部署，方便发您简历吗？'
            with self.assertRaisesRegex(GreetingRejected,'资料中未找到的术语（Docker）'):
                pipeline.greeting(item,DEMO_PROFILE,fit)

    def test_python_ai_and_remote_priority(self):
        basic=assess(candidate(),DEMO_PROFILE,CONFIG)
        self.assertTrue(basic['eligible']);self.assertEqual(basic['category'],'Python')
        remote=assess(candidate(jd=candidate()['jd']+'支持远程办公。'),DEMO_PROFILE,CONFIG)
        self.assertGreater(remote['priority'],basic['priority'])
        ai=assess(candidate('AI应用开发实习生'),DEMO_PROFILE,CONFIG)
        self.assertTrue(ai['eligible']);self.assertEqual(ai['category'],'AI应用')
        self.assertFalse(assess(candidate(jd=candidate()['jd']+'不支持远程办公。'),DEMO_PROFILE,CONFIG)['remote'])
    def test_wrong_role_and_hard_requirements(self):
        for item in [candidate('Java开发'),candidate('Python编程老师'),candidate('高级Python开发'),
                     candidate(jd=candidate()['jd']+'要求3年以上开发经验。'),candidate(meta={'requirements':'3-5年 本科'}),
                     candidate(jd=candidate()['jd']+'硕士及以上学历。')]:
            with self.subTest(item=item):self.assertFalse(assess(item,DEMO_PROFILE,CONFIG)['eligible'])
    def test_unknowns_are_not_invented(self):
        result=assess(candidate(jd=candidate()['jd']+'一周可\n全职工作4天，实习至少3个月。'),DEMO_PROFILE,CONFIG)
        self.assertFalse(result['eligible']);self.assertEqual(len(result['gaps']),2)
        config={**CONFIG,'weekly_days':4,'internship_months':3}
        self.assertTrue(assess(candidate(jd=candidate()['jd']+'每周至少4天，实习至少3个月。'),DEMO_PROFILE,config)['eligible'])
        cohort=assess(candidate(jd=candidate()['jd']+'面向2027届校招。'),DEMO_PROFILE,CONFIG)
        self.assertFalse(cohort['eligible']);self.assertTrue(any('届别' in g for g in cohort['gaps']))

    def test_experience_unlimited_can_be_contacted_if_other_requirements_pass(self):
        jd='使用 Python、FastAPI 开发 SQL 接口，维护测试与文档。'
        for item in [
            candidate('Python开发',jd=jd+'经验不限。'),
            candidate('Python开发',jd=jd,meta={'requirements':'经验不限 · 本科'}),
            candidate('Python开发',jd=jd+'不限工作经验。'),
        ]:
            fit=assess(item,DEMO_PROFILE,CONFIG)
            self.assertTrue(fit['eligible'])
            self.assertIn('经验不限，可沟通确认是否接受在读实习',fit['reasons'])
        for restriction in ['不接受实习生。','仅招全职员工。','要求3年以上开发经验。']:
            with self.subTest(restriction=restriction):
                fit=assess(candidate('Python开发',jd=jd+'经验不限。'+restriction),DEMO_PROFILE,CONFIG)
                self.assertFalse(fit['eligible'])
                self.assertTrue(fit['blocked'])
        self.assertFalse(assess(candidate('Python开发',jd=jd+'经验不限。'),DEMO_PROFILE,{**CONFIG,'min_score':95})['eligible'])
        self.assertTrue(assess(candidate(jd=candidate()['jd']+'仅招全职实习生。'),DEMO_PROFILE,CONFIG)['eligible'])
    def test_location_uses_location_not_company_intro(self):
        config={**CONFIG,'nationwide':False,'cities':['合肥']}
        item=candidate(jd=candidate()['jd']+'公司在合肥和北京设有分部。',meta={'location':'北京'})
        self.assertFalse(assess(item,DEMO_PROFILE,config)['eligible'])
        self.assertFalse(assess(candidate(),DEMO_PROFILE,config)['eligible'])
    def test_invalid_preferences(self):
        for invalid in [{'daily_limit':151},{'daily_limit':True},{'enabled':True},{'cities':'全国'},{'related_limit':16}]:
            with self.assertRaises(ValueError):preferences(invalid)


class DailyLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(self.temp.name)
        self.store.save_setting('paused',False);self.store.save_setting('profile',DEMO_PROFILE)
    def tearDown(self):self.store.db.close();self.temp.cleanup()
    def action(self,index=0,kind='greeting',hr=None,**changes):
        job=self.store.upsert({'job_id':str(index),'hr_id':hr or 'hr-'+str(index),'company':'测试公司',
            'url':'https://www.zhipin.com/job_detail/'+str(index)+'.html',**candidate(),**changes})
        self.store.update(job['id'],status='待沟通')
        return self.store.action(job['id'],kind,{'text':'测试招呼'})
    def test_concurrent_limit_and_distinct_resume_counter(self):
        self.store.save_setting('targeting',{'daily_limit':2,'related_limit':0})
        actions=[self.action(i) for i in range(8)]
        def claim(a):
            try:self.store.claim(a['id']);return True
            except Conflict:return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:self.assertEqual(sum(pool.map(claim,actions)),2)
        self.store.claim(self.action(99,kind='resume')['id'])
        usage=self.store.daily_usage();self.assertEqual(usage['greeting']['reserved'],2);self.assertEqual(usage['resume']['reserved'],1)
    def test_unknown_result_counts_until_manual_resolution(self):
        self.store.save_setting('targeting',{'daily_limit':1,'related_limit':0})
        first=self.action();self.store.claim(first['id']);self.store.receipt(first['id'],'uncertain','未能核对网页结果')
        with self.assertRaises(Conflict):self.store.claim(self.action(1)['id'])
        self.assertEqual(self.store.daily_usage()['greeting']['uncertain'],1)
        self.store.resolve(first['id'],False)
        self.store.claim(first['id']);self.store.receipt(first['id'],'confirmed','网页新增招呼语')
        self.assertEqual(self.store.daily_usage()['greeting']['confirmed'],1)
    def test_day_rollover_and_restart_preserve_reservations(self):
        self.store.save_setting('targeting',{'daily_limit':1,'related_limit':0})
        with patch('assistant.store.local_day',return_value='2026-10-29'):self.store.claim(self.action()['id'])
        self.store.db.close();self.store=Store(self.temp.name);self.store.save_setting('paused',False)
        self.assertEqual(self.store.daily_usage('2026-10-29')['greeting']['reserved'],1)
        with patch('assistant.store.local_day',return_value='2026-10-30'):self.store.claim(self.action(1)['id'])
        self.assertEqual(self.store.daily_usage('2026-10-30')['greeting']['reserved'],1)
    def test_duplicate_job_different_hr_and_unbound(self):
        first=self.action();self.store.claim(first['id'])
        with self.assertRaises(Conflict):self.store.claim(self.action(hr='another-hr')['id'])
        with self.assertRaises(Conflict):self.store.claim(self.action(1,hr='unbound:1')['id'])
        self.assertEqual(self.store.daily_usage()['greeting']['reserved'],1)
    def test_matching_and_related_limit_enforced_at_claim(self):
        self.store.save_setting('targeting',{**CONFIG,'related_limit':1})
        with self.assertRaises(Conflict):self.store.claim(self.action(title='Java开发')['id'])
        self.store.claim(self.action(1,title='后端开发实习生')['id'])
        with self.assertRaises(Conflict):self.store.claim(self.action(2,title='后端开发实习生')['id'])
        self.store.claim(self.action(3)['id'])

    def test_full_day_of_150_distinct_confirmed_greetings(self):
        self.store.save_setting('targeting',CONFIG)
        day='2026-11-03'
        with patch('assistant.store.local_day',return_value=day):
            for index in range(150):
                title='后端开发实习生' if index<15 else 'Python 开发实习生'
                action=self.action(index,title=title)
                self.store.claim(action['id'])
                self.store.receipt(action['id'],'confirmed',f'隔离测试送达回执 {index}')
            with self.assertRaisesRegex(Conflict,'今日首次沟通已达到设置上限'):
                self.store.claim(self.action(150)['id'])
            resume=self.action(0,kind='resume',title='后端开发实习生')
            self.store.claim(resume['id'])
            self.store.receipt(resume['id'],'confirmed','隔离测试附件回执')
            usage=self.store.daily_usage()
            self.assertEqual((usage['greeting']['confirmed'],usage['greeting']['related'],usage['resume']['confirmed']),(150,15,1))
        self.store.db.close();self.store=Store(self.temp.name)
        self.assertEqual(self.store.daily_usage(day)['greeting']['confirmed'],150)
        with patch('assistant.store.local_day',return_value='2026-11-04'):
            self.store.claim(self.action(150)['id'])
            self.assertEqual(self.store.daily_usage()['greeting']['reserved'],1)

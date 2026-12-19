import concurrent.futures
import hashlib
import io
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from pathlib import Path
from http.server import ThreadingHTTPServer

from assistant.store import Store,Conflict
from assistant.pipeline import classify_reply,guard_changes,DEMO_PROFILE,Pipeline,validate_profile,model_material,Model,ModelUnavailable,GreetingRejected
from assistant.server import Application,make_handler


def job(**change):
    return {'job_id':'job-a','hr_id':'hr-a','company':'虚构公司','title':'Python 实习',
        'url':'https://www.zhipin.com/job_detail/job-a.html',
        'jd':'招聘 Python 开发实习生，使用 FastAPI 开发接口，参与文档检索和异常输入测试，使用 SQLite 管理本地数据。',**change}


class ModelTests(unittest.TestCase):
    def test_retry_only_generation_on_transient_disconnect(self):
        valid=b'{"choices":[{"message":{"content":"{\\"ok\\":true}"}}]}'
        with patch.dict('os.environ',{'QWEN_API_KEY':'test-key'}),patch('assistant.pipeline.time.sleep'):
            with patch('urllib.request.urlopen',side_effect=[ConnectionResetError(),io.BytesIO(valid)]) as request:
                self.assertEqual(Model()('JSON'),{'ok':True})
                self.assertEqual(request.call_count,2)
            with patch('urllib.request.urlopen',side_effect=ConnectionResetError) as request:
                with self.assertRaisesRegex(ModelUnavailable,'生成已重试一次'):
                    Model()('JSON')
                self.assertEqual(request.call_count,2)
            auth=urllib.error.HTTPError('https://example.invalid',401,'unauthorized',{},None)
            with patch('urllib.request.urlopen',side_effect=auth) as request:
                with self.assertRaisesRegex(ValueError,'HTTP 401'):
                    Model()('JSON')
                self.assertEqual(request.call_count,1)

    def test_null_model_content_retries_draft_and_then_skips_only_job(self):
        invalid=b'{"choices":[{"message":{"content":null}}]}'
        result={'text':'您好，我用 Python、FastAPI 开发接口，方便发您简历吗？','jd_focus':'开发接口','evidence_ids':['skills']}
        valid=json.dumps({'choices':[{'message':{'content':json.dumps(result)}}]}).encode()
        fit={'score':85,'reasons':[],'gaps':[]}
        with tempfile.TemporaryDirectory() as root,patch.dict('os.environ',{'QWEN_API_KEY':'test-key'}):
            pipeline=Pipeline(root)
            with patch('urllib.request.urlopen',side_effect=[io.BytesIO(invalid),io.BytesIO(valid)]) as request:
                self.assertEqual(pipeline.greeting(job(),DEMO_PROFILE,fit)['greeting'],result['text'])
                self.assertEqual(request.call_count,2)
            with patch('urllib.request.urlopen',side_effect=lambda *a,**k:io.BytesIO(invalid)) as request:
                with self.assertRaisesRegex(GreetingRejected,'模型没有返回有效 JSON'):
                    pipeline.greeting(job(),DEMO_PROFILE,fit)
                self.assertEqual(request.call_count,2)

    def test_qwen38_bounded_json_mode(self):
        for model,enabled in [('qwen3.8-flash',True),('other-model',False)]:
            with self.subTest(model=model),patch.dict('os.environ',{'QWEN_API_KEY':'test-key','OPENAI_MODEL':model,'OPENAI_BASE_URL':'https://example.invalid/v1'}):
                def respond(request,timeout):
                    payload=json.loads(request.data)
                    if enabled:
                        self.assertIs(payload['enable_thinking'],False)
                        self.assertEqual(payload['max_tokens'],4096)
                        self.assertEqual(payload['response_format'],{'type':'json_object'})
                    else:self.assertNotIn('enable_thinking',payload)
                    return io.BytesIO(json.dumps({'choices':[{'message':{'content':'{"ok":true}'}}]}).encode())
                with patch('urllib.request.urlopen',side_effect=respond):self.assertEqual(Model()('JSON'),{'ok':True})


class StoreTests(unittest.TestCase):
    def test_bind_preview_preserves_record_and_rejects_different_recruiter(self):
        data=job(job_id='job-b',hr_id='unbound:job-b')
        preview=self.store.upsert(data)
        self.store.update(preview['id'],status='待沟通',greeting='你好')
        pending=self.store.action(preview['id'],'greeting',{'text':'你好'})
        bound=self.store.bind_conversation('job-b','hr-b')
        self.assertEqual(bound['id'],preview['id'])
        self.assertEqual(bound['greeting'],'你好')
        self.assertEqual(self.store.upsert(data)['id'],bound['id'])
        self.assertEqual(self.store.upsert({**data,'hr_id':'hr-b'})['id'],bound['id'])
        self.assertEqual(self.store.bind_conversation('job-b','hr-b')['id'],bound['id'])
        with self.assertRaises(Conflict):self.store.bind_conversation('job-b','hr-other')
        self.assertEqual(self.store.claim(pending['id'])['payload']['hr_id'],'hr-b')

    def test_unbound_recruiter_is_preview_only(self):
        record=self.store.upsert(job(hr_id='unbound:job-a'))
        self.store.update(record['id'],status='待沟通')
        action=self.store.action(record['id'],'greeting',{'text':'测试'})
        with self.assertRaises(Conflict):self.store.claim(action['id'])
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(self.temp.name)
        self.record=self.store.upsert(job());self.store.update(self.record['id'],status='待沟通');self.store.save_setting('paused',False)
    def tearDown(self):self.store.db.close();self.temp.cleanup()
    def test_stable_job_hr_identity(self):
        self.assertEqual(self.record['id'],self.store.upsert(job())['id'])
        self.assertNotEqual(self.record['id'],self.store.upsert(job(job_id='job-b'))['id'])
        self.assertNotEqual(self.record['id'],self.store.upsert(job(hr_id='hr-b'))['id'])
        with self.assertRaises(Conflict):self.store.upsert(job(jd=job()['jd']+'岗位要求已改变。'))

    def test_rotating_boss_watermark_does_not_change_existing_job(self):
        base='岗位职责：参与 Python API 开发。工作地点：[郑州]。每周至少 4 天，连续实习 6 个月。'
        first=job(job_id='watermark',jd='boss'+base.replace('工作地点','工作地来自BOSS直聘点'))
        saved=self.store.upsert(first)
        refreshed=job(job_id='watermark',jd=base.replace('参与','kanzhun参与').replace('郑州','直聘郑州'))
        self.assertEqual(self.store.upsert(refreshed)['id'],saved['id'])
        self.assertEqual(self.store.get(saved['id'])['jd'],first['jd'])
        with self.assertRaises(Conflict):self.store.upsert({**refreshed,'jd':refreshed['jd'].replace('4 天','6 天')})
    def test_concurrent_claim_only_once(self):
        action=self.store.action(self.record['id'],'greeting',{'text':'您好'})
        def take(_):
            try:self.store.claim(action['id']);return True
            except Conflict:return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(take,range(16))),1)
    def test_crash_becomes_uncertain_and_manual_resolution(self):
        action=self.store.action(self.record['id'],'greeting',{})
        self.store.claim(action['id']);self.store.db.close();self.store=Store(self.temp.name)
        self.assertEqual(self.store.get(self.record['id'])['status'],'待核对')
        self.assertEqual(self.store.actions(self.record['id'])[0]['state'],'uncertain')
        self.store.resolve(action['id'],False)
        self.assertEqual(self.store.claim(action['id'])['state'],'claimed')
    def test_pause_and_human_stop_claim(self):
        action=self.store.action(self.record['id'],'greeting',{})
        self.store.save_setting('paused',True)
        with self.assertRaises(Conflict):self.store.claim(action['id'])
        self.store.save_setting('paused',False);self.store.update(self.record['id'],status='需你处理')
        with self.assertRaises(Conflict):self.store.claim(action['id'])
    def test_receipt_not_click_alone(self):
        action=self.store.action(self.record['id'],'greeting',{})
        self.store.claim(action['id'])
        self.store.receipt(action['id'],'uncertain','网页超时')
        self.assertEqual(self.store.get(self.record['id'])['status'],'待核对')
        with self.assertRaises(Conflict):self.store.claim(action['id'])
        self.store.resolve(action['id'],True)
        self.assertEqual(self.store.get(self.record['id'])['status'],'已打招呼')

    def test_legacy_start_date_draft_is_blocked_before_claim(self):
        action=self.store.action(self.record['id'],'greeting',{'text':'您好，可随时到岗。'})
        with self.assertRaisesRegex(Conflict,'未确认的到岗日期'):
            self.store.claim(action['id'])
        self.assertEqual(self.store.daily_usage()['greeting']['reserved'],0)

    def test_manual_resume_confirms_exact_filename_once(self):
        self.store.update(self.record['id'],status='简历已准备')
        action=self.store.action(self.record['id'],'resume',{'filename':'岗位版.pdf'})
        with self.assertRaises(Conflict):self.store.confirm_manual_resume(action['id'],'其他简历.pdf')
        self.assertEqual(self.store.daily_usage()['resume']['confirmed'],0)
        self.store.confirm_manual_resume(action['id'],'岗位版.pdf')
        self.assertEqual(self.store.get(self.record['id'])['status'],'已发简历')
        self.assertEqual(self.store.daily_usage()['resume']['confirmed'],1)
        self.assertEqual(self.store.daily_usage()['greeting']['confirmed'],0)
        with self.assertRaises(Conflict):self.store.confirm_manual_resume(action['id'],'岗位版.pdf')

    def test_late_receipt_does_not_overwrite_human_handoff(self):
        action=self.store.action(self.record['id'],'greeting',{})
        self.store.claim(action['id']);self.store.update(self.record['id'],status='需你处理',note='面试邀约')
        self.store.receipt(action['id'],'confirmed','新增本人消息')
        self.assertEqual(self.store.get(self.record['id'])['status'],'需你处理')


class PipelineTests(unittest.TestCase):
    def test_model_material_excludes_contacts_and_local_paths(self):
        profile={**DEMO_PROFILE,'contact':'13800000000 private@example.invalid',
                 'facts':'做过 Python 接口。电话：13800000000，邮箱：private@example.invalid。',
                 'provenance':{'resume_file':'private/local/path.docx'}}
        value=json.dumps(model_material(profile),ensure_ascii=False)
        self.assertNotIn('13800000000',value)
        self.assertNotIn('private@example.invalid',value)
        self.assertNotIn('private/local/path.docx',value)
        self.assertIn('Python',value)
    def test_personal_metadata_survives_validation_and_snapshot(self):
        source={'id':'tutorial','title':'项目来源','url':'https://github.com/example/tutorial',
                'personal_scope':'仅作为公开技术背景，不证明个人原创','block_ids':['project']}
        profile={**DEMO_PROFILE,'identity':{'graduation_year':None},'preferences':{'cities':[]},
                 'project_sources':[source],'boundaries':['不虚构任职'],'provenance':{'resume_sha256':'test'}}
        cleaned=validate_profile(profile)
        self.assertIsNone(cleaned['identity']['graduation_year'])
        self.assertEqual(cleaned['project_sources'][0]['personal_scope'],source['personal_scope'])
        with tempfile.TemporaryDirectory() as root:
            app=Application(root,demo=True);app.store.save_setting('profile',cleaned)
            ident=app.store.upsert(job())['id'];snapshot=app.snapshot(ident)
            self.assertEqual(snapshot['project_sources'][0]['block_ids'],['project'])
            self.assertEqual(snapshot['boundaries'],['不虚构任职']);app.store.db.close()

    def test_project_source_cannot_reference_unknown_block(self):
        with self.assertRaises(ValueError):validate_profile({**DEMO_PROFILE,'project_sources':[
            {'id':'s','title':'来源','url':'https://github.com/example/source','personal_scope':'仅背景','block_ids':['not-real']}]})

    def test_real_pipeline_with_fake_model(self):
        responses=iter([
            {'title':'Python 实习','hard_requirements':['FastAPI'],'nice_to_have':[],'keywords':['Python'],'one_line':'开发接口'},
            {'items':[{'requirement':'FastAPI','evidence':'skills 段落','strength':'强'}],'strongest':['接口实践']},
            {'text':'接口开发实践'*20+'方便发您简历吗？','evidence_ids':['skills']},
            {'text':'您好，我用 Python、FastAPI 开发接口，方便发您简历吗？','jd_focus':'开发接口','evidence_ids':['skills']},
            {'changes':[{'block_id':'skills','revised':'后端：'+('使用 Python、FastAPI、SQLite 开发接口。'*12),'basis':'强调接口开发'}],'missing':[]},
            {'changes':[{'block_id':'skills','revised':'后端：使用 Python、FastAPI、SQLite 开发接口与本地数据管理。','basis':'JD 要求接口开发；skills 有真实实践'}],'missing':[]},
        ])
        prompts=[]
        def respond(prompt):
            prompts.append(prompt)
            return next(responses)
        with tempfile.TemporaryDirectory() as root:
            p=Pipeline(root,model=respond)
            j={**job(),'id':'real-mode-fake-model'}
            greeting=p.greeting(j,DEMO_PROFILE)
            self.assertIn('FastAPI',greeting['greeting'])
            self.assertEqual(len(prompts),4)
            self.assertIn('上次输出未通过检查',prompts[-1])
            result=p.resume({**j,'analysis':greeting['analysis']},DEMO_PROFILE)
            self.assertEqual(len(result['accepted']),1)
            self.assertIn('本人动作',prompts[-2])
            self.assertIn('超过原段落宽度',prompts[-1])
    def test_declined_resume_cannot_be_claimed(self):
        with tempfile.TemporaryDirectory() as root:
            app=Application(root,demo=True);j=app.store.upsert(job());ident=j['id']
            app.reply(ident,'req1','请发一份简历')
            app.reply(ident,'req2','暂时不用发了')
            action=next(a for a in app.store.actions(ident) if a['kind']=='resume')
            app.store.save_setting('paused',False)
            with self.assertRaises(Conflict):app.store.claim(action['id'])
            app.store.db.close()
    def test_intent_negation_and_context(self):
        for text in ['已收到你的简历','你好']:
            self.assertEqual(classify_reply(text),'ordinary',text)
        for text in ['不需要发简历','不用发简历','别发简历了']:
            self.assertEqual(classify_reply(text),'cancel',text)
        self.assertEqual(classify_reply('可以'),'human')
        self.assertEqual(classify_reply('如果合适我再让你发简历'),'human')
        self.assertEqual(classify_reply('请发一份简历，明天下午能面试吗？'),'human')
        self.assertEqual(classify_reply('请发一份简历'),'resume')
        self.assertEqual(classify_reply('简历发我看看'),'resume')
        self.assertEqual(classify_reply('不合适，岗位已招满'),'closed')
        self.assertEqual(classify_reply('明天下午能面试吗？'),'human')
    def test_reuses_upstream_guardrails(self):
        blocks=[{'id':'a','text':'后端：熟悉 Python、FastAPI 和 SQLite，能够开发接口。','section':'技能','editable':True}]
        accepted,dropped=guard_changes(blocks,[
            {'block_id':'a','revised':'后端：熟悉 Python、FastAPI 和 SQLite，开发接口。','basis':'强调接口实践'},
            {'block_id':'a','revised':'重复','basis':'重复'},
            {'block_id':'unknown','revised':'虚构','basis':'虚构'},
        ],'')
        self.assertEqual(len(accepted),1);self.assertEqual(len(dropped),2)
        _,dropped=guard_changes(blocks,[{'block_id':'a','revised':'后端：精通 Python、FastAPI 和 SQLite。','basis':'测试'}],'')
        self.assertEqual(dropped[0]['reason'],'新增夸大表达')
    def test_demo_resume_has_real_pdf_and_versions(self):
        from pypdf import PdfReader
        with tempfile.TemporaryDirectory() as root:
            p=Pipeline(root,demo=True);j={**job(),'id':'job-a','analysis':{}}
            r=p.resume(j,DEMO_PROFILE)
            self.assertEqual(r['version'],p.resume(j,DEMO_PROFILE)['version'])
            file=Path(root)/r['path'];self.assertTrue(file.read_bytes().startswith(b'%PDF'))
            self.assertEqual(len(PdfReader(file).pages),1)
            self.assertIn('Python',PdfReader(file).pages[0].extract_text())
            resources=PdfReader(file).pages[0]['/Resources']['/Font']
            embedded=[]
            for reference in resources.values():
                font=reference.get_object();descriptor=font.get('/FontDescriptor')
                if descriptor:embedded.append(bool(descriptor.get_object().get('/FontFile2')))
            self.assertIn(True,embedded,'PDF 必须嵌入字形，避免提取正常但显示空白')
    def test_message_dedup_and_closed_stays_closed(self):
        with tempfile.TemporaryDirectory() as root:
            app=Application(root,demo=True);j=app.store.upsert(job());ident=j['id']
            app.generate_greeting(ident)
            first=app.reply(ident,'reply1','您好');self.assertEqual(first['decision'],'ordinary')
            self.assertTrue(app.reply(ident,'reply1','您好')['duplicate'])
            result=app.reply(ident,'reply2','请发一份简历')
            self.assertEqual(result['job']['status'],'简历已准备')
            self.assertEqual(len([a for a in result['actions'] if a['kind']=='resume']),1)
            app.reply(ident,'reply3','岗位已招满')
            result=app.reply(ident,'reply4','请发一份简历')
            self.assertEqual(result['job']['status'],'已结束')
            app.store.db.close()
    def test_profile_snapshot_is_per_job(self):
        with tempfile.TemporaryDirectory() as root:
            app=Application(root,demo=True);j=app.store.upsert(job());app.generate_greeting(j['id'])
            app.store.save_setting('profile',{**DEMO_PROFILE,'name':'后来修改的名字'})
            self.assertEqual(app.snapshot(j['id'])['name'],'演示同学');app.store.db.close()


class ResumeWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app=Application(self.temp.name,model=self.model)
        self.store=self.app.store
        self.addCleanup(self.store.db.close)
        self.addCleanup(self.app.resume_executor.shutdown)
        self.store.save_setting('profile',DEMO_PROFILE)

    @staticmethod
    def model(prompt):
        if '知识库方向' in prompt:
            change={'block_id':'project','revised':'文档检索练习项目：实现文档导入、关键词检索和结果展示，并测试异常输入。','basis':'知识库 JD 强调文档检索，资料有对应项目'}
        else:
            change={'block_id':'skills','revised':'后端：使用 Python、FastAPI、SQLite 开发接口与本地数据管理。','basis':'接口 JD 要求 FastAPI，资料有对应技术能力'}
        return {'changes':[change],'missing':[]}

    def test_state_drives_different_pdfs_at_0_149_and_150_greetings(self):
        for count in (0,149,150):
            for index in range(self.store.daily_usage()['greeting']['confirmed'],count):
                sent=self.store.upsert(job(job_id=f'outgoing-{index}'))
                self.store.update(sent['id'],status='待沟通')
                action=self.store.action(sent['id'],'greeting',{'job_id':sent['job_id'],'hr_id':sent['hr_id']})
                self.store.claim(action['id'])
                self.store.receipt(action['id'],'confirmed','隔离测试回执')
            self.app.control(True)
            jd=job()['jd']+(' 知识库方向，负责文档检索。' if count==149 else '')
            item=self.store.upsert(job(job_id=f'target-{count}',jd=jd))
            ident=item['id'];pair=(item['job_id'],item['hr_id'])
            with self.assertRaises(Conflict):
                self.app.reply(ident,'wrong','请发一份简历',(item['job_id'],'another-hr'))
            self.assertEqual(self.app.reply(ident,'hello','你好',pair)['job']['status'],'HR 已回复')
            self.assertEqual(self.app.reply(ident,'request','请发一份简历',pair)['job']['status'],'HR 已索要简历')
            self.assertTrue(self.app.reply(ident,'request','请发一份简历',pair)['duplicate'])
            self.app.reply(ident,'repeat','请再发一份简历',pair)
            self.app.control(False)
            self.app.resume_executor.submit(lambda: None).result(timeout=10)
            prepared=self.store.get(ident)
            self.assertEqual(prepared['status'],'简历已准备')
            self.assertEqual(prepared['resume_request_id'],'request')
            resume=prepared['resume']
            self.assertEqual([c['block_id'] for c in resume['accepted']],['project' if count==149 else 'skills'])
            file=self.store.root/resume['path']
            self.assertTrue(file.read_bytes().startswith(b'%PDF'))
            self.assertEqual(hashlib.sha256(file.read_bytes()).hexdigest(),resume['sha256'])
            editable=file.with_name('resume.html').read_text()
            self.assertIn(DEMO_PROFILE['contact'],editable)
            self.assertIn(DEMO_PROFILE['blocks'][0]['text'],editable)
            self.assertEqual(self.store.setting('profile'),DEMO_PROFILE)
            self.assertEqual(len(self.store.actions(ident)),1)
            self.assertEqual(len(self.store.messages(ident)),3)
            usage=self.store.daily_usage()
            self.assertEqual((usage['greeting']['confirmed'],usage['resume']['confirmed']),(count,0))

    def test_cancellation_during_generation_never_creates_a_send_action(self):
        entered=threading.Event(); release=threading.Event()
        render=self.app.pipeline.resume
        def delayed(job,profile):
            entered.set()
            if not release.wait(8):raise TimeoutError('test did not release render')
            return render(job,profile)
        self.app.pipeline.resume=delayed
        self.app.control(False)
        ident=self.store.upsert(job())['id']
        pair=('job-a','hr-a')
        self.app.reply(ident,'request','请发一份简历',pair)
        try:
            self.assertTrue(entered.wait(5))
            self.assertEqual(self.store.get(ident)['status'],'简历准备中')
            self.assertEqual(self.app.reply(ident,'cancel','暂时不用发了',pair)['job']['status'],'需你处理')
        finally:
            release.set()
        self.app.resume_executor.submit(lambda: None).result(timeout=10)
        self.assertEqual(self.store.get(ident)['resume_request_id'],'request')
        self.assertEqual(self.store.get(ident)['resume'],{})
        self.assertEqual(self.store.actions(ident),[])

    def test_restart_recovers_interrupted_preparation_without_replaying_messages(self):
        ident=self.store.upsert(job())['id']
        self.app.reply(ident,'request','请发一份简历',('job-a','hr-a'))
        self.store.update(ident,status='简历准备中')
        restarted=Application(self.temp.name,model=self.model)
        self.addCleanup(restarted.store.db.close)
        self.addCleanup(restarted.resume_executor.shutdown)
        self.assertEqual(restarted.store.get(ident)['status'],'HR 已索要简历')
        restarted.control(False)
        restarted.resume_executor.submit(lambda: None).result(timeout=10)
        self.assertEqual(restarted.store.get(ident)['status'],'简历已准备')
        self.assertEqual(len(restarted.store.messages(ident)),1)


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.app=Application(self.temp.name,demo=True)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(self.app))
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}'
    def tearDown(self):self.server.shutdown();self.server.server_close();self.thread.join();self.app.store.db.close();self.temp.cleanup()
    def request(self,path,data=None,token=True,origin=None):
        headers={}
        if token:headers['Authorization']='Bearer '+self.app.store.setting('token')
        if origin:headers['Origin']=origin
        req=urllib.request.Request(self.base+path,data=json.dumps(data).encode() if data is not None else None,headers=headers)
        with urllib.request.urlopen(req) as response:return json.loads(response.read())
    def test_requires_token_and_rejects_foreign_origin(self):
        for kwargs in [{'token':False},{'origin':'https://www.zhipin.com'}]:
            with self.assertRaises(urllib.error.HTTPError) as caught:self.request('/api/jobs',**kwargs)
            self.assertEqual(caught.exception.code,403)
        with self.assertRaises(urllib.error.HTTPError):self.request('/bootstrap',origin='https://evil.invalid')
        self.assertTrue(self.request('/api/health')['paused'])
    def test_generation_errors_report_recoverable_stage_without_exposing_data(self):
        for error,status,code in [
            (ModelUnavailable('模型连接中断'),503,'model_unavailable'),
            (RuntimeError('private diagnostic payload'),500,'greeting_internal'),
        ]:
            with patch.object(self.app,'generate_greeting',side_effect=error),patch('assistant.server.sys.stderr',new_callable=io.StringIO) as log:
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    self.request('/api/jobs/record/greeting',{})
                self.assertEqual(caught.exception.code,status)
                self.assertEqual(json.load(caught.exception)['code'],code)
                self.assertNotIn('private diagnostic payload',log.getvalue())
    def test_end_to_end_api(self):
        response=self.request('/api/demo/seed',{});ident=response['job']['id']
        self.request('/api/control',{'paused':False});action=response['action']
        self.request('/api/actions/'+action['id']+'/claim',{})
        self.request('/api/actions/'+action['id']+'/receipt',{'outcome':'confirmed','evidence':'模拟网页新增消息'})
        result=self.request('/api/jobs/'+ident+'/reply',{'event_id':'hr1','text':'请发一份简历'})
        self.assertEqual(result['job']['status'],'简历已准备')
        self.assertTrue(self.request('/api/jobs/'+ident+'/file')['base64'].startswith('JVBER'))
        self.assertEqual(len(self.request('/api/export')['jobs']),1)
    def test_formal_resume_download_handoff_and_send_gate(self):
        ident=self.app.store.upsert(job())['id']
        self.app.reply(ident,'request','请发一份简历')
        prepared=self.app.store.get(ident)
        action=self.app.store.actions(ident)[0]
        self.app.demo=False
        path='/api/jobs/'+ident
        action_path='/api/actions/'+action['id']
        with self.assertRaises(urllib.error.HTTPError) as caught:self.request(action_path+'/claim',{})
        self.assertEqual(caught.exception.code,409)
        self.assertEqual(self.request(path+'/resume-handoff',{})['job']['status'],'需你处理')
        self.assertTrue(self.request(path)['manual_resume_ready'])
        self.assertEqual(self.request(path+'/file')['sha256'],prepared['resume']['sha256'])
        self.request(path+'/reply',{'event_id':'cancel','job_id':'job-a','hr_id':'hr-a','text':'不用发了'})
        self.assertFalse(self.request(path)['manual_resume_ready'])
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request(action_path+'/manual-resume',{'filename':prepared['resume']['filename']})
        self.assertEqual(caught.exception.code,409)
        self.assertEqual(self.app.store.actions(ident)[0]['state'],'pending')
    def test_targeting_settings_and_rank_api(self):
        self.assertEqual(self.request('/api/targeting')['preferences']['daily_limit'],150)
        self.request('/api/targeting',{'enabled':True,'nationwide':True,'prefer_remote':True})
        candidates=[job(),job(title='Java高级开发'),job(title='Python开发实习生',jd=job()['jd']+'支持远程办公。')]
        ranked=self.request('/api/rank',{'candidates':candidates})['candidates']
        self.assertTrue(ranked[0]['fit']['remote'])
        self.assertFalse(ranked[-1]['fit']['eligible'])
        with self.assertRaises(urllib.error.HTTPError) as caught:self.request('/api/targeting',{'daily_limit':151})
        self.assertEqual(caught.exception.code,400)


if __name__=='__main__':unittest.main()

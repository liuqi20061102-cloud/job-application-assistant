from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from .pipeline import Pipeline, DEMO_PROFILE, validate_profile, classify_reply, load_env, promises_start_date, GreetingRejected, ModelUnavailable
from .store import Store, Conflict, RESUME_REQUESTED, RESUME_HANDOFF, manual_resume_ready
from .targeting import preferences, assess

ROOT=Path(__file__).resolve().parent.parent


class Application:
    def __init__(self,data,demo=False,model=None):
        self.store=Store(data); self.demo=demo
        self.pipeline=Pipeline(self.store.root,model=model,demo=demo)
        self.operation_lock=threading.RLock()
        self.resume_executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix="resume")
        self.store.save_setting('paused',True)
        if demo and not self.store.setting('profile'):
            self.store.save_setting('profile',DEMO_PROFILE)

    def snapshot(self,ident):
        profile=self.store.setting('profile:'+ident)
        if not profile:
            profile=validate_profile(self.store.setting('profile',{}))
            self.store.save_setting('profile:'+ident,profile)
        return profile

    def describe(self,job):
        return {**job,'fit':assess(job,self.store.setting('profile',{}),self.store.setting('targeting',{}))}

    def generate_greeting(self,ident):
        with self.operation_lock:
            job=self.store.get(ident)
            if job['status'] in ('已结束','需你处理','待核对'):
                raise Conflict('当前会话需要核对，不能生成新的招呼语')
            existing=next((a for a in self.store.actions(ident) if a['kind']=='greeting'),None)
            if existing:
                text=existing['payload'].get('text','')
                if self.demo or existing['state']!='pending' or (
                    job['analysis'].get('jd_focus') and not promises_start_date(text)
                    and not self.store.greeting_used_elsewhere(job['job_id'],text)
                ):
                    return {'job':job,'action':existing}
            config=preferences(self.store.setting('targeting',{}))
            snapshot=self.snapshot(ident)
            fit=assess(job,snapshot,config) if config['enabled'] else None
            def used(text):
                return self.store.greeting_used_elsewhere(job['job_id'],text)
            result=self.pipeline.greeting(job,snapshot,assessment=fit,is_used=used)
            if existing:
                job,action=self.store.replace_pending_greeting(existing['id'],result)
                return {'job':job,'action':action}
            note='已按已确认经历生成本地招呼语' if result['analysis'].get('greeting_source')=='local_evidence' else '已生成招呼语'
            job=self.store.update(ident,**result,status='待沟通',note=note)
            action=self.store.action(ident,'greeting',{'text':job['greeting'],'job_id':job['job_id'],'hr_id':job['hr_id']})
            return {'job':job,'action':action}

    def reply(self,ident,event_id,text,pair=None):
        decision=self.store.record_hr_reply(ident,event_id,text,pair)
        if decision=='resume':
            self.prepare_resume(ident,synchronous=self.demo)
        return {'decision':decision,'duplicate':decision=='duplicate','job':self.store.get(ident),'actions':self.store.actions(ident)}

    def prepare_resume(self,ident,synchronous=False):
        with self.store.lock:
            job=self.store.get(ident)
            if job['status']!=RESUME_REQUESTED or not job['resume_request_id']:
                return {'job':job,'started':False}
            if not synchronous and self.store.setting('paused',True):
                return {'job':job,'started':False}
            self.store.update(ident,status='简历准备中',note='根据当前岗位 JD 准备简历')
            if not synchronous:
                self.resume_executor.submit(self._prepare_resume,job)
        if synchronous:
            self._prepare_resume(job)
        return {'job':self.store.get(ident),'started':True}

    def control(self,paused):
        if not paused:validate_profile(self.store.setting('profile',{}))
        self.store.save_setting('paused',paused)
        if not paused:
            for ident in self.store.pending_resume_ids():
                self.prepare_resume(ident,synchronous=self.demo)
        return {'paused':paused}

    def _prepare_resume(self,job):
        ident=job['id']
        with self.store.lock:
            current=self.store.get(ident)
            if current['status']!='简历准备中' or current['resume_request_id']!=job['resume_request_id']:
                return
        try:
            resume=self.pipeline.resume(job,self.snapshot(ident))
            self.store.finish_resume(ident,job['resume_request_id'],resume)
        except Exception:
            with self.store.lock:
                current=self.store.get(ident)
                if current['status']=='简历准备中' and current['resume_request_id']==job['resume_request_id']:
                    self.store.update(ident,status='需你处理',note='简历生成失败，请检查资料或模型配置')
            if self.demo:raise

    def retry_resume(self,ident):
        with self.store.lock:
            job=self.store.get(ident)
            messages=self.store.messages(ident)
            if job['status']!='需你处理' or not messages or classify_reply(messages[-1]['text'])!='resume':
                raise Conflict('当前会话没有待重试的明确索要')
            if any(a['kind']=='resume' for a in self.store.actions(ident)):
                raise Conflict('简历已进入发送流程，请核对原任务')
            self.store.update(ident,status=RESUME_REQUESTED,resume_request_id=messages[-1]['event_id'],note='等待重新生成简历')
        return self.prepare_resume(ident,synchronous=self.demo)


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version='BossAssistant/0.1'

        def log_message(self,fmt,*args):
            # Do not print query strings, personal data, model payloads or tokens.
            pass

        def send(self,body,status=200,content_type='application/json; charset=utf-8',extra=None):
            if isinstance(body,(dict,list)):body=json.dumps(body,ensure_ascii=False).encode()
            elif isinstance(body,str):body=body.encode()
            self.send_response(status)
            self.send_header('Content-Type',content_type)
            self.send_header('Content-Length',str(len(body)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('X-Frame-Options','DENY')
            self.send_header('Referrer-Policy','no-referrer')
            origin=self.headers.get('Origin','')
            if origin.startswith('chrome-extension://'):
                self.send_header('Access-Control-Allow-Origin',origin)
                self.send_header('Vary','Origin')
            if extra:
                for k,v in extra.items():self.send_header(k,v)
            self.end_headers(); self.wfile.write(body)

        def authorized(self):
            host=self.headers.get('Host','').split(':')[0]
            if host not in ('127.0.0.1','localhost'):
                raise PermissionError('只允许本机访问')
            origin=self.headers.get('Origin','')
            allowed={'http://127.0.0.1:'+str(self.server.server_port),'http://localhost:'+str(self.server.server_port)}
            if origin and origin not in allowed and not origin.startswith('chrome-extension://'):
                raise PermissionError('来源不受信任')
            expected=app.store.setting('token')
            token=self.headers.get('Authorization','').removeprefix('Bearer ')
            if not secrets.compare_digest(token,expected):
                raise PermissionError('请先连接本地助手')

        def do_OPTIONS(self):
            self.send('',204,extra={'Access-Control-Allow-Methods':'GET,POST,OPTIONS','Access-Control-Allow-Headers':'Authorization,Content-Type'})

        def do_GET(self):
            self.handle_request('GET')

        def do_POST(self):
            self.handle_request('POST')

        def handle_request(self,method):
            path=''
            try:
                parsed=urlsplit(self.path); path=parsed.path
                # Local UI bootstrap is same-origin, never exposed to websites via CORS.
                if method=='GET' and path in ('/','/app.js','/style.css','/mock-boss','/mock-boss.js','/bootstrap'):
                    if self.headers.get('Host','').split(':')[0] not in ('127.0.0.1','localhost'):
                        raise PermissionError('只允许本机访问')
                    if path.startswith('/mock-') and not app.demo:raise KeyError('测试页面只在演示模式可用')
                    if path=='/bootstrap':
                        if self.headers.get('Origin') and self.headers['Origin'] not in ('http://127.0.0.1:'+str(self.server.server_port),'http://localhost:'+str(self.server.server_port)):
                            raise PermissionError('只允许记录页连接')
                        self.send({'token':app.store.setting('token'),'demo':app.demo}); return
                    name={'/':'index.html','/mock-boss':'mock-boss.html'}.get(path,path[1:])
                    mime='text/html; charset=utf-8' if name.endswith('.html') else ('text/css; charset=utf-8' if name.endswith('.css') else 'text/javascript; charset=utf-8')
                    self.send((ROOT/'web'/name).read_bytes(),content_type=mime); return
                self.authorized()
                data={}
                if method=='POST':
                    length=int(self.headers.get('Content-Length','0'))
                    if length<=0 or length>12_000_000:raise ValueError('请求大小不正确')
                    data=json.loads(self.rfile.read(length))
                    if not isinstance(data,dict):raise ValueError('请求必须为 JSON 对象')
                result=self.route(method,path,parse_qs(parsed.query),data)
                self.send(result)
            except PermissionError as exc:self.send({'error':str(exc)},403)
            except Conflict as exc:self.send({'error':str(exc)},409)
            except KeyError:self.send({'error':'记录或页面不存在'},404)
            except GreetingRejected as exc:self.send({'error':str(exc),'code':'greeting_rejected'},400)
            except ModelUnavailable as exc:self.send({'error':str(exc),'code':'model_unavailable'},503)
            except (ValueError,TypeError) as exc:self.send({'error':str(exc)},400)
            except Exception as exc:
                frame=traceback.extract_tb(exc.__traceback__)[-1]
                print(f'服务异常 {type(exc).__name__} {Path(frame.filename).name}:{frame.lineno} {frame.name}',file=sys.stderr,flush=True)
                if method=='POST' and path.startswith('/api/jobs/') and path.endswith('/greeting'):
                    self.send({'error':'招呼语生成异常，已记录错误位置','code':'greeting_internal'},500)
                else:self.send({'error':'本地服务处理失败，已记录错误位置，请查看服务日志'},500)

        def route(self,method,path,query,data):
            parts=path.strip('/').split('/')
            store=app.store
            if method=='GET':
                if path=='/api/health':return {'ok':True,'demo':app.demo,'paused':store.setting('paused',True),'model_configured':bool(os.getenv('QWEN_API_KEY') or os.getenv('OPENAI_API_KEY'))}
                if path=='/api/profile':return store.setting('profile',{})
                if path=='/api/model':return {'configured':bool(os.getenv('QWEN_API_KEY') or os.getenv('OPENAI_API_KEY')),'base_url':os.getenv('OPENAI_BASE_URL','https://dashscope.aliyuncs.com/compatible-mode/v1'),'model':os.getenv('OPENAI_MODEL','qwen-plus')}
                if path=='/api/targeting':return {'preferences':preferences(store.setting('targeting',{})),'usage':store.daily_usage()}
                if path=='/api/jobs':return {'jobs':[app.describe(j) for j in store.list_jobs()]}
                if path=='/api/reply-jobs':
                    return {'jobs':store.reply_jobs()}
                if path=='/api/export':return {'version':1,'jobs':[{**j,'messages':store.messages(j['id']),'actions':store.actions(j['id'])} for j in store.list_jobs()]}
                if len(parts)==3 and parts[:2]==['api','jobs']:
                    job=store.get(parts[2]);return {'job':app.describe(job),'messages':store.messages(job['id']),'actions':store.actions(job['id']),'manual_resume_ready':manual_resume_ready(job)}
                if len(parts)==4 and parts[:2]==['api','jobs'] and parts[3]=='file':
                    job=store.get(parts[2]);resume=job['resume']
                    file=(store.root/resume['path']).resolve()
                    if not file.is_relative_to(store.root/'resumes'):raise PermissionError('附件路径错误')
                    return {'filename':resume['filename'],'sha256':resume['sha256'],'base64':base64.b64encode(file.read_bytes()).decode()}
            else:
                if path=='/api/control':
                    paused=data.get('paused')
                    if not isinstance(paused,bool):raise ValueError('paused 必须为布尔值')
                    return app.control(paused)
                if path=='/api/profile':
                    profile=validate_profile(data);store.save_setting('profile',profile);return {'saved':True}
                if path=='/api/targeting':
                    config=preferences(data);store.save_setting('targeting',config);return {'saved':True,'preferences':config,'usage':store.daily_usage()}
                if path=='/api/rank':
                    candidates=data.get('candidates')
                    if not isinstance(candidates,list) or len(candidates)>300:raise ValueError('候选岗位最多 300 个')
                    if any(not isinstance(j,dict) or not isinstance(j.get('title'),str) or not isinstance(j.get('jd'),str) or len(j['jd'])>30000 for j in candidates):raise ValueError('候选岗位格式不正确')
                    config=preferences(store.setting('targeting',{}));profile=store.setting('profile',{})
                    result=[{**j,'fit':assess(j,profile,config)} for j in candidates]
                    return {'candidates':sorted(result,key=lambda j:j['fit']['priority'],reverse=True)}
                if path=='/api/model':
                    if app.demo:raise ValueError('演示模式不需要模型 Key，请在正式模式配置')
                    base=data.get('base_url','').strip().rstrip('/');model=data.get('model','').strip();key=data.get('api_key','').strip()
                    url=urlsplit(base)
                    if url.scheme!='https' or not url.hostname or url.username or url.password or url.query or url.fragment:
                        raise ValueError('请填写 HTTPS 模型接口地址，不包含账号、查询参数或片段')
                    if not model or any(c in model+base+key for c in '\n\r\x00') or len(model)>150 or len(key)>1000:
                        raise ValueError('模型配置格式不正确')
                    if not key:key=os.getenv('QWEN_API_KEY') or os.getenv('OPENAI_API_KEY') or ''
                    if not key:raise ValueError('请填写模型 API Key')
                    values={'QWEN_API_KEY':key,'OPENAI_BASE_URL':base,'OPENAI_MODEL':model}
                    env=ROOT/'.env'
                    env.write_text('\n'.join(k+'='+v for k,v in values.items())+'\n',encoding='utf-8');env.chmod(0o600)
                    os.environ.update(values)
                    return {'saved':True,'configured':True}
                if path=='/api/jobs':
                    url=urlsplit(data.get('url',''))
                    if not app.demo and (url.scheme!='https' or url.hostname not in ('www.zhipin.com','zhipin.com')):
                        raise ValueError('仅接受 BOSS 直聘岗位链接')
                    return {'job':app.describe(store.upsert(data))}
                if path=='/api/chat/bind' and not app.demo:
                    with app.operation_lock:
                        return {'job':app.describe(store.bind_conversation(data.get('job_id'),data.get('hr_id')))}
                if len(parts)==4 and parts[:2]==['api','jobs']:
                    ident=parts[2]
                    if parts[3]=='greeting':return app.generate_greeting(ident)
                    if parts[3]=='reply':
                        pair=None if app.demo else (data.get('job_id'),data.get('hr_id'))
                        return app.reply(ident,data.get('event_id',''),data.get('text',''),pair=pair)
                    if parts[3]=='resume-handoff':
                        with store.lock:
                            job=store.get(ident)
                            if job['status']=='简历已准备' and job['resume_request_id'] and any(a['kind']=='resume' and a['state']=='pending' for a in store.actions(ident)):
                                job=store.update(ident,status='需你处理',note=RESUME_HANDOFF,resume_handoff=1)
                            return {'job':job}
                    if parts[3]=='retry-resume':return app.retry_resume(ident)
                    if parts[3]=='resume-automation':
                        with store.lock:
                            job=store.get(ident)
                            if job['status']!='需你处理' or job['resume_handoff']:raise Conflict('当前会话无法恢复监听')
                            return {'job':store.update(ident,status='HR 已回复',note='用户已处理，恢复监听',resume_request_id='')}
                    if parts[3]=='note':
                        note=data.get('note','')
                        if not isinstance(note,str) or len(note)>2000:raise ValueError('备注过长')
                        return {'job':store.update(ident,note=note)}
                if len(parts)==4 and parts[:2]==['api','actions']:
                    if parts[3]=='claim':
                        if not app.demo and store.action_kind(parts[2])=='resume':
                            raise Conflict('真实会话内的新附件入口尚未验收，请在记录页下载并手动发送')
                        return {'action':store.claim(parts[2])}
                    if parts[3]=='manual-resume':
                        store.confirm_manual_resume(parts[2],data.get('filename'));return {'saved':True}
                    if parts[3]=='receipt':
                        store.receipt(parts[2],data.get('outcome'),data.get('evidence',''));return {'saved':True}
                    if parts[3]=='resolve':
                        if not isinstance(data.get('sent'),bool):raise ValueError('请选择实际发送结果')
                        store.resolve(parts[2],data['sent']);return {'saved':True}
                if path=='/api/demo/seed' and app.demo:
                    job=store.upsert({'job_id':'demo-python','hr_id':'demo-hr','company':'演示科技（虚构）','title':'Python 开发实习生',
                       'url':f'http://127.0.0.1:{self.server.server_port}/mock-boss','jd':'招聘 Python 开发实习生，使用 FastAPI 构建接口，使用 SQLite 管理本地数据，参与文档检索功能与异常输入测试。此职位为虚构演示。'})
                    return app.generate_greeting(job['id'])
            raise KeyError(path)
    return Handler


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--data',default=str(ROOT/'data'))
    parser.add_argument('--demo',action='store_true')
    args=parser.parse_args()
    if args.demo and args.data==str(ROOT/'data'):args.data=str(ROOT/'data'/'demo')
    load_env(ROOT/'.env')
    app=Application(args.data,demo=args.demo)
    server=ThreadingHTTPServer(('127.0.0.1',args.port),make_handler(app))
    print(f'BOSS 求职助手已启动：http://127.0.0.1:{args.port} （'+('演示模式，不能用于真实投递' if args.demo else '正式模式，默认暂停')+'）',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close();app.resume_executor.shutdown(wait=True);app.store.db.close()


if __name__=='__main__':main()

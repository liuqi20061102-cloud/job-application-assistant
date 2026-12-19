from __future__ import annotations

import json
import re
import secrets
import sqlite3
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .targeting import preferences, assess
from .pipeline import classify_reply, promises_start_date

RESUME_REQUESTED = 'HR 已索要简历'
RESUME_HANDOFF = '岗位版 PDF 已准备。当前 BOSS 会话的新文件入口尚未验收，请下载并手动发送。'


def manual_resume_ready(job):
    return job['status']=='简历已准备' or job['status']=='需你处理' and job['resume_handoff']


def now():
    return datetime.now(timezone.utc).isoformat()


def local_day():
    return datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()


def comparable_boss_jd(value):
    text=unicodedata.normalize('NFKC',value)
    text=re.sub(r'来自BOSS直聘|BOSS直聘|直聘|(?<![A-Za-z0-9])(?:boss|kanzhun)(?![A-Za-z0-9])','',text)
    text=' '.join(text.split())
    return re.sub(r'(?<![A-Za-z0-9]) | (?![A-Za-z0-9])','',text)


class Conflict(ValueError):
    pass


class Store:
    def __init__(self, root, *, recover=True):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.root / 'applications.sqlite3', check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        # Only the coordinator bootstraps and recovers, before any workers start.
        # A late worker must never reset another process's active claim.
        if not recover:
            self.db.execute("SELECT id FROM actions LIMIT 0")
            return
        self.db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY,job_id TEXT NOT NULL,hr_id TEXT NOT NULL,
            company TEXT NOT NULL,title TEXT NOT NULL,url TEXT NOT NULL,jd TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT '待处理',greeting TEXT NOT NULL DEFAULT '',
            analysis TEXT NOT NULL DEFAULT '{}',resume TEXT NOT NULL DEFAULT '{}',
            note TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
            UNIQUE(job_id,hr_id));
        CREATE TABLE IF NOT EXISTS messages(
            id INTEGER PRIMARY KEY,application_id TEXT NOT NULL,event_id TEXT NOT NULL,
            text TEXT NOT NULL,direction TEXT NOT NULL,created_at TEXT NOT NULL,
            UNIQUE(application_id,event_id));
        CREATE TABLE IF NOT EXISTS actions(
            id TEXT PRIMARY KEY,application_id TEXT NOT NULL,kind TEXT NOT NULL,
            state TEXT NOT NULL,payload TEXT NOT NULL,receipt TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
            UNIQUE(application_id,kind));
        CREATE TABLE IF NOT EXISTS send_reservations(
            action_id TEXT PRIMARY KEY,day TEXT NOT NULL,kind TEXT NOT NULL,
            related INTEGER NOT NULL DEFAULT 0);
        ''')
        if 'meta' not in {r['name'] for r in self.db.execute('PRAGMA table_info(jobs)')}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN meta TEXT NOT NULL DEFAULT '{}'")
        if 'resume_request_id' not in {r['name'] for r in self.db.execute('PRAGMA table_info(jobs)')}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN resume_request_id TEXT NOT NULL DEFAULT ''")
        if 'resume_handoff' not in {r['name'] for r in self.db.execute('PRAGMA table_info(jobs)')}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN resume_handoff INTEGER NOT NULL DEFAULT 0")
        self.db.execute("UPDATE jobs SET status=?,note='上次生成中断，等待重新准备' WHERE status='简历准备中' AND resume_request_id<>''",(RESUME_REQUESTED,))
        if not self.setting('token'):
            self.save_setting('token', secrets.token_urlsafe(32))
        # A crash after claiming may have happened after sending. Never retry it automatically.
        self.db.execute("UPDATE actions SET state='uncertain' WHERE state='claimed'")
        self.db.execute("UPDATE jobs SET status='待核对',note='上次执行中断，请核对网页发送结果' WHERE id IN (SELECT application_id FROM actions WHERE state='uncertain')")
        self.db.commit()

    def setting(self, key, default=None):
        with self.lock:
            row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def save_setting(self, key, value):
        with self.lock, self.db:
            self.db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (key, json.dumps(value, ensure_ascii=False)))

    def get(self, ident):
        with self.lock:
            row = self.db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
        if not row:
            raise KeyError('岗位不存在')
        data = dict(row)
        for key in ('analysis', 'resume', 'meta'):
            data[key] = json.loads(data[key])
        return data

    def list_jobs(self):
        with self.lock:
            ids = self.db.execute('SELECT id FROM jobs ORDER BY updated_at DESC').fetchall()
        return [self.get(row[0]) for row in ids]

    def reply_jobs(self):
        with self.lock:
            return [dict(row) for row in self.db.execute(
                "SELECT id,job_id,hr_id,status FROM jobs WHERE hr_id NOT LIKE 'unbound:%' AND status<>'已结束'")]

    def upsert(self, data):
        for key in ('job_id', 'hr_id', 'company', 'title', 'url', 'jd'):
            if not isinstance(data.get(key), str) or not data[key].strip():
                raise ValueError(f'缺少 {key}；无法准确识别岗位或 HR 时停止')
        if len(data['jd'].strip()) < 40:
            raise ValueError('JD 太短，请打开完整职位详情')
        if len(data['jd']) > 30000:
            raise ValueError('JD 超过长度限制')
        data={key:value.strip() if isinstance(value,str) else value for key,value in data.items()}
        if any(len(data[key])>500 for key in ('job_id','hr_id','company','title')):
            raise ValueError('岗位或 HR 标识过长')
        meta=data.get('meta',{})
        if not isinstance(meta,dict) or set(meta)-{'location','requirements'} or any(not isinstance(v,str) or len(v)>3000 for v in meta.values()):
            raise ValueError('岗位城市或任职条件格式不正确')
        import hashlib
        ident = hashlib.sha256((data['job_id'] + '\0' + data['hr_id']).encode()).hexdigest()[:24]
        with self.lock, self.db:
            existing = self.db.execute('SELECT id,jd FROM jobs WHERE job_id=? AND hr_id=?',(data['job_id'],data['hr_id'])).fetchone()
            if not existing and data['hr_id']=='unbound:'+data['job_id']:
                # Only reuse the same preview after an explicit verified bind.
                existing=self.db.execute('SELECT id,jd FROM jobs WHERE id=? AND job_id=?',(ident,data['job_id'])).fetchone()
            if existing and existing['jd'] != data['jd']:
                boss_page=urlsplit(data['url']).hostname in ('www.zhipin.com','zhipin.com')
                if not boss_page or comparable_boss_jd(existing['jd'])!=comparable_boss_jd(data['jd']):
                    raise Conflict('该岗位 JD 已变化，请在记录页核对，未自动覆盖原记录')
            if existing:
                return self.get(existing['id'])
            self.db.execute('''INSERT OR IGNORE INTO jobs
                (id,job_id,hr_id,company,title,url,jd,created_at,updated_at,meta)
                VALUES (?,?,?,?,?,?,?,?,?,?)''',
                (ident, *(data[k].strip() for k in ('job_id','hr_id','company','title','url','jd')), now(), now(),json.dumps(meta,ensure_ascii=False)))
        return self.get(ident)

    def bind_conversation(self, job_id, hr_id):
        if any(not isinstance(value,str) or not re.fullmatch(r'[\w~%-]{1,200}',value,re.ASCII) for value in (job_id,hr_id)):
            raise ValueError('会话的岗位或 HR 编号无效')
        with self.lock, self.db:
            exact=self.db.execute('SELECT id FROM jobs WHERE job_id=? AND hr_id=?',(job_id,hr_id)).fetchone()
            if exact:
                return self.get(exact['id'])
            preview=self.db.execute('SELECT id FROM jobs WHERE job_id=? AND hr_id=?',(job_id,'unbound:'+job_id)).fetchone()
            if not preview:
                raise Conflict('请先读取这个岗位的完整 JD')
            ident=preview['id']
            other=self.db.execute('SELECT 1 FROM jobs WHERE job_id=? AND id<>?',(job_id,ident)).fetchone()
            actions=self.actions(ident)
            if other or any(action['state']!='pending' or action['kind']!='greeting' for action in actions) or self.messages(ident):
                raise Conflict('该岗位已有其他会话或沟通记录，需要人工核对')
            self.db.execute('UPDATE jobs SET hr_id=?,updated_at=? WHERE id=?',(hr_id,now(),ident))
            for action in actions:
                payload={**action['payload'],'hr_id':hr_id,'job_id':job_id}
                self.db.execute('UPDATE actions SET payload=?,updated_at=? WHERE id=?',(json.dumps(payload,ensure_ascii=False),now(),action['id']))
        return self.get(ident)

    def update(self, ident, **changes):
        allowed = {'status','greeting','analysis','resume','note','resume_request_id','resume_handoff'}
        if set(changes) - allowed:
            raise ValueError('不支持的字段')
        values = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict,list)) else v for k,v in changes.items()}
        values['updated_at'] = now()
        with self.lock, self.db:
            self.db.execute('UPDATE jobs SET ' + ','.join(k+'=?' for k in values) + ' WHERE id=?', (*values.values(), ident))
        return self.get(ident)

    def message(self, ident, event_id, text, direction='hr'):
        self.get(ident)
        if not event_id or not text or len(text)>10000 or direction not in ('hr','self'):
            raise ValueError('消息格式不正确')
        with self.lock, self.db:
            cursor = self.db.execute('INSERT OR IGNORE INTO messages(application_id,event_id,text,direction,created_at) VALUES (?,?,?,?,?)', (ident,event_id,text,direction,now()))
        return cursor.rowcount == 1

    def messages(self, ident):
        with self.lock:
            return [dict(r) for r in self.db.execute('SELECT * FROM messages WHERE application_id=? ORDER BY id', (ident,))]

    def pending_resume_ids(self):
        with self.lock:
            return [row['id'] for row in self.db.execute(
                "SELECT id FROM jobs WHERE status=? AND resume_request_id<>'' ORDER BY updated_at", (RESUME_REQUESTED,))]

    def record_hr_reply(self, ident, event_id, text, pair=None):
        if not isinstance(event_id,str) or not 1<=len(event_id)<=200 or not isinstance(text,str) or not 1<=len(text.strip())<=10000:
            raise ValueError('消息格式不正确')
        with self.lock, self.db:
            job=self.get(ident)
            if job['hr_id'].startswith('unbound:') or pair is not None and pair!=(job['job_id'],job['hr_id']):
                raise Conflict('当前消息的岗位和 HR 身份无法核对')
            if not self.db.execute('INSERT OR IGNORE INTO messages(application_id,event_id,text,direction,created_at) VALUES (?,?,?,?,?)',
                                   (ident,event_id,text,'hr',now())).rowcount:
                return 'duplicate'
            decision=classify_reply(text)
            status=job['status'];request_id=job['resume_request_id']
            if status in ('已结束','待核对'):
                return 'closed' if status=='已结束' else 'human'
            if decision=='closed':status,note,request_id='已结束',text[:300],''
            elif decision=='cancel':status,note='需你处理','HR 取消或暂缓索要简历：'+text[:250]
            elif decision=='human':status,note='需你处理',text[:300]
            elif status=='需你处理':return 'human'
            elif decision=='resume' and not request_id:
                action=next((a for a in self.actions(ident) if a['kind']=='resume'),None)
                if not action:
                    status,note,request_id=RESUME_REQUESTED,'HR 明确索要简历',event_id
                elif action['state']=='pending' and job['resume'].get('version'):
                    status,note,request_id='简历已准备','已保留此前生成的岗位版简历',event_id
                    payload={**action['payload'],'request_event_id':event_id}
                    self.db.execute('UPDATE actions SET payload=?,updated_at=? WHERE id=?',
                                    (json.dumps(payload,ensure_ascii=False),now(),action['id']))
                else:return decision
            elif decision=='ordinary' and status not in (RESUME_REQUESTED,'简历准备中','简历已准备','已发简历','需你处理'):
                status,note='HR 已回复',text[:300]
            else:return decision
            self.db.execute('UPDATE jobs SET status=?,note=?,resume_request_id=?,resume_handoff=0,updated_at=? WHERE id=?',
                            (status,note,request_id,now(),ident))
            return decision

    def finish_resume(self, ident, request_id, resume):
        with self.lock, self.db:
            job=self.get(ident)
            if job['status']!='简历准备中' or job['resume_request_id']!=request_id:return False
            payload={**{k:resume[k] for k in ('version','filename','path','sha256')},
                     'job_id':job['job_id'],'hr_id':job['hr_id'],'request_event_id':request_id}
            self.db.execute('INSERT INTO actions(id,application_id,kind,state,payload,created_at,updated_at) VALUES (?,?,?,?,?,?,?)',
                            (secrets.token_urlsafe(18),ident,'resume','pending',json.dumps(payload,ensure_ascii=False),now(),now()))
            self.db.execute('UPDATE jobs SET status=?,resume=?,note=?,updated_at=? WHERE id=?',
                            ('简历已准备',json.dumps(resume,ensure_ascii=False),'岗位版简历已生成，等待上传发送',now(),ident))
            return True

    def action(self, ident, kind, payload):
        if kind not in ('greeting','resume'):
            raise ValueError('未知动作')
        with self.lock, self.db:
            self.db.execute('INSERT OR IGNORE INTO actions(id,application_id,kind,state,payload,created_at,updated_at) VALUES (?,?,?,?,?,?,?)',
                (secrets.token_urlsafe(18),ident,kind,'pending',json.dumps(payload,ensure_ascii=False),now(),now()))
            row=self.db.execute('SELECT * FROM actions WHERE application_id=? AND kind=?', (ident,kind)).fetchone()
        return self.decode_action(row)

    @staticmethod
    def decode_action(row):
        data=dict(row); data['payload']=json.loads(data['payload']); return data

    def actions(self, ident):
        with self.lock:
            return [self.decode_action(r) for r in self.db.execute('SELECT * FROM actions WHERE application_id=?', (ident,))]

    def action_kind(self, action_id):
        with self.lock:
            row=self.db.execute('SELECT kind FROM actions WHERE id=?',(action_id,)).fetchone()
            if not row:raise KeyError('动作不存在')
            return row['kind']

    def greeting_used_elsewhere(self, job_id, text, confirmed_only=False):
        if not text:return False
        with self.lock:
            return self.db.execute('''SELECT 1 FROM jobs j JOIN actions a ON a.application_id=j.id
                WHERE j.job_id<>? AND j.greeting=? AND a.kind='greeting'
                  AND (?=0 OR a.state IN ('claimed','confirmed','uncertain')) LIMIT 1''',
                (job_id,text,int(confirmed_only))).fetchone() is not None

    def replace_pending_greeting(self, action_id, result):
        with self.lock, self.db:
            row=self.db.execute("SELECT * FROM actions WHERE id=? AND kind='greeting' AND state='pending'",(action_id,)).fetchone()
            if not row:raise Conflict('招呼语动作已变化，请重新核对')
            payload=json.loads(row['payload']);payload['text']=result['greeting']
            self.db.execute('UPDATE actions SET payload=?,updated_at=? WHERE id=?',(json.dumps(payload,ensure_ascii=False),now(),action_id))
            job=self.update(row['application_id'],**result,note='已重新生成岗位定制招呼语')
            return job,next(action for action in self.actions(job['id']) if action['id']==action_id)

    def daily_usage(self, day=None):
        day=day or local_day()
        with self.lock:
            rows=self.db.execute('''SELECT r.kind,a.state,COUNT(*) AS amount,SUM(r.related) AS related
                FROM send_reservations r JOIN actions a ON a.id=r.action_id
                WHERE r.day=? AND a.state IN ('claimed','confirmed','uncertain')
                GROUP BY r.kind,a.state''',(day,)).fetchall()
        result={'day':day,'timezone':'Asia/Shanghai','greeting':{'reserved':0,'confirmed':0,'uncertain':0,'related':0},
                'resume':{'reserved':0,'confirmed':0,'uncertain':0,'related':0}}
        for row in rows:
            item=result[row['kind']];item['reserved']+=row['amount'];item['related']+=row['related']
            if row['state'] in ('confirmed','uncertain'):item[row['state']]+=row['amount']
        return result

    def claim(self, action_id):
        with self.lock, self.db:
            # Serialize the eligibility read and transition across SQLite connections.
            self.db.execute("BEGIN IMMEDIATE")
            if self.setting('paused', True):
                raise Conflict('已暂停')
            action=self.db.execute('SELECT * FROM actions WHERE id=?',(action_id,)).fetchone()
            if not action:
                raise KeyError('动作不存在')
            job=self.get(action['application_id'])
            if job['hr_id'].startswith('unbound:'):
                raise Conflict('HR 身份尚未绑定，该记录只允许预览，禁止发送')
            if job['status'] in ('需你处理','已结束','待核对'):
                raise Conflict('该会话已暂停自动发送，请先核对记录')
            if action['kind']=='greeting' and job['status']!='待沟通':
                raise Conflict('该会话已进入后续阶段，不能再发送首次招呼')
            config=preferences(self.setting('targeting',{}))
            today=local_day()
            related=False
            if action['kind']=='greeting':
                text=json.loads(action['payload']).get('text','')
                if promises_start_date(text):raise Conflict('招呼语包含未确认的到岗日期或即时到岗承诺，请重新生成')
                if self.greeting_used_elsewhere(job['job_id'],text,confirmed_only=True):
                    raise Conflict('该招呼语已用于其他岗位，请重新生成')
                duplicate=self.db.execute('''SELECT 1 FROM actions a JOIN jobs j ON j.id=a.application_id
                    WHERE j.job_id=? AND a.kind='greeting' AND a.state IN ('claimed','confirmed','uncertain') LIMIT 1''',(job['job_id'],)).fetchone()
                if duplicate:raise Conflict('该岗位已沟通过或发送结果待核对，不重复联系其他 HR')
                if config['enabled']:
                    fit=assess(job,self.setting('profile',{}),config)
                    if not fit['eligible']:raise Conflict('未通过自动筛选：'+'；'.join(fit['blocked']+fit['gaps'] or ['匹配分低于门槛']))
                    related=fit['related']
                usage=self.daily_usage(today)['greeting']
                if usage['reserved']>=config['daily_limit']:
                    raise Conflict('今日首次沟通已达到设置上限，停止新增投递')
                if related and usage['related']>=config['related_limit']:
                    raise Conflict('今日相关开发岗位已达到少量投递上限')
            changed=self.db.execute("UPDATE actions SET state='claimed',updated_at=? WHERE id=? AND state='pending'",(now(),action_id)).rowcount
            if not changed:
                raise Conflict('动作已被领取或执行过，不能重复执行')
            self.db.execute('INSERT OR REPLACE INTO send_reservations(action_id,day,kind,related) VALUES (?,?,?,?)',
                            (action_id,today,action['kind'],int(related)))
            row=self.db.execute('SELECT * FROM actions WHERE id=?',(action_id,)).fetchone()
        return self.decode_action(row)

    def receipt(self, action_id, outcome, evidence):
        if outcome not in ('confirmed','uncertain','not_sent'):
            raise ValueError('未知执行结果')
        with self.lock, self.db:
            # Serialize the eligibility read and transition across SQLite connections.
            self.db.execute("BEGIN IMMEDIATE")
            row=self.db.execute('SELECT * FROM actions WHERE id=?',(action_id,)).fetchone()
            if not row:
                raise KeyError('动作不存在')
            if row['state'] != 'claimed':
                raise Conflict('该动作没有执行中，拒绝覆盖历史结果')
            if not evidence:
                raise ValueError('缺少网页结果证据')
            state = 'confirmed' if outcome=='confirmed' else 'uncertain'
            self.db.execute('UPDATE actions SET state=?,receipt=?,updated_at=? WHERE id=?',(state,evidence[:2000],now(),action_id))
            status = ('已打招呼' if row['kind']=='greeting' else '已发简历') if state=='confirmed' else '待核对'
            job=self.get(row['application_id'])
            if job['status'] in ('需你处理','已结束'):
                self.update(row['application_id'],note=(job['note']+'；发送结果：'+evidence)[:500])
            else:
                self.update(row['application_id'], status=status, note=evidence[:500])

    def resolve(self, action_id, sent):
        with self.lock, self.db:
            # Serialize the eligibility read and transition across SQLite connections.
            self.db.execute("BEGIN IMMEDIATE")
            row=self.db.execute('SELECT * FROM actions WHERE id=?',(action_id,)).fetchone()
            if not row or row['state']!='uncertain':
                raise Conflict('只能核对结果不确定的动作')
            state='confirmed' if sent else 'pending'
            self.db.execute('UPDATE actions SET state=?,updated_at=? WHERE id=?',(state,now(),action_id))
            status=('已打招呼' if row['kind']=='greeting' else '已发简历') if sent else ('待沟通' if row['kind']=='greeting' else '简历已准备')
            self.update(row['application_id'],status=status,note='用户已核对网页结果')

    def confirm_manual_resume(self, action_id, filename):
        with self.lock, self.db:
            row=self.db.execute('SELECT * FROM actions WHERE id=?',(action_id,)).fetchone()
            if not row or row['kind']!='resume' or row['state']!='pending':
                raise Conflict('只能登记仍待发送的简历附件')
            job=self.get(row['application_id'])
            payload=json.loads(row['payload'])
            if not filename or filename!=payload.get('filename') or job['hr_id'].startswith('unbound:') or not manual_resume_ready(job):
                raise Conflict('岗位、简历或会话状态已变化，请重新核对')
            evidence='用户已核对网页附件：'+filename
            self.db.execute("UPDATE actions SET state='confirmed',receipt=?,updated_at=? WHERE id=?",(evidence,now(),action_id))
            self.db.execute('INSERT OR REPLACE INTO send_reservations(action_id,day,kind,related) VALUES (?,?,?,0)',(action_id,local_day(),'resume'))
            self.update(row['application_id'],status='已发简历',note=evidence)

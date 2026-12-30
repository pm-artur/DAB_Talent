import unittest,runpy,json
from pathlib import Path
import tempfile,sqlite3,os,subprocess,sys
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
d=runpy.run_path(str(ROOT/'workflow.py'))
KEY='1234567:'+'a'*35
class Demo(unittest.TestCase):
 def setUp(self):
    from unittest.mock import patch
    m=patch('time.time');self.clock=m.start();self.addCleanup(m.stop);self.when(28)
    tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
    self.path=Path(tmp.name)/'test.sqlite3'
    self.s=d['Session'](KEY,path=self.path);self.p=self.s.p
    self.batch=[];self.logs=[];self.s.call=self.request;self.views={};self.idx=20
    self.send(1,'/start '+self.p.owner_code)
    self.link='/start '+self.p.e.read()['invite']
    self.addCleanup(lambda:self.s.close())
 def reboot(self):
    self.s.close()
    self.s=d['Session'](KEY,path=self.path)
    self.s.call=self.request
    self.p=self.s.p
    self.s.poll()
 def request(self,method,**body):
    if method=='getMe':return dict(username=d['BOT'])
    if method=='getWebhookInfo':return dict(url='')
    if method=='getUpdates':
        b=self.batch;self.batch=[];return b
    self.logs.append((method,body))
    if method in ('sendMessage','editMessageText'):
        u=body['chat_id'];self.idx+=1
        if method=='editMessageText':self.assertEqual(self.views[u]['message_id'],body['message_id'])
        else:body['message_id']=self.idx
        self.views[u]=body
        b=body['text'].encode('utf-16-le')
        self.assertLessEqual(len(b),8192)
        for e in body.get('entities',[]):
            i=e['offset']*2;end=i+e['length']*2
            self.assertLessEqual(end,len(b));self.assertTrue(b[i:end].decode('utf-16-le').strip())
        self.assertLessEqual(sum('style' in b for row in body['reply_markup']['inline_keyboard'] for b in row),1)
        for row in body['reply_markup']['inline_keyboard']:
            for btn in row:self.assertLessEqual(len(btn.get('callback_data','').encode()),64)
        self.assertNotRegex(str(body).lower(),'резерв|заметк')
        return body
 def send(self,u,t='',a='',doc=None):
    who=dict(id=u,username='bood_project' if u==1 else 'user%d'%u)
    self.idx+=1
    msg={'message_id':self.views[u]['message_id'] if a else self.idx,'from':who,'chat':{'id':u,'type':'private'},'text':t}
    if doc:msg['document']=doc
    self.batch.append(dict({'callback_query':{'message':msg,'from':who,'data':a,'id':'button'}} if a else {'message':msg},update_id=self.idx))
    self.s.poll()
    return msg['message_id']
 def buttons(self,u):
    return [b for row in self.views[u]['reply_markup']['inline_keyboard'] for b in row]
 def choose(self,u,action):
    keys=[x.get('callback_data','')[len(self.p.prefix):] for x in self.buttons(u)]
    self.assertTrue(any(k.startswith(action) for k in keys),(action,keys))
    self.send(u,a=self.p.prefix+next(k for k in keys if k.startswith(action)))
 def register(self,u):
    self.send(u,self.link);self.choose(u,'agree')
    original=self.views[u]['message_id']
    entered=self.send(u,'Кандидат '+str(u))
    self.assertIn(('deleteMessage',dict(chat_id=u,message_id=entered)),self.logs)
    self.assertEqual(self.views[u]['message_id'],original)
    self.send(u,doc={'file_name':'resume.pdf','file_id':'resume-'+str(u)})
    for j in range(4):self.send(u,'Ответ №%d.%d'%(u,j))
    self.assertEqual(self.views[1]['text'].count('Ответ №%d.'%u),4)
 def test_two_owners(self):
    self.s.close()
    self.s=d['Session'](KEY,path=self.path,owner_id='1,2')
    self.p=self.s.p;self.s.call=self.request
    self.batch=[];self.views={};self.logs=[]
    self.assertEqual(self.p.e.owners,['1','2'])
    self.link='/start '+self.p.e.read()['invite']
    for u in (1,2):
        self.send(u,'/menu')
        self.assertEqual([b['text'] for b in self.buttons(u)],['Все кандидаты','Звонки','Стартовые задачи','Статистика','Задачи из CRM','Ссылка для кандидатов'])
    self.register(5)
    self.assertIn(2,self.views)
    self.assertIn('Кандидат 5',self.views[2]['text'])
    self.send(2,'/id')
    self.assertIn('1',self.views[2]['text']);self.assertIn('2',self.views[2]['text'])
 def test_flow(self):
    self.register(2)
    self.choose(1,'p2|invite:')
    for a in ('day:','slot:'):self.choose(2,a)
    self.choose(1,'main');self.choose(1,'calls');self.choose(1,'p2|home')
    for k in ('confirm:','tracker:','test:'):self.choose(1,'p2|'+k)
    self.choose(2,'menu')
    for i in range(3):
        for k in ('group:'+str(i),'card:','pick:'):self.choose(2,k)
    self.choose(2,'begin')
    for k in list(self.p.person()['picked'])+['extra']:
        self.choose(2,'ans:'+k);self.send(2,'Работа')
    self.choose(2,'submit');self.choose(2,'done')
    for k in ('work','work@1','work@2','work@3','decide:','hire:','accept:'):self.choose(1,'p2|'+k)
    self.assertEqual(self.p.person()['stage'],'accepted')
 def test_review_shortcut_and_directory(self):
    self.register(2)
    self.screen('main')
    self.assertNotIn('Анкеты —',self.views[1]['text'])
    self.assertEqual([b['text'] for b in self.buttons(1)][:2],['Проверить анкету  ·  1','Все кандидаты'])
    self.assertIn('Ответ №2',self.screen('new'))
    self.screen('main');self.screen('all')
    self.assertFalse(any('Ждут проверки' in b['text'] for b in self.buttons(1)))
    self.screen('p2|home');self.screen('p2|invite')
    self.screen('main')
    self.assertFalse(any('Проверить анкет' in b['text'] for b in self.buttons(1)))
    self.register(3);self.register(4);self.screen('main')
    self.assertEqual(self.buttons(1)[0]['text'],'Проверить анкеты  ·  2')
    self.assertNotIn('Анкеты —',self.views[1]['text'])
    self.assertIn('Анкеты на проверку · 2',self.screen('new'))
    self.assertNotIn('Кандидат 2',str(self.buttons(1)))
    self.screen('main')
    self.assertIn('Все кандидаты · 3',self.screen('all'))
    self.assertIn('Кандидат 2',str(self.buttons(1)))
 def test_multi(self):
    self.register(2);self.register(3)
    self.choose(1,'main');self.choose(1,'new');self.choose(1,'p2|home')
    self.assertNotIn('Ответ №3',self.views[1]['text'])
    self.choose(1,'p2|invite:')
    self.assertEqual(self.p.e.read()['people']['3']['stage'],'review')
    self.send(3,a=self.p.prefix+'p2|home')
    self.assertNotIn('Ответ №2',self.views[3]['text'])
    for u in range(4,11):self.send(u,self.link)
    self.send(1,'/menu');self.choose(1,'all');self.choose(1,'all:1')
    self.assertEqual(len(self.p.e.read()['people']),9)
 def test_fail(self):
    self.register(2)
    for k in ('refuse','why0','no0'):self.choose(1,'p2|'+k)
    self.assertNotIn('Опыт',self.views[2]['text'])
    self.assertEqual(self.p.person()['stage'],'rejected')
 def test_link(self):
    self.choose(1,'link')
    self.assertEqual(self.buttons(1)[0]['copy_text']['text'],self.p.link())
    self.send(5,'/start somethingelse')
    self.assertNotIn(5,self.views)
    self.choose(1,'main')
    self.assertEqual([b['text'] for b in self.buttons(1)],['Все кандидаты','Звонки','Стартовые задачи','Статистика','Задачи из CRM','Ссылка для кандидатов'])
 def test_invalid(self):
    self.send(2,self.link);self.choose(2,'agree')
    bad=self.send(2,'a'*101)
    self.assertNotIn(('deleteMessage',dict(chat_id=2,message_id=bad)),self.logs)
    self.send(2,'Имя');saved=self.send(2,doc={'file_name':'a.pdf','file_id':'stored'})
    self.assertIn(('deleteMessage',dict(chat_id=2,message_id=saved)),self.logs)
    for _ in range(4):self.send(2,'ответ')
    self.choose(1,'p2|resume')
    self.assertTrue(any(m=='sendDocument' and b['document']=='stored' and b['chat_id']==1 for m,b in self.logs))
 def test_restart(self):
    self.register(2);before=self.p.e.read()
    self.send(1,'/reset');self.assertIn('отключён',self.views[1]['text'])
    self.send(1,a=self.p.prefix+'clear')
    self.reboot()
    self.assertEqual(self.link,'/start '+self.p.e.read()['invite'])
    self.assertEqual(before,self.p.e.read())
 def test_network(self):
    self.send(2,self.link);self.choose(2,'agree')
    def fail(method,**data):
        if method=='editMessageText':raise OSError('Offline')
        return self.request(method,**data)
    self.s.call=fail
    with self.assertRaises(OSError):self.send(2,'Фамилия')
    self.assertEqual(self.p.person()['name'],'Фамилия')
    self.assertNotIn(('deleteMessage',dict(chat_id=2,message_id=self.idx)),self.logs)
    self.s.call=self.request
    self.s.poll()
    self.assertFalse(self.s.cleanup)
 def test_copy(self):
    self.send(2,self.link);self.choose(2,'agree');self.send(2,'Кандидат');self.send(2,doc={'file_name':'resume.docx','file_id':'resume-2'})
    for i in range(4):self.send(2,'😀'*2000)
    replies=''
    for i in range(12):
        v=self.views[1]
        self.assertLessEqual(len(v['text'].encode('utf-16-le'))//2,4096)
        replies+=v['text']
        if not any('Далее' in x['text'] for x in self.buttons(1)):break
        self.choose(1,'p2|home@'+str(i+1))
    self.assertEqual(replies.count('😀'),8000)
 def when(self,day,hour=9,minute=0):
    self.clock.return_value=int(d['dt'].datetime(2026,12,day,hour,minute,tzinfo=d['MSK']).timestamp())
 def invite(self,u=2):
    self.register(u);self.choose(1,'p%d|invite:'%u)
 def book(self,u=2):
    self.invite(u);self.choose(u,'day:');self.choose(u,'slot:')
 def proposal(self,u=2,submit=True):
    for act in ['offer:','date','picktime']+(['propose'] if submit else []):self.choose(1,'p%d|'%u+act)
 def test_monday(self):
    self.invite()
    self.assertEqual([b['text'] for b in self.buttons(2)],['Сегодня','Завтра'])
    self.choose(2,'day:2026-12-29')
    self.assertEqual([b['text'] for b in self.buttons(2)][:12],['%d:%02d'%(10+i//2,i%2*30) for i in range(12)])
    self.choose(2,'days');self.choose(2,'day:2026-12-28');self.choose(2,'slot:')
    self.assertIn('28 декабря в 10:00 МСК',self.views[2]['text'])
    self.assertIn('Сегодня, 28 декабря',self.views[1]['text'])
    self.assertIn('10:00–10:30 МСК',self.views[1]['text'])
    self.choose(1,'p2|answers');self.assertIn('Ответ №2',self.views[1]['text'])
    self.choose(1,'p2|home');self.choose(1,'main')
    self.assertIn('Кандидат 2 · 28.12 в 10:00 МСК',self.views[1]['text'])
    for screen in ('wait','all','calls'):
        self.choose(1,screen)
        self.assertTrue(any('28.12  10:00' in b['text'] for b in self.buttons(1)))
        self.choose(1,'main')
 def test_late(self):
    self.when(28,15,30);self.invite()
    self.assertEqual([b['text'] for b in self.buttons(2)],['Завтра'])
    self.when(29,11);self.choose(2,'day:')
    self.assertEqual(self.buttons(2)[0]['text'],'11:30')
    self.choose(2,'days');self.assertEqual([b['text'] for b in self.buttons(2)],['Сегодня'])
 def test_weekend(self):
    self.when(25);self.invite()
    self.assertEqual([b['text'] for b in self.buttons(2)],['Сегодня','Пн · 28.12'])
    self.when(26);self.invite(3)
    self.assertEqual([b['text'] for b in self.buttons(3)],['Пн · 28.12'])
 def test_expired_window(self):
    self.register(2);self.when(30);self.choose(1,'p2|invite:')
    self.assertEqual(self.p.person()['stage'],'reschedule')
    self.proposal();self.choose(2,'yes:')
    self.assertEqual(self.p.person()['stage'],'interview')
 def test_offer(self):
    self.book();old=self.views[2];self.proposal(submit=False)
    self.assertEqual(old,self.views[2]);self.choose(1,'p2|home')
    self.assertEqual(self.p.person()['stage'],'pending')
    self.proposal()
    self.assertIn('10:00',self.views[1]['text']);self.assertIn('10:30',self.views[1]['text'])
    self.assertEqual([b['text'] for b in self.buttons(2)],['✅ Мне подходит','Предложить другое время'])
    self.choose(2,'yes:')
    self.assertIn('28.12 в 10:30 МСК',self.views[1]['text'])
    self.assertIn('28 декабря в 10:30 по московскому времени',self.views[2]['text'])
    self.assertEqual(self.p.person()['stage'],'interview')
 def test_no(self):
    self.book();self.proposal();self.choose(2,'no:')
    self.assertIn('Кандидату не подходит',self.views[1]['text'])
    self.assertEqual(self.p.person()['stage'],'pending')
    self.choose(1,'p2|confirm:');self.proposal();self.choose(2,'no:')
    self.assertEqual(self.p.person()['stage'],'interview')
    self.assertIn('10:00',self.views[2]['text'])
 def test_invited_offer(self):
    self.invite();self.proposal();old=self.buttons(2)[0]['callback_data']
    self.proposal();self.send(2,a=old);self.assertEqual(self.p.person()['stage'],'offered')
    self.choose(2,'no:');self.assertEqual(self.p.person()['stage'],'reschedule')
    self.assertEqual(self.buttons(2),[])
 def test_stale(self):
    self.invite();self.choose(2,'day:');button=self.buttons(2)[0]['callback_data']
    self.choose(2,'days');self.send(2,a=button);self.assertEqual(self.p.person()['stage'],'invited')
    self.choose(2,'day:');self.book(3);self.send(2,a=button)
    self.assertEqual(self.p.person()['stage'],'invited')
    self.assertIn('недоступно',self.views[2]['text'])
 def test_offer_expired(self):
    self.invite();self.proposal();self.when(28,10,1);self.s.poll()
    self.assertEqual(self.p.person()['stage'],'reschedule')
    self.assertIn('Предложение истекло',self.views[1]['text'])
 def test_same_batch(self):
    self.invite();self.choose(2,'day:')
    cb=self.buttons(2)[0]['callback_data']
    self.idx+=1
    self.batch.append(dict(update_id=self.idx,callback_query={'message':{'message_id':self.views[2]['message_id'],'chat':{'id':2,'type':'private'}},'from':{'id':2},'data':cb,'id':'click'}))
    self.send(1,a=self.p.prefix+'all')
    self.assertIn('10:00–10:30 МСК',self.views[1]['text'])
 def test_resume_required_in_default_mode(self):
    self.send(2,self.link)
    self.assertNotRegex(self.views[2]['text'].lower(),'учебн|вымышлен|демо')
    self.assertIn('Резюме и ответы видит руководитель',self.views[2]['text'])
    self.choose(2,'agree');self.send(2,'Кандидат')
    self.assertNotIn('Учебное резюме',str(self.buttons(2)))
    self.assertNotIn(self.p.prefix+'fake',str(self.buttons(2)))
    self.send(2,a=self.p.prefix+'fake')
    self.send(2,'Пропустить')
    self.send(2,doc={'file_name':'resume.txt','file_id':'txt'})
    self.send(2,doc={'file_name':'resume.pdf','file_id':'large','file_size':15*1024**2+1})
    self.assertEqual(len(self.p.person()['answers']),1)
    self.assertFalse(self.p.person().get('resume'))
    self.send(2,doc={'file_name':'resume.doc','file_id':'file-2'})
    self.assertEqual(self.p.person()['resume'],'file-2')
    self.assertEqual(len(self.p.person()['answers']),2)
 def test_invalid_resume_messages_are_removed(self):
    self.send(2,self.link);self.choose(2,'agree');self.send(2,'Кандидат')
    prompt=self.views[2]['message_id']
    self.logs.clear()
    for text,file in [('не файл',None),('ссылка',None),('',{'file_name':'photo.jpg','file_id':'bad'}),
                      ('',{'file_name':'resume.pdf','file_id':'big','file_size':15*1024**2+1})]:
        mid=self.send(2,text,doc=file)
        self.assertIn(('deleteMessage',dict(chat_id=2,message_id=mid)),self.logs)
        self.assertEqual(self.views[2]['message_id'],prompt)
        self.assertIn('PDF, DOC или DOCX',self.views[2]['text'])
        self.assertEqual(self.p.person()['answers'],['Кандидат'])
        self.assertFalse(self.p.person().get('resume'))
    self.assertNotIn(('deleteMessage',dict(chat_id=2,message_id=prompt)),self.logs)
    self.assertFalse(any(m=='sendMessage' for m,_ in self.logs))
    self.send(2,doc={'file_name':'resume.PDF','file_id':'valid'})
    self.assertEqual(self.p.person()['resume'],'valid')
    self.assertIn('текущей занятости',self.views[2]['text'])
 def test_resume_media_and_repeated_hint(self):
    import io,urllib.error
    self.send(2,self.link);self.choose(2,'agree');self.send(2,'Кандидат')
    self.send(2,'текст вместо файла')
    def same_hint(method,**params):
        if method=='editMessageText':
            raise urllib.error.HTTPError('mock',400,'Bad Request',{},io.BytesIO(b'{"description":"Bad Request: message is not modified"}'))
        return self.request(method,**params)
    self.s.call=same_hint
    for kind in ('photo','voice','sticker'):
        self.idx+=1
        msg={'message_id':self.idx,'from':{'id':2},'chat':{'id':2,'type':'private'},kind:{'file_id':'media'}}
        self.batch.append(dict(message=msg,update_id=self.idx))
    mids=range(self.idx-2,self.idx+1)
    self.s.poll()
    for mid in mids:self.assertIn(('deleteMessage',dict(chat_id=2,message_id=mid)),self.logs)
    self.assertEqual(self.p.person()['answers'],['Кандидат'])
    self.assertFalse(self.p.person().get('resume'))
 def test_task_labels(self):
    tasks=self.p.e.read()['tasks']
    self.assertEqual(len(tasks),9)
    for k,t in tasks.items():
        self.assertNotIn('учебн',d['task_body'](k,t).lower())
        for old,clean in d['LEGACY_BRIEFS'].items():
            if t['brief']==clean:
                self.assertEqual(d['task_body'](k,dict(t,brief=old)),d['task_body'](k,t))
    self.assertEqual(d['task_brief']({'brief':'Учебный пример. Другой текст'}),'Учебный пример. Другой текст')
    keys=self.begin_test()
    self.choose(2,'ans:'+keys[0])
    self.assertNotIn('учебн',self.views[2]['text'].lower())
    self.assertNotIn('учебн',self.screen('p2|work').lower())
 def test_messages(self):
    self.send(2,self.link);self.assertIn('Привет! 👋 Давай знакомиться.',self.views[2]['text'])
    self.choose(2,'agree');self.assertIn('Как вас зовут?',self.views[2]['text'])
    self.send(2,'Иван Иванов');self.assertIn('актуальное резюме',self.views[2]['text'])
    self.send(2,doc={'file_name':'resume.docx','file_id':'resume-2'})
    for t in ('текущей занятости','эффективность как маркетолога','из 30 каналов','две недели'):
        self.assertIn(t,self.views[2]['text']);self.send(2,'пример')
    self.assertEqual(self.views[2]['text'],d['RECEIVED'])
    self.assertIn('Иван Иванов · Новая анкета',self.views[1]['text'])
    self.choose(1,'p2|invite:');self.assertEqual(self.views[2]['text'],d['INVITE'])
 def test_reminders(self):
    self.book();self.choose(1,'p2|confirm:')
    self.assertIn('Собеседования сегодня — 1',self.screen('main'))
    self.assertIn('Всё согласовано!',self.views[2]['text'])
    self.assertIn('Уже через час',self.views[2]['text'])
    self.when(28,9,45);self.s.poll()
    self.assertIn('через 15 минут',self.views[2]['text']);self.assertIn('через 15 минут',self.views[1]['text'])
    old=self.idx;self.s.poll();self.assertEqual(old,self.idx)
 def test_late_confirm(self):
    self.book();self.when(28,9,35);self.choose(1,'p2|confirm:')
    self.assertIn('Всё согласовано!',self.views[2]['text'])
    self.assertNotIn('через час',self.views[2]['text'])
 def screen(self,a):
    self.choose(1,a);return self.views[1]['text']
 def begin_test(self,u=2):
    self.book(u)
    for action in ('confirm','tracker','test'):self.choose(1,'p%d|%s:'%(u,action))
    self.assertIn('Твои стартовые задачи уже доступны',self.views[u]['text'])
    self.choose(u,'menu')
    for i in range(3):
        self.choose(u,'group:'+str(i));self.assertIn(d['DIRECTIONS'][i],self.views[u]['text'])
        self.choose(u,'card:');self.assertIn('Цель\n',self.views[u]['text']);self.choose(u,'pick:')
    self.assertIn('Отлично, с задачами определились!',self.views[u]['text'])
    self.choose(u,'edit');self.choose(u,'preview');self.choose(u,'begin')
    return list(self.p.person()['picked'])
 def test_live_progress_in_card(self):
    keys=self.begin_test()
    original=self.views[1]['message_id']
    self.logs.clear()
    for i,k in enumerate(keys):
        self.choose(2,'ans:'+k)
        self.send(2,'ответ' if i!=1 else '',doc=None if i!=1 else {'file_id':'pdf','file_name':'answer.pdf'})
        self.assertIn(f'выполнено {i+1} из 3',self.views[1]['text'])
        self.assertEqual(original,self.views[1]['message_id'])
        if i==0:self.reboot()
    self.choose(2,'ans:extra');self.send(2,'идея')
    self.assertIn('дополнительная задача',self.views[1]['text'])
    self.assertIn('выполнено 3 из 3',self.views[1]['text'])
    self.assertEqual(self.p.person()['stage'],'work')
    self.assertFalse(any(m=='sendMessage' and v['chat_id']==1 for m,v in self.logs))
    self.choose(2,'submit');self.choose(2,'done')
    self.assertIn('Работа сдана',self.views[1]['text'])
 def test_progress_does_not_steal_screen(self):
    k=self.begin_test()[0]
    self.screen('p2|work')
    self.choose(2,'ans:'+k);self.send(2,'первый вариант')
    self.assertIn('первый вариант',self.views[1]['text'])
    self.choose(2,'ans:'+k);self.send(2,'исправленный ответ')
    self.assertIn('исправленный ответ',self.views[1]['text'])
    self.screen('p2|home')
    self.assertIn('выполнено 1 из 3',self.views[1]['text'])
    self.screen('main');before=self.views[1]
    self.choose(2,'ans:extra');self.send(2,'идея')
    self.assertIs(self.views[1],before)
    self.register(3);before=self.views[1]
    self.choose(2,'ans:'+k);self.send(2,'другой вариант')
    self.assertIs(self.views[1],before)
 def test_progress_retry_after_disconnect(self):
    k=self.begin_test()[0]
    self.choose(2,'ans:'+k)
    def offline(method,**params):
        if method=='editMessageText' and params['chat_id']==1:raise OSError('offline')
        return self.request(method,**params)
    self.s.call=offline
    with self.assertRaises(OSError):self.send(2,'сохрани ответ')
    self.reboot()
    self.assertIn('выполнено 1 из 3',self.views[1]['text'])
    self.assertEqual(self.p.person()['results'][k]['text'],'сохрани ответ')
 def test_live_selection_in_card(self):
    self.book()
    for action in ('confirm','tracker','test'):self.choose(1,'p2|'+action+':')
    self.choose(2,'menu')
    for i in range(3):
        for action in ('group:'+str(i),'card:','pick:'):self.choose(2,action)
        self.assertIn(f'выбрано {i+1} из 3',self.views[1]['text'])
 def test_deadline_and_release(self):
    keys=self.begin_test()
    for k in [keys[0],'extra']:
        self.choose(2,'ans:'+k);self.send(2,'готово')
    self.assertIn('Выполнено — 1 из 3',self.views[2]['text'])
    self.assertFalse(set(keys)&set(self.p.e.available()))
    self.when(29);self.s.poll()
    self.assertEqual(self.views[2]['text'],d['EXPIRED'].format(count=1))
    self.assertTrue(set(keys)<=set(self.p.e.available()))
    self.screen('main');self.screen('tasks');self.screen('ready');self.screen('p2|home')
    self.assertIn('готово',self.screen('p2|work'))
 def test_stats(self):
    self.begin_test();self.screen('main')
    txt=self.screen('stats')
    for title in ('Открыли анкету','Заполнили анкету','Согласовали звонок','Перешли к трекеру','Начали работу'):
        self.assertIn(title+' — 1',txt)
    self.assertIn('Отправили на проверку — 0',txt)
    self.send(2,a=self.p.prefix+'stats');self.assertNotIn('Статистика',self.views[2]['text'])
 def test_manage(self):
    self.screen('tasks');self.screen('catalog');self.screen('pool0');self.screen('item:crm')
    self.assertIn('Скрыто',self.screen('hide:crm'))
    self.assertFalse(self.p.e.read()['tasks']['crm']['live'])
    self.assertIn('Свободно',self.screen('restore:crm'))
    self.assertTrue(self.p.e.read()['tasks']['crm']['live'])
 def test_submit_without_extra(self):
    keys=self.begin_test()
    for k in keys:
        self.choose(2,'ans:'+k);self.send(2,'готово')
    self.choose(2,'submit');self.assertEqual(self.views[2]['text'],d['SEND_CHECK'])
    self.choose(2,'done');self.assertTrue(set(keys)<=set(self.p.e.available()))
    self.assertEqual(self.views[2]['text'],d['SUBMITTED'])
    for k in ('work','work@1','work@2','decide:','refuse','why2','no2'):self.choose(1,'p2|'+k)
    self.assertEqual(self.views[2]['text'],d['REJECT'][2])
 def test_interview_refusal(self):
    self.book()
    self.choose(1,'p2|confirm');self.when(28,10,25)
    for k in ('refuse','why0','no0'):self.choose(1,'p2|'+k)
    self.assertEqual(self.views[2]['text'],d['REJECT'][1])
 def test_transfer(self):
    self.book();self.assertIn('📞 Согласование звонка',self.screen('p2|offer'))
    self.screen('p2|more:');self.screen('p2|date2026-12-30')
    self.screen('p2|picktime');self.screen('p2|propose')
    self.assertIn('30 декабря в 10:00 МСК',self.views[2]['text'])
    self.choose(2,'no:');self.assertIn(d['OTHER'],self.views[2]['text'])
 def test_slot_when_waiting_on_move(self):
    self.book();self.choose(1,'p2|confirm:');self.proposal()
    self.when(28,9,45);self.s.poll()
    self.assertIn('через 15 минут',self.views[2]['text'])
    self.assertIn('10:30',self.views[2]['text'])
    self.choose(2,'no:');self.assertEqual(self.p.person()['stage'],'interview')
 def test_task_collision(self):
    self.when(28,8)
    keys=self.begin_test(2)
    other=self.begin_test(3)
    self.assertFalse(set(keys)&set(other))
    self.assertEqual(len(self.p.e.available()),3)
    self.send(1,'/menu');self.screen('tasks');self.screen('catalog');self.screen('pool2')
    self.screen('item:channel');self.screen('hide:channel')
    self.choose(2,'ans:channel')
    self.assertIn('Цель',self.views[2]['text'])
 def test_assignment_resubmit(self):
    keys=self.begin_test()
    for v in ('старая версия','новая версия'):
        self.choose(2,'ans:'+keys[0]);self.send(2,v)
    self.assertEqual(len(self.p.person()['results']),1)
    self.assertIn('новая версия',self.screen('p2|work'))
 def test_decline_before_call(self):
    self.book()
    for k in ('confirm','refuse','why0','no0'):self.choose(1,'p2|'+k)
    self.assertEqual(self.views[2]['text'],d['REJECT'][0])
 def test_mac_locale_reschedule(self):
    import locale
    old=locale.setlocale(locale.LC_ALL)
    self.addCleanup(locale.setlocale,locale.LC_ALL,old)
    locale.setlocale(locale.LC_ALL,'C')
    self.when(29,13,4)
    self.invite()
    self.choose(2,'day:2026-12-30');self.choose(2,'slot:')
    self.assertIn('30 декабря в 10:00 МСК',self.views[2]['text'])
    self.screen('p2|offer:');self.screen('p2|date2026-12-30')
    button=next(b for b in self.buttons(1) if b['text']=='14:30')
    self.send(1,a=button['callback_data'])
    self.assertIn('Кандидат выбрал 30.12 в 10:00 МСК',self.views[1]['text'])
    self.assertIn('Предложить звонок 30.12 в 14:30 МСК?',self.views[1]['text'])
    self.screen('p2|propose')
    self.assertIn('Сможешь пообщаться 30 декабря в 14:30 МСК?',self.views[2]['text'])
    self.choose(2,'yes:')
    self.assertIn('30.12 в 14:30 МСК',self.views[1]['text'])
    self.assertIn('30 декабря в 14:30 по московскому времени',self.views[2]['text'])
    for h,m in [(13,30),(14,15)]:
        self.when(30,h,m);self.s.poll()
        for u in (1,2):self.assertIn('14:30 МСК',self.views[u]['text'])
 def test_locale_midnight(self):
    dt=d['dt']
    midnight=int(dt.datetime(2026,12,31,21,5,tzinfo=dt.timezone.utc).timestamp())
    self.assertEqual(d['fmt'](midnight),'01.01 в 00:05 МСК')
    self.assertEqual(d['when'](midnight),'1 января в 00:05')
    self.assertEqual(d['fmt'](0),'—')
 def test_deadline_both_sides(self):
    import locale
    self.addCleanup(locale.setlocale,locale.LC_ALL,locale.setlocale(locale.LC_ALL))
    locale.setlocale(locale.LC_ALL,'C')
    self.when(29,13,6)
    self.book()
    for a in ['confirm','tracker','test']:self.screen('p2|'+a)
    line='⏳ Срок сдачи — 29 декабря, 23:59 МСК'
    for u in (1,2):self.assertIn(line,self.views[u]['text'].splitlines())
    self.assertIn('выбрано 0 из 3',self.views[1]['text'])
    self.choose(2,'menu')
    for i in range(3):
        for a in ('group:'+str(i),'card:','pick:'):self.choose(2,a)
        self.assertIn(line,self.views[2]['text'].splitlines())
        self.send(1,'/menu');self.screen('all');self.screen('p2|home')
        self.assertIn('выбрано %d из 3'%(i+1),self.views[1]['text'])
    self.choose(2,'begin')
    self.assertIn('выполнено 0 из 3',self.views[1]['text'])
    for u in (1,2):self.assertIn(line,self.views[u]['text'].splitlines())
    self.assertEqual(d['deadline']({'end':0}),'')
 def submit_review(self,answer='Ответ'):
    keys=self.begin_test()
    for k in keys:
        self.choose(2,'ans:'+k);self.send(2,answer)
    self.choose(2,'submit');self.choose(2,'done')
 def offer_job(self):
    self.submit_review()
    for action in ('work','work@1','work@2','decide','hire','accept'):
        self.screen('p2|'+action)
 def test_start_date_owner_only(self):
    self.offer_job()
    self.assertIn('Выход на работу · 1',self.views[1]['text'])
    self.assertIn('Указать дату',self.buttons(1)[0]['text'])
    self.logs.clear()
    self.screen('p2|startdate')
    self.assertIn('Сегодня · 28.12',str(self.buttons(1)))
    target=next(b['callback_data'] for b in self.buttons(1) if 'setdate2027-01-02' in b['callback_data'])
    self.send(2,a=target)
    self.assertNotIn('start_date',self.p.person())
    self.assertIn('Выход на работу',self.screen('p2|setdate2027-01-02'))
    self.assertIn('02.01.2027',self.buttons(1)[0]['text'])
    self.reboot()
    self.assertEqual(self.p.person()['start_date'],'2027-01-02')
    self.screen('main');self.screen('starts');self.screen('p2|startdate')
    self.screen('p2|week2027-01-09')
    self.screen('p2|setdate2027-01-11')
    self.assertEqual(self.p.person()['start_date'],'2027-01-11')
    self.send(1,a=target)
    self.assertEqual(self.p.person()['start_date'],'2027-01-11')
    self.assertFalse(any(v.get('chat_id')==2 for m,v in self.logs))
    self.screen('main');self.screen('all')
    self.assertIn('11.01.2027',self.screen('p2|home'))
 def test_start_date_only_after_accept(self):
    self.register(2)
    with self.assertRaises(ValueError):
        self.p.e.run('admin',dict(op='start_date',uid='2',rev=self.p.person()['rev'],value='2026-12-30'))
    self.assertNotIn('start_date',self.p.person())
    self.screen('main');self.assertNotIn('Выход на работу',str(self.buttons(1)))
 def test_start_list_existing_and_pages(self):
    self.offer_job()
    state=self.p.e.read()
    for uid in range(3,10):
        state['people'][str(uid)]=dict(state['people']['2'],uid=str(uid),name='Кандидат '+str(uid))
    with self.p.e.db:self.p.e.db.execute('UPDATE state SET content=? WHERE id=1',(json.dumps(state),))
    self.send(1,'/menu');self.screen('starts')
    self.screen('p2|startdate');self.screen('p2|setdate2026-12-30')
    self.assertIn('Кандидат 2  ·  30.12.2026',str(self.buttons(1)))
    self.screen('p2|startdate');self.screen('startsfor2')
    self.assertIn('Кандидат 2  ·  30.12.2026',str(self.buttons(1)))
    self.screen('starts:0')
    self.assertNotIn('Кандидат 2  ·',str(self.buttons(1)))
 def test_clean_submission(self):
    self.submit_review()
    rows=self.views[1]['reply_markup']['inline_keyboard']
    self.assertEqual([[b['text'] for b in row] for row in rows],[['Проверить работу'],['Анкета','Главное меню']])
    self.assertEqual([b.get('style') for b in self.buttons(1)],['primary',None,None])
    self.assertIn('Работа сдана · 3 из 3',self.views[1]['text'])
    before=self.views[2]
    for step in ('answers','home','work','work@1','work@2','decide','hire','decide','retry','decide','refuse','why2','decide','work','home'):
        self.screen('p2|'+step)
    self.assertEqual(before,self.views[2])
    self.assertEqual(self.p.person()['stage'],'submitted')
 def test_repeat_confirm(self):
    self.submit_review()
    for step in ('work','work@1','work@2','decide','retry'):self.screen('p2|'+step)
    self.assertEqual(self.p.person()['attempt'],1)
    self.screen('p2|repeat')
    self.assertEqual(self.p.person()['attempt'],2)
    self.assertIn('ещё один набор задач',self.views[2]['text'])
    self.assertEqual(self.p.person()['stage'],'select')
    self.assertEqual(len(self.p.person()['previous'][0]['results']),3)
 def test_decide_last_page(self):
    self.submit_review('a'*3000)
    self.screen('p2|work')
    for page in range(1,15):
        if any(b['text']=='Принять решение' for b in self.buttons(1)):break
        self.screen('p2|work@'+str(page))
    self.assertGreater(page,1)
    self.screen('p2|decide')
    self.assertEqual(self.p.person()['stage'],'submitted')
 def test_expired_empty(self):
    self.begin_test();self.when(29);self.s.poll()
    self.assertIn('Нет сохранённых ответов',self.views[1]['text'])
    self.screen('p2|decide');self.screen('p2|home')
 def test_persist_answers_stats_and_owner(self):
    self.submit_review('проверить сохранность')
    self.screen('p2|work');self.screen('p2|work@1');self.screen('p2|work@2');self.screen('p2|decide');self.screen('p2|hire');self.screen('p2|accept')
    self.register(3)
    for action in ('refuse','why2','no2'):self.screen('p3|'+action)
    expected=self.p.e.read()
    self.send(1,'/menu');stats=self.screen('stats')
    self.assertIn('Открыли анкету — 2',stats)
    self.assertIn('Отправили на проверку — 1',stats)
    self.assertIn('Продолжили работу — 1',stats)
    self.assertIn('Получили отказ — 1',stats)
    self.reboot()
    self.assertEqual(self.p.owner,'1')
    self.assertIsNone(self.p.owner_code)
    self.assertEqual(self.p.e.read(),expected)
    self.screen('main')
    self.assertEqual(self.screen('stats'),stats)
    self.assertNotIn(KEY.encode(),self.path.read_bytes())
    self.assertEqual(self.path.stat().st_mode & 0o777,0o600)
 def test_form_resume_and_document(self):
    self.send(2,self.link);self.reboot()
    self.choose(2,'agree');self.send(2,'Человек')
    self.send(2,doc={'file_name':'resume.pdf','file_id':'file-resume'})
    self.send(2,'ответ');self.reboot()
    self.assertEqual(len(self.p.person()['answers']),3)
    for i in range(3):self.send(2,str(i))
    self.reboot();self.choose(1,'p2|resume')
    self.assertTrue(any(m=='sendDocument' and b['document']=='file-resume' for m,b in self.logs))
 def test_offer_after_restart(self):
    self.book();self.proposal()
    offer=self.p.person()['slot'];prev=self.p.person()['prior_slot']
    self.reboot()
    e=self.p.e
    available=d['slots'](int(self.clock.return_value),e.cfg,e.people)
    self.assertNotIn(prev,available);self.assertNotIn(offer,available)
    self.choose(2,'yes:');self.reboot()
    self.assertEqual(self.p.person()['slot'],offer)
    self.assertEqual(self.p.person()['stage'],'interview')
    self.when(28,9,30)
    self.reboot()
    self.assertIn('через час',self.views[2]['text'])
    old=self.idx;self.reboot();self.assertEqual(self.idx,old)
 def test_busy_and_deadline_after_restart(self):
    keys=self.begin_test()
    self.choose(2,'ans:'+keys[0]);self.reboot()
    self.send(2,doc={'file_name':'file.pdf','file_id':'file-output'})
    self.reboot()
    self.assertFalse(set(keys)&set(self.p.e.available()))
    self.assertEqual(self.p.person()['results'][keys[0]]['file'],'file-output')
    self.when(29);self.reboot()
    self.assertEqual(self.p.person()['stage'],'expired')
    self.assertTrue(set(keys)<=set(self.p.e.available()))
    self.screen('p2|work');self.screen('p2|file0:')
    self.assertTrue(any(m=='sendDocument' and b['document']=='file-output' for m,b in self.logs))
 def test_catalog_toggle_sticks(self):
    for a in ('tasks','catalog','pool0','item:crm','hide:crm'):self.screen(a)
    self.reboot();self.assertFalse(self.p.e.read()['tasks']['crm']['live'])
    self.assertNotIn('crm',self.p.e.available())
 def test_existing_database_protected(self):
    with self.assertRaises(d['StorageError']):d['Session'](KEY,path=self.path)
    self.s.close()
    with self.assertRaises(d['StorageError']):d['Session'](KEY,path=self.path,owner_id=2)
    with self.assertRaises(d['StorageError']):d['Session'](KEY,path=self.path,mode='live',owner_id=1)
    with self.assertRaises(d['StorageError']):d['Session']('9999999:'+'b'*35,path=self.path)
    self.s=d['Session']('1234567:'+'b'*35,path=self.path,owner_id=1)
    self.assertEqual(self.s.p.owner,'1')
 def test_recovery_after_failure_and_replay(self):
    self.send(2,self.link);self.choose(2,'agree')
    before=self.s.offset
    fake=dict(update_id=before+1,message={'from':{'id':2},'message_id':500,'chat':{'id':2,'type':'private'},'text':'Имя'})
    self.batch=[fake]
    def fail(method,**body):
        if method=='editMessageText':raise OSError('offline')
        return self.request(method,**body)
    self.s.call=fail
    with self.assertRaises(OSError):self.s.poll()
    self.batch=[fake];self.reboot()
    self.assertEqual(self.p.person()['answers'],['Имя'])
    self.assertEqual(self.s.offset,before+2)
    self.assertIn('резюме',self.views[2]['text'])
    self.assertEqual(self.p.e.db.execute('SELECT count(*) FROM jobs').fetchone()[0],0)
 def test_rollback_mid_update(self):
    self.send(2,self.link);self.choose(2,'agree')
    before=self.s.offset
    old=self.p.e.set_meta
    def fail(key,val):
        if key=='offset':raise sqlite3.OperationalError('disk full')
        return old(key,val)
    self.p.e.set_meta=fail
    with self.assertRaises(sqlite3.Error):self.send(2,'не записано')
    self.reboot()
    self.assertEqual(self.s.offset,before);self.assertEqual(self.p.person()['answers'],[])
 def test_process_stop(self):
    self.register(2);self.s.close()
    code="""import workflow as w,sys,os
s=w.Session('1234567:'+'x'*35,path=sys.argv[1])
s.p.e.run('admin',dict(op='toggle',value='crm'))
s.p.e.db.execute('BEGIN IMMEDIATE')
s.p.e.db.execute('DELETE FROM state')
os._exit(17)"""
    result=subprocess.run([sys.executable,'-B','-c',code,str(self.path)],cwd=ROOT)
    self.assertEqual(result.returncode,17)
    self.reboot()
    self.assertEqual(self.p.person()['stage'],'review')
    self.assertFalse(self.p.e.read()['tasks']['crm']['live'])
 def cli(self,*args,ok=True):
    result=subprocess.run([sys.executable,'-B',str(ROOT/'server.py'),*map(str,args)],cwd=ROOT,capture_output=True)
    self.assertEqual(result.returncode==0,ok,result.stderr)
 def test_online_backup_restore(self):
    self.register(2)
    copy=self.path.with_name('copy.sqlite3')
    new=self.path.with_name('restored.sqlite3')
    self.cli('--db',self.path,'backup',copy)
    self.cli('--db',self.path,'check')
    self.cli('--db',self.path,'restore',copy,ok=False)
    self.cli('--db',new,'restore',copy)
    self.cli('--db',new,'restore',copy,ok=False)
    recovered=d['Session'](KEY,path=new,owner_id=1)
    try:self.assertEqual(recovered.p.e.read(),self.p.e.read())
    finally:recovered.close()
 def test_live_no_fake_no_demo(self):
    self.s.close()
    tasks=runpy.run_path(str(ROOT/'server.py'))['catalog'](ROOT/'tasks.example.json')
    path=self.path.with_name('live.sqlite3')
    self.s=d['Session'](KEY,path=path,mode='live',owner_id=1,tasks=tasks)
    self.s.call=self.request;self.p=self.s.p
    self.send(1,'/menu')
    self.assertIn('Панель управления',self.views[1]['text'])
    self.assertEqual(self.p.e.read()['tasks'],tasks)
    self.send(2,'/start '+self.p.e.read()['invite'])
    self.assertNotIn('Учебный',self.views[2]['text'])
    self.choose(2,'agree');self.send(2,'Кандидат')
    self.assertNotIn('Учебное резюме',[b['text'] for b in self.buttons(2)])
    self.send(2,a=self.p.prefix+'fake')
    self.assertFalse(self.p.person().get('resume'))
    self.cli('validate-tasks','tasks.example.json')
 def test_reject_unknown_schema(self):
    self.s.close()
    db=sqlite3.connect(self.path)
    db.execute('PRAGMA user_version=999');db.close()
    with self.assertRaises(d['StorageError']):d['Session'](KEY,path=self.path)
 def test_empty_db_never_reinitialized(self):
    bad=self.path.with_name("truncated.sqlite3")
    bad.touch()
    with self.assertRaises(d["StorageError"]):d["Session"](KEY,path=bad)
    self.assertEqual(bad.stat().st_size,0)
 def test_bound_owner_id(self):
    self.reboot()
    self.send(1,"/id")
    self.assertEqual(self.views[1]["text"],"Telegram ID руководителя\n\n1")
    self.send(2,"/id")
    self.assertNotIn(2,self.views)
 def test_inbox_and_return(self):
    self.submit_review()
    self.book(3)
    self.register(4)
    self.send(1,'/menu')
    self.assertEqual(self.buttons(1)[0]['text'],'Требуют внимания  ·  3')
    self.screen('inbox')
    self.assertEqual([b['text'].split('  ·')[0] for b in self.buttons(1)[:3]],['Кандидат 3','Кандидат 4','Кандидат 2'])
    self.screen('p3|home');self.screen('p3|confirm');self.screen('inbox:0')
    self.assertNotIn('Кандидат 3',str(self.buttons(1)))
    self.screen('p2|home');self.screen('p2|work');self.screen('p2|home');self.screen('inbox:0')
    self.assertIn('Требуют внимания · 2',self.views[1]['text'])
 def test_back_second_page(self):
    for u in range(2,10):self.register(u)
    self.send(1,'/menu')
    self.screen('all');self.screen('all:1')
    labels=self.buttons(1)
    self.screen('p8|home');self.reboot();self.screen('p8|invite');self.screen('all:1')
    self.assertEqual([b['callback_data'] for b in labels],[b['callback_data'] for b in self.buttons(1)])
 def test_review_pages(self):
    keys=self.begin_test()
    for i,k in enumerate(keys[::-1]):
        self.choose(2,'ans:'+k);self.send(2,'Ответ по задаче '+k,doc={'file_name':'file.pdf','file_id':'doc'+k})
    self.choose(2,'submit');self.choose(2,'done')
    for i,k in enumerate(keys):
        text=self.screen('p2|work'+('@'+str(i) if i else ''))
        self.assertIn('Ответ по задаче '+k,text)
        self.assertEqual(text.count('Ответ по задаче'),1)
        self.assertEqual(any(b['text']=='Принять решение' for b in self.buttons(1)),i==2)
        self.screen('p2|file')
        self.assertEqual([b['document'] for m,b in self.logs if m=='sendDocument'][-1],'doc'+k)
 def test_paid_start_and_decision(self):
    self.book();self.screen('p2|confirm');self.screen('p2|tracker')
    self.assertIn('Работа оплачивается с первого дня.',self.views[2]['text'])
    self.assertIn('Илья',self.views[2]['text'])
    self.assertNotIn('тестов',self.views[2]['text'].lower())
    self.screen('p2|test')
    self.assertIn('тайм-трекер',self.views[2]['text'])
    self.screen('main')
    self.assertIn('Стартовые задачи',self.screen('tasks'))
    self.assertIn('Начало работы',self.screen('tests'))
 def test_old_default_and_custom_rejection(self):
    self.register(2)
    for prior,expected in [(d['LEGACY_OUTCOME'],d['REJECT'][2]),('Свой ответ','Свой ответ')]:
        s=self.p.e.read()
        s['settings']['reject'][2]=prior
        with self.p.e.db:self.p.e.db.execute('UPDATE state SET content=? WHERE id=1',(json.dumps(s),))
        self.reboot()
        s['settings']['reject'][2]=expected
        self.assertEqual(s,self.p.e.read())
 def test_new_decision_texts(self):
    self.submit_review()
    for step in ('work','work@1','work@2','decide','retry','decide','hire','accept'):
        self.assertNotIn('тест',self.screen('p2|'+step).lower())
    self.assertIn('Продолжаем работать вместе',self.views[2]['text'])
    self.assertIn('оплаты отработанного времени',d['REJECT'][2])
    self.assertNotIn('тест',d['REJECT'][2].lower())
 def test_crm_catalog_and_handout(self):
    import re as _re
    pool={'crm_t1':{'id':'crm_t1','title':'Разбор лидов','text':'Разбор лидов\n\nПосмотри заявки и предложи, где теряются обращения. Контакт: [скрыто]'}}
    self.p.e.run('syncpool',pool)
    self.send(1,'/menu')
    self.assertIn('Задачи из CRM',[b['text'] for b in self.buttons(1)])
    self.choose(1,'crm')
    self.assertIn('Задачи из CRM · 1',self.views[1]['text'])
    self.assertIn('Разбор лидов',[b['text'] for b in self.buttons(1)])
    self.choose(1,'crmitem:')
    self.assertIn('Получить ссылку для кандидата',[b['text'] for b in self.buttons(1)])
    self.choose(1,'handout:')
    m=_re.search(r'start=([A-Za-z0-9_-]+)',self.views[1]['text'])
    self.assertTrue(m)
    tok=m[1]
    self.assertIn('Что увидит кандидат',self.views[1]['text'])
    self.assertEqual(self.buttons(1)[0]['copy_text']['text'],'https://t.me/'+d['BOT']+'?start='+tok)
    self.send(5,'/start '+tok)
    self.assertIn('Разбор лидов',self.views[5]['text'])
    self.assertIn('где теряются обращения',self.views[5]['text'])
    self.assertNotIn('5',self.p.e.read()['people'])
 def test_handout_survives_restart(self):
    pool={'crm_x':{'id':'crm_x','title':'Задача X','text':'Задача X\n\nСделай обзор рынка.'}}
    self.p.e.run('syncpool',pool)
    self.send(1,'/menu');self.choose(1,'crm');self.choose(1,'crmitem:');self.choose(1,'handout:')
    import re as _re
    tok=_re.search(r'start=([A-Za-z0-9_-]+)',self.views[1]['text'])[1]
    self.reboot()
    self.send(7,'/start '+tok)
    self.assertIn('Сделай обзор рынка',self.views[7]['text'])
 def test_handout_bad_link(self):
    self.send(6,'/start nope')
    self.assertNotIn(6,self.views)
    self.assertNotIn('6',self.p.e.read()['people'])
 def fake_ai(self,replies):
    import review
    from types import SimpleNamespace
    self.ai_calls=[]
    def run(inputs,load):
        self.ai_calls.append(inputs)
        answer=replies.pop(0)
        if isinstance(answer,Exception):raise answer
        return answer
    self.s.assistant=SimpleNamespace(enabled=lambda:True,run=run,snapshot=review.snapshot)
 def fill_ai_form(self):
    self.send(2,self.link)
    self.assertEqual(self.views[2]['text'],self.p.e.read()['settings']['intro'])
    self.assertNotRegex(self.views[2]['text'],r'ИИ|OpenAI|ChatGPT')
    self.assertEqual([b['text'] for b in self.buttons(2)],['Заполнить анкету'])
    self.assertNotIn('По желанию',self.views[2]['text'])
    self.choose(2,'agree_form')
    self.assertTrue(self.p.person()['ai_review'])
    self.send(2,'Не передавать имя')
    self.send(2,doc=dict(file_name='private.pdf',file_id='fake-id'))
    for i in range(4):self.send(2,'Ответ '+str(i))
 def pump(self):
    for _,future in list(self.s.pending.values()):
        try:future.result(timeout=2)
        except RuntimeError:pass
    self.s.poll()
 def test_ai_legacy_no_ai_stays_off(self):
    self.fake_ai([])
    self.send(2,self.link)
    self.send(2,a=self.p.prefix+'agree')
    self.send(2,'Пример')
    self.send(2,doc={'file_name':'profile.pdf','file_id':'demo'})
    for i in range(4):self.send(2,'Ответ')
    self.assertFalse(self.p.person()['ai_review'])
    self.assertFalse(self.ai_calls)
    self.assertNotIn('Разбор ИИ',str(self.buttons(1)))
 def test_ai_follow_and_report(self):
    self.fake_ai([['Первое уточнение?','Второе уточнение?','Лишний вопрос?'],'Только руководителю','Разбор работы'])
    self.fill_ai_form();self.pump()
    self.assertIn('Первое уточнение',self.views[2]['text'])
    self.send(2,'Один');self.send(2,'Два')
    self.assertEqual(self.p.person()['stage'],'review')
    self.screen('p2|analysis');self.pump()
    self.assertIn('Только руководителю',self.views[1]['text'])
    self.assertNotIn('Только руководителю',str(self.p.e.snapshot('hr')))
    self.assertNotIn('Не передавать имя',str(self.ai_calls))
    self.assertNotIn('fake-id',str(self.ai_calls[0]))
    self.assertEqual(self.ai_calls[1][2],[('resume','fake-id')])
    self.send(2,a=self.p.prefix+'p2|analysis')
    self.assertNotIn('Только руководителю',self.views[2]['text'])
    self.screen('p2|home')
    self.register=lambda u:None
    self.submit_review();self.pump()
    self.assertEqual(len(self.ai_calls[2][1]['work']),3)
    self.assertNotIn('fake-id',str(self.ai_calls[2]))
    self.screen('p2|analysis')
    self.assertIn('Разбор работы',self.views[1]['text'])
    self.assertEqual(self.p.person()['stage'],'submitted')
    self.reboot()
    self.assertEqual(self.p.person()['analysis']['work'],'Разбор работы')
 def test_ai_failure_does_not_block_application(self):
    self.fake_ai([RuntimeError('secret'),RuntimeError('secret')])
    self.fill_ai_form();self.pump();self.pump();self.pump()
    self.assertEqual(self.p.person()['stage'],'review')
    self.assertIn('Разбор недоступен',self.screen('p2|analysis'))
    self.assertNotIn('secret',str(self.logs))
 def test_ai_offline_while_waiting(self):
    self.fake_ai([['Нужен пример?']])
    self.fill_ai_form()
    self.s.assistant.enabled=lambda:False
    self.pump()
    self.assertEqual(self.p.person()['stage'],'review')
    self.assertNotIn('analysis',self.p.person())
 def test_follow_generation(self):
    import review
    from unittest.mock import patch
    first='Как ты связал рост записей на 37% именно с рекламой у блогера?'
    second='Как проверишь, что аудитория двух выбранных каналов живая?'
    sample=dict(questions=['Имя','Файл','Опыт','Площадки'],
                answers=['Имя','Файл','Блогер дал рост записей на 37%','Выберу два крупных канала'],resume='private')
    inputs=review.snapshot(sample,{'kind':'follow'},None,None)
    self.assertEqual(inputs[1],{'answers':[('Опыт',sample['answers'][2]),('Площадки',sample['answers'][3])]})
    self.assertEqual(inputs[2],[])
    with patch.object(review,'enabled',return_value=True),patch.object(review.subprocess,'run') as mock:
        mock.return_value.stdout=json.dumps(dict(text=json.dumps([first,first.upper(),second,'Какой третий вопрос?'])))
        self.assertEqual(review.run(inputs,None),[first,second])
        packet=json.loads(mock.call_args.kwargs['input'])
        self.assertNotIn('options',packet['data'])
        self.assertNotIn(first,packet['instructions'])
        mock.return_value.stdout=json.dumps({'error':'offline'})
        self.assertEqual(review.run(inputs,None),[])
    decimal='Как ты узнал, откуда пришли заявки по 2.50 рубля?'
    self.assertEqual(review.follow_questions(json.dumps([decimal]),[]),[decimal])
    for malformed in ['[]','Вопрос?',None,'{"q":"Что было дальше?"}','["numbers","cost"]']:
        self.assertEqual(review.follow_questions(malformed,[]),[])
    for unsafe in ['Какой у тебя пароль?', 'Дай номер телефона?', 'Какой у тебя возраст?', 'Перейди на https://example.org?',
                   'Как дела? Что нового?', 'Какой ответ\\nдашь?', 'На какой адрес @user отправить?', 'А'*221+'?', first]:
        self.assertEqual(review.follow_questions(json.dumps([unsafe,second]),[(first,'Ответ')]),[second])
 def test_zero_generated_questions(self):
    self.fake_ai([[],'Разбор'])
    self.fill_ai_form();self.pump()
    self.assertEqual(self.p.person()['stage'],'review')
    self.assertEqual(len(self.p.person()['questions']),6)
 def test_one_generated_question(self):
    q='Как ты определил, что именно новый пост привёл 17 гостей?'
    self.fake_ai([[q],'Разбор'])
    self.fill_ai_form();self.pump()
    self.assertIn(q,self.views[2]['text'])
    self.send(2,'У каждого поста отдельный промокод.')
    self.pump()
    self.assertEqual(self.p.person()['stage'],'review')
    self.assertEqual(self.ai_calls[1][1]['answers'][-1],(q,'У каждого поста отдельный промокод.'))
    self.assertEqual(len(self.ai_calls),2)
 def test_ai_attachment_fallback(self):
    import review
    from unittest.mock import patch
    with patch.object(review,'enabled',return_value=True),patch.object(review.subprocess,'run') as mock:
        mock.return_value.stdout=json.dumps(dict(text='Проверь цифры'))
        output=review.run((review.FORM,{},[('resume','fake-id')]),None)
        self.assertIn('Файлы не проверены',output)
        self.assertNotIn('fake-id',str(mock.call_args))
 def test_ai_file_scope(self):
    import review,io
    from unittest.mock import Mock
    opener=Mock();opener.open.return_value=io.BytesIO(b'%PDF-Fake')
    for bad in ('../file.pdf','documents/../file.pdf','https://bad/path.pdf','documents/file.zip'):
        with self.assertRaises(ValueError):
            review.attachment(opener,KEY,lambda *a,**k:dict(file_path=bad),'id','resume',90)
    opener.open.assert_not_called()
    item,n=review.attachment(opener,KEY,lambda *a,**k:dict(file_path='documents/test.pdf'),'id','resume',90)
    self.assertEqual(n,9)
    self.assertNotIn(KEY,str(item))
    self.assertEqual(item['filename'],'resume.pdf')

 def test_server_ai_live(self):
    import io, server, urllib.request
    from unittest.mock import patch
    self.s.close()
    env=dict(DAB_AI='openai',OPENAI_API_KEY='synthetic-test-key',DAB_OWNER_ID='1',
             DAB_MODE='live',DAB_TASKS_FILE=str(ROOT/'tasks.example.json'))
    path=self.path.with_name('live.sqlite3')
    with patch.dict(os.environ,env,clear=True):
        self.s=server.Session(KEY,assistant=server.configured_ai(),**server.config(path))
    self.p=self.s.p
    self.link='/start '+self.p.e.read()['invite']
    self.s.call=lambda method,**kw: (dict(file_path='documents/file.pdf') if method=='getFile'
                                     else self.request(method,**kw))
    self.send(1,'/menu')
    q='Какие данные показали, что реклама привела клиентов?'
    answers=iter([json.dumps([q,q,'Как ты считал стоимость заявки?','Что ещё сделал?']),
                  'Сводка для руководителя','Проверка заданий'])
    requests=[]
    def respond(req, timeout):
        if isinstance(req,str):
            self.assertTrue(req.startswith('https://api.telegram.org/file/'))
            return io.BytesIO(b'%PDF-Example')
        self.assertEqual(req.full_url,'https://api.openai.com/v1/responses')
        self.assertEqual(req.get_header('Authorization'),'Bearer synthetic-test-key')
        body=json.loads(req.data)
        self.assertFalse(body['store'])
        self.assertEqual(body['model'],'gpt-5.4-mini')
        requests.append(body)
        reply=dict(status='completed',output=[dict(type='reasoning'),dict(type='message',
                   role='assistant',content=[dict(type='output_text',text=next(answers))])])
        return io.BytesIO(json.dumps(reply).encode())
    with patch.object(urllib.request,'build_opener') as build:
        build.return_value.open.side_effect=respond
        self.fill_ai_form()
        self.pump()
        self.assertIn(q,self.views[2]['text'])
        self.send(2,'UTM');self.send(2,'Расходы разделил на число заявок')
        self.pump()
        self.assertIn('Сводка для руководителя',self.screen('p2|analysis'))
        self.assertNotIn('Сводка для руководителя',str(self.views[2]))
        self.screen('p2|home')
        self.register=lambda u:None
        self.submit_review();self.pump()
        self.assertIn('Проверка заданий',self.screen('p2|analysis'))
    self.assertEqual(len(requests),3)
    for secret in [KEY,'fake-id','private.pdf','Не передавать имя','synthetic-test-key']:
        self.assertNotIn(secret,str(requests))
    self.assertEqual(len(requests[0]['input'][0]['content']),1)
    self.assertIn('Ответ 3',requests[0]['input'][0]['content'][0]['text'])
    self.assertIn('UTM',requests[1]['input'][0]['content'][0]['text'])
    self.assertEqual(requests[1]['input'][0]['content'][1]['filename'],'resume.pdf')
    self.assertEqual(len(json.loads(requests[2]['input'][0]['content'][0]['text'])['work']),3)
    self.assertNotIn('synthetic-test-key',self.path.read_bytes().decode('latin1'))
 def test_server_ai_late_question(self):
    self.fake_ai([['Какие данные использовал?'],'Отчёт'])
    self.fill_ai_form()
    self.clock.return_value+=26
    self.pump()
    self.assertEqual(self.p.person()['stage'],'review')
    self.assertNotIn('Какие данные использовал?',self.views[2]['text'])
 def test_server_ai_configuration(self):
    import server
    from unittest.mock import patch
    with patch.dict(os.environ,{'OPENAI_API_KEY':'unrelated-test-key'},clear=True):
        self.assertIsNone(server.configured_ai())
        os.environ['DAB_AI']='openai'
        path=self.path.with_name('provider.key')
        os.environ['DAB_OPENAI_KEY_FILE']=str(path)
        with self.assertRaises(server.StorageError):server.configured_ai()
        path.write_text('another-test-key\n')
        self.assertEqual(server.configured_ai()._key,'another-test-key')
        os.environ['DAB_OPENAI_MODEL']='bad\nmodel'
        with self.assertRaises(server.StorageError):server.configured_ai()
 def test_server_ai_errors_redacted(self):
    import server_ai,review,io,contextlib,urllib.error
    from unittest.mock import patch
    ai=server_ai.OpenAIReview('private-key','model')
    logs=io.StringIO()
    with patch('urllib.request.build_opener') as build,contextlib.redirect_stderr(logs):
        for code in [400,401,429,500]:
            build.return_value.open.side_effect=urllib.error.HTTPError('url',code,'private-message',{},io.BytesIO(b'private-data'))
            self.assertIsNone(ai.run((review.FORM,{},[]),None))
        build.return_value.open.side_effect=TimeoutError('private-message')
        self.assertIsNone(ai.run((review.FOLLOW,{'answers':[]},[]),None))
    self.assertIn('429',logs.getvalue())
    self.assertNotIn('private',logs.getvalue())
    for invalid in [{},{'status':'incomplete'},{'status':'completed','output':[{'type':'message',
                    'role':'assistant','content':[{'type':'refusal'}]}]}]:
        with self.assertRaises(ValueError):server_ai.response_text(invalid)
 def test_server_ai_check(self):
    import server,io,contextlib
    from unittest.mock import patch
    env={'DAB_AI':'openai','OPENAI_API_KEY':'synthetic-test-key'}
    with patch.dict(os.environ,env,clear=True),patch.object(sys,'argv',['server.py','check-ai']), \
         patch('urllib.request.build_opener') as build,patch.object(server,'Session') as session, \
         contextlib.redirect_stderr(io.StringIO()):
        reply=dict(status='completed',output=[dict(type='message',role='assistant',
                   content=[dict(type='output_text',text='OK')])])
        build.return_value.open.return_value=io.BytesIO(json.dumps(reply).encode())
        self.assertEqual(server.main(),0)
        build.return_value.open.assert_called_once()
        session.assert_not_called()

if __name__=='__main__'  :unittest.main()

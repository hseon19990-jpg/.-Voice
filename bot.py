import asyncio
import logging
import signal
import secrets
from dataclasses import dataclass
from time import monotonic

import httpx
from config import Config
from telegram_api import Telegram, APIError
from engines import Engines, EngineError, NAMES
from audio import normalize, MAX_FILE_BYTES

log=logging.getLogger('voice_test_bot')
# Test session stays in RAM only; no saved voice profiles or recordings.
SAMPLE_TTL=1800


def button(text,callback_data):
    return {'text':text,'callback_data':callback_data}


@dataclass
class Session:
    engine: str='chatterbox'
    consent: bool=False
    sample: bytes|None=None
    sample_time: float=0
    duration: float=0
    last_text: str=''
    nonce: str=''

    def clear(self):
        self.consent=False; self.sample=None; self.sample_time=0; self.duration=0; self.last_text=''; self.nonce=secrets.token_hex(4)

    def valid(self):
        if self.sample is not None and monotonic()-self.sample_time>SAMPLE_TTL:
            self.clear()
        return self.sample is not None and self.consent


class Bot:
    def __init__(self,cfg,tg,engines):
        self.cfg=cfg; self.tg=tg; self.engines=engines
        self.s=Session(); self.s.clear()
        self.job=None

    def owner(self,user,chat):
        return user.get('id')==self.cfg.owner_id and chat.get('id')==self.cfg.owner_id and chat.get('type')=='private'

    def busy(self): return self.job is not None and not self.job.done()

    def menu(self):
        s=self.s
        mark=lambda k:'✅ ' if s.engine==k else ''
        rows=[[button(mark('chatterbox')+'Chatterbox','engine:chatterbox'),button(mark('xtts')+'XTTS-v2','engine:xtts')],
              [button('🎙 تسجيل جديد','new'),button('🔎 حالة المحركين','status')]]
        if s.valid() and s.last_text:
            rows.append([button('🔁 نفس النص بالمحرك الحالي',f'repeat:{s.nonce}')])
        if s.valid() and s.last_text:
            rows.append([button('🔄 تبديل وتجربة نفس النص',f'compare:{s.nonce}')])
        rows.append([button('🗑 حذف التسجيل','clear'),button('ℹ️ التعليمات','help')])
        return rows

    async def home(self,chat):
        await self.tg.say(chat,'🎙 مختبر استنساخ الأصوات — خاص بالمالك\n\nالمحرك الحالي: '+NAMES[self.s.engine]+'\n'+('التسجيل جاهز. أرسل النص الذي تريد توليده.' if self.s.valid() else 'اضغط تسجيل جديد، ثم أرسل تسجيلًا واضحًا مدته 10–15 ثانية.'),self.menu())

    async def new(self,chat):
        if self.busy(): return await self.tg.say(chat,'انتظر انتهاء التوليد الحالي أولًا.')
        self.s.clear()
        await self.tg.say(chat,'قبل إرسال التسجيل: استخدم صوتك أو صوت شخص وافق صراحة على الاستنساخ والتجربة الشخصية. لا تستخدم الصوت لانتحال الشخص أو التضليل. تُعالج العينات في خدماتك على Railway؛ تحذف من ذاكرة البوت بعد 30 دقيقة من تسجيلها عند الاستخدام التالي، أو عند حذفها/إعادة التشغيل. لا ترسل معلومات حساسة.\n\nXTTS-v2 للتجربة الشخصية غير التجارية فقط.',[[button('✅ أؤكد الموافقة',f'consent:{self.s.nonce}'),button('إلغاء','clear')]])

    async def receive(self,chat,msg):
        if self.busy(): return await self.tg.say(chat,'انتظر انتهاء التوليد الحالي.')
        self.s.valid() # expire previous sample
        if not self.s.consent:
            return await self.new(chat)
        media=msg.get('voice') or msg.get('audio') or msg.get('document')
        if not media: return
        if media.get('file_size',0)>MAX_FILE_BYTES:
            return await self.tg.say(chat,'حجم الملف كبير. أرسل تسجيلًا من 10–15 ثانية.')
        if 'document' in msg and not (media.get('mime_type','').startswith('audio/') or media.get('file_name','').lower().endswith(('.mp3','.wav','.ogg','.m4a','.opus','.flac'))):
            return await self.tg.say(chat,'أرسل ملفًا صوتيًا أو رسالة صوتية فقط.')
        await self.tg.say(chat,'⏳ أتحقق من التسجيل...')
        try:
            raw=await self.tg.download(media['file_id'],MAX_FILE_BYTES)
            sample,duration=await normalize(raw)
        except ValueError as exc:
            if str(exc).startswith('duration:'):
                return await self.tg.say(chat,'التسجيل ليس بطول 10–15 ثانية. أرسل تسجيلًا مناسبًا.')
            return await self.tg.say(chat,'تعذر قراءة التسجيل. حاول بصيغة صوتية أخرى.')
        except (APIError,httpx.HTTPError,asyncio.TimeoutError):
            return await self.tg.say(chat,'تعذر تحميل التسجيل. حاول مجددًا.')
        self.s.sample=sample; self.s.duration=duration; self.s.sample_time=monotonic(); self.s.last_text=''; self.s.nonce=secrets.token_hex(4)
        await self.tg.say(chat,f'✅ التسجيل جاهز ({duration:.1f} ثوانٍ).\nأرسل الآن النص، بحد أقصى {self.cfg.max_chars} حرفًا.\nالمحرك: {NAMES[self.s.engine]}',self.menu())

    async def start_job(self,chat,text):
        if self.busy(): return await self.tg.say(chat,'⏳ توجد عملية توليد جارية. انتظر وصولها.')
        if not self.s.valid(): return await self.new(chat)
        if not 1<=len(text)<=self.cfg.max_chars:
            return await self.tg.say(chat,f'أرسل نصًا من 1 إلى {self.cfg.max_chars} حرفًا.')
        self.s.last_text=text
        engine=self.s.engine; sample=self.s.sample
        await self.tg.say(chat,f'⏳ جاري التوليد عبر {NAMES[engine]}...\nقد يستغرق الطلب الأول عدة دقائق بسبب تحميل النموذج؛ المعالجة على CPU قد تكون بطيئة. يمكنك انتظار النتيجة.')
        self.job=asyncio.create_task(self.generate(chat,engine,sample,text))

    async def generate(self,chat,engine,sample,text):
        try:
            start=monotonic()
            audio=await self.engines.generate(engine,sample,text)
            elapsed=monotonic()-start
            await self.tg.voice(chat,audio)
            await self.tg.say(chat,f'✅ صوت مُولّد بالذكاء الاصطناعي عبر {NAMES[engine]}\nالمدة الإجمالية: {elapsed:.1f} ثانية.\nاختر المحرك الآخر وأعد تجربة النص نفسه للمقارنة.',self.menu())
        except EngineError as e:
            messages={401:'تحقق من ENGINE_TOKEN المتطابق في الخدمتين.',403:'الخدمة رفضت الطلب؛ تحقق من إعدادات الترخيص والمصادقة.',422:'الخدمة رفضت عينة الصوت أو النص.',429:'محرك الصوت مشغول، حاول مرة أخرى.',500:'حدث خطأ داخل النموذج. راجع Deploy Logs لخدمة المحرك.',503:'الخدمة غير جاهزة أو لم يتم تحميل النموذج بعد.'}
            await self.tg.say(chat,f'⚠️ {messages.get(e.status,"تعذر توليد الصوت.")} (HTTP {e.status})',self.menu())
        except httpx.TimeoutException:
            await self.tg.say(chat,'⚠️ تجاوز التوليد مدة الانتظار. قد يكون النموذج ما زال يحمّل الملفات أو يحتاج موارد أقوى. راجع Deploy Logs.',self.menu())
        except (httpx.HTTPError,APIError):
            await self.tg.say(chat,'⚠️ تعذر الاتصال بالمحرك أو إرسال الصوت. تحقق من عنوان الخدمة وسجلات Railway.',self.menu())
        except Exception as e:
            log.warning('Generation error: %s',type(e).__name__)
            try: await self.tg.say(chat,'⚠️ خطأ غير متوقع. راجع سجلات التشغيل.')
            except Exception: pass

    async def status(self,chat):
        a,b=await asyncio.gather(self.engines.status('chatterbox'),self.engines.status('xtts'))
        await self.tg.say(chat,f'Chatterbox: {a}\nXTTS-v2: {b}\nالاتصال لا يضمن نجاح التوليد الفعلي.',self.menu())

    async def help(self,chat):
        await self.tg.say(chat,'1. اضغط تسجيل جديد وأكد الموافقة.\n2. أرسل تسجيلًا 10–15 ثانية.\n3. اختر المحرك وأرسل نصًا عربيًا.\n4. اضغط تبديل وتجربة نفس النص للمقارنة.\n5. اضغط حذف التسجيل عند الانتهاء.\n\n/start القائمة · /new تسجيل جديد · /clear حذف العينة · /status حالة الخدمات · /help التعليمات\nالبوت خاص بالمالك، بلا دفع أو ElevenLabs حاليًا. محركات الاستنساخ لا تضمن تطابقًا كاملًا.',self.menu())

    async def clear(self,chat):
        if self.busy(): return await self.tg.say(chat,'انتظر انتهاء التوليد قبل حذف التسجيل.')
        self.s.clear()
        await self.tg.say(chat,'🗑 تم حذف العينة والنص من جلسة البوت. الرسائل المرسلة سابقًا تبقى في Telegram.',self.menu())

    async def callback(self,chat,data):
        if data.startswith('engine:') and data.split(':')[1] in NAMES:
            self.s.engine=data.split(':')[1]
            return await self.home(chat)
        if data=='new': return await self.new(chat)
        if data=='clear': return await self.clear(chat)
        if data=='status': return await self.status(chat)
        if data=='help': return await self.help(chat)
        if data.startswith('consent:'):
            if data!=f'consent:{self.s.nonce}' or self.s.sample is not None: return await self.tg.say(chat,'هذا الزر قديم. اضغط تسجيل جديد.')
            self.s.consent=True
            return await self.tg.say(chat,'أرسل تسجيلًا نظيفًا من 10–15 ثانية الآن.')
        if data.startswith(('repeat:','compare:')):
            if self.busy(): return await self.tg.say(chat,'انتظر انتهاء التوليد الحالي.')
            if data.partition(':')[2]!=self.s.nonce or not self.s.valid() or not self.s.last_text:
                return await self.tg.say(chat,'هذه الجلسة انتهت أو لا يوجد نص محفوظ.')
            if data.startswith('compare:'):
                self.s.engine='xtts' if self.s.engine=='chatterbox' else 'chatterbox'
            return await self.start_job(chat,self.s.last_text)

    async def update(self,update):
        if 'callback_query' in update:
            q=update['callback_query']; chat=(q.get('message') or {}).get('chat',{})
            if not self.owner(q.get('from',{}),chat): return await self.tg.answer(q['id'],'البوت خاص بالمالك فقط.')
            await self.tg.answer(q['id'])
            return await self.callback(chat['id'],q.get('data',''))
        msg=update.get('message',{}); chat=msg.get('chat',{})
        if not self.owner(msg.get('from',{}),chat):
            if chat.get('type')=='private' and msg.get('text','').startswith('/start'):
                await self.tg.say(chat['id'],'البوت خاص بالمالك فقط.')
            return
        if any(k in msg for k in ('voice','audio','document')): return await self.receive(chat['id'],msg)
        text=msg.get('text','').strip()
        if not text: return
        cmd=text.split()[0].split('@')[0].lower()
        commands={'/start':self.home,'/new':self.new,'/clear':self.clear,'/cancel':self.clear,'/status':self.status,'/help':self.help}
        if cmd in commands: return await commands[cmd](chat['id'])
        if text.startswith('/'): return await self.tg.say(chat['id'],'أمر غير معروف. استخدم /help.')
        return await self.start_job(chat['id'],text)

    async def run(self,stop):
        await self.tg.call('deleteWebhook',{'drop_pending_updates':False})
        await self.tg.call('setMyCommands',{'commands':[{'command':k,'description':v} for k,v in [('start','الرئيسية'),('new','تسجيل جديد'),('clear','حذف التسجيل'),('status','حالة المحركين'),('help','التعليمات')]]})
        log.info('Bot ready; polling Telegram.')
        offset=None
        while not stop.is_set():
            if not self.busy(): self.s.valid()
            try:
                params={'timeout':25,'allowed_updates':['message','callback_query']}
                if offset is not None: params['offset']=offset
                updates=await self.tg.call('getUpdates',params)
                for update in updates:
                    offset=update['update_id']+1
                    try: await self.update(update)
                    except Exception as e:
                        log.warning('Update failed: %s',type(e).__name__)
                        chat=(update.get('message') or update.get('callback_query',{}).get('message') or {}).get('chat',{})
                        if chat.get('id')==self.cfg.owner_id:
                            try: await self.tg.say(self.cfg.owner_id,'حدث خطأ. راجع Deploy Logs.')
                            except Exception: pass
            except (APIError,httpx.HTTPError) as e:
                log.warning('Polling issue: %s',type(e).__name__)
                try: await asyncio.wait_for(stop.wait(),timeout=max(3,getattr(e,'retry_after',0)))
                except asyncio.TimeoutError: pass
        if self.busy():
            self.job.cancel()
            await asyncio.gather(self.job,return_exceptions=True)
        self.s.clear()


async def main():
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    cfg=Config.from_env(); stop=asyncio.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):
        try: asyncio.get_running_loop().add_signal_handler(sig,stop.set)
        except NotImplementedError: pass
    async with httpx.AsyncClient(follow_redirects=False) as client:
        await Bot(cfg,Telegram(cfg.bot_token,client),Engines(cfg,client)).run(stop)


if __name__=='__main__':
    try: asyncio.run(main())
    except Exception as exc:
        logging.error('Startup failed: %s. Verify environment variables and Telegram token.',type(exc).__name__)
        raise SystemExit(1) from None

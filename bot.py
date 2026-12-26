import asyncio
import logging
import math
import re
import signal
import secrets
from dataclasses import dataclass, field

import httpx

from api import APIError, Eleven, Telegram, mp3_sample
from config import Config
from store import Store, now

log=logging.getLogger('voice_bot')
PAGE_SIZE=8
MAX_FILE=12*1024*1024
MAX_SAMPLES=4
PREVIEW='هلو، شلونك؟ شخبارك؟ إن شاء الله زين.'


def button(label, data):
    return {'text':label,'callback_data':data}


@dataclass
class Session:
    mode: str='idle'
    name: str=''
    consent_at: str=''
    samples: list[bytes]=field(default_factory=list)
    pending_text: str=''
    link_id: str=''
    nonce: str=field(default_factory=lambda: secrets.token_hex(4))

    def reset(self):
        self.mode='idle'
        self.name=''
        self.consent_at=''
        self.samples.clear()
        self.pending_text=''
        self.link_id=''
        self.nonce=secrets.token_hex(4)


class Bot:
    def __init__(self, cfg, tg, engine, store):
        self.cfg=cfg
        self.tg=tg
        self.engine=engine
        self.store=store
        self.session=Session()

    def owner(self, user, chat):
        return user.get('id')==self.cfg.owner_id and chat.get('type')=='private' and chat.get('id')==self.cfg.owner_id

    def home_rows(self):
        return [[button('🎙 إضافة صوت','add'),button('🎧 الأصوات','list:0')],
                [button('📝 تحويل نص إلى صوت','speak'),button('📊 الاستهلاك','usage')],
                [button('ℹ️ التعليمات','help')]]

    async def home(self,chat):
        self.session.reset()
        await self.tg.say(chat, f'أهلًا بك في بوت الأصوات الخاص بك.\n\nالأصوات: {self.store.count()}/{self.cfg.max_voices}\nأرسل أي نص، أو اختر أحد الخيارات أدناه.',self.home_rows())

    async def help(self,chat):
        await self.tg.say(chat, 'الأوامر:\n/start — الرئيسية\n/add — إضافة صوت من تسجيلات\n/voices — إدارة الأصوات وسماع عينات\n/speak — بدء تحويل النص\n/link — إضافة صوت مصرح لك به من حساب ElevenLabs\n/usage — استهلاك اليوم\n/cancel — إلغاء العملية الحالية\n/help — التعليمات\n\nأرسل أي نص مباشرة لتحويله. البوت خاص بالمالك.\nأضف فقط صوتك أو صوت شخص وافق صراحة على استنساخ صوته والاستخدام المقصود. لا تستخدمه لانتحال الشخص أو خداع الآخرين. عينات التسجيل تُرسل إلى مزود الصوت ولا تُحفظ محليًا بصورة دائمة.',self.home_rows())

    async def begin_add(self, chat, link=False):
        self.session.reset()
        if self.store.count()>=self.cfg.max_voices:
            return await self.tg.say(chat,'وصلت إلى الحد الأقصى للأصوات في البوت.')
        self.session.mode='link' if link else 'name'
        if link:
            await self.tg.say(chat,'أرسل اسم الصوت ومعرّفه من ElevenLabs مفصولين بعلامة |\nمثال: صوت ١ | abc123Example\nيجب أن يكون لديك حق استخدام الصوت في حسابك.')
        else:
            await self.tg.say(chat,'أرسل اسم الصوت الذي تريد إضافته (حتى 40 حرفًا).\nمثال: صوت عراقي 01')

    async def consent_prompt(self,chat):
        await self.tg.say(chat, f'الصوت: {self.session.name}\n\nقبل المتابعة، أكد أنك صاحب الصوت أو لديك موافقة صريحة من صاحبه على استنساخه واستخدامه في هذا البوت وإرسال تسجيلاته إلى مزود الصوت. لا تستخدم الأصوات للإيهام بأنها تسجيلات حقيقية لأصحابها.',
                          [[button('✅ أؤكد الموافقة والحقوق',f'consent:{self.session.nonce}'),button('إلغاء','cancel')]])

    async def ask_text(self,chat):
        self.session.reset()
        self.session.mode='text'
        await self.tg.say(chat, f'أرسل النص الذي تريد سماعه (حد أقصى {self.cfg.max_chars} حرفًا).\nمثال: هلو شلونك شخبارك إن شاء الله زين مشتاقلك هواي')

    async def list_voices(self,chat,page=0,pick=False):
        count=self.store.count()
        if not count:
            return await self.tg.say(chat,'لا توجد أصوات بعد. اضغط إضافة صوت أولًا.',[[button('🎙 إضافة صوت','add')]])
        maxpage=max(0,math.ceil(count/PAGE_SIZE)-1)
        page=max(0,min(page,maxpage))
        rows=[]
        for v in self.store.page(page,PAGE_SIZE):
            tag=' ⚠️' if v['pending_verification'] else ''
            rows.append([button(f"🎙 {v['name']}{tag}",f"pick:{v['id']}:{self.session.nonce}" if pick else f"voice:{v['id']}")])
        nav=[]
        prefix='choose' if pick else 'list'
        if page>0: nav.append(button('◀️ السابق',f'{prefix}:{page-1}:{self.session.nonce}' if pick else f'{prefix}:{page-1}'))
        if page<maxpage: nav.append(button('التالي ▶️',f'{prefix}:{page+1}:{self.session.nonce}' if pick else f'{prefix}:{page+1}'))
        if nav: rows.append(nav)
        rows.append([button('إلغاء','cancel'),button('الرئيسية','home')])
        await self.tg.say(chat,f"{'اختر صوتًا لنطق النص' if pick else 'قائمة الأصوات'}\nالصفحة {page+1}/{maxpage+1} · {count} صوت",rows)

    async def show_voice(self,chat,voice_id):
        v=self.store.get(voice_id)
        if v is None:
            return await self.tg.say(chat,'هذا الصوت غير موجود.')
        warning='\n⚠️ قد يطلب مزود الصوت التحقق من هذا الصوت قبل التوليد. أكمل التحقق من حسابك لدى المزود.' if v['pending_verification'] else ''
        await self.tg.say(chat,f"🎙 {v['name']}{warning}",[[button('▶️ سماع عينة',f'preview:{voice_id}')],
                                   [button('🗑 إزالة الصوت',f'delete:{voice_id}'),button('عودة','list:0')]])

    async def usage(self,chat):
        used=self.store.daily_used()
        await self.tg.say(chat,f'الأصوات: {self.store.count()}/{self.cfg.max_voices}\nالحروف المحجوزة اليوم: {used}/{self.cfg.daily_chars}\nالتوقيت: UTC. العداد محلي احترازي وليس فاتورة ElevenLabs، وقد يحتسب محاولة فاشلة. لا توجد رسوم للمستخدم في هذه النسخة.',self.home_rows())

    async def generate(self,chat,voice_id,text,preview=False):
        voice=self.store.get(voice_id)
        if voice is None:
            return await self.tg.say(chat,'الصوت غير موجود، اختر صوتًا آخر.')
        if not self.store.reserve(len(text),self.cfg.daily_chars):
            return await self.tg.say(chat,'وصلت إلى الحد اليومي لتوليد الصوت. يمكنك تعديله من متغير DAILY_CHAR_LIMIT إذا لزم.')
        await self.tg.say(chat,f"⏳ جاري توليد {'العينة' if preview else 'الرسالة'} بصوت {voice['name']}...")
        try:
            audio=await self.engine.generate(voice['provider_id'],text)
            await self.tg.voice(chat,audio)
        except (APIError,httpx.HTTPError,ValueError) as exc:
            await self.report_error(chat,exc)
            return
        if voice['pending_verification']:
            with self.store.db:
                self.store.db.execute('UPDATE voices SET pending_verification=0 WHERE id=?',(voice_id,))
        if not preview:
            self.session.reset()
            await self.tg.say(chat,'✅ تم إنشاء الصوت. أرسل نصًا جديدًا للتوليد مرة أخرى.',self.home_rows())
        else:
            await self.show_voice(chat,voice_id)

    async def report_error(self,chat,exc):
        if isinstance(exc,APIError):
            status=exc.status
            if exc.service=='ElevenLabs':
                reasons={400:'الطلب أو عينة الصوت غير مدعومة، أو لم يكتمل التحقق من الصوت.',401:'مفتاح ElevenLabs غير صالح أو بلا صلاحية كافية.',402:'لا توجد أرصدة كافية أو الخطة لا تدعم هذه العملية.',403:'العملية غير مسموح بها؛ تحقق من صلاحيات الحساب والموافقة والتحقق المطلوب.',404:'الصوت غير متاح في حساب ElevenLabs.',422:'تحقق من صيغة الملف ومتطلبات عملية الاستنساخ.',429:'تم تجاوز حد الطلبات أو الاستخدام لدى مزود الصوت.'}
                msg=reasons.get(status,'حدث خطأ لدى مزود الصوت. راجع حساب ElevenLabs وسجلات الاستخدام.')
            else:
                msg='تعذر الاتصال بتيليجرام أو إرسال الملف.'
            await self.tg.say(chat,f'⚠️ {msg}\nرمز الخطأ: {status}')
        else:
            await self.tg.say(chat,'⚠️ تعذر إكمال الطلب. تحقق من الشبكة أو صيغة الملف وحاول لاحقًا.')

    async def finish_add(self,chat):
        s=self.session
        if s.mode!='collect' or not s.consent_at or not s.samples:
            return await self.tg.say(chat,'أضف تسجيلًا واحدًا على الأقل بعد تأكيد الموافقة.')
        if self.store.count()>=self.cfg.max_voices or self.store.by_name(s.name):
            s.reset()
            return await self.tg.say(chat,'الاسم مستخدم أو وصلت إلى حد الأصوات.')
        await self.tg.say(chat,'⏳ جاري إنشاء نموذج الصوت. قد يستغرق ذلك بعض الوقت.')
        try:
            provider_id,pending=await self.engine.clone(s.name,list(s.samples))
            self.store.add_voice(s.name,provider_id,s.consent_at,pending)
        except (APIError,httpx.HTTPError,ValueError) as exc:
            return await self.report_error(chat,exc)
        name=s.name
        s.reset()
        warning='\n⚠️ يتطلب الصوت تحققًا من ElevenLabs. أكمله في حسابك قبل استخدام الصوت.' if pending else ''
        await self.tg.say(chat,f'✅ تم حفظ {name}.{warning}\nالأصوات الآن: {self.store.count()}/{self.cfg.max_voices}',self.home_rows())

    async def finish_link(self,chat):
        s=self.session
        if not s.consent_at or not s.link_id or self.store.count()>=self.cfg.max_voices:
            return await self.tg.say(chat,'تعذر إضافة الصوت. أعد العملية.')
        try:
            await self.engine.inspect(s.link_id)
            self.store.add_voice(s.name,s.link_id,s.consent_at)
        except (APIError,httpx.HTTPError,ValueError) as exc:
            s.reset()
            return await self.report_error(chat,exc)
        name=s.name
        s.reset()
        await self.tg.say(chat,f'✅ تم ربط {name}. يظل استخدامه خاضعًا لصلاحيات والتحقق لدى مزود الصوت.',self.home_rows())

    async def receive_audio(self,chat,message):
        s=self.session
        if s.mode!='collect' or not s.consent_at:
            return await self.tg.say(chat,'لإضافة تسجيل صوتي، ابدأ باستخدام /add ووافق على شروط الاستخدام.')
        if len(s.samples)>=MAX_SAMPLES:
            return await self.tg.say(chat,'وصلت إلى 4 ملفات. اضغط إنشاء الصوت.',[[button('✅ إنشاء الصوت','finish')]])
        media=message.get('voice') or message.get('audio') or message.get('document')
        if not media: return
        if media.get('file_size',0)>MAX_FILE:
            return await self.tg.say(chat,'حجم الملف يتجاوز 12 MB. أرسل تسجيلًا أصغر.')
        if 'document' in message and not (media.get('mime_type','').startswith('audio/') or media.get('file_name','').lower().endswith(('.mp3','.wav','.ogg','.m4a','.flac','.opus'))):
            return await self.tg.say(chat,'أرسل ملفًا صوتيًا MP3 أو WAV أو OGG أو رسالة صوتية.')
        await self.tg.say(chat,'⏳ أهيئ التسجيل...')
        try:
            raw=await self.tg.download(media['file_id'],MAX_FILE)
            sample=await mp3_sample(raw)
        except (APIError,httpx.HTTPError,ValueError,asyncio.TimeoutError) as exc:
            return await self.report_error(chat,exc)
        s.samples.append(sample)
        await self.tg.say(chat,f'✅ تم استقبال التسجيل {len(s.samples)}/{MAX_SAMPLES}. يمكنك إضافة تسجيل آخر أو إنشاء الصوت.\nيفضل أن يكون إجمالي التسجيلات الواضحة 1–3 دقائق.',[[button('✅ إنشاء الصوت','finish'),button('إلغاء','cancel')]])

    async def text(self,chat,text):
        s=self.session
        text=text.strip()
        if not text: return
        if text.startswith('/'):
            command=text.split()[0].split('@')[0].lower()
            actions={'/start':self.home,'/help':self.help,'/add':self.begin_add,'/voices':self.list_voices,'/speak':self.ask_text,'/usage':self.usage,'/cancel':self.home}
            if command in actions:
                return await actions[command](chat)
            if command=='/link': return await self.begin_add(chat,link=True)
            if command=='/done': return await self.finish_add(chat)
            return await self.tg.say(chat,'أمر غير معروف. اكتب /help.')
        if s.mode in ('name','link'):
            link=s.mode=='link'
            if link:
                parts=text.split('|',1)
                if len(parts)!=2 or not re.fullmatch(r'[A-Za-z0-9_-]{5,80}',parts[1].strip()):
                    return await self.tg.say(chat,'اكتب الاسم | Voice ID صحيحًا.')
                name,provider_id=map(str.strip,parts)
                if self.store.by_provider(provider_id):
                    return await self.tg.say(chat,'هذا المعرّف مضاف مسبقًا.')
                s.link_id=provider_id
            else:
                name=text
            if not 1<=len(name)<=40 or '\n' in name or self.store.by_name(name):
                return await self.tg.say(chat,'اختر اسمًا جديدًا بطول 1–40 حرفًا ومن دون أسطر متعددة.')
            s.name=name
            s.mode='link_consent' if link else 'consent'
            return await self.consent_prompt(chat)
        if s.mode in ('consent','link_consent'):
            return await self.tg.say(chat,'اضغط زر تأكيد الموافقة أو الإلغاء.')
        if s.mode=='collect':
            return await self.tg.say(chat,'أرسل رسالة صوتية أو ملفًا صوتيًا، ثم اضغط إنشاء الصوت.')
        if len(text)>self.cfg.max_chars:
            return await self.tg.say(chat,f'النص أطول من الحد الحالي ({self.cfg.max_chars} حرفًا). اختصره.')
        if not self.store.count():
            return await self.tg.say(chat,'أضف صوتًا أولًا باستخدام /add.')
        s.reset()
        s.pending_text=text
        s.mode='choose'
        return await self.list_voices(chat,pick=True)

    async def callback(self,chat,data):
        s=self.session
        if data in ('home','cancel'): return await self.home(chat)
        if data=='add': return await self.begin_add(chat)
        if data=='speak': return await self.ask_text(chat)
        if data=='usage': return await self.usage(chat)
        if data=='help': return await self.help(chat)
        if data.startswith('consent:'):
            if data!=f'consent:{s.nonce}' or s.mode not in ('consent','link_consent'):
                return await self.tg.say(chat,'انتهت هذه العملية. ابدأ إضافة الصوت من جديد.')
            s.consent_at=now()
            if s.mode=='link_consent': return await self.finish_link(chat)
            s.mode='collect'
            return await self.tg.say(chat,'أرسل الآن 1–4 تسجيلات واضحة للشخص نفسه. يفضل 1–3 دقائق إجمالًا. كل ملف بحد 12 MB، ويقتصر التحويل على أول 3 دقائق من كل ملف. ثم اضغط إنشاء الصوت.')
        if data=='finish': return await self.finish_add(chat)
        parts=data.split(':')
        if len(parts)<2: return
        action,value=parts[:2]
        if not value.isdecimal(): return
        if action in ('pick','choose') and (len(parts)!=3 or parts[2]!=s.nonce):
            return await self.tg.say(chat,'انتهت صلاحية هذه القائمة. أرسل النص مجددًا.')
        number=int(value)
        if action=='list':
            s.reset()
            return await self.list_voices(chat,number)
        if action=='choose':
            if s.mode=='choose' and s.pending_text: return await self.list_voices(chat,number,True)
            return await self.ask_text(chat)
        if action=='voice': return await self.show_voice(chat,number)
        if action=='preview': return await self.generate(chat,number,PREVIEW,True)
        if action=='pick':
            if s.mode!='choose' or not s.pending_text: return await self.ask_text(chat)
            return await self.generate(chat,number,s.pending_text)
        if action=='delete':
            v=self.store.get(number)
            if not v: return await self.tg.say(chat,'الصوت غير موجود.')
            return await self.tg.say(chat,f"إزالة {v['name']}؟\nيمكنك حذفه من البوت فقط، أو حذفه كذلك من حساب ElevenLabs إذا كان الصوت ملكًا لك ومصرحًا لك بحذفه. الحذف من المزود قد يؤثر على تطبيقات أخرى.",[[button('إزالة من البوت',f'unlink:{number}')],[button('حذف من المزود والبوت',f'purge:{number}')],[button('إلغاء','list:0')]])
        if action in ('unlink','purge'):
            v=self.store.get(number)
            if not v: return await self.tg.say(chat,'الصوت غير موجود.')
            if action=='purge':
                try:
                    await self.engine.delete(v['provider_id'])
                except (APIError,httpx.HTTPError,ValueError) as exc:
                    return await self.report_error(chat,exc)
            self.store.delete(number)
            s.reset()
            await self.tg.say(chat,'✅ تمت الإزالة.',self.home_rows())

    async def update(self,update):
        if 'callback_query' in update:
            q=update['callback_query']
            msg=q.get('message') or {}
            chat=msg.get('chat') or {}
            if not self.owner(q.get('from',{}),chat):
                return await self.tg.answer(q['id'],'البوت خاص بالمالك فقط.')
            await self.tg.answer(q['id'])
            return await self.callback(chat['id'],q.get('data',''))
        msg=update.get('message',{})
        chat=msg.get('chat',{})
        if not self.owner(msg.get('from',{}),chat):
            if chat.get('type')=='private' and msg.get('text','').startswith('/start'):
                await self.tg.say(chat['id'],'البوت خاص بالمالك فقط.')
            return
        if any(key in msg for key in ('voice','audio','document')):
            return await self.receive_audio(chat['id'],msg)
        if 'text' in msg: return await self.text(chat['id'],msg['text'])

    async def run(self,stop):
        await self.tg.call('deleteWebhook',{'drop_pending_updates':False})
        await self.tg.call('setMyCommands',{'commands':[{'command':k,'description':v} for k,v in [('start','الرئيسية'),('add','إضافة صوت'),('voices','قائمة الأصوات'),('speak','تحويل النص'),('link','ربط صوت موجود'),('usage','الاستهلاك'),('cancel','إلغاء'),('help','التعليمات')]]})
        offset=None
        log.info('Bot ready; polling Telegram.')
        while not stop.is_set():
            try:
                params={'timeout':25,'allowed_updates':['message','callback_query']}
                if offset is not None: params['offset']=offset
                updates=await self.tg.call('getUpdates',params)
                for update in updates:
                    offset=update['update_id']+1
                    try:
                        await self.update(update)
                    except Exception as exc:
                        # Do not log request URLs, keys, input text or recordings.
                        log.warning('Update failed: %s',type(exc).__name__)
                        chat=(update.get('message') or update.get('callback_query',{}).get('message') or {}).get('chat',{})
                        if chat.get('id')==self.cfg.owner_id:
                            try: await self.tg.say(self.cfg.owner_id,'تعذر إكمال العملية. حاول مجددًا أو راجع سجل Railway.')
                            except Exception: pass
            except (APIError,httpx.HTTPError) as exc:
                delay=max(3,getattr(exc,'retry_after',0))
                log.warning('Polling unavailable (%s); retrying.',type(exc).__name__)
                try: await asyncio.wait_for(stop.wait(),timeout=delay)
                except asyncio.TimeoutError: pass


async def main():
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    config=Config.from_env()
    store=Store(config.db_path)
    stop=asyncio.Event()
    loop=asyncio.get_running_loop()
    for sig in (signal.SIGINT,signal.SIGTERM):
        try: loop.add_signal_handler(sig,stop.set)
        except NotImplementedError: pass
    try:
        async with httpx.AsyncClient(follow_redirects=False) as client:
            await Bot(config,Telegram(config.token,client),Eleven(config.eleven_key,config.model,client),store).run(stop)
    finally:
        store.close()


if __name__=='__main__':
    try:
        asyncio.run(main())
    except Exception as exc:
        # Avoid displaying credential-bearing request URLs in startup errors.
        logging.error('Startup failed: %s. Check Railway variables and API credentials.',type(exc).__name__)
        raise SystemExit(1) from None

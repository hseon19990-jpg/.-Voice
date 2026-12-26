import io
import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from api import Eleven, Telegram, mp3_sample
from bot import Bot
from config import Config
from store import Store


class StoreTests(unittest.TestCase):
    def test_150_and_persistence(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'voices.sqlite3'
            db=Store(path)
            for i in range(150):
                db.add_voice(f'Voice {i}',f'provider{i:03d}','consent')
            self.assertEqual(db.count(),150)
            self.assertEqual(len(db.page(18)),6)
            self.assertTrue(db.reserve(600,1000))
            self.assertFalse(db.reserve(401,1000))
            db.close()
            db=Store(path)
            self.assertEqual(db.count(),150)
            self.assertEqual(db.daily_used(),600)
            db.delete(1)
            self.assertEqual(db.count(),149)
            db.close()


class FlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        path=Path(self.temp.name)/'db.sqlite3'
        self.db=Store(path)
        self.cfg=Config('token',123,'key','model',path,150,600,1000)
        self.tg=AsyncMock()
        self.eng=AsyncMock()
        self.eng.clone.return_value=('voice_ABC',False)
        self.eng.generate.return_value=b'audio'
        self.tg.download.return_value=b'raw consented sample'
        self.bot=Bot(self.cfg,self.tg,self.eng,self.db)

    async def asyncTearDown(self):
        self.db.close()
        self.temp.cleanup()

    async def msg(self,text,user=123):
        await self.bot.update({'message':{'from':{'id':user},'chat':{'id':user,'type':'private'},'text':text}})

    async def cb(self,data,user=123):
        await self.bot.update({'callback_query':{'id':'callback-id','from':{'id':user},'message':{'chat':{'id':user,'type':'private'}},'data':data}})

    async def test_owner_protection(self):
        await self.msg('/add',456)
        await self.cb('add',456)
        self.assertEqual(self.bot.session.mode,'idle')
        self.eng.clone.assert_not_called()
        self.eng.generate.assert_not_called()

    async def test_add_flow_consent_and_speak(self):
        await self.msg('/add')
        await self.msg('صوت عراقي')
        await self.cb('finish')
        self.eng.clone.assert_not_called()
        await self.cb(f'consent:{self.bot.session.nonce}')
        with patch('bot.mp3_sample',new=AsyncMock(return_value=b'normalized')):
            await self.bot.update({'message':{'from':{'id':123},'chat':{'id':123,'type':'private'},'voice':{'file_id':'f','file_size':20}}})
        await self.cb('finish')
        self.assertEqual(self.db.count(),1)
        self.eng.clone.assert_awaited_once_with('صوت عراقي', [b'normalized'])
        await self.msg('هلو شلونك')
        await self.cb(f'pick:1:{self.bot.session.nonce}')
        self.eng.generate.assert_awaited_once_with('voice_ABC','هلو شلونك')
        self.tg.voice.assert_awaited_once_with(123,b'audio')
        self.assertEqual(self.db.daily_used(),len('هلو شلونك'))
        await self.cb(f'pick:1:{self.bot.session.nonce}')
        self.assertEqual(self.eng.generate.await_count,1)

    async def test_link_and_remove(self):
        await self.msg('/link')
        await self.msg('مصرح به | voice_ABC')
        await self.cb(f'consent:{self.bot.session.nonce}')
        self.eng.inspect.assert_awaited_once_with('voice_ABC')
        self.assertEqual(self.db.count(),1)
        await self.cb('unlink:1')
        self.assertEqual(self.db.count(),0)
        self.eng.delete.assert_not_called()

    async def test_limit(self):
        self.db.add_voice('Authorized','voice_ABC','consent')
        self.db.reserve(1000,1000)
        await self.msg('hello')
        await self.cb(f'pick:1:{self.bot.session.nonce}')
        self.eng.generate.assert_not_called()


class APITests(unittest.IsolatedAsyncioTestCase):
    async def test_eleven_api(self):
        def handler(req):
            self.assertEqual(req.headers['xi-api-key'],'test-key')
            if req.url.path.endswith('/voices/add'):
                self.assertIn(b'name="files"',req.content)
                self.assertIn(b'name="name"',req.content)
                return httpx.Response(200,json={'voice_id':'voice_ABC','requires_verification':True})
            self.assertIn('/text-to-speech/voice_ABC',req.url.path)
            self.assertEqual(req.url.params['output_format'],'mp3_44100_128')
            return httpx.Response(200,content=b'mp3')
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            engine=Eleven('test-key','model',client)
            self.assertEqual(await engine.clone('Test',[b'abc']),('voice_ABC',True))
            self.assertEqual(await engine.generate('voice_ABC','text'),b'mp3')

    async def test_telegram_api(self):
        def handler(req):
            self.assertTrue(req.url.path.endswith('/sendVoice'))
            self.assertIn(b'name="voice"',req.content)
            return httpx.Response(200,json={'ok':True,'result':{'message_id':1}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            self.assertEqual(await Telegram('token',client).voice(123,b'audio'),{'message_id':1})

    async def test_audio_conversion(self):
        buf=io.BytesIO()
        with wave.open(buf,'wb') as f:
            f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
            f.writeframes(b''.join(struct.pack('<h',int(500*math.sin(2*math.pi*300*i/16000))) for i in range(16000)))
        result=await mp3_sample(buf.getvalue())
        self.assertGreater(len(result),512)


if __name__=='__main__': unittest.main()

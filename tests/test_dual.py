import asyncio
import io
import unittest
import wave
from unittest.mock import AsyncMock, patch

import httpx
from audio import normalize, duration
from bot import Bot
from config import Config
from engines import Engines, EngineError
from worker import create_app, valid_reference

TOKEN='private-test-token-'+'x'*24


def wav(seconds=12,rate=24000):
    out=io.BytesIO()
    with wave.open(out,'wb') as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(rate)
        f.writeframes(b'\x11\x00'*(seconds*rate))
    return out.getvalue()


class AudioTests(unittest.IsolatedAsyncioTestCase):
    async def test_valid(self):
        data,seconds=await normalize(wav(12,16000))
        self.assertAlmostEqual(seconds,12,places=1)
        self.assertTrue(valid_reference(data))
        self.assertAlmostEqual(duration(data),12,places=1)

    async def test_invalid_length(self):
        for secs in (5,20):
            with self.assertRaises(ValueError): await normalize(wav(secs))


class FakeModel:
    def __init__(self,name='chatterbox'):
        self.name=name; self.model=None; self.calls=[]
    def synth(self,ref,text):
        self.calls.append((ref,text)); self.model=True
        return b'fake-mp3-for-test'


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_auth_validation_and_response(self):
        model=FakeModel(); app=create_app(model,TOKEN)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            r=await client.get('/health'); self.assertEqual(r.status_code,401)
            headers={'Authorization':f'Bearer {TOKEN}'}
            r=await client.get('/health',headers=headers); self.assertFalse(r.json()['loaded'])
            r=await client.post('/synthesize',headers=headers,data={'text':'هلو','language':'ar'},files={'reference':('ref.wav',wav(5),'audio/wav')}); self.assertEqual(r.status_code,422)
            r=await client.post('/synthesize',headers=headers,data={'text':'هلو','language':'ar'},files={'reference':('ref.wav',wav(),'audio/wav')}); self.assertEqual(r.status_code,200); self.assertEqual(r.content,b'fake-mp3-for-test')
            r=await client.get('/health',headers=headers); self.assertTrue(r.json()['loaded'])
            self.assertEqual(len(model.calls),1)

    async def test_xtts_license_gate(self):
        model=FakeModel('xtts')
        with patch.dict('os.environ',{'ACCEPT_XTTS_LICENSE':'no'}):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(model,TOKEN)),base_url='http://test') as client:
                r=await client.post('/synthesize',headers={'Authorization':f'Bearer {TOKEN}'},data={'text':'test','language':'ar'},files={'reference':('ref.wav',wav(),'audio/wav')})
                self.assertEqual(r.status_code,403)
                self.assertFalse(model.calls)

    async def test_engine_client(self):
        def handler(req):
            self.assertEqual(req.headers['authorization'],f'Bearer {TOKEN}')
            self.assertEqual(req.url.host,'xtts.test')
            self.assertIn(b'name="reference"',req.content)
            return httpx.Response(200,headers={'content-type':'audio/mpeg'},content=b'mp3')
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            cfg=Config('t',123,TOKEN,'http://cb.test','http://xtts.test')
            self.assertEqual(await Engines(cfg,client).generate('xtts',wav(),'هلا'),b'mp3')


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tg=AsyncMock(); self.engines=AsyncMock(); self.engines.generate.return_value=b'mp3'
        self.tg.download.return_value=wav()
        self.bot=Bot(Config('t',123,TOKEN,'http://cb.test','http://xtts.test'),self.tg,self.engines)

    async def msg(self,text,user=123):
        await self.bot.update({'message':{'chat':{'id':user,'type':'private'},'from':{'id':user},'text':text}})
    async def cb(self,data,user=123):
        await self.bot.update({'callback_query':{'id':'id','from':{'id':user},'message':{'chat':{'id':user,'type':'private'}},'data':data}})
    async def sample(self):
        await self.bot.update({'message':{'chat':{'id':123,'type':'private'},'from':{'id':123},'voice':{'file_id':'f','file_size':500000}}})

    async def test_consent_switch_and_clear(self):
        await self.sample(); self.tg.download.assert_not_awaited()
        await self.cb('consent:'+self.bot.s.nonce)
        await self.sample(); self.assertTrue(self.bot.s.valid())
        saved=self.bot.s.sample; text='هلو شلونك شخبارك'
        await self.msg(text); await self.bot.job
        self.engines.generate.assert_awaited_once_with('chatterbox',saved,text)
        await self.cb('compare:'+self.bot.s.nonce); await self.bot.job
        self.engines.generate.assert_awaited_with('xtts',saved,text)
        self.assertEqual(self.tg.voice.await_count,2)
        await self.msg('/clear'); self.assertFalse(self.bot.s.valid()); self.assertIsNone(self.bot.s.sample)

    async def test_owner_only(self):
        await self.msg('/start',456); await self.cb('engine:xtts',456)
        self.assertEqual(self.bot.s.engine,'chatterbox'); self.engines.generate.assert_not_awaited()

    async def test_expired_sample(self):
        await self.msg('/new'); await self.cb('consent:'+self.bot.s.nonce); await self.sample()
        self.bot.s.sample_time-=1801
        await self.msg('hi'); self.assertIsNone(self.bot.s.sample); self.engines.generate.assert_not_awaited()


if __name__=='__main__': unittest.main()

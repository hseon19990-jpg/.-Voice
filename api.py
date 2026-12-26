import asyncio
import re
import httpx


class APIError(Exception):
    def __init__(self, service, status, retry_after=0):
        self.service=service
        self.status=status
        self.retry_after=retry_after
        super().__init__(f'{service} status {status}')


class Telegram:
    def __init__(self, token, client):
        self.base=f'https://api.telegram.org/bot{token}'
        self.file_base=f'https://api.telegram.org/file/bot{token}'
        self.client=client

    async def call(self, method, data=None, files=None):
        if files:
            resp=await self.client.post(f'{self.base}/{method}', data=data or {}, files=files, timeout=90)
        else:
            resp=await self.client.post(f'{self.base}/{method}', json=data or {}, timeout=65)
        try:
            body=resp.json()
        except ValueError:
            raise APIError('Telegram',resp.status_code) from None
        if not resp.is_success or not body.get('ok'):
            raise APIError('Telegram',body.get('error_code',resp.status_code),body.get('parameters',{}).get('retry_after',0))
        return body['result']

    async def say(self, chat, text, rows=None):
        data={'chat_id':chat,'text':text}
        if rows:
            data['reply_markup']={'inline_keyboard':rows}
        return await self.call('sendMessage',data)

    async def answer(self, callback_id, text=''):
        return await self.call('answerCallbackQuery',{'callback_query_id':callback_id,'text':text})

    async def voice(self, chat, audio):
        return await self.call('sendVoice', {'chat_id':str(chat)}, {'voice':('voice.mp3',audio,'audio/mpeg')})

    async def download(self, file_id, max_bytes):
        info=await self.call('getFile',{'file_id':file_id})
        if info.get('file_size',0)>max_bytes:
            raise ValueError('file too large')
        buf=bytearray()
        async with self.client.stream('GET',f'{self.file_base}/{info["file_path"]}',timeout=60) as resp:
            if not resp.is_success:
                raise APIError('Telegram',resp.status_code)
            async for block in resp.aiter_bytes():
                buf.extend(block)
                if len(buf)>max_bytes:
                    raise ValueError('file too large')
        return bytes(buf)


class Eleven:
    def __init__(self,key,model,client):
        self.headers={'xi-api-key':key}
        self.model=model
        self.client=client
        self.base='https://api.elevenlabs.io/v1'

    @staticmethod
    def check(resp):
        if not resp.is_success:
            raise APIError('ElevenLabs',resp.status_code)
        return resp

    async def clone(self,name,samples):
        files=[('files', (f'sample_{i}.mp3',audio,'audio/mpeg')) for i,audio in enumerate(samples,1)]
        resp=await self.client.post(f'{self.base}/voices/add',headers=self.headers,data={'name':name},files=files,timeout=120)
        body=self.check(resp).json()
        return body['voice_id'],bool(body.get('requires_verification',False))

    async def inspect(self,voice_id):
        if not re.fullmatch(r'[A-Za-z0-9_-]{5,80}',voice_id):
            raise ValueError('Invalid voice ID')
        return self.check(await self.client.get(f'{self.base}/voices/{voice_id}',headers=self.headers,timeout=30)).json()

    async def generate(self,voice_id,text):
        if not re.fullmatch(r'[A-Za-z0-9_-]{5,80}',voice_id):
            raise ValueError('Invalid voice ID')
        resp=await self.client.post(f'{self.base}/text-to-speech/{voice_id}',headers=self.headers,
                                    params={'output_format':'mp3_44100_128'},
                                    json={'text':text,'model_id':self.model},timeout=120)
        audio=self.check(resp).content
        if not audio or len(audio)>49*1024*1024:
            raise ValueError('Invalid audio response')
        return audio

    async def delete(self,voice_id):
        if not re.fullmatch(r'[A-Za-z0-9_-]{5,80}',voice_id):
            raise ValueError('Invalid voice ID')
        resp=await self.client.delete(f'{self.base}/voices/{voice_id}',headers=self.headers,timeout=30)
        if resp.status_code != 404:
            self.check(resp)


async def mp3_sample(raw):
    """Normalize Telegram voice/audio in memory; bound input duration and conversion time."""
    cmd=['ffmpeg','-hide_banner','-loglevel','error','-nostdin','-i','pipe:0','-t','180','-vn','-ac','1','-ar','44100','-b:a','96k','-f','mp3','pipe:1']
    proc=await asyncio.create_subprocess_exec(*cmd,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
    try:
        output,_=await asyncio.wait_for(proc.communicate(raw),timeout=40)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    if proc.returncode or len(output)<512:
        raise ValueError('Unreadable audio')
    return output

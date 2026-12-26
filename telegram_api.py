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

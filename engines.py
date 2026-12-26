import httpx

NAMES={'chatterbox':'Chatterbox Multilingual V3','xtts':'XTTS-v2'}


class EngineError(Exception):
    def __init__(self,status: int):
        self.status=status
        super().__init__(f'Engine status: {status}')


class Engines:
    def __init__(self,cfg,client):
        self.urls={'chatterbox':cfg.chatterbox_url,'xtts':cfg.xtts_url}
        self.token=cfg.engine_token
        self.timeout=cfg.timeout
        self.client=client

    async def generate(self,engine,sample,text):
        async with self.client.stream('POST',self.urls[engine]+'/synthesize',
                headers={'Authorization':f'Bearer {self.token}'},
                data={'text':text,'language':'ar'},
                files={'reference':('reference.wav',sample,'audio/wav')},
                timeout=httpx.Timeout(self.timeout,connect=15)) as resp:
            if not resp.is_success:
                raise EngineError(resp.status_code)
            if not resp.headers.get('content-type','').startswith('audio/mpeg'):
                raise EngineError(502)
            output=bytearray()
            async for chunk in resp.aiter_bytes():
                output.extend(chunk)
                if len(output)>20*1024*1024:
                    raise EngineError(502)
            if not output:
                raise EngineError(502)
            return bytes(output)

    async def status(self,engine):
        try:
            r=await self.client.get(self.urls[engine]+'/health',headers={'Authorization':f'Bearer {self.token}'},timeout=8)
            if r.is_success:
                result=r.json()
                return 'متصل — النموذج محمّل' if result.get('loaded') else 'متصل — التحميل عند أول طلب'
            return f'غير جاهز (HTTP {r.status_code})'
        except (httpx.HTTPError,ValueError):
            return 'غير متصل'

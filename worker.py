"""Private inference worker. Set ENGINE_NAME to chatterbox or xtts in Dockerfile."""
import asyncio
import hmac
import io
import logging
import os
import subprocess
import tempfile
import wave
from pathlib import Path
from threading import Lock

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, Response

log=logging.getLogger('voice_worker')
MAX_INPUT=900_000  # 15.5s, mono PCM16, 24 kHz is <= 744kB
MAX_CHARS=400


class Model:
    def __init__(self,name,device='cpu'):
        self.name=name; self.device=device; self.model=None; self.lock=Lock()

    def load(self):
        if self.model is not None: return
        import torch
        torch.set_num_threads(max(1,min(8,int(os.getenv('TORCH_THREADS','2')))))
        if self.name=='chatterbox':
            from chatterbox.mtl_tts import ChatterboxMultilingualTTS
            # Official multilingual V3 checkpoint; fail rather than silently fall back to V2.
            self.model=ChatterboxMultilingualTTS.from_pretrained(device=self.device,t3_model='v3')
        elif self.name=='xtts':
            if os.getenv('ACCEPT_XTTS_LICENSE','').lower()!='yes':
                raise PermissionError('XTTS noncommercial license acceptance required')
            # Set only after the owner has explicitly accepted the noncommercial license.
            os.environ['COQUI_TOS_AGREED']='1'
            from TTS.api import TTS
            self.model=TTS('tts_models/multilingual/multi-dataset/xtts_v2',progress_bar=False).to(self.device)
        else:
            raise ValueError('unknown model')
        log.info('%s model loaded',self.name)

    def synth(self,reference,text):
        # Different model dependencies are isolated in separate services.
        # Avoid concurrent model mutations and remove temporary samples on normal exit/error.
        with self.lock, tempfile.TemporaryDirectory(prefix='voice-test-') as folder:
            ref=Path(folder)/'reference.wav'; ref.write_bytes(reference)
            wav=Path(folder)/'result.wav'
            self.load()
            if self.name=='chatterbox':
                import torch
                import torchaudio as ta
                with torch.inference_mode():
                    result=self.model.generate(text,language_id='ar',audio_prompt_path=str(ref))
                ta.save(str(wav),result.detach().cpu(),self.model.sr)
            else:
                self.model.tts_to_file(text=text,language='ar',speaker_wav=str(ref),file_path=str(wav),split_sentences=True)
            result=subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-nostdin','-i',str(wav),'-vn','-c:a','libmp3lame','-b:a','96k','-f','mp3','pipe:1'], check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=60).stdout
            if not result or len(result)>20*1024*1024: raise ValueError('invalid result')
            return result


def valid_reference(raw):
    if not raw or len(raw)>MAX_INPUT: return False
    try:
        with wave.open(io.BytesIO(raw),'rb') as f:
            seconds=f.getnframes()/f.getframerate()
            return f.getnchannels()==1 and f.getsampwidth()==2 and f.getframerate()==24000 and 9.5<=seconds<=15.5 and len(f.readframes(f.getnframes()))==f.getnframes()*2
    except (wave.Error,EOFError,ZeroDivisionError):
        return False


def create_app(model,token):
    if len(token)<24: raise ValueError('ENGINE_TOKEN must be at least 24 characters')
    app=FastAPI(title='Private voice test worker',docs_url=None,redoc_url=None,openapi_url=None)
    lock=asyncio.Lock()

    @app.middleware('http')
    async def authorize(request: Request,call_next):
        received=request.headers.get('authorization','')
        if not hmac.compare_digest(received.encode(),('Bearer '+token).encode()):
            return JSONResponse({'error':'unauthorized'},status_code=401)
        if request.method=='POST':
            try: length=int(request.headers.get('content-length','0'))
            except ValueError: length=0
            if not 0<length<=MAX_INPUT+20_000:
                return JSONResponse({'error':'body size'},status_code=413)
        return await call_next(request)

    @app.get('/health')
    async def health():
        if model.name=='xtts' and os.getenv('ACCEPT_XTTS_LICENSE','').lower()!='yes':
            return JSONResponse({'error':'accept noncommercial license first'},status_code=403)
        return {'engine':model.name,'loaded':model.model is not None}

    @app.post('/synthesize')
    async def synthesize(text: str=Form(...),language: str=Form(...),reference: UploadFile=File(...)):
        try: raw=await reference.read(MAX_INPUT+1)
        finally: await reference.close()
        text=text.strip()
        if language!='ar' or not 1<=len(text)<=MAX_CHARS or not valid_reference(raw):
            return JSONResponse({'error':'invalid prompt or reference'},status_code=422)
        if model.name=='xtts' and os.getenv('ACCEPT_XTTS_LICENSE','').lower()!='yes':
            return JSONResponse({'error':'accept noncommercial license first'},status_code=403)
        if lock.locked(): return JSONResponse({'error':'busy'},status_code=429)
        async with lock:
            try:
                audio=await asyncio.to_thread(model.synth,raw,text)
                return Response(audio,media_type='audio/mpeg')
            except PermissionError:
                return JSONResponse({'error':'license required'},status_code=403)
            except Exception as e:
                # Record exception class, not user text/audio or token.
                log.error('Inference failed (%s): %s',model.name,type(e).__name__)
                return JSONResponse({'error':'inference failed'},status_code=500)
    return app


if __name__=='__main__':
    import uvicorn
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    name=os.getenv('ENGINE_NAME','')
    if name not in ('chatterbox','xtts'): raise SystemExit('Set ENGINE_NAME')
    # Model weights are loaded lazily at first inference, not during startup.
    token=os.getenv('ENGINE_TOKEN','')
    app=create_app(Model(name,os.getenv('ENGINE_DEVICE','cpu')),token)
    uvicorn.run(app,host=os.getenv('BIND_HOST','::'),port=int(os.getenv('PORT','8080')),access_log=False)

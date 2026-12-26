"""Bound and normalize short reference clips without retaining recordings on disk."""
import asyncio
import io
import wave

MIN_SECONDS=9.5
MAX_SECONDS=15.5
MAX_FILE_BYTES=12*1024*1024


def duration(wav: bytes) -> float:
    with wave.open(io.BytesIO(wav), 'rb') as f:
        return f.getnframes()/f.getframerate()


async def normalize(raw: bytes) -> tuple[bytes,float]:
    if not raw or len(raw)>MAX_FILE_BYTES:
        raise ValueError('file size')
    cmd=['ffmpeg','-hide_banner','-loglevel','error','-nostdin','-i','pipe:0',
         '-t','17','-vn','-ac','1','-ar','24000','-c:a','pcm_s16le','-f','s16le','pipe:1']
    proc=await asyncio.create_subprocess_exec(*cmd,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
    try:
        pcm,_=await asyncio.wait_for(proc.communicate(raw),timeout=30)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    if proc.returncode or not pcm:
        raise ValueError('invalid audio')
    seconds=len(pcm)/(24000*2)
    if not MIN_SECONDS<=seconds<=MAX_SECONDS:
        raise ValueError(f'duration:{seconds:.1f}')
    out=io.BytesIO()
    with wave.open(out,'wb') as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(24000); f.writeframes(pcm)
    return out.getvalue(),seconds

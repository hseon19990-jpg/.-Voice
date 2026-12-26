import os
from dataclasses import dataclass
from urllib.parse import urlparse


def number(name,default,low,high):
    value=int(os.getenv(name,str(default)))
    if not low<=value<=high:
        raise ValueError(f'{name} outside allowed range')
    return value


@dataclass(frozen=True)
class Config:
    bot_token: str
    owner_id: int
    engine_token: str
    chatterbox_url: str
    xtts_url: str
    max_chars: int=200
    timeout: int=900

    @classmethod
    def from_env(cls):
        bot_token=os.getenv('BOT_TOKEN','').strip()
        owner_id=os.getenv('OWNER_ID','').strip()
        engine_token=os.getenv('ENGINE_TOKEN','').strip()
        if not bot_token or not owner_id.isdecimal() or int(owner_id)<1 or len(engine_token)<24:
            raise ValueError('Set BOT_TOKEN, OWNER_ID and ENGINE_TOKEN (at least 24 characters)')
        urls=[os.getenv('CHATTERBOX_URL','http://chatterbox.railway.internal:8080').strip().rstrip('/'),
              os.getenv('XTTS_URL','http://xtts.railway.internal:8080').strip().rstrip('/')]
        if any(urlparse(url).scheme not in ('http','https') or not urlparse(url).hostname for url in urls):
            raise ValueError('Invalid engine URL')
        return cls(bot_token,int(owner_id),engine_token,*urls,number('MAX_TEXT_CHARS',200,20,400),number('ENGINE_TIMEOUT',900,60,1800))

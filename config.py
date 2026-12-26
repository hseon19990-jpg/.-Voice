from dataclasses import dataclass
import os
from pathlib import Path


def _integer(name: str, default: int, low: int, high: int) -> int:
    value = int(os.getenv(name, str(default)))
    if not low <= value <= high:
        raise ValueError(f'{name} must be between {low} and {high}')
    return value


@dataclass(frozen=True)
class Config:
    token: str
    owner_id: int
    eleven_key: str
    model: str
    db_path: Path
    max_voices: int
    max_chars: int
    daily_chars: int

    @classmethod
    def from_env(cls):
        token = os.environ.get('BOT_TOKEN', '').strip()
        key = os.environ.get('ELEVENLABS_API_KEY', '').strip()
        owner = os.environ.get('OWNER_ID', '').strip()
        if not token or not key or not owner.isdecimal() or int(owner) < 1:
            raise ValueError('Set BOT_TOKEN, OWNER_ID (numeric), and ELEVENLABS_API_KEY')
        return cls(token, int(owner), key,
                   os.getenv('ELEVENLABS_MODEL', 'eleven_multilingual_v2').strip(),
                   Path(os.getenv('DATA_DIR', './data')) / 'voices.sqlite3',
                   _integer('MAX_VOICES', 150, 1, 150),
                   _integer('MAX_TEXT_CHARS', 600, 1, 2000),
                   _integer('DAILY_CHAR_LIMIT', 3000, 1, 1000000))

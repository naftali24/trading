"""Read only Alpaca credentials from process environment or a local dotenv file."""
from pathlib import Path
import os
from dotenv import dotenv_values

KEY_NAMES=('APCA_API_KEY_ID','ALPACA_API_KEY_ID','ALPACA_KEY_ID','ALPACA_API_KEY','APCA_API_KEY','ALPACA_KEY','APCA-API-KEY-ID')
SECRET_NAMES=('APCA_API_SECRET_KEY','ALPACA_API_SECRET_KEY','ALPACA_SECRET_KEY','ALPACA_API_SECRET','APCA_API_SECRET','ALPACA_SECRET','APCA-API-SECRET-KEY')

def _pair(values):
    def first(names):
        for name in names:
            value=values.get(name)
            if isinstance(value,str) and value.strip():
                return value.strip()
        return None
    key,secret=first(KEY_NAMES),first(SECRET_NAMES)
    return (key,secret) if key and secret else None

def read_credentials(folder=None,environ=None):
    """A complete environment pair takes precedence; never mix partial pairs."""
    pair=_pair(os.environ if environ is None else environ)
    if pair:return pair,'משתני סביבה'
    base=Path(folder) if folder is not None else Path(__file__).resolve().parent
    for name in ('.env','ENV','.env.txt','env.txt','env'):
        path=base/name
        try:
            if not path.is_file():continue
            pair=_pair(dotenv_values(path,encoding='utf-8-sig',interpolate=False))
            if pair:return pair,name
        except (OSError,UnicodeError,ValueError):
            continue
    return None,None

def credentials():
    return read_credentials()[0]

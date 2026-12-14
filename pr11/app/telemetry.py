import contextvars
import datetime
import json
import logging
import os
import sys
import uuid
from pathlib import Path
from dotenv import load_dotenv
load_dotenv()
LOG_FILE = Path(os.getenv('LOG_FILE', 'logs/app.jsonl'))
LOG_LEVEL = os.getenv('LOG_LEVEL', 'INFO').upper()
request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar('request_id', default=None)

def new_request_id() -> str:
    return uuid.uuid4().hex[:12]

def settings() -> dict:
    return {'log_file': LOG_FILE.as_posix(), 'log_level': LOG_LEVEL}
_STANDARD = set(logging.LogRecord('', 0, '', 0, '', (), None).__dict__) | {'message', 'asctime'}

def _extra(record: logging.LogRecord) -> dict:
    return {k: v for k, v in record.__dict__.items() if k not in _STANDARD and (not k.startswith('_'))}

class JsonFormatter(logging.Formatter):

    def format(self, record: logging.LogRecord) -> str:
        data = {'ts': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds'), 'level': record.levelname, 'logger': record.name, 'event': record.getMessage()}
        extra = _extra(record)
        request_id = extra.pop('request_id', None) or request_id_var.get()
        if request_id:
            data['request_id'] = request_id
        data.update(extra)
        if record.exc_info:
            data['exc'] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False, default=str)

class ConsoleFormatter(logging.Formatter):

    def format(self, record: logging.LogRecord) -> str:
        stamp = datetime.datetime.now().strftime('%H:%M:%S')
        fields = ' '.join((f'{k}={v}' for k, v in _extra(record).items()))
        line = f'{stamp} {record.levelname:<7} {record.getMessage()}  {fields}'.rstrip()
        if record.exc_info:
            line += '\n' + self.formatException(record.exc_info)
        return line

def setup() -> None:
    root = logging.getLogger()
    if getattr(root, '_pr11_configured', False):
        return
    root._pr11_configured = True
    root.setLevel(LOG_LEVEL)
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    file_handler = logging.FileHandler(LOG_FILE, encoding='utf-8')
    file_handler.setFormatter(JsonFormatter())
    root.addHandler(file_handler)
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(ConsoleFormatter())
    root.addHandler(console)
    logging.getLogger('uvicorn.access').disabled = True

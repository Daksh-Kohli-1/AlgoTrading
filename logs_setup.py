import logging
import re
import logzero


class Redact(logging.Filter):
    """The SDK logs request headers on errors. Strip keys and session tokens."""
    def filter(self, record):
        text = record.getMessage()
        text = re.sub(r"Headers: \{.*?\}, Request", "Headers: [hidden], Request", text, flags=re.S)
        text = re.sub(r"Bearer [\w.\-]+", "Bearer [hidden]", text)
        record.msg, record.args = text, None
        return True


logzero.logger.addFilter(Redact())
from logging.handlers import RotatingFileHandler

class Clean(logging.Formatter):
    def format(self, record):
        text = super().format(record)
        text = re.sub(r"Bearer [\w.\-]+|eyJ[\w\-]+\.[\w\-]+\.[\w\-]+", "[hidden]", text)
        return re.sub(r"Headers: \{.*?\}", "Headers: [hidden]", text, flags=re.S)


log = logging.getLogger("trader")
if not log.handlers:
    log.setLevel(logging.INFO)
    for handler in (logging.StreamHandler(),
                    RotatingFileHandler("app.log", maxBytes=1_000_000, backupCount=3,
                                        encoding="utf-8")):
        handler.setFormatter(Clean("%(asctime)s %(levelname)s [%(threadName)s] %(message)s"))
        log.addHandler(handler)
    log.propagate = False

import logging
from os import environ
from pathlib import Path

from tiddl.cli.const import APP_PATH

log_path = Path(environ.get("TIDDL_LOG_DIR", str(APP_PATH)))
log_path.mkdir(parents=True, exist_ok=True)
file_handler = logging.FileHandler(log_path / "latest.log", encoding="utf-8", mode="w")
file_handler.setLevel(logging.DEBUG)
file_handler.setFormatter(
    logging.Formatter(
        "%(asctime)s %(levelname)s\t[%(name)s.%(funcName)s] %(message)s"
    )
)

log = logging.getLogger("tiddl")
log.setLevel(logging.DEBUG)
log.addHandler(file_handler)

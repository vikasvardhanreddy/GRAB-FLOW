import os
import time
from pathlib import Path

folder = Path(os.getenv("DOWNLOAD_DIR", "/tmp/grabflow"))
for item in folder.glob("*"):
    try:
        if item.is_file() and item.stat().st_mtime < time.time() - 86400:
            item.unlink()
    except OSError:
        pass

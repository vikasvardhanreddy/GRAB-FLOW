from pathlib import Path
import re

from yt_dlp.version import __version__

requirements = Path("backend/requirements.txt")
contents = requirements.read_text()
contents, count = re.subn(
    r"(?m)^yt-dlp==[^\n]+$", f"yt-dlp=={__version__}", contents
)
if count != 1:
    raise SystemExit("Could not find one yt-dlp pin in backend/requirements.txt")
requirements.write_text(contents)
print(f"Pinned yt-dlp=={__version__}")

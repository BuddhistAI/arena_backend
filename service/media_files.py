"""The recordings and page images in a paper's zip file, as the AIs get them."""
import io
import zipfile
from pathlib import PurePath

from PIL import Image
from tinytag import TinyTag

MAX_SECONDS = 60
SPARE_SECONDS = 1
"""Encoders add a little silence, so a cut of 60 seconds is a bit longer."""

MAX_BYTES = {"recordings": 25 * 1024 * 1024, "pages": 10 * 1024 * 1024}
"""25 MB is OpenRouter's limit for one recording."""
MAX_MEASURED_BYTES = 100 * 1024 * 1024

AUDIO = {".mp3": "mp3", ".wav": "wav", ".flac": "flac", ".m4a": "m4a", ".mp4": "m4a", ".aac": "aac",
         ".ogg": "ogg", ".oga": "ogg", ".opus": "ogg", ".webm": "webm"}
IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


class UnusableFile(Exception):
    """``problem`` is one of ``service.drafts.PROBLEMS``."""

    def __init__(self, problem):
        super().__init__(problem)
        self.problem = problem


def seconds(name, content):
    """How long a recording is; None when the file does not say."""
    try:
        length = TinyTag.get(name, file_obj=io.BytesIO(content)).duration
    except Exception:  # noqa: BLE001  a broken file must not break the page
        return None
    return round(float(length), 1) if length and length > 0 else None


def too_long(length):
    return length is not None and length > MAX_SECONDS + SPARE_SECONDS


def lengths(archive, names):
    """The seconds of each of these recordings, None where unknown."""
    archive.seek(0)
    try:
        with zipfile.ZipFile(archive) as source:
            return {name: seconds(name, source.read(name))
                    if source.getinfo(name).file_size <= MAX_MEASURED_BYTES else None for name in names}
    finally:
        archive.seek(0)


PLAYED = {"mp3": "audio/mpeg", "wav": "audio/wav", "flac": "audio/flac", "m4a": "audio/mp4", "aac": "audio/aac",
          "ogg": "audio/ogg", "webm": "audio/webm"}


def shown(source, kind, name):
    """One file of an open zip as ``(content, media type)`` for a browser."""
    try:
        if source.getinfo(name).file_size > MAX_MEASURED_BYTES:
            raise UnusableFile("too_large")
        content = source.read(name)
    except (KeyError, zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError):
        raise UnusableFile("unreadable") from None
    suffix = PurePath(name).suffix.lower()
    if kind == "recordings":
        return content, PLAYED.get(AUDIO.get(suffix), "application/octet-stream")
    return (content, IMAGES[suffix]) if suffix in IMAGES else (_as_jpeg(content), "image/jpeg")


def load(source, kind, name):
    """One file of an open zip as ``(content, format)`` for an AI."""
    try:
        if source.getinfo(name).file_size > MAX_BYTES[kind]:
            raise UnusableFile("too_large")
        content = source.read(name)
    except (KeyError, zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError):
        raise UnusableFile("unreadable") from None
    suffix = PurePath(name).suffix.lower()
    if kind == "recordings":
        if suffix not in AUDIO:
            raise UnusableFile("format")
        if too_long(seconds(name, content)):
            raise UnusableFile("too_long")
        return content, AUDIO[suffix]
    return (content, IMAGES[suffix]) if suffix in IMAGES else (_as_jpeg(content), "image/jpeg")


def _as_jpeg(content):
    """Scans often come as TIFF, which the AIs do not take."""
    out = io.BytesIO()
    try:
        with Image.open(io.BytesIO(content)) as image:
            image.convert("RGB").save(out, "JPEG", quality=92)
    except Exception:  # noqa: BLE001  Pillow raises many kinds for a broken file
        raise UnusableFile("format") from None
    return out.getvalue()

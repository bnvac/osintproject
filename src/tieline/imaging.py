"""Image intake: sniff the real format and strip metadata. Pure, stdlib only.

Photos routinely carry GPS coordinates, device serials and author names in
EXIF/XMP/comments. Those never reach storage. Only raster formats a browser
can render are accepted; SVG is refused because it can carry script.

Orientation lives in EXIF, so a phone JPEG sent straight to the API may show
rotated after stripping. The extension and UI avoid that by re-encoding
through a canvas (which bakes orientation in) before upload.
"""

from __future__ import annotations

import base64
import binascii
import struct

MIME_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}


class ImageError(ValueError):
    pass


def sniff(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def decode_data_url(url: str) -> tuple[str, bytes]:
    """Decode a base64 data: URL. The returned type comes from the bytes, not the declared header."""
    if not isinstance(url, str) or not url.startswith("data:") or ";base64," not in url[:100]:
        raise ImageError("image must be a base64 data: URL")
    try:
        data = base64.b64decode(url.split(",", 1)[1], validate=True)
    except (binascii.Error, ValueError):
        raise ImageError("image is not valid base64") from None
    mime = sniff(data)
    if mime is None:
        raise ImageError("image must be PNG, JPEG, WebP or GIF")
    return mime, data


def strip_metadata(data: bytes, mime: str) -> bytes:
    try:
        return _STRIPPERS[mime](data)
    except (IndexError, struct.error) as e:
        raise ImageError(f"{mime} is truncated or malformed") from e


# ---- PNG -------------------------------------------------------------------

_PNG_DROP = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"}


def _png(data: bytes) -> bytes:
    out, i = [data[:8]], 8
    while i < len(data):
        (n,) = struct.unpack(">I", data[i:i + 4])
        ctype = data[i + 4:i + 8]
        end = i + 12 + n
        if end > len(data):
            raise ImageError("image/png is truncated or malformed")
        if ctype not in _PNG_DROP:
            out.append(data[i:end])
        i = end
        if ctype == b"IEND":
            break
    return b"".join(out)


# ---- JPEG ------------------------------------------------------------------

_JPEG_DROP = {0xE1, 0xEC, 0xED, 0xFE}  # APP1 (EXIF/XMP), APP12 (Ducky), APP13 (IPTC), COM
_JPEG_STANDALONE = {0x01, *range(0xD0, 0xD8)}


def _jpeg(data: bytes) -> bytes:
    out, i = [data[:2]], 2
    while i < len(data):
        if data[i] != 0xFF:
            raise ImageError("image/jpeg is truncated or malformed")
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker in _JPEG_STANDALONE:
            out.append(data[i:i + 2])
            i += 2
            continue
        if marker == 0xD9:
            out.append(data[i:i + 2])
            break
        (n,) = struct.unpack(">H", data[i + 2:i + 4])
        end = i + 2 + n
        if end > len(data) or n < 2:
            raise ImageError("image/jpeg is truncated or malformed")
        if marker == 0xDA:  # start of scan: entropy-coded data runs to EOI, copy verbatim
            out.append(data[i:])
            break
        if marker not in _JPEG_DROP:
            out.append(data[i:end])
        i = end
    return b"".join(out)


# ---- WebP ------------------------------------------------------------------

def _webp(data: bytes) -> bytes:
    chunks, i = [], 12
    while i + 8 <= len(data):
        fourcc = data[i:i + 4]
        (n,) = struct.unpack("<I", data[i + 4:i + 8])
        end = i + 8 + n + (n & 1)
        if i + 8 + n > len(data):
            raise ImageError("image/webp is truncated or malformed")
        chunk = data[i:min(end, len(data))]
        if fourcc == b"VP8X":
            chunk = chunk[:8] + bytes([chunk[8] & ~0x0C & 0xFF]) + chunk[9:]  # clear EXIF/XMP flags
        if fourcc not in (b"EXIF", b"XMP "):
            chunks.append(chunk)
        i = end
    body = b"WEBP" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


# ---- GIF -------------------------------------------------------------------

def _sub_blocks_end(data: bytes, i: int) -> int:
    while True:
        n = data[i]
        i += 1 + n
        if n == 0:
            return i


def _gif(data: bytes) -> bytes:
    flags = data[10]
    i = 13 + (3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0)
    out = [data[:i]]
    while True:
        b = data[i]
        if b == 0x3B:
            out.append(b"\x3b")
            break
        if b == 0x21:
            label = data[i + 1]
            end = _sub_blocks_end(data, i + 2)
            app_id = data[i + 3:i + 14] if label == 0xFF else b""
            if label != 0xFE and app_id != b"XMP DataXMP":
                out.append(data[i:end])
            i = end
        elif b == 0x2C:
            lflags = data[i + 9]
            j = i + 10 + (3 * 2 ** ((lflags & 7) + 1) if lflags & 0x80 else 0)
            end = _sub_blocks_end(data, j + 1)
            out.append(data[i:end])
            i = end
        else:
            raise ImageError("image/gif is truncated or malformed")
    return b"".join(out)


_STRIPPERS = {"image/png": _png, "image/jpeg": _jpeg, "image/webp": _webp, "image/gif": _gif}

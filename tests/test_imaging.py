import base64
import struct
import zlib

import pytest

from tieline.imaging import ImageError, decode_data_url, sniff, strip_metadata

# ---- tiny but structurally valid images, built by hand -------------------


def png_chunk(ctype: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data))


def make_png(extra_chunks=()) -> bytes:
    ihdr = png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    idat = png_chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
    return b"\x89PNG\r\n\x1a\n" + ihdr + b"".join(extra_chunks) + idat + png_chunk(b"IEND", b"")


def png_types(data: bytes) -> list[bytes]:
    out, i = [], 8
    while i < len(data):
        (n,) = struct.unpack(">I", data[i:i + 4])
        out.append(data[i + 4:i + 8])
        i += 12 + n
    return out


def jpeg_seg(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def make_jpeg(extra=()) -> bytes:
    app0 = jpeg_seg(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
    dqt = jpeg_seg(0xDB, b"\x00" + bytes(64))
    sof = jpeg_seg(0xC0, b"\x08\x00\x01\x00\x01\x01\x01\x11\x00")
    sos = jpeg_seg(0xDA, b"\x01\x01\x00\x00\x3f\x00")
    scan = b"\x12\x34\xff\x00\x56"  # entropy data with a stuffed 0xFF00
    return b"\xff\xd8" + app0 + b"".join(extra) + dqt + sof + sos + scan + b"\xff\xd9"


def riff_chunk(fourcc: bytes, data: bytes) -> bytes:
    pad = b"\x00" if len(data) % 2 else b""
    return fourcc + struct.pack("<I", len(data)) + data + pad


def make_webp(flags: int, extra=()) -> bytes:
    vp8x = riff_chunk(b"VP8X", bytes([flags, 0, 0, 0]) + b"\x00\x00\x00\x00\x00\x00")
    body = b"WEBP" + vp8x + riff_chunk(b"VP8L", b"\x2f\x00\x00\x00\x00") + b"".join(extra)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def make_gif(extra_blocks=b"") -> bytes:
    header = b"GIF89a" + struct.pack("<HH", 1, 1) + b"\x80\x00\x00"  # GCT of 2 colors
    gct = b"\x00\x00\x00\xff\xff\xff"
    image = b"\x2c" + struct.pack("<HHHH", 0, 0, 1, 1) + b"\x00" + b"\x02\x02\x44\x01\x00"
    return header + gct + extra_blocks + image + b"\x3b"


# ---- sniffing --------------------------------------------------------------


@pytest.mark.parametrize("data,mime", [
    (make_png(), "image/png"),
    (make_jpeg(), "image/jpeg"),
    (make_webp(0), "image/webp"),
    (make_gif(), "image/gif"),
])
def test_sniff_known_formats(data, mime):
    assert sniff(data) == mime


def test_sniff_rejects_svg_and_junk():
    assert sniff(b"<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>") is None
    assert sniff(b"hello") is None


def test_decode_data_url_uses_bytes_not_declared_type():
    url = "data:image/jpeg;base64," + base64.b64encode(make_png()).decode()
    mime, data = decode_data_url(url)
    assert mime == "image/png"
    assert data.startswith(b"\x89PNG")


def test_decode_data_url_rejects_non_image():
    url = "data:image/png;base64," + base64.b64encode(b"<svg/>").decode()
    with pytest.raises(ImageError, match="PNG, JPEG, WebP or GIF"):
        decode_data_url(url)


def test_decode_data_url_rejects_bad_base64():
    with pytest.raises(ImageError, match="base64"):
        decode_data_url("data:image/png;base64,@@@")


def test_decode_data_url_rejects_non_data_url():
    with pytest.raises(ImageError, match="data:"):
        decode_data_url("https://example.com/x.png")


# ---- metadata stripping ----------------------------------------------------


def test_png_drops_text_exif_and_time_chunks():
    dirty = make_png([
        png_chunk(b"tEXt", b"Author\x00Jane"),
        png_chunk(b"eXIf", b"MM\x00*GPS"),
        png_chunk(b"iTXt", b"XML:com.adobe.xmp\x00\x00\x00\x00\x00<x/>"),
        png_chunk(b"tIME", b"\x07\xea\x0c\x01\x00\x00\x00"),
    ])
    clean = strip_metadata(dirty, "image/png")
    assert png_types(clean) == [b"IHDR", b"IDAT", b"IEND"]


def test_jpeg_drops_exif_xmp_and_comments_keeps_image_data():
    exif = jpeg_seg(0xE1, b"Exif\x00\x00MM\x00*GPSLatitude")
    xmp = jpeg_seg(0xE1, b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta/>")
    com = jpeg_seg(0xFE, b"shot at home")
    icc = jpeg_seg(0xE2, b"ICC_PROFILE\x00\x01\x01data")
    clean = strip_metadata(make_jpeg([exif, xmp, com, icc]), "image/jpeg")
    assert b"GPSLatitude" not in clean and b"xmpmeta" not in clean and b"shot at home" not in clean
    assert b"ICC_PROFILE" in clean  # colour profile kept
    assert clean == make_jpeg([icc])


def test_jpeg_truncated_is_rejected():
    with pytest.raises(ImageError):
        strip_metadata(b"\xff\xd8\xff\xe1\x00\x40Exif", "image/jpeg")


def test_webp_drops_exif_xmp_and_clears_flags():
    dirty = make_webp(0x08 | 0x04 | 0x10, [riff_chunk(b"EXIF", b"MM\x00*GPS"), riff_chunk(b"XMP ", b"<x/>")])
    clean = strip_metadata(dirty, "image/webp")
    assert b"EXIF" not in clean and b"XMP " not in clean
    assert clean == make_webp(0x10)
    assert struct.unpack("<I", clean[4:8])[0] == len(clean) - 8


def test_gif_drops_comments_and_xmp_keeps_looping():
    comment = b"\x21\xfe\x05hello\x00"
    xmp = b"\x21\xff\x0bXMP DataXMP\x03<x/\x00"
    loop = b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
    clean = strip_metadata(make_gif(comment + xmp + loop), "image/gif")
    assert clean == make_gif(loop)


def test_clean_image_passes_through_unchanged():
    for data, mime in [(make_png(), "image/png"), (make_jpeg(), "image/jpeg"),
                       (make_webp(0x10), "image/webp"), (make_gif(), "image/gif")]:
        assert strip_metadata(data, mime) == data

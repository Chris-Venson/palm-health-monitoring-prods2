"""Konstanta kategori, warna, dan encoder PNG tile (stdlib zlib) yang dipakai layer peta."""
import struct
import zlib

# Kategori kesehatan; angka lebih tinggi menimpa yang lebih rendah bila berbagi piksel
CAT_NORMAL = 0
CAT_AWAN = 1
CAT_BORDERLINE = 2
CAT_RUSAK_SATU = 3
CAT_RUSAK_KEDUANYA = 4

CATEGORY_RGBA = {
    CAT_NORMAL: (35, 139, 69, 175),          # Green
    CAT_AWAN: (148, 163, 184, 165),          # Slate gray
    CAT_BORDERLINE: (250, 204, 21, 215),     # Amber/Yellow
    CAT_RUSAK_SATU: (252, 141, 89, 225),     # Orange
    CAT_RUSAK_KEDUANYA: (215, 48, 39, 235),  # Red
}

HALF_CELL_DEG = 0.000135  # ~15m half-width for 30m grid cells


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    chunk = chunk_type + data
    return struct.pack("!I", len(data)) + chunk + struct.pack("!I", zlib.crc32(chunk) & 0xFFFFFFFF)


def encode_rgba_png(width: int, height: int, rgba: bytearray) -> bytes:
    """Encode an RGBA bytearray into a PNG byte string using stdlib zlib."""
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)  # Filter type 0 (None)
        start = y * stride
        raw.extend(rgba[start : start + stride])

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=1)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


EMPTY_TILE_PNG = encode_rgba_png(1, 1, bytearray([0, 0, 0, 0]))

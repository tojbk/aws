"""imghdr 兼容垫片: Python 3.13 起删掉了标准库 imghdr,
但 python-telegram-bot 13.7 还在用 imghdr.what() 判断图片类型。
本文件只实现 telegram 用到的 what(), 放在 durain.py 同目录下
就会被优先导入, 不影响其他程序。"""

def what(file, h=None):
    if h is None:
        if isinstance(file, (bytes, bytearray)):
            h = bytes(file)
        else:
            with open(file, "rb") as f:
                h = f.read(32)
    if isinstance(h, (bytes, bytearray)):
        h = bytes(h)
    else:
        return None
    if h.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if h.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if h[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if h.startswith(b"BM"):
        return "bmp"
    if h[:4] == b"RIFF" and h[8:12] == b"WEBP":
        return "webp"
    if h[:4] in (b"MM\x00*", b"II*\x00"):
        return "tiff"
    return None

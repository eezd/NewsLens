import base64
import hashlib
import hmac
import secrets
import struct
import zlib

SCRYPT_N = 16384


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("密码不能为空")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=8, p=1)
    return f"scrypt${SCRYPT_N}$8$1${salt.hex()}${digest.hex()}"


def parse_password_hash(encoded: str) -> tuple[int, int, int, bytes, bytes]:
    try:
        algorithm, n, r, p, salt, digest = encoded.split("$")
        if algorithm != "scrypt" or (int(n), int(r), int(p)) != (SCRYPT_N, 8, 1):
            raise ValueError
        salt_bytes, digest_bytes = bytes.fromhex(salt), bytes.fromhex(digest)
        if len(salt_bytes) != 16 or len(digest_bytes) != 64:
            raise ValueError
        return int(n), int(r), int(p), salt_bytes, digest_bytes
    except (ValueError, TypeError) as error:
        raise ValueError("ADMIN_PASSWORD_HASH 无效，请使用 hash-password 命令生成") from error


def verify_password(password: str, encoded: str) -> bool:
    n, r, p, salt, expected = parse_password_hash(encoded)
    actual = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p)
    return hmac.compare_digest(actual, expected)


def digest_secret(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


# 5×7 点阵仅用于服务端绘制，不把字形文本或答案写入 PNG 元数据。
CAPTCHA_FONT = {
    "A": "0E11111F111111",
    "B": "1E11111E11111E",
    "C": "0F10101010100F",
    "D": "1E11111111111E",
    "E": "1F10101E10101F",
    "F": "1F10101E101010",
    "G": "0F10101711110F",
    "H": "1111111F111111",
    "J": "0702020212120C",
    "K": "11121418141211",
    "L": "1010101010101F",
    "M": "111B1515111111",
    "N": "11191513111111",
    "P": "1E11111E101010",
    "Q": "0E11111115120D",
    "R": "1E11111E141211",
    "S": "0F10100E01011E",
    "T": "1F040404040404",
    "U": "1111111111110E",
    "V": "11111111110A04",
    "W": "11111115151B11",
    "X": "11110A040A1111",
    "Y": "11110A04040404",
    "Z": "1F01020408101F",
    "2": "0E11010204081F",
    "3": "1E01010E01011E",
    "4": "02060A121F0202",
    "5": "1F10101E01011E",
    "6": "0E10101E11110E",
    "7": "1F010204080808",
    "8": "0E11110E11110E",
    "9": "0E11110F01010E",
}


def generate_captcha_code() -> str:
    return "".join(secrets.choice(tuple(CAPTCHA_FONT)) for _ in range(4))


def captcha_image(code: str) -> str:
    width, height = 120, 42
    pixels = bytearray([245, 248, 250] * width * height)
    for index, char in enumerate(code):
        glyph = bytes.fromhex(CAPTCHA_FONT[char])
        left, top = 8 + index * 28 + secrets.randbelow(3), 5 + secrets.randbelow(5)
        for y, row in enumerate(glyph):
            for x in range(5):
                if row & (1 << (4 - x)):
                    for dy in range(4):
                        for dx in range(4):
                            offset = ((top + y * 4 + dy) * width + left + x * 4 + dx) * 3
                            pixels[offset : offset + 3] = b"\x23\x40\x50"
    # 少量浅色噪点，不遮盖字形；不声称图片验证码能抵御 OCR。
    for _ in range(90):
        offset = secrets.randbelow(width * height) * 3
        pixels[offset : offset + 3] = b"\xad\xbd\xc8"

    def chunk(kind, data):
        return (
            struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))
        )

    raw = b"".join(b"\x00" + pixels[y * width * 3 : (y + 1) * width * 3] for y in range(height))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack("!2I5B", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(png).decode()

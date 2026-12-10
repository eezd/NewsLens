import base64
import hashlib
import hmac
import secrets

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


def captcha_image(code: str) -> str:
    # code 仅由内部大写字母和数字生成，不插入外部输入。
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="40">'
        '<rect width="120" height="40" fill="#edf2f7"/>'
        f'<text x="12" y="29" font-size="26" letter-spacing="4">{code}</text></svg>'
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()

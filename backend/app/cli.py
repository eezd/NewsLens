import argparse
from getpass import getpass

from app.core.security import hash_password


def main() -> None:
    parser = argparse.ArgumentParser(description="NewsLens 管理命令")
    parser.add_argument("command", choices=["hash-password"])
    parser.parse_args()
    password = getpass("管理员密码：")
    if password != getpass("再次输入："):
        parser.error("两次密码不一致")
    if not password:
        parser.error("密码不能为空")
    print(hash_password(password))


if __name__ == "__main__":
    main()

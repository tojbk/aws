#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AWS 免费套餐机器人一键启动脚本 (Windows / Linux 通用)

用法: 把本文件放到 aws-bot 项目文件夹里, 然后运行:
    python run.py

脚本会做:
  1. 没有虚拟环境就创建 .venv
  2. 安装 requirements.txt, 并固定 urllib3==1.26.18 和
     setuptools==69.5.1 (python-telegram-bot 13.7 在新版
     Python 上不加这两个固定会导入失败, 已实测)
  3. Python 3.13+ 没有 imghdr 时写一个兼容垫片 imghdr.py
  4. 读 .env 拿配置, 没有就逐项问你, 问完可选择保存到 .env,
     然后验一下 BOT_TOKEN 再启动 aws_bot.py

配置项 (都不写进本脚本, 只存在 .env 或内存里):
  BOT_TOKEN              Telegram 机器人 token
  AUTHORIZED_USERS       你的 Telegram 数字 ID, 多个用英文逗号隔开
  AWS_ACCESS_KEY_ID      AWS 访问密钥 ID
  AWS_SECRET_ACCESS_KEY  AWS 访问密钥
  AWS_REGION             区域, 可空; 不填就在 Telegram 里选 (不设默认区域)
"""

import getpass
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(ROOT, ".env")
KEYS = ["BOT_TOKEN", "AUTHORIZED_USERS", "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY", "AWS_REGION"]
PROMPTS = {
    "BOT_TOKEN": "Telegram BOT_TOKEN: ",
    "AUTHORIZED_USERS": "你的 Telegram 数字 ID AUTHORIZED_USERS (多个用英文逗号隔开): ",
    "AWS_ACCESS_KEY_ID": "AWS 访问密钥 ID: ",
    "AWS_SECRET_ACCESS_KEY": "AWS 访问密钥: ",
    "AWS_REGION": "AWS 区域 (可回车跳过, 在 Telegram 里选): ",
}
SECRET_KEYS = {"BOT_TOKEN", "AWS_SECRET_ACCESS_KEY"}

IMGHDR_SHIM = '''"""imghdr 兼容垫片: Python 3.13 起删掉了标准库 imghdr,
但 python-telegram-bot 13.7 还在用 imghdr.what() 判断图片类型。
本文件只实现 telegram 用到的 what(), 放在 aws_bot.py 同目录下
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
    if h.startswith(b"\\xff\\xd8\\xff"):
        return "jpeg"
    if h.startswith(b"\\x89PNG\\r\\n\\x1a\\n"):
        return "png"
    if h[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if h.startswith(b"BM"):
        return "bmp"
    if h[:4] == b"RIFF" and h[8:12] == b"WEBP":
        return "webp"
    if h[:4] in (b"MM\\x00*", b"II*\\x00"):
        return "tiff"
    return None
'''


def venv_python():
    if os.name == "nt":
        return os.path.join(ROOT, ".venv", "Scripts", "python.exe")
    return os.path.join(ROOT, ".venv", "bin", "python")


def run(cmd, **kwargs):
    print("$ " + " ".join(cmd))
    subprocess.check_call(cmd, cwd=ROOT, **kwargs)


def ensure_venv():
    py = venv_python()
    if os.path.exists(py):
        print("虚拟环境已存在, 跳过创建")
        return py
    print("创建虚拟环境 .venv ...")
    run([sys.executable, "-m", "venv", ".venv"])
    return py


def install_deps(py):
    req = os.path.join(ROOT, "requirements.txt")
    if os.path.exists(req):
        run([py, "-m", "pip", "install", "-r", "requirements.txt"])
    run([py, "-m", "pip", "install",
         "urllib3==1.26.18", "setuptools==69.5.1"])


def ensure_imghdr(py):
    """Python 3.13+ 没有 imghdr, 缺了就写一个垫片到项目目录."""
    probe = subprocess.run(
        [py, "-c", "import imghdr"], capture_output=True)
    if probe.returncode == 0:
        return
    target = os.path.join(ROOT, "imghdr.py")
    if not os.path.exists(target):
        print("当前 Python 没有 imghdr, 写一个兼容垫片 imghdr.py ...")
        with open(target, "w", encoding="utf-8", newline="\n") as f:
            f.write(IMGHDR_SHIM)
    print("已补 imghdr 垫片 (Python 3.13+ 需要)")


def load_env_file():
    env = {}
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
        print("已从 .env 读取配置")
    return env


def prompt_missing(env):
    for key in KEYS:
        if env.get(key):
            continue
        if key == "AWS_REGION":
            value = input(PROMPTS[key]).strip()
        elif key in SECRET_KEYS:
            value = getpass.getpass(PROMPTS[key]).strip()
        else:
            value = input(PROMPTS[key]).strip()
        env[key] = value
    if not env.get("BOT_TOKEN"):
        print("BOT_TOKEN 为空, 无法启动, 先退出")
        sys.exit(1)
    if not env.get("AWS_ACCESS_KEY_ID") or not env.get("AWS_SECRET_ACCESS_KEY"):
        print("警告: AWS 密钥没填, 机器人能启动但查不到机器, 先继续")
    return env


def maybe_save(env):
    if os.path.exists(ENV_FILE):
        return
    ans = input("是否把配置保存到 .env, 下次不用再输? (y/N): ").strip().lower()
    if ans != "y":
        print("不保存, 本次只在内存里用")
        return
    with open(ENV_FILE, "w", encoding="utf-8", newline="\n") as f:
        for key in KEYS:
            f.write("{}={}\n".format(key, env.get(key, "")))
    print("已保存到 .env (别把它发给别人, 也别提交到 git)")


def check_bot_token(token):
    """启动前先用 getMe 验一下 BOT_TOKEN, 无效就用中文说清楚再退出。"""
    if not token or ":" not in token:
        print("BOT_TOKEN 格式不对: 应该是 数字:字母 这种样子")
        print("请去 Telegram 找 @BotFather -> /mybots -> 你的机器人 -> API Token 复制")
        sys.exit(1)
    url = "https://api.telegram.org/bot{}/getMe".format(token)
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            print("BOT_TOKEN 无效, Telegram 拒绝了这个 token (Unauthorized)。")
            print("原因一般是: token 拷错了 / 多了空格引号 / 在 @BotFather 里重新生成过。")
            print("办法: 去 @BotFather -> /mybots -> 你的机器人 -> API Token,")
            print("复制最新的 token, 改到 .env 的 BOT_TOKEN= 这一行再重跑。")
            sys.exit(1)
        print("校验 token 时 Telegram 返回 HTTP {}, 先继续启动。".format(e.code))
        return
    except Exception as e:
        print("校验 token 时网络不通 ({}), 跳过校验直接启动。".format(e))
        return
    if data.get("ok"):
        print("token 有效, 机器人是 @{}".format(
            data.get("result", {}).get("username", "?")))
    else:
        print("token 校验没通过: {}".format(data))
        sys.exit(1)


def main():
    os.chdir(ROOT)
    py = ensure_venv()
    install_deps(py)
    ensure_imghdr(py)
    env = prompt_missing(load_env_file())
    maybe_save(env)
    check_bot_token(env.get("BOT_TOKEN", ""))
    print("启动 aws_bot.py ... (关掉本窗口即停止机器人)")
    full_env = dict(os.environ)
    full_env.update(env)
    try:
        subprocess.check_call(
            [py, os.path.join(ROOT, "aws_bot.py")],
            cwd=ROOT, env=full_env)
    except subprocess.CalledProcessError as e:
        print("")
        print("机器人退出了, 退出码 {}。".format(e.returncode))
        print("常见原因:")
        print("  - BOT_TOKEN 无效: Telegram 报 Unauthorized, 按上面 token 那段提示换 token")
        print("  - AWS 密钥不对: 看 Telegram 里的报错, 去 IAM 重新建一对密钥")
        print("  - 网络问题: 连不上 api.telegram.org 或 AWS, 换个网络再试")
        sys.exit(e.returncode)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AWS 免费套餐 Telegram 机器人 (EC2 + Lightsail)

功能: 创建 / 删除 / 开关机 / 换 IP / 查配额
机器: EC2 (t2.micro / t3.micro) 和 Lightsail (试用套餐)
系统: Windows Server 2025/2022 简体中文版、Debian 13/12、Ubuntu 24.04/22.04
磁盘: EC2 根盘固定 30 GB gp3 (免费套餐上限), Lightsail 用套餐自带盘

免费套餐边界 (2026 年查到的规则, 机器人也会硬拦):
  EC2: 每月 750 小时 t2.micro 或 t3.micro, EBS 总共 30 GB。
       2025-07-15 之前注册的老账号是 12 个月免费期;
       之后注册的新账号是 100-200 美元额度、6 个月 Free Plan,
       额度用完就开始计费, 所以只开一台、及时关机/删除。
  Lightsail: 新账号首 3 个月免费, Linux 5/7/12 美元档、
       Windows 9.5/14/22 美元档 (每月 750 小时), 3 个月后按原价收费。
  注意: 公网 IPv4 / Elastic IP 不用时也会收费, 不用的机器请删除,
       不要只关机。

配置 (环境变量, 不要写进代码或聊天记录):
  BOT_TOKEN               Telegram 机器人 token (@BotFather)
  AUTHORIZED_USERS        能用这个 Bot 的 Telegram 数字 ID, 英文逗号隔开
  AWS_ACCESS_KEY_ID       AWS 访问密钥 ID (IAM 用户, 只要 ec2 + lightsail 权限)
  AWS_SECRET_ACCESS_KEY   AWS 访问密钥
  区域不在这里设, 启动后在 Telegram 里选 (不设默认区域)
                          (没有 t2.micro 的区域会自动改用 t3.micro)

启动: python run.py (同目录, 会建虚拟环境、装依赖、验 token)
"""

import json
import logging
import os
import random
import re
import string
import sys
import threading
import time

import boto3
import telegram
from botocore.exceptions import (ClientError, EndpointConnectionError,
                                NoCredentialsError)
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (CallbackQueryHandler, CommandHandler, Filters,
                          MessageHandler, Updater)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO)
logger = logging.getLogger(__name__)

# ---------------- 配置 ----------------
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
AUTHORIZED_USERS = os.environ.get("AUTHORIZED_USERS", "")
AUTHORIZED_LIST = [int(u) for u in AUTHORIZED_USERS.split(",") if u.strip()]
AWS_REGION = os.environ.get("AWS_REGION") or None  # 不设默认区域

# ---------------- 免费套餐硬限制 (机器人拒绝超出) ----------------
EC2_TYPES = ["t2.micro", "t3.micro"]   # 免费套餐只认这两个
MAX_DISK_GB = 30                        # EBS 免费总额度
LIGHTSAIL_MAX_PRICE = {"linux": 12.0, "windows": 22.0}  # 试用档月费上限 ($)

OS_CHOICES = {
    "win2025": {"label": "Windows Server 2025 简体中文版", "family": "windows"},
    "win2022": {"label": "Windows Server 2022 简体中文版", "family": "windows"},
    "debian13": {"label": "Debian 13", "family": "linux"},
    "debian12": {"label": "Debian 12", "family": "linux"},
    "ubuntu24": {"label": "Ubuntu 24.04 LTS", "family": "linux"},
    "ubuntu22": {"label": "Ubuntu 22.04 LTS", "family": "linux"},
}

# EC2 镜像: SSM 公共参数现查最新版, 不写死 AMI ID
SSM_AMI = {
    "win2025": "/aws/service/ami-windows-latest/"
               "Windows_Server-2025-Chinese_Simplified-Full-Base",
    "win2022": "/aws/service/ami-windows-latest/"
               "Windows_Server-2022-Chinese_Simplified-Full-Base",
    "ubuntu24": "/aws/service/canonical/ubuntu/server/24.04/stable/current/"
                "amd64/hvm/ebs-gp3/ami-id",
    "ubuntu22": "/aws/service/canonical/ubuntu/server/22.04/stable/current/"
                "amd64/hvm/ebs-gp3/ami-id",
}
# Debian 走官方 owner 查最新镜像
DEBIAN_PATTERN = {"debian13": "debian-13-amd64-*",
                  "debian12": "debian-12-amd64-*"}
SG_NAME = "aws-bot-sg"
KEY_DIR = "keys"

STATE = {}  # chat_id -> {"step": ..., "kind": ..., "os": ..., "name": ...}
RESTART_EXIT_CODE = 42  # 机器人在 Telegram 里点了"重启"就用这个码退出,
# run.py 看到就自动重新启动; 正常重启走 execv, 只有 execv 失败才走这条路
UPDATER = None  # main() 里填, 重启时先停掉它再换新进程

REGION_FILE = "regions.json"
REGIONS = {}  # str(chat_id) -> 区域代码, 没选过就返回 None, 用之前必须先选


def load_regions():
    global REGIONS
    try:
        with open(REGION_FILE, encoding="utf-8") as f:
            REGIONS = json.load(f)
    except Exception:
        REGIONS = {}


def save_regions():
    try:
        with open(REGION_FILE, "w", encoding="utf-8") as f:
            json.dump(REGIONS, f)
    except Exception:
        pass


def region_for(chat_id):
    """这个聊天当前用的区域; 没选过、环境变量也没填就返回 None,
    用之前必须先在 Telegram 里选一个。"""
    return REGIONS.get(str(chat_id)) or AWS_REGION


load_regions()


# ---------------- 通用 ----------------
def authorized(update):
    uid = update.effective_user.id
    return uid in AUTHORIZED_LIST


def aws(region=None):
    """返回 (ec2, lightsail, quotas) 三个 client, 缺凭据时返回 (None, 原因)。
    region 没给又没选过区域时直接报错, 不偷偷用默认区域。"""
    region = region or AWS_REGION
    if not region:
        raise RuntimeError("还没选区域, 先在主菜单点 🌍 切换区域选一个。")
    try:
        session = boto3.session.Session(region_name=region)
        return (session.client("ec2"),
                session.client("lightsail"),
                session.client("service-quotas")), None
    except (NoCredentialsError, ClientError) as e:
        return None, "AWS 凭据有问题: {}".format(e)


def aws_err(e):
    """把 boto3 报错翻成中文短句。"""
    if isinstance(e, EndpointConnectionError):
        return ("连不上这个区域的服务端点: 这个区域可能没有这项服务"
                "(比如 Lightsail 只在 34 个区域里的 19 个有), "
                "换个区域再试, 也可能是网络问题。")
    if isinstance(e, ClientError):
        code = e.response.get("Error", {}).get("Code", "?")
        msg = e.response.get("Error", {}).get("Message", "")
        hints = {
            "UnrecognizedClientException": "AWS 密钥不对: AK/SK 拷错了、多了空格引号, "
                "或者 IAM 里这对密钥被删了/停用了。去 IAM 重新建一对密钥, "
                "改到 .env 里再重启机器人。",
            "InvalidClientTokenId": "AWS 密钥不对: AK/SK 拷错了、多了空格引号, "
                "或者 IAM 里这对密钥被删了/停用了。去 IAM 重新建一对密钥, "
                "改到 .env 里再重启机器人。",
            "SignatureDoesNotMatch": "签名不对, 一般是 Secret Key 拷错了或多了空格, "
                "检查 .env 里的 AWS_SECRET_ACCESS_KEY, 改完重启机器人。",
            "AuthFailure": "AWS 密钥不对或已停用, 检查 .env 里的 "
                "AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY, 改完重启机器人。",
            "UnauthorizedOperation": "这个 IAM 用户没有这个操作的权限, 去 IAM 加 ec2 / lightsail 权限。",
            "OptInRequired": "这个区域还没开通 EC2 / Lightsail, 去控制台开一下。",
            "InvalidKeyPair.NotFound": "密钥对不存在。",
            "InvalidGroup.NotFound": "安全组不存在。",
            "InvalidAMIID.NotFound": "镜像在当前区域找不到, 换个区域或系统再试。",
            "VcpuLimitExceeded": "vCPU 配额不够了, 先删掉不用的机器或去控制台提配额。",
            "InstanceLimitExceeded": "实例数量到配额上限了, 先删掉不用的机器。",
            "InvalidParameterValue": "参数不对, 可能是这个区域不支持这个机型/镜像。",
        }
        return "{}: {}".format(code, hints.get(code, msg))
    return str(e)


# EC2 全区域后备表: describe_regions(AllRegions=True) 的结果
# (2026-11-29 核对, 标准分区共 34 个, 不含中国区 / GovCloud)。
# 正常走现查, 只有现查失败 (比如还没配 AWS 密钥) 时才用这张表,
# 所以没配好密钥也能先选区域。名字只写中文, 按钮上显示 "香港 ap-east-1"。
EC2_REGIONS = [
    ("us-east-1", "弗吉尼亚"),
    ("us-east-2", "俄亥俄"),
    ("us-west-1", "北加利福尼亚"),
    ("us-west-2", "俄勒冈"),
    ("af-south-1", "开普敦"),
    ("ap-southeast-4", "墨尔本"),
    ("ap-east-1", "香港"),
    ("ap-east-2", "台湾"),
    ("ap-south-2", "海得拉巴"),
    ("ap-southeast-3", "雅加达"),
    ("ap-southeast-5", "马来西亚"),
    ("ap-southeast-6", "新西兰"),
    ("ap-south-1", "孟买"),
    ("ap-northeast-3", "大阪"),
    ("ap-northeast-2", "首尔"),
    ("ap-southeast-1", "新加坡"),
    ("ap-southeast-2", "悉尼"),
    ("ap-southeast-7", "泰国"),
    ("ap-northeast-1", "东京"),
    ("ca-central-1", "加拿大中部"),
    ("ca-west-1", "卡尔加里"),
    ("eu-central-1", "法兰克福"),
    ("eu-west-1", "爱尔兰"),
    ("eu-west-2", "伦敦"),
    ("eu-south-1", "米兰"),
    ("eu-west-3", "巴黎"),
    ("eu-south-2", "西班牙"),
    ("eu-north-1", "斯德哥尔摩"),
    ("eu-central-2", "苏黎世"),
    ("mx-central-1", "墨西哥中部"),
    ("me-south-1", "巴林"),
    ("me-central-1", "阿联酋"),
    ("il-central-1", "特拉维夫"),
    ("sa-east-1", "圣保罗"),
]


# 区域中文名 = 后备表里的中文名, 按钮、主菜单、配额、详情都用它显示。
REGION_CN = dict(EC2_REGIONS)

# 区域分组 (按大洲, 顺序: 美国、亚洲、大洋洲、欧洲、非洲、加拿大、中东、
# 墨西哥、南美洲)。注意: 新西兰和澳大利亚在地理上属于大洋洲, 不是亚洲,
# 虽然 AWS 把它们标在 "Asia Pacific (亚太)" 里, 这里按地理单独分一组。
REGION_GROUPS = [
    ("美国", ["us-east-1", "us-east-2", "us-west-1", "us-west-2"]),
    ("亚洲", ["ap-east-1", "ap-east-2", "ap-south-1", "ap-south-2",
             "ap-northeast-1", "ap-northeast-2", "ap-northeast-3",
             "ap-southeast-1", "ap-southeast-3", "ap-southeast-5",
             "ap-southeast-7"]),
    ("大洋洲", ["ap-southeast-2", "ap-southeast-4", "ap-southeast-6"]),
    ("欧洲", ["eu-central-1", "eu-central-2", "eu-west-1", "eu-west-2",
             "eu-west-3", "eu-south-1", "eu-south-2", "eu-north-1"]),
    ("非洲", ["af-south-1"]),
    ("加拿大", ["ca-central-1", "ca-west-1"]),
    ("中东", ["me-south-1", "me-central-1", "il-central-1"]),
    ("墨西哥", ["mx-central-1"]),
    ("南美洲", ["sa-east-1"]),
]


def region_cn(code):
    """区域代码对应的中文名, 没有就直接显示代码。"""
    return REGION_CN.get(code, code)


def list_regions():
    """EC2 全区域: 优先现查 describe_regions(AllRegions=True),
    失败 (比如还没配 AWS 密钥) 时用内置的 EC2_REGIONS 表。"""
    try:
        session = boto3.session.Session(region_name="us-east-1")
        regs = session.client("ec2").describe_regions(
            AllRegions=True)["Regions"]
        codes = [r["RegionName"] for r in regs]
        if codes:
            return codes
    except Exception:
        pass
    return [code for code, _ in EC2_REGIONS]


def region_keyboard(chat_id):
    """区域选择第一级: 按大洲分组 (美国、亚洲、欧洲、非洲……),
    每组显示有几个区域, 当前选中的区域所在组打勾。"""
    cur = region_for(chat_id)
    kb = []
    for i, (name, codes) in enumerate(REGION_GROUPS):
        mark = " ✅" if cur in codes else ""
        kb.append([InlineKeyboardButton(
            "{} ({} 个){}".format(name, len(codes), mark),
            callback_data="rg:{}".format(i))])
    kb.append([InlineKeyboardButton("⬅️ 回主菜单", callback_data="menu")])
    return InlineKeyboardMarkup(kb)


def region_group_keyboard(chat_id, group_idx):
    """区域选择第二级: 该分组里的区域, 中文名 + 代码, 当前选中的打勾。"""
    cur = region_for(chat_id)
    name, codes = REGION_GROUPS[group_idx]
    kb = []
    for code in codes:
        text = ("✅ " if code == cur else "") + region_cn(code)
        kb.append([InlineKeyboardButton(
            text, callback_data="setregion:" + code)])
    kb.append([InlineKeyboardButton("⬅️ 返回分组", callback_data="region")])
    return InlineKeyboardMarkup(kb)


def main_menu():
    kb = [
        [InlineKeyboardButton("🖥 EC2 创建", callback_data="ec2_new"),
         InlineKeyboardButton("📋 EC2 列表", callback_data="ec2_list")],
        [InlineKeyboardButton("💡 Lightsail 创建", callback_data="ls_new"),
         InlineKeyboardButton("📋 Lightsail 列表", callback_data="ls_list")],
        [InlineKeyboardButton("📊 查配额 / 免费额度", callback_data="quota")],
        [InlineKeyboardButton("🌍 切换区域", callback_data="region")],
        [InlineKeyboardButton("🔄 重启机器人", callback_data="restart")],
    ]
    return InlineKeyboardMarkup(kb)


def restart_bot():
    """在后台线程里重启机器人: 先停掉轮询, 再用新进程替换当前进程。
    execv 失败 (极少见) 就用退出码 42 退出, run.py 会自动重新启动。"""
    def _do_restart():
        time.sleep(1)  # 让"正在重启"的提示先发出去
        try:
            if UPDATER is not None:
                UPDATER.stop()
        except Exception:
            pass
        try:
            os.execv(sys.executable,
                     [sys.executable, os.path.abspath(__file__)] + sys.argv[1:])
        except Exception:
            sys.exit(RESTART_EXIT_CODE)
    threading.Thread(target=_do_restart, daemon=True).start()


def back_menu():
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("⬅️ 回主菜单", callback_data="menu")]])


def os_menu(kind, family=None):
    """选系统。family 给了就只显示这个家族的系统
    (Lightsail 选了套餐之后, 套餐是 Linux 的就只显示 Linux 系统)。"""
    items = [(k, v) for k, v in OS_CHOICES.items()
             if family is None or v["family"] == family]
    kb = [[InlineKeyboardButton(v["label"],
                                callback_data="os:{}:{}".format(kind, k))]
          for k, v in items]
    if kind == "ls":
        kb.append([InlineKeyboardButton("⬅️ 重新选套餐",
                                        callback_data="ls_new")])
    else:
        kb.append([InlineKeyboardButton("⬅️ 回主菜单", callback_data="menu")])
    return InlineKeyboardMarkup(kb)


def rand_suffix(n=4):
    return "".join(random.choice(string.ascii_lowercase + string.digits)
                   for _ in range(n))


# ---------------- EC2 ----------------
def ec2_free_type(ec2):
    """按顺序找本区域免费套餐可用的机型, t2.micro 优先, 没有就 t3.micro。"""
    try:
        off = ec2.describe_instance_type_offerings(
            LocationType="region",
            Filters=[{"Name": "instance-type", "Values": EC2_TYPES}])
        have = {o["InstanceType"] for o in off.get("InstanceTypeOfferings", [])}
    except ClientError:
        have = set(EC2_TYPES)
    for t in EC2_TYPES:
        if t in have:
            return t
    return EC2_TYPES[0]


def get_ami(ec2, os_key, region=AWS_REGION):
    """查各系统的官方最新镜像 ID (SSM 参数 / 官方 owner 查, 不写死 AMI)。
    Windows 用简体中文版 Full 镜像。"""
    if os_key in SSM_AMI:
        ssm = boto3.session.Session(region_name=region).client("ssm")
        p = ssm.get_parameter(Name=SSM_AMI[os_key])
        return p["Parameter"]["Value"]
    if os_key in DEBIAN_PATTERN:
        imgs = ec2.describe_images(
            Owners=["136693071363"],
            Filters=[{"Name": "name", "Values": [DEBIAN_PATTERN[os_key]]},
                     {"Name": "state", "Values": ["available"]}])
        imgs = sorted(imgs["Images"], key=lambda i: i["CreationDate"],
                      reverse=True)
        if not imgs:
            raise RuntimeError("这个区域找不到 {} 官方镜像".format(
                OS_CHOICES[os_key]["label"]))
        return imgs[0]["ImageId"]
    raise RuntimeError("不支持的系统: {}".format(os_key))


def ensure_keypair(ec2, name):
    """密钥对不存在就建一个, 私钥存到 keys/ 目录 (Windows 密码解密要用)。"""
    os.makedirs(KEY_DIR, exist_ok=True)
    try:
        ec2.describe_key_pairs(KeyNames=[name])
        return os.path.join(KEY_DIR, name + ".pem"), False
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "InvalidKeyPair.NotFound":
            raise
    kp = ec2.create_key_pair(KeyName=name)
    path = os.path.join(KEY_DIR, name + ".pem")
    if os.path.exists(path):
        # 之前跑剩的只读 .pem (0400), 先加写权限再覆盖
        os.chmod(path, 0o600)
    with open(path, "w", encoding="utf-8") as f:
        f.write(kp["KeyMaterial"])
    try:
        os.chmod(path, 0o400)
    except OSError:
        pass
    return path, True


def ensure_sg(ec2, os_key):
    """安全组不存在就建一个, 只放行 SSH 22 / RDP 3389。"""
    try:
        g = ec2.describe_security_groups(GroupNames=[SG_NAME])
        return g["SecurityGroups"][0]["GroupId"]
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "InvalidGroup.NotFound":
            raise
    g = ec2.create_security_group(
        GroupName=SG_NAME, Description="aws-bot: SSH/RDP only")
    gid = g["GroupId"]
    port = 3389 if OS_CHOICES[os_key]["family"] == "windows" else 22
    ec2.authorize_security_group_ingress(
        GroupId=gid,
        IpPermissions=[{"IpProtocol": "tcp", "FromPort": port, "ToPort": port,
                        "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}])
    return gid


def ec2_create(kind_os, name, region=AWS_REGION):
    """创建一台免费套餐内 EC2, 返回实例信息 dict。"""
    clients, err = aws(region)
    if clients is None:
        raise RuntimeError(err)
    ec2 = clients[0]
    itype = ec2_free_type(ec2)
    ami = get_ami(ec2, kind_os, region)
    key_path, _ = ensure_keypair(ec2, name)
    sg = ensure_sg(ec2, kind_os)
    r = ec2.run_instances(
        ImageId=ami, InstanceType=itype, MinCount=1, MaxCount=1,
        KeyName=name, SecurityGroupIds=[sg],
        BlockDeviceMappings=[{
            "DeviceName": "/dev/sda1",
            "Ebs": {"VolumeSize": MAX_DISK_GB, "VolumeType": "gp3",
                    "DeleteOnTermination": True}}],
        TagSpecifications=[{"ResourceType": "instance",
                            "Tags": [{"Key": "Name", "Value": name},
                                     {"Key": "CreatedBy", "Value": "aws-bot"},
                                     {"Key": "OS", "Value": kind_os}]}])
    inst = r["Instances"][0]
    return {"id": inst["InstanceId"], "type": itype, "ami": ami,
            "key": key_path, "os": kind_os}


def ec2_list(region=AWS_REGION):
    clients, err = aws(region)
    if clients is None:
        raise RuntimeError(err)
    ec2 = clients[0]
    r = ec2.describe_instances()
    out = []
    for res in r.get("Reservations", []):
        for i in res["Instances"]:
            name = next((t["Value"] for t in i.get("Tags", [])
                         if t["Key"] == "Name"), "")
            out.append({
                "id": i["InstanceId"], "name": name,
                "type": i.get("InstanceType", ""),
                "state": i["State"]["Name"],
                "ip": i.get("PublicIpAddress", "-"),
                "priv": i.get("PrivateIpAddress", "-"),
                "os": next((t["Value"] for t in i.get("Tags", [])
                            if t["Key"] == "OS"), "?")})
    return out


def ec2_detail(iid, region=AWS_REGION):
    clients, err = aws(region)
    if clients is None:
        raise RuntimeError(err)
    r = clients[0].describe_instances(InstanceIds=[iid])
    return r["Reservations"][0]["Instances"][0]


def ec2_action(iid, action, region=AWS_REGION):
    clients, err = aws(region)
    if clients is None:
        raise RuntimeError(err)
    ec2 = clients[0]
    if action == "start":
        ec2.start_instances(InstanceIds=[iid])
    elif action == "stop":
        ec2.stop_instances(InstanceIds=[iid])
    elif action == "reboot":
        ec2.reboot_instances(InstanceIds=[iid])
    elif action == "delete":
        ec2.terminate_instances(InstanceIds=[iid])
    elif action == "changeip":
        return ec2_change_ip(ec2, iid)
    return None


def ec2_change_ip(ec2, iid):
    """换 IP: 分配新 Elastic IP 并绑定, 旧的解绑释放。
    注意: Elastic IP 挂在运行中的实例上免费, 空挂着要收费, 旧的一定释放。"""
    old_alloc = None
    for a in ec2.describe_addresses().get("Addresses", []):
        if a.get("InstanceId") == iid:
            old_alloc = a
            break
    new = ec2.allocate_address(Domain="vpc")
    ec2.associate_address(InstanceId=iid, AllocationId=new["AllocationId"])
    if old_alloc:
        try:
            ec2.disassociate_address(
                AssociationId=old_alloc.get("AssociationId"))
        except ClientError:
            pass
        try:
            ec2.release_address(AllocationId=old_alloc["AllocationId"])
        except ClientError:
            pass
    return new["PublicIp"]


def ec2_windows_password(iid, key_name, region=AWS_REGION):
    """试着用 keys/ 里的私钥解密 Windows 密码; 解不开就告诉用户去控制台解。"""
    clients, err = aws(region)
    if clients is None:
        raise RuntimeError(err)
    ec2 = clients[0]
    r = ec2.get_password_data(InstanceId=iid)
    enc = r.get("PasswordData", "")
    if not enc:
        return "密码还没生成 (Windows 刚开机要等几分钟), 稍后再点一次。"
    key_path = os.path.join(KEY_DIR, key_name + ".pem")
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        import base64
        with open(key_path, "rb") as f:
            key = serialization.load_pem_private_key(f.read(), password=None)
        plain = key.decrypt(base64.b64decode(enc),
                            padding.PKCS1v15())
        return "Windows 密码:\n`{}`\n(用户名 Administrator)".format(
            plain.decode())
    except ImportError:
        return ("密码已加密, 本机没装 cryptography 解不开。\n"
                "去 AWS 控制台 → EC2 → 实例 → 连接 → RDP，"
                "用 keys/{}.pem 解密即可。".format(key_name))
    except Exception as e:
        return "解密失败 ({}), 去控制台用 keys/{}.pem 手动解密。".format(e, key_name)


# ---------------- Lightsail ----------------
def ls_blueprint(ls, os_key):
    """按系统名在 get_blueprints() 里找, 不写死 blueprintId。"""
    bps = ls.get_blueprints()["blueprints"]
    want = {"win2025": "windows server 2025",
            "win2022": "windows server 2022",
            "debian13": "debian 13",
            "debian12": "debian 12",
            "ubuntu24": "ubuntu 24.04",
            "ubuntu22": "ubuntu 22.04"}[os_key]
    for b in bps:
        if want in (b.get("name", "") + " " + b.get("description", "")).lower():
            return b["blueprintId"]
    raise RuntimeError("这个区域找不到 {} 的蓝图".format(OS_CHOICES[os_key]["label"]))


def ls_bundle_label(b):
    """套餐显示成一行中文: $7 · 1GB内存 · 2核 · 40GB盘 · 2TB流量。"""
    ram = b["ramSizeInGb"]
    ram_s = "{}GB".format(int(ram)) if float(ram) == int(ram) else "{}GB".format(ram)
    return "${} · {}内存 · {}核 · {}GB盘 · {}TB流量".format(
        "{:g}".format(b["price"]), ram_s, b["cpuCount"],
        b["diskSizeInGb"], b["transferPerMonthInGb"] // 1024)


def ls_bundle_options(ls):
    """两个系统家族的通用型前 3 档, 一次现查 get_bundles 分出来。
    返回 {"linux": [...], "windows": [...]} (定价页顺序:
    Linux $5/$7/$12, Windows $9.50/$14/$22)。
    只取带公网 IPv4 的 (publicIpv4AddressCount==1), 排除 IPv6-only 的
    便宜档 ($3.50/$8 那种, 没公网 IPv4 没法直接连)。"""
    bundles = ls.get_bundles()["bundles"]
    out = {}
    for family in ("linux", "windows"):
        limit = LIGHTSAIL_MAX_PRICE[family]
        platform = "LINUX_UNIX" if family == "linux" else "WINDOWS"
        ok = [b for b in bundles
              if platform in (b.get("supportedPlatforms") or [])
              and b.get("isActive", True)
              and b.get("price", 999) <= limit
              and b.get("publicIpv4AddressCount", 1) != 0
              and "ipv6" not in b.get("bundleId", "").lower()]
        ok.sort(key=lambda b: b["price"])
        out[family] = ok[:3]
    return out


def ls_bundles(ls, family):
    """单个家族的通用型前 3 档, 见 ls_bundle_options。"""
    return ls_bundle_options(ls)[family]


def ls_bundle(ls, os_key):
    """跳过选套餐时的兜底: 在试用档里找最便宜的套餐。"""
    opts = ls_bundles(ls, OS_CHOICES[os_key]["family"])
    if not opts:
        raise RuntimeError("这个区域没有免费试用档的套餐")
    return opts[0]


def ls_create(os_key, name, region=AWS_REGION, bundle=None):
    """创建 Lightsail。bundle 是用户在 Telegram 里选的套餐 ID,
    不传 (跳过) 就自动选最便宜的试用档。"""
    clients, err = aws(region)
    if clients is None:
        raise RuntimeError(err)
    ls = clients[1]
    bp = ls_blueprint(ls, os_key)
    if bundle:
        picked = next((b for b in ls.get_bundles()["bundles"]
                       if b["bundleId"] == bundle), None)
        if picked is None:
            raise RuntimeError("选的套餐在这个区域找不到了, 重新选一个")
        chosen = picked
    else:
        chosen = ls_bundle(ls, os_key)
    ls.create_instances(
        instanceNames=[name], availabilityZone=region + "a",
        blueprintId=bp, bundleId=chosen["bundleId"])
    return {"name": name, "blueprint": bp, "bundle": chosen["bundleId"],
            "price": chosen["price"],
            "bundle_label": ls_bundle_label(chosen)}


def ls_list(region=AWS_REGION):
    clients, err = aws(region)
    if clients is None:
        raise RuntimeError(err)
    ls = clients[1]
    return ls.get_instances()["instances"]


def ls_action(name, action, region=AWS_REGION):
    clients, err = aws(region)
    if clients is None:
        raise RuntimeError(err)
    ls = clients[1]
    if action == "start":
        ls.start_instance(instanceName=name)
    elif action == "stop":
        ls.stop_instance(instanceName=name)
    elif action == "reboot":
        ls.reboot_instance(instanceName=name)
    elif action == "delete":
        ls.delete_instance(instanceName=name)
    elif action == "changeip":
        return ls_change_ip(ls, name)
    return None


def ls_change_ip(ls, name):
    """换 IP: 分配新静态 IP 并绑定, 旧的解绑释放 (静态 IP 不绑定也要收费)。"""
    insts = ls.get_instances()["instances"]
    inst = next((i for i in insts if i["name"] == name), None)
    old = inst.get("staticIp", {}).get("name") if inst else None
    new_name = "ip-" + name + "-" + rand_suffix()
    ls.allocate_static_ip(staticIpName=new_name)
    if old:
        try:
            ls.detach_static_ip(staticIpName=old)
        except ClientError:
            pass
        try:
            ls.release_static_ip(staticIpName=old)
        except ClientError:
            pass
    ls.attach_static_ip(staticIpName=new_name, instanceName=name)
    ip = ls.get_static_ip(staticIpName=new_name)["staticIp"]["ipAddress"]
    return ip


# ---------------- 配额 ----------------
def quota_text(region=AWS_REGION):
    clients, err = aws(region)
    if clients is None:
        return "AWS 凭据有问题: {}".format(err)
    ec2, ls, quotas = clients
    lines = ["📊 配额 / 免费额度 (区域 {})".format(region_cn(region)), ""]
    try:
        run = ec2.describe_instances()
        n_running = n_total = 0
        for res in run.get("Reservations", []):
            for i in res["Instances"]:
                n_total += 1
                if i["State"]["Name"] == "running":
                    n_running += 1
        vols = ec2.describe_volumes()["Volumes"]
        ebs_gb = sum(v["Size"] for v in vols)
        lines.append("EC2 实例: 共 {} 台, 运行中 {} 台".format(n_total, n_running))
        lines.append("EBS 总用量: {} GB / 免费 30 GB".format(ebs_gb))
        lines.append("EC2 免费时长: 750 小时/月 (1 台 24×7 刚好; 多开要分摊)")
        try:
            q = quotas.get_service_quota(
                ServiceCode="ec2", QuotaCode="L-1216C47A")
            lines.append("运行中实例配额上限: {} 台".format(q["Quota"]["Value"]))
        except ClientError:
            pass
        ips = ec2.describe_addresses().get("Addresses", [])
        lines.append("Elastic IP: {} 个 (空挂着要收费)".format(len(ips)))
    except ClientError as e:
        lines.append("EC2 查询失败: {}".format(aws_err(e)))
    try:
        insts = ls.get_instances()["instances"]
        lines.append("")
        lines.append("Lightsail 实例: {} 台".format(len(insts)))
        lines.append("Lightsail 试用: 首 3 个月免费 "
                     "(Linux ≤$12/月档, Windows ≤$22/月档, 750 小时/月)")
    except ClientError as e:
        lines.append("Lightsail 查询失败: {}".format(aws_err(e)))
    lines.append("")
    lines.append("⚠️ 免费≠永远免费: EC2 12 个月 / Lightsail 3 个月到期后按原价收费, "
                 "不用就删, 别只关机。")
    return "\n".join(lines)


# ---------------- Telegram 界面 ----------------
def start(update, context):
    if not authorized(update):
        update.message.reply_text("你没有使用这个 Bot 的权限。")
        return
    region = region_for(update.message.chat_id)
    if not region:
        update.message.reply_text(
            "先选个区域 (AWS 全区可选, 之后随时能换):",
            reply_markup=region_keyboard(update.message.chat_id))
        return
    update.message.reply_text(
        "AWS 免费套餐机器人 (当前区域 {})\n"
        "EC2: t2/t3.micro, 根盘 30GB\n"
        "Lightsail: 试用档, 首 3 个月免费\n"
        "点 🌍 切换区域可以换到 AWS 任意区域。\n"
        "选下面的操作:".format(region_cn(region)),
        reply_markup=main_menu())


def help_cmd(update, context):
    update.message.reply_text(
        "/start 主菜单\n/list 列出所有机器\n/quota 查配额和免费额度\n"
        "创建只会在免费套餐内开: EC2 t2/t3.micro + 30GB, "
        "Lightsail 试用档。Windows 密码在 keys/ 目录的 .pem 解密。")


def quota_cmd(update, context):
    if not authorized(update):
        return
    region = region_for(update.message.chat_id)
    if not region:
        update.message.reply_text(
            "先选个区域 (AWS 全区可选):",
            reply_markup=region_keyboard(update.message.chat_id))
        return
    update.message.reply_text(
        quota_text(region), reply_markup=main_menu())


def list_cmd(update, context):
    if not authorized(update):
        return
    region = region_for(update.message.chat_id)
    if not region:
        update.message.reply_text(
            "先选个区域 (AWS 全区可选):",
            reply_markup=region_keyboard(update.message.chat_id))
        return
    try:
        items = ec2_list(region)
        insts = ls_list(region)
    except (ClientError, RuntimeError) as e:
        update.message.reply_text("查询失败: {}".format(aws_err(e)))
        return
    lines = ["EC2 ({} 台):".format(len(items))]
    for i in items:
        lines.append("• {} {} {} {} IP {}".format(
            i["name"] or i["id"], i["type"], i["state"], i["os"], i["ip"]))
    lines.append("")
    lines.append("Lightsail ({} 台):".format(len(insts)))
    for i in insts:
        lines.append("• {} {} {} IP {}".format(
            i["name"], i.get("blueprintId", ""),
            i.get("state", {}).get("name", "?"),
            i.get("publicIpAddress", "-")))
    update.message.reply_text("\n".join(lines) or "没有机器",
                              reply_markup=main_menu())


def button(update, context):
    query = update.callback_query
    chat_id = query.message.chat_id
    if query.from_user.id not in AUTHORIZED_LIST:
        query.answer("没有权限")
        return
    data = query.data
    if (data not in ("menu", "region", "restart", "restart_yes")
            and not data.startswith("setregion:")
            and not data.startswith("rg:")
            and not region_for(chat_id)):
        query.edit_message_text(
            "还没选区域, 先选一个 (AWS 全区可选):",
            reply_markup=region_keyboard(chat_id))
        return
    try:
        if data == "menu":
            STATE.pop(chat_id, None)
            query.edit_message_text("选下面的操作:", reply_markup=main_menu())
        elif data == "quota":
            query.edit_message_text(
                quota_text(region_for(chat_id)), reply_markup=back_menu())
        elif data == "region":
            cur = region_for(chat_id)
            query.edit_message_text(
                "选区域 (当前: {}):".format(
                    region_cn(cur) if cur else "还没选"),
                reply_markup=region_keyboard(chat_id))
        elif data.startswith("rg:"):
            idx = int(data.split(":", 1)[1])
            query.edit_message_text(
                "选区域 - {}:".format(REGION_GROUPS[idx][0]),
                reply_markup=region_group_keyboard(chat_id, idx))
        elif data.startswith("setregion:"):
            code = data.split(":", 1)[1]
            REGIONS[str(chat_id)] = code
            save_regions()
            query.edit_message_text(
                "区域已切换到 {}, 之后创建、列表、查配额都用这个区域。".format(
                    region_cn(code)),
                reply_markup=main_menu())
        elif data == "restart":
            query.edit_message_text(
                "确定重启机器人吗? 重启大概需要几秒, 之后照常用。",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅ 确认重启",
                                         callback_data="restart_yes"),
                    InlineKeyboardButton("取消", callback_data="menu")]]))
        elif data == "restart_yes":
            query.edit_message_text(
                "正在重启机器人, 稍等几秒, 之后发 /start 就能继续用。")
            restart_bot()
        elif data in ("ec2_new", "ls_new"):
            kind = "ec2" if data == "ec2_new" else "ls"
            if kind == "ls":
                clients, err = aws(region_for(chat_id))
                if clients is None:
                    raise RuntimeError(err)
                opts = ls_bundle_options(clients[1])
                if not opts["linux"] and not opts["windows"]:
                    raise RuntimeError("这个区域没有免费试用档的套餐")
                STATE[chat_id] = {"step": "bundle", "kind": kind,
                                  "bundles": opts}
                show_bundle_menu(query, STATE[chat_id])
            else:
                STATE[chat_id] = {"step": "os", "kind": kind}
                query.edit_message_text("选系统 (免费套餐内):",
                                        reply_markup=os_menu(kind))
        elif data.startswith("os:"):
            _, kind, os_key = data.split(":")
            st = STATE.get(chat_id, {})
            if (kind == "ls" and st.get("family")
                    and OS_CHOICES[os_key]["family"] != st["family"]):
                # 正常点不到 (菜单已经按家族过滤了), 只有点了旧消息的按钮
                # 才可能到这里: 回套餐那步重选
                st["step"] = "bundle"
                STATE[chat_id] = st
                show_bundle_menu(query, st,
                                 note="选的系统和套餐不匹配, 重新选套餐:")
            else:
                st.update({"step": "name", "kind": kind, "os": os_key})
                STATE[chat_id] = st
                ask_name(query, st)
        elif data.startswith("bundle:"):
            st = STATE.get(chat_id, {})
            if st.get("step") != "bundle":
                query.edit_message_text("选下面的操作:",
                                        reply_markup=main_menu())
            else:
                bid = data.split(":", 1)[1]
                if bid == "auto":
                    st["bundle"] = None
                    st["bundle_label"] = None
                    st["family"] = None
                else:
                    picked = None
                    fam = None
                    for family, opts in st.get("bundles", {}).items():
                        for b in opts:
                            if b["bundleId"] == bid:
                                picked, fam = b, family
                    if picked is None:
                        raise RuntimeError("这个套餐找不到了, 重新选一个")
                    st["bundle"] = bid
                    st["bundle_label"] = ls_bundle_label(picked)
                    st["family"] = fam
                st["step"] = "os"
                STATE[chat_id] = st
                query.edit_message_text(
                    "选系统 (套餐: {}):".format(
                        st.get("bundle_label") or "自动选最便宜的"),
                    reply_markup=os_menu("ls", family=st.get("family")))
        elif data == "skipname":
            st = STATE.get(chat_id, {})
            st["name"] = "{}-{}".format(st.get("os", "vm"), rand_suffix())
            st["step"] = "confirm"
            STATE[chat_id] = st
            show_confirm(query, st)
        elif data == "confirm":
            st = STATE.get(chat_id, {})
            st["region"] = region_for(chat_id)
            query.edit_message_text("正在创建, 稍等…")
            threading.Thread(target=do_create,
                             args=(chat_id, context.bot, dict(st))).start()
        elif data == "ec2_list":
            show_ec2_list(query)
        elif data == "ls_list":
            show_ls_list(query)
        elif data.startswith("ec2:"):
            _, iid, action = data.split(":")
            if action == "detail":
                show_ec2_detail(query, iid)
            elif action == "delete":
                STATE[chat_id] = {"step": "del", "kind": "ec2", "id": iid}
                query.edit_message_text(
                    "确定删除 EC2 {} 吗? 实例和根盘都会删掉, 不可恢复。".format(iid),
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("✅ 确定删除",
                                             callback_data="ec2:{}:del_yes".format(iid)),
                        InlineKeyboardButton("取消", callback_data="menu")]]))
            elif action == "del_yes":
                query.edit_message_text("正在删除 {}…".format(iid))
                threading.Thread(target=do_action,
                                 args=(chat_id, context.bot, "ec2", iid,
                                       "delete", region_for(chat_id))).start()
            elif action == "password":
                query.edit_message_text("正在取 Windows 密码…")
                threading.Thread(target=do_password,
                                 args=(chat_id, context.bot, iid,
                                       region_for(chat_id))).start()
            else:
                query.edit_message_text("正在执行 {} {}…".format(action, iid))
                threading.Thread(target=do_action,
                                 args=(chat_id, context.bot, "ec2", iid,
                                       action, region_for(chat_id))).start()
        elif data.startswith("ls:"):
            _, name, action = data.split(":")
            if action == "detail":
                show_ls_detail(query, name)
            elif action == "delete":
                query.edit_message_text(
                    "确定删除 Lightsail {} 吗? 不可恢复。".format(name),
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("✅ 确定删除",
                                             callback_data="ls:{}:del_yes".format(name)),
                        InlineKeyboardButton("取消", callback_data="menu")]]))
            elif action == "del_yes":
                query.edit_message_text("正在删除 {}…".format(name))
                threading.Thread(target=do_action,
                                 args=(chat_id, context.bot, "ls", name,
                                       "delete", region_for(chat_id))).start()
            else:
                query.edit_message_text("正在执行 {} {}…".format(action, name))
                threading.Thread(target=do_action,
                                 args=(chat_id, context.bot, "ls", name,
                                       action, region_for(chat_id))).start()
    except (ClientError, RuntimeError) as e:
        query.edit_message_text("失败: {}\n".format(aws_err(e)),
                                reply_markup=back_menu())
    except Exception as e:
        logger.exception("button error")
        query.edit_message_text("出错了: {}".format(e),
                                reply_markup=back_menu())


def show_bundle_menu(query, st, note=""):
    """Lightsail 先选套餐: 两个家族的通用型前 3 档 + 跳过。
    套餐定了系统家族, 后面选系统时只显示这个家族的系统。"""
    opts = st.get("bundles", {})
    kb = []
    for family, fname in (("linux", "Linux"), ("windows", "Windows")):
        for b in opts.get(family, []):
            kb.append([InlineKeyboardButton(
                "{} {}".format(fname, ls_bundle_label(b)),
                callback_data="bundle:" + b["bundleId"])])
    kb.append([InlineKeyboardButton("⏭ 跳过, 自动选最便宜的",
                                    callback_data="bundle:auto")])
    kb.append([InlineKeyboardButton("⬅️ 回主菜单", callback_data="menu")])
    text = "选套餐 (先选定价, 再选系统):"
    if note:
        text = note + "\n" + text
    query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb))


def ask_name(query, st):
    """创建流程里问名字; Lightsail 的话先告诉用户套餐选了什么
    (或跳过自动选最便宜的)。"""
    lines = ["系统: {}".format(OS_CHOICES[st["os"]]["label"])]
    if st["kind"] == "ls":
        lines.append("套餐: {}".format(
            st.get("bundle_label") or "自动选最便宜的"))
    lines.append("回复一个名字 (字母数字横线, 3-20 字), 或点跳过用自动名字:")
    query.edit_message_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("跳过, 用自动名字",
                                 callback_data="skipname")]]))


def confirm_text(st, chat_id):
    """确认页的文字, 两条路 (打字输名字 / 跳过用自动名字) 共用,
    保证 Lightsail 的套餐两边都显示。"""
    kind = "EC2" if st["kind"] == "ec2" else "Lightsail"
    if st["kind"] == "ec2":
        spec = "机型 t2/t3.micro (自动选本区域免费的), 根盘 30GB gp3"
    else:
        spec = "套餐 {} (首 3 个月免费)".format(
            st.get("bundle_label") or "自动选最便宜的试用档")
    return ("确认创建?\n类型: {}\n系统: {}\n名字: {}\n区域: {}\n{}".format(
        kind, OS_CHOICES[st["os"]]["label"], st["name"],
        region_cn(region_for(chat_id)), spec))


def confirm_keyboard():
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ 确认创建", callback_data="confirm"),
        InlineKeyboardButton("取消", callback_data="menu")]])


def show_confirm(query, st):
    query.edit_message_text(
        confirm_text(st, query.message.chat_id),
        reply_markup=confirm_keyboard())


def show_ec2_list(query):
    items = ec2_list(region_for(query.message.chat_id))
    if not items:
        query.edit_message_text("没有 EC2 实例", reply_markup=back_menu())
        return
    kb = [[InlineKeyboardButton(
        "{} {} {} {}".format(i["name"] or i["id"], i["type"], i["state"],
                             i["ip"]),
        callback_data="ec2:{}:detail".format(i["id"]))] for i in items]
    kb.append([InlineKeyboardButton("⬅️ 回主菜单", callback_data="menu")])
    query.edit_message_text("EC2 列表 (点一台看操作):",
                            reply_markup=InlineKeyboardMarkup(kb))


def show_ec2_detail(query, iid):
    i = ec2_detail(iid, region_for(query.message.chat_id))
    name = next((t["Value"] for t in i.get("Tags", []) if t["Key"] == "Name"),
                "")
    os_key = next((t["Value"] for t in i.get("Tags", []) if t["Key"] == "OS"),
                  "?")
    text = ("EC2 {}\n名字: {}\n系统: {}\n机型: {}\n状态: {}\n"
            "公网 IP: {}\n内网 IP: {}\n区域: {}").format(
                iid, name, os_key, i.get("InstanceType", ""),
                i["State"]["Name"], i.get("PublicIpAddress", "-"),
                i.get("PrivateIpAddress", "-"),
                region_cn(region_for(query.message.chat_id)))
    kb = [
        [InlineKeyboardButton("▶️ 开机", callback_data="ec2:{}:start".format(iid)),
         InlineKeyboardButton("⏸ 关机", callback_data="ec2:{}:stop".format(iid)),
         InlineKeyboardButton("🔄 重启", callback_data="ec2:{}:reboot".format(iid))],
        [InlineKeyboardButton("🌐 换 IP (新 Elastic IP)",
                              callback_data="ec2:{}:changeip".format(iid))],
        [InlineKeyboardButton("🗑 删除", callback_data="ec2:{}:delete".format(iid)),
         InlineKeyboardButton("⬅️ 返回", callback_data="ec2_list")],
    ]
    if OS_CHOICES.get(os_key, {}).get("family") == "windows":
        kb.insert(2, [InlineKeyboardButton(
            "🔑 取 Windows 密码",
            callback_data="ec2:{}:password".format(iid))])
    query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb))


def show_ls_list(query):
    insts = ls_list(region_for(query.message.chat_id))
    if not insts:
        query.edit_message_text("没有 Lightsail 实例", reply_markup=back_menu())
        return
    kb = [[InlineKeyboardButton(
        "{} {} {}".format(i["name"], i.get("blueprintId", ""),
                          i.get("state", {}).get("name", "?")),
        callback_data="ls:{}:detail".format(i["name"]))] for i in insts]
    kb.append([InlineKeyboardButton("⬅️ 回主菜单", callback_data="menu")])
    query.edit_message_text("Lightsail 列表 (点一台看操作):",
                            reply_markup=InlineKeyboardMarkup(kb))


def show_ls_detail(query, name):
    insts = ls_list(region_for(query.message.chat_id))
    i = next((x for x in insts if x["name"] == name), None)
    if i is None:
        query.edit_message_text("找不到这台机器", reply_markup=back_menu())
        return
    text = ("Lightsail {}\n蓝图: {}\n套餐: {}\n状态: {}\n"
            "公网 IP: {}\n用户名: {}\n区域: {}").format(
                name, i.get("blueprintId", ""), i.get("bundleId", ""),
                i.get("state", {}).get("name", "?"),
                i.get("publicIpAddress", "-"), i.get("username", "-"),
                region_cn(region_for(query.message.chat_id)))
    kb = [
        [InlineKeyboardButton("▶️ 开机", callback_data="ls:{}:start".format(name)),
         InlineKeyboardButton("⏸ 关机", callback_data="ls:{}:stop".format(name)),
         InlineKeyboardButton("🔄 重启", callback_data="ls:{}:reboot".format(name))],
        [InlineKeyboardButton("🌐 换 IP (新静态 IP)",
                              callback_data="ls:{}:changeip".format(name))],
        [InlineKeyboardButton("🗑 删除", callback_data="ls:{}:delete".format(name)),
         InlineKeyboardButton("⬅️ 返回", callback_data="ls_list")],
    ]
    query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb))


def do_create(chat_id, bot, st):
    region = st.get("region", AWS_REGION)
    try:
        if st["kind"] == "ec2":
            r = ec2_create(st["os"], st["name"], region)
            bot.send_message(
                chat_id,
                "✅ EC2 已创建: {}\n机型: {}\n名字: {}\n"
                "系统: {}\n区域: {}\n密钥: {} (Windows 密码解密要用, 别删)\n"
                "IP 要等开机完成, 点 EC2 列表查看。".format(
                    r["id"], r["type"], st["name"],
                    OS_CHOICES[st["os"]]["label"], region_cn(region),
                    r["key"]),
                reply_markup=main_menu())
        else:
            r = ls_create(st["os"], st["name"], region,
                          bundle=st.get("bundle"))
            bot.send_message(
                chat_id,
                "✅ Lightsail 已创建: {}\n蓝图: {}\n套餐: {}\n"
                "区域: {}\nIP 要等开机完成, 点 Lightsail 列表查看。".format(
                    st["name"], r["blueprint"], r["bundle_label"],
                    region_cn(region)),
                reply_markup=main_menu())
    except (ClientError, RuntimeError) as e:
        bot.send_message(chat_id, "创建失败: {}".format(aws_err(e)),
                         reply_markup=main_menu())
    STATE.pop(chat_id, None)


def do_action(chat_id, bot, kind, ident, action, region=AWS_REGION):
    labels = {"start": "开机", "stop": "关机", "reboot": "重启",
              "delete": "删除", "changeip": "换 IP"}
    try:
        if kind == "ec2":
            r = ec2_action(ident, action, region)
        else:
            r = ls_action(ident, action, region)
        if action == "changeip":
            bot.send_message(chat_id, "✅ 已换 IP, 新 IP: {}".format(r),
                             reply_markup=main_menu())
        elif action == "delete":
            bot.send_message(chat_id, "✅ {} 已删除。".format(ident),
                             reply_markup=main_menu())
        else:
            bot.send_message(chat_id, "✅ {} 已执行, 稍后刷新列表查看状态。".format(
                labels.get(action, action)), reply_markup=main_menu())
    except (ClientError, RuntimeError) as e:
        bot.send_message(chat_id, "失败: {}".format(aws_err(e)),
                         reply_markup=main_menu())


def do_password(chat_id, bot, iid, region=AWS_REGION):
    try:
        i = ec2_detail(iid, region)
        name = next((t["Value"] for t in i.get("Tags", [])
                     if t["Key"] == "Name"), iid)
        bot.send_message(chat_id, ec2_windows_password(iid, name, region),
                         reply_markup=main_menu())
    except (ClientError, RuntimeError) as e:
        bot.send_message(chat_id, "失败: {}".format(aws_err(e)),
                         reply_markup=main_menu())


def on_text(update, context):
    """创建流程里收名字。"""
    if not authorized(update):
        return
    chat_id = update.message.chat_id
    st = STATE.get(chat_id)
    if not st or st.get("step") != "name":
        update.message.reply_text("用 /start 打开主菜单。",
                                  reply_markup=main_menu())
        return
    name = update.message.text.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-]{2,19}", name):
        update.message.reply_text(
            "名字不行: 字母数字横线, 3-20 字, 开头要是字母或数字, 再发一个。")
        return
    st["name"] = name
    st["step"] = "confirm"
    STATE[chat_id] = st
    update.message.reply_text(
        confirm_text(st, chat_id),
        reply_markup=confirm_keyboard())


def main():
    global UPDATER
    if not BOT_TOKEN:
        print("BOT_TOKEN 为空, 先在 .env 里填好再启动")
        sys.exit(1)
    updater = Updater(BOT_TOKEN, use_context=True)
    UPDATER = updater
    dp = updater.dispatcher
    dp.add_handler(CommandHandler("start", start))
    dp.add_handler(CommandHandler("help", help_cmd))
    dp.add_handler(CommandHandler("list", list_cmd))
    dp.add_handler(CommandHandler("quota", quota_cmd))
    dp.add_handler(CallbackQueryHandler(button))
    dp.add_handler(MessageHandler(Filters.text & ~Filters.command, on_text))
    updater.start_polling()
    logger.info("AWS bot started, default region %s",
                AWS_REGION or "未设, 等用户在 Telegram 里选")
    updater.idle()


if __name__ == "__main__":
    main()

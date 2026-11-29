# AWS 免费套餐机器人

Telegram 机器人, 管 EC2 和 Lightsail: 创建 / 删除 / 开关机 / 换 IP / 查配额。
入口 `python run.py`, 主程序 `aws_bot.py`。

## 需要的配置 (环境变量, 别提交到 git)

| 变量 | 说明 |
| --- | --- |
| BOT_TOKEN | Telegram Bot Token (@BotFather) |
| AUTHORIZED_USERS | 能用这个 Bot 的 Telegram 数字 ID, 英文逗号隔开 |
| AWS_ACCESS_KEY_ID | AWS 访问密钥 ID |
| AWS_SECRET_ACCESS_KEY | AWS 访问密钥 |
| AWS_REGION | 区域, 默认 ap-southeast-1 (新加坡) |

AWS 密钥去 IAM 建一个专用用户, 只要 `ec2:*` + `lightsail:*` +
`servicequotas:GetServiceQuota` 权限, 不要给 root 密钥。
不要把这 5 个值写进聊天记录或提交到 git。

区域不设默认值: 第一次用先在 Telegram 里选区域 (AWS 全区可选,
列表是现查 `describe_regions` 的所有已启用区域, 不写死),
之后随时点主菜单的 🌍 切换区域换。选完记在 `regions.json` 里,
重启机器人也不丢; 没选区域之前创建、列表、查配额都会先让你选。
`AWS_REGION` 环境变量也可以空着, 填了就当作已选的区域。
注意: 免费额度是按账号算的, 换区域不会多给 750 小时;
另外 Lightsail 有些区域没有, 选了会报错, 换回有 Lightsail 的区域就行。

## 免费套餐边界 (机器人会硬拦)

- EC2: 只开 **t2.micro / t3.micro** (本区域有 t2.micro 就用它, 没有自动改 t3.micro),
  根盘固定 **30 GB gp3**。每月 750 小时, 1 台 24×7 刚好。
- Lightsail: 只开试用档, Linux ≤$12/月、Windows ≤$22/月, 首 3 个月免费。
- 系统: Windows Server 2025 / 2022 简体中文版、Debian 13 / 12、
  Ubuntu 24.04 / 22.04, 镜像每次现查官方最新 (SSM 参数 / 官方 owner),
  不写死 AMI。注意: Lightsail 的 Windows 蓝图只有英文版,
  简体中文只在 EC2 上; Debian 13 和 Windows Server 2025 的蓝图
  有些区域还没有, 选了会报错, 换个区域或换个系统就行。
- 2025-07-15 之前注册的老账号: 12 个月免费期; 之后注册的新账号:
  100-200 美元额度、6 个月 Free Plan, 额度用完就开始计费。
  所以只开一台, 不用就删, 别只关机。
- 公网 IPv4 / Elastic IP / 静态 IP 空挂着也要收费,
  换 IP 时旧的会自动解绑释放; 快照、负载均衡都不在免费内, 别开。

## 在 Windows 上跑

1. Python 3.10 / 3.12 / 3.15 都能跑。3.13+ 已删标准库 `imghdr`,
   `run.py` 会自动写一个 `imghdr.py` 垫片, 不用降级。
2. 把 `run.py`、`aws_bot.py`、`requirements.txt` 放到同一个文件夹,
   运行 `python run.py`, 按提示填 5 个配置 (可保存到 `.env`)。
3. 去 Telegram 给机器人发 `/start`, 点按钮操作。
   EC2 Windows 机器的密码: 点机器详情里的“取 Windows 密码”,
   私钥在 `keys/<名字>.pem`, 机器人会尽量直接解密给你。

## 在这台虚拟机上跑

```bash
cd ~/workspace/aws-bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install "urllib3==1.26.18" "setuptools==69.5.1"
.venv/bin/python aws_bot.py   # 或 python3 run.py
```

## 功能清单

- 创建: EC2 / Lightsail, 选系统 → 写名字 (或跳过自动生成) → 确认
- 列表: EC2 / Lightsail, 点一台进详情
- 开机 / 关机 / 重启 / 删除 (删除要二次确认)
- 换 IP: EC2 分配新 Elastic IP 并绑定、释放旧的;
  Lightsail 分配新静态 IP 并绑定、释放旧的
- 查配额: EC2 实例数、EBS 总用量 / 30GB、运行实例配额上限、
  Elastic IP 个数、Lightsail 台数, 加免费额度提醒
- Windows: 取密码 (有 cryptography 时直接解密, 否则告诉你去控制台用 .pem 解)

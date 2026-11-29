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

AWS 密钥去 IAM 建一个专用用户, 只要 `ec2:*` + `lightsail:*` +
`servicequotas:GetServiceQuota` 权限, 不要给 root 密钥。
不要把这 4 个值写进聊天记录或提交到 git。

区域不设默认值: 第一次用先在 Telegram 里选区域, 之后随时点主菜单的
🌍 切换区域换。EC2 和 Lightsail 用同一个区域选择。
区域先按大洲分组再选: 美国、亚洲、大洋洲、欧洲、非洲、加拿大、中东、
墨西哥、南美洲, 点进分组再选具体区域, 区域名都显示中文 (如新加坡、
弗吉尼亚), 当前选中的打勾。注: 新西兰和澳大利亚按地理属于大洋洲,
虽然 AWS 把它们标在 "Asia Pacific (亚太)" 里。区域列表直接用 EC2 的全区域: 优先现查
`describe_regions(AllRegions=True)` (标准分区 34 个, 不含中国区 /
GovCloud, 那两个分区要另外的账号), 现查失败 (比如还没配 AWS 密钥)
时用内置的同一份表, 所以没配好密钥也能先选区域; opt-in 区域
(如 af-south-1、ap-east-1) 也都能选, 账号没开通那个区域时 AWS 会
报 `OptInRequired`, 机器人会提示去控制台开通。区域名只写中文,
按钮、主菜单、配额、详情、确认页都只显示中文名 (如新加坡、香港),
代码 (ap-southeast-1 这种) 只留在内部调用里, 不显示。
选完记在 `regions.json` 里, 重启机器人也不丢; 没选区域之前创建、
列表、查配额都会先让你选。区域只在 Telegram 里选, `run.py` 启动时
不再问区域; `.env` 里就算有旧的 `AWS_REGION` 也会被忽略。
注意: 免费额度是按账号算的, 换区域不会多给 750 小时。
另外 Lightsail 只在其中 19 个区域有 (弗吉尼亚、俄亥俄、俄勒冈、香港、
雅加达、马来西亚、孟买、首尔、新加坡、悉尼、东京、加拿大中部、法兰克福、
爱尔兰、伦敦、巴黎、斯德哥尔摩、西班牙、圣保罗), 选了没有 Lightsail 的
区域, 机器人会提示换个区域再试。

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
   `cryptography` 是可选依赖: 装不上 (32 位 Python 常没有对应轮子,
   从源码编还要 Rust) 也不影响启动, 密码改去 AWS 控制台用 `.pem`
   手动解密就行。
   重启机器人: 主菜单点“🔄 重启机器人”, 确认后机器人先停掉轮询,
   再用新进程替换自己, 几秒后照常用; 万一替换失败就用退出码 42
   退出, `run.py` 看到 42 会自动重新启动, 不用手动再跑。
   Lightsail 套餐: 创建时先选套餐再选系统。点 Lightsail 创建后先出
   套餐菜单, 通用型前 3 档现查 `get_bundles` (Linux $5/$7/$12,
   Windows $9.50/$14/$22, 都是带公网 IPv4 的, 含定价页
   https://aws.amazon.com/cn/lightsail/pricing/ 的通用型前 3 档;
   IPv6-only 的便宜档 $3.50/$8 不算, 没公网 IPv4 没法直接连)。
   选了套餐, 后面选系统时只显示这个家族的系统 (Linux 套餐就只显示
   Debian / Ubuntu, Windows 套餐就只显示 Windows Server)。
   这步是可选的, 也可以点“跳过, 自动选最便宜的”, 机器人就按以前
   那样自动挑最便宜的试用档, 系统也就不限制家族。
   AWS 密钥: `run.py` 启动时会先用 STS 验一下密钥, 有效就打印账号,
   无效 (UnrecognizedClientException / InvalidClientTokenId /
   SignatureDoesNotMatch) 就直接告诉你密钥不对并退出, 别等到创建机器
   才报英文; 网络不通之类的只警告, 照常启动。`.env` 里的值如果带了
   引号 (如 `AWS_SECRET_ACCESS_KEY="xxx"`), 读的时候会自动去掉,
   不然引号跟着密钥发过去 AWS 就报密钥无效。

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

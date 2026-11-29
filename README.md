# AWS 免费套餐 Telegram 机器人

用 Telegram 管 AWS 免费套餐内的机器: 创建 / 删除 / 开机 / 关机 / 重启 / 换 IP / 查配额。

- **EC2**: 只开 t2.micro / t3.micro, 根盘固定 30 GB gp3
- **Lightsail**: 只开试用档 (Linux ≤$12/月, Windows ≤$22/月), 首 3 个月免费
- **系统**: Windows Server 2025 / 2022 简体中文版、Debian 13 / 12、Ubuntu 24.04 / 22.04
- **区域**: 不设默认值, 第一次用在 Telegram 里从 AWS 全区里选

用法和配置见 [RUN.md](RUN.md)。入口 `python run.py`, 主程序 `aws_bot.py`。

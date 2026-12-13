# Polymarket 尾盘扫描器

找"结果已出、等待结算"、还有 0.95–0.99 卖单的市场，推送提醒，并记录模拟盘。**只读公开数据，不下单。**

- 方案与风控：`PLAN.md`
- 回测：`backtest/tail_backtest.py`，结果见 `backtest/RESULTS.md`

## 运行（自己电脑，Python 3.10+）

```bash
pip install -r requirements.txt
cp bot/config.example.json bot/config.json   # 按需修改
python -m bot.scanner once     # 扫一次
python -m bot.scanner run      # 持续运行（默认每 60 秒）
python -m bot.scanner report   # 模拟盘报表
```

## 通知（邮件 / 微信 / LINE / Telegram，可同时开多个）
```bash
cp .env.example .env        # 填上你要用的渠道；.env 不会提交到仓库
python -m bot.scanner test-notify   # 发一条测试消息
```
| 渠道 | 怎么拿到配置 | 备注 |
|---|---|---|
| 邮件 | 邮箱的 SMTP 地址 + 应用专用密码 / 授权码 | 最稳，免费 |
| 微信 · PushPlus | pushplus.plus 微信扫码 → token | 免费每天 200 条，推荐 |
| 微信 · Server酱 | sct.ftqq.com 微信扫码 → SendKey | 免费每天 5 条 |
| LINE | LINE Developers 建 Messaging API channel → token + 你的 user ID | LINE Notify 已于 2025 年停止服务 |
| Telegram | @BotFather 建机器人 → token + chat id | |

没配置任何渠道时只在终端打印。

## 提醒分级
- 🟢 **A**：UMA 已提案（挑战期通常 2 小时）
- 🟡 **B**：已过截止时间、还没提案 —— 需要你自己确认结果确实已出
- ⚠️ 提案了但离截止还很远：可能是提前结算，也可能是错误提案

## 主要配置（`bot/config.json`）
| 键 | 含义 |
|---|---|
| `min_price` / `max_price` | 只提醒卖一在这个区间的（默认 0.95–0.99） |
| `min_fill_usd` / `max_stake_usd` | ≤ max_price 至少能买多少 / 每个市场最多买多少 |
| `exclude_tags` / `exclude_keywords` | 黑名单：体育、加密、天气、推文计数、温度、年度人物等 |
| `level_b_exclude_tags` | B 级额外排除选举（计票可能翻转） |

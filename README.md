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

## Telegram 推送（可选）
1. 在 Telegram 找 @BotFather，`/newbot` 创建机器人，拿到 token
2. 给你的机器人发一条消息，然后打开 `https://api.telegram.org/bot<token>/getUpdates` 找到 `chat.id`
3. 运行前设置环境变量（不要写进代码或提交到仓库）：
   ```bash
   export TELEGRAM_BOT_TOKEN=...
   export TELEGRAM_CHAT_ID=...
   ```
没设置时只在终端打印。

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

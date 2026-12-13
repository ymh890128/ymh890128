"""推送通知。配置了哪个渠道就发哪个，可以同时开多个；都没配置时只打印到终端。

在仓库根目录的 .env 文件（不会提交到仓库）或系统环境变量里设置：

  邮件（SMTP，Gmail / QQ 邮箱 / 163 等都可以，密码用"应用专用密码/授权码"）
    SMTP_HOST=smtp.gmail.com  SMTP_PORT=465  SMTP_USER=you@gmail.com
    SMTP_PASS=应用专用密码     EMAIL_TO=you@gmail.com

  微信（二选一）
    PUSHPLUS_TOKEN=...    # pushplus.plus 扫码关注后获取，免费每天 200 条
    SERVERCHAN_KEY=...    # sct.ftqq.com（Server酱），免费每天 5 条

  LINE（LINE Messaging API；原来的 LINE Notify 已在 2025 年停止服务）
    LINE_CHANNEL_TOKEN=... # Messaging API channel 的 long-lived access token
    LINE_USER_ID=...       # 你的 user ID（U 开头），在 LINE Developers 后台 Basic settings 里

  Telegram
    TELEGRAM_BOT_TOKEN=...  TELEGRAM_CHAT_ID=...
"""

from __future__ import annotations

import os
import smtplib
import ssl
from email.mime.text import MIMEText
from email.header import Header
from pathlib import Path

import requests

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def _load_env_file() -> None:
    if not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env_file()


def _env(*names: str) -> list[str] | None:
    vals = [os.getenv(n) for n in names]
    return vals if all(vals) else None


# ---------------------------------------------------------------- 各渠道


def _email(title: str, text: str) -> None:
    cfg = _env("SMTP_HOST", "SMTP_USER", "SMTP_PASS", "EMAIL_TO")
    if not cfg:
        return
    host, user, pw, to = cfg
    port = int(os.getenv("SMTP_PORT", "465"))
    msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"] = Header(title, "utf-8")
    msg["From"] = user
    msg["To"] = to
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=30) as s:
            s.login(user, pw)
            s.sendmail(user, [x.strip() for x in to.split(",")], msg.as_string())
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls(context=ssl.create_default_context())
            s.login(user, pw)
            s.sendmail(user, [x.strip() for x in to.split(",")], msg.as_string())


def _pushplus(title: str, text: str) -> None:
    cfg = _env("PUSHPLUS_TOKEN")
    if not cfg:
        return
    r = requests.post(
        "https://www.pushplus.plus/send",
        json={"token": cfg[0], "title": title, "content": text, "template": "txt"},
        timeout=20,
    )
    if r.status_code != 200 or r.json().get("code") != 200:
        raise RuntimeError(r.text[:200])


def _serverchan(title: str, text: str) -> None:
    cfg = _env("SERVERCHAN_KEY")
    if not cfg:
        return
    r = requests.post(f"https://sctapi.ftqq.com/{cfg[0]}.send", data={"title": title[:100], "desp": text}, timeout=20)
    if r.status_code != 200 or r.json().get("code") != 0:
        raise RuntimeError(r.text[:200])


def _line(title: str, text: str) -> None:
    cfg = _env("LINE_CHANNEL_TOKEN", "LINE_USER_ID")
    if not cfg:
        return
    token, uid = cfg
    r = requests.post(
        "https://api.line.me/v2/bot/message/push",
        headers={"Authorization": f"Bearer {token}"},
        json={"to": uid, "messages": [{"type": "text", "text": text[:4900]}]},
        timeout=20,
    )
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code} {r.text[:200]}")


def _telegram(title: str, text: str) -> None:
    cfg = _env("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")
    if not cfg:
        return
    r = requests.post(
        f"https://api.telegram.org/bot{cfg[0]}/sendMessage",
        json={"chat_id": cfg[1], "text": text, "disable_web_page_preview": True},
        timeout=20,
    )
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code} {r.text[:200]}")


CHANNELS = {"邮件": _email, "PushPlus微信": _pushplus, "Server酱微信": _serverchan, "LINE": _line, "Telegram": _telegram}


def enabled() -> list[str]:
    need = {
        "邮件": ("SMTP_HOST", "SMTP_USER", "SMTP_PASS", "EMAIL_TO"),
        "PushPlus微信": ("PUSHPLUS_TOKEN",),
        "Server酱微信": ("SERVERCHAN_KEY",),
        "LINE": ("LINE_CHANNEL_TOKEN", "LINE_USER_ID"),
        "Telegram": ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"),
    }
    return [k for k, v in need.items() if _env(*v)]


def send(text: str, title: str | None = None) -> None:
    """打印到终端，并发到所有已配置的渠道；某个渠道失败不影响其它渠道。"""
    print(text, flush=True)
    print("-" * 60, flush=True)
    title = title or " ".join(text.splitlines()[:2])[:80]
    for name, fn in CHANNELS.items():
        try:
            fn(title, text)
        except Exception as e:  # noqa: BLE001
            print(f"[{name}] 发送失败: {e}", flush=True)

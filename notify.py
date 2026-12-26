"""GitHub Actions 构建通知：PushPlus + QQ 邮件（UTF-8，避免乱码）。

依赖环境变量：
  PUSHPLUS_TOKEN  PushPlus 令牌（可空）
  SMTP_USER / SMTP_PASS / MAIL_TO  可选，缺省则不发电邮
  VERSION / STATUS / RUN_URL / DL_URL / SKIPPED
"""
import os
import smtplib
import ssl
import sys
import urllib.parse
import urllib.request
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr

# Windows runner 的控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

ver = os.environ.get("VERSION", "?")
status = os.environ.get("STATUS", "?")
run_url = os.environ.get("RUN_URL", "")
dl_url = os.environ.get("DL_URL", "")
skipped = os.environ.get("SKIPPED", "false")

if status == "success":
    title = "v2rayN %s 已是最新定制版" % ver if skipped == "true" else "v2rayN %s 定制版编译完成" % ver
else:
    title = "v2rayN 自动编译失败（%s）" % status

body = "版本: %s\n状态: %s\n跑批: %s\n下载: %s\n" % (ver, status, run_url, dl_url)
if skipped == "true":
    body += "说明: 该版本已存在 Release，本次跳过编译。\n"
print(body)

# 1) PushPlus
token = os.environ.get("PUSHPLUS_TOKEN", "").strip()
if token:
    data = urllib.parse.urlencode(
        {"token": token, "title": title, "content": body, "template": "txt"},
        encoding="utf-8",
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://www.pushplus.plus/send",
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            print("pushplus:", r.read().decode("utf-8", "ignore")[:200])
    except Exception as e:  # noqa: BLE001
        print("pushplus failed:", repr(e))

# 2) QQ 邮件
user = os.environ.get("SMTP_USER", "").strip()
pwd = os.environ.get("SMTP_PASS", "").strip()
to = (os.environ.get("MAIL_TO", "").strip() or user)
if user and pwd and to:
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = Header(title, "utf-8")
    msg["From"] = formataddr((str(Header("v2rayN 自动编译", "utf-8")), user))
    msg["To"] = to
    try:
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=60, context=ctx) as s:
            s.login(user, pwd)
            s.sendmail(user, [x.strip() for x in to.split(",") if x.strip()], msg.as_string())
        print("mail sent ->", to)
    except Exception as e:  # noqa: BLE001
        print("mail failed:", repr(e))
        sys.exit(0)

"""构建失败邮件提醒（成功时不发）。

依赖环境变量：
  SMTP_USER / SMTP_PASS / MAIL_TO  缺省则不发
  VERSION / STATUS / RUN_URL / CONFLICT
"""
import os
import re
import smtplib
import ssl
import sys
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr

# Windows runner 控制台默认 cp1252，打印中文会 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

ver = os.environ.get("VERSION", "?")
status = os.environ.get("STATUS", "failure")
run_url = os.environ.get("RUN_URL", "")
conflict = (os.environ.get("CONFLICT") or os.environ.get("PATCH_CONFLICT") or "").strip() in ("1", "true", "True")

# 上游改动撞车时，把 git apply 的冲突行带进邮件，省得再去翻日志
conflict_lines = []
if conflict:
    log = os.path.join(os.environ.get("GITHUB_WORKSPACE", "."), "apply.log")
    try:
        with open(log, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if re.search(r"error:|does not apply|patch failed", line):
                    conflict_lines.append(line.strip()[:300])
    except Exception as exc:  # noqa: BLE001
        conflict_lines.append("（读取 apply.log 失败：%s）" % exc)
    conflict_lines = conflict_lines[:15]

if conflict:
    title = "【需要手工适配】v2rayN 定制补丁与上游冲突（%s）" % ver
else:
    title = "【编译失败】v2rayN 定制版 %s 构建失败" % ver

body = ["版本: %s" % ver, "状态: %s" % status, "跑批: %s" % run_url, ""]
if conflict:
    body += [
        "上游源码改到了定制补丁涉及的文件，git apply 打不上，本次没有出包。",
        "旧版本 Release 未受影响，客户端不会拿到坏包。",
        "处理办法：在服务器拉取上游新版本，按下面的冲突文件重新适配后重出补丁。",
        "",
        "--- git apply 冲突输出 ---",
    ]
    body += conflict_lines or ["（无输出，请打开跑批日志查看）"]
else:
    body += ["失败原因不是补丁冲突，请打开跑批日志看具体步骤。"]

body += ["", "只在失败时发信，编译成功不会再发邮件。"]

text = "\n".join(body)
print(text)

summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
if summary:
    try:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## %s\n\n```\n%s\n```\n" % (title, text))
    except Exception as e:  # noqa: BLE001
        print("summary failed:", repr(e))

user = os.environ.get("SMTP_USER", "").strip()
pwd = os.environ.get("SMTP_PASS", "").strip()
to = os.environ.get("MAIL_TO", "").strip() or user
if not (user and pwd and to):
    print("未配置 SMTP，跳过发信")
    sys.exit(0)

msg = MIMEText(text, "plain", "utf-8")
msg["Subject"] = Header(title, "utf-8")
msg["From"] = formataddr((str(Header("v2rayN 自动编译", "utf-8")), user))
msg["To"] = to

ctx = ssl.create_default_context()
sent = False
for port in (465, 587):
    try:
        if port == 465:
            s = smtplib.SMTP_SSL("smtp.qq.com", port, timeout=60, context=ctx)
        else:
            s = smtplib.SMTP("smtp.qq.com", port, timeout=60)
            s.starttls(context=ctx)
        with s:
            s.login(user, pwd)
            s.sendmail(user, [x.strip() for x in to.split(",") if x.strip()], msg.as_string())
        print("mail sent via %d -> %s" % (port, to))
        sent = True
        break
    except Exception as e:  # noqa: BLE001
        print("mail failed on %d: %r" % (port, e))

sys.exit(0 if sent else 1)

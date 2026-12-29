#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""代理可用性巡检：连不上就开 issue 并发邮件；恢复后自动关 issue 再发一封恢复信。

环境变量：
  PROXY_URL      http://user:pass@host:port
  SMTP_USER / SMTP_PASS / MAIL_TO
  GITHUB_TOKEN / GITHUB_REPO / RUN_URL
"""
import json
import os
import smtplib
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr
from urllib.parse import urlparse

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

TAG = "[代理不可用]"
API = "https://api.github.com"
PROBE_TARGET = "https://api.github.com/zen"
RETRIES = 3
RETRY_GAP = 8

proxy_url = os.environ.get("PROXY_URL", "").strip()
token = os.environ.get("GITHUB_TOKEN", "").strip()
repo = os.environ.get("GITHUB_REPO", "").strip()
run_url = os.environ.get("RUN_URL", "").strip()


def masked():
    """代理的脱敏展示：host:port。"""
    try:
        u = urlparse(proxy_url)
        return "%s:%s" % (u.hostname, u.port)
    except Exception:  # noqa: BLE001
        return "（未配置）"


def api(method, path, payload=None):
    """path 以 / 开头；仓库级调用请自行带上 /repos/<repo> 前缀。"""
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("User-Agent", "proxy-watch")
    req.add_header("Accept", "application/vnd.github+json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode(errors="replace")
            return r.status, (json.loads(body) if body.strip().startswith(("[", "{")) else body)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")[:400]


def probe_once(timeout=20):
    """经代理请求一次，返回 (ok, 说明)。"""
    u = urlparse(proxy_url)
    try:
        with socket.create_connection((u.hostname, u.port or 80), timeout=10):
            pass
    except Exception as e:  # noqa: BLE001
        return False, "TCP 连不上：%r" % (e,)

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    )
    req = urllib.request.Request(PROBE_TARGET, headers={"User-Agent": "proxy-watch"})
    try:
        with opener.open(req, timeout=timeout) as r:
            return (r.status == 200), "HTTP %d" % r.status
    except Exception as e:  # noqa: BLE001
        return False, "经代理请求失败：%r" % (e,)


def send_mail(title, body):
    user = os.environ.get("SMTP_USER", "").strip()
    pwd = os.environ.get("SMTP_PASS", "").strip()
    to = os.environ.get("MAIL_TO", "").strip() or user
    if not (user and pwd and to):
        print("未配置 SMTP，跳过发信")
        return False
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = Header(title, "utf-8")
    msg["From"] = formataddr((str(Header("代理巡检", "utf-8")), user))
    msg["To"] = to
    ctx = ssl.create_default_context()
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
            return True
        except Exception as e:  # noqa: BLE001
            print("mail failed on %d: %r" % (port, e))
    return False


def main():
    if not proxy_url:
        print("未配置 PROXY_URL，退出")
        return 0

    # 基线：先确认检测机自己能上 GitHub，否则无法区分“代理挂了”和“检测机网络不通”
    st, _ = api("GET", "/zen")
    if st != 200:
        print("检测机自身访问 GitHub 失败（HTTP %s），本轮跳过判定，不发通知" % st)
        return 0

    ok, detail = False, ""
    for i in range(RETRIES):
        ok, detail = probe_once()
        print("第 %d/%d 次：%s %s" % (i + 1, RETRIES, "可用" if ok else "不可用", detail))
        if ok:
            break
        if i < RETRIES - 1:
            time.sleep(RETRY_GAP)

    st, issues = api("GET", "/repos/%s/issues?state=open&per_page=50" % repo)
    if st != 200 or not isinstance(issues, list):
        print("查 issue 失败：%s %s" % (st, issues))
        return 1
    existing = [x for x in issues if x.get("title", "").startswith(TAG)]

    if not ok:
        text = "\n".join([
            "代理 %s 连续 %d 次检测不可用。" % (masked(), RETRIES),
            "最后一次错误：%s" % detail,
            "时间：%s（UTC）" % time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
            "跑批：%s" % run_url,
            "",
            "修复后下一次巡检会自动恢复并再发一封恢复通知。",
        ])
        if existing:
            print("已有 open issue #%s，故障持续中，不重复发信" % existing[0]["number"])
            api("POST", "/repos/%s/issues/%d/comments" % (repo, existing[0]["number"]),
                {"body": "再次检测失败：%s\n%s" % (detail, run_url)})
        else:
            st, issue = api("POST", "/repos/%s/issues" % repo, {
                "title": "%s %s 连不上（%s）" % (TAG, masked(), time.strftime("%Y-%m-%d %H:%M")),
                "body": text,
            })
            print("创建 issue：%s" % (issue.get("number") if isinstance(issue, dict) else st))
            send_mail("【代理挂了】%s 连不上" % masked(), text)
        return 0

    # 可用
    if existing:
        n = existing[0]["number"]
        api("POST", "/repos/%s/issues/%d/comments" % (repo, n), {"body": "巡检已恢复可用：%s\n%s" % (detail, run_url)})
        api("PATCH", "/repos/%s/issues/%d" % (repo, n), {"state": "closed"})
        print("已关闭 issue #%d" % n)
        send_mail("【代理恢复】%s 已可用" % masked(), "\n".join([
            "代理 %s 已恢复（%s）。" % (masked(), detail),
            "时间：%s（UTC）" % time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
            "跑批：%s" % run_url,
        ]))
    else:
        print("代理可用（%s），无需通知" % detail)
    return 0


if __name__ == "__main__":
    sys.exit(main())

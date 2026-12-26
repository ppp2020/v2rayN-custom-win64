"""GitHub Actions 构建通知：不发送任何邮件，只把结果写进跑批摘要。

依赖环境变量：
  VERSION / STATUS / RUN_URL / DL_URL / SKIPPED
"""
import os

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

summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
if summary:
    try:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## %s\n\n```\n%s```\n" % (title, body))
    except Exception as e:  # noqa: BLE001
        print("summary failed:", repr(e))

print("notify: 仅写入跑批摘要，未发送邮件")

# v2rayN 定制版自动编译（GitHub Actions）

在 GitHub 云端（windows-latest）自动把上游 [2dust/v2rayN](https://github.com/2dust/v2rayN) 编译成 Windows exe，并打上定制补丁：

1. **全节点自动测延迟**：后台每 10 秒对列表里全部节点做一轮「真连接延迟」测试，工具栏秒表按钮可开关（默认开）。
2. **自动更新**：程序启动 2 分钟后检查本仓库最新 Release，版本更高就后台下载 → 校验 sha256 → 解包 → 写一个替换脚本 → 重启完成更新；之后每 6 小时复查一次。内置「检查更新」菜单同样指向本仓库。

本仓库只放这几样东西：

- `.github/workflows/build-custom-win64.yml` —— 工作流：读上游版本 → 克隆源码 → 应用补丁 → 编译 → 组装官方内核 → 发 Release → 通知
- `auto-realping.patch` —— 定制补丁（8 个文件、304 行，含新增 `CustomUpdater.cs`）
- `notify.py` —— 构建通知：PushPlus + QQ 邮件，全部走 UTF-8（Windows runner 控制台默认 cp1252，早先用 curl 发中文会变 `??`，已改由 Python 显式编码）

## 触发方式

| 方式 | 说明 |
| --- | --- |
| 定时 | 每周一 09:00（北京时间，cron `0 1 * * 1`）自动跑 |
| 手动 | Actions → build-custom-win64 → Run workflow，可指定上游 ref（默认 master，也可填 tag） |

同一版本只编译一次：若已存在同版本 Release，直接跳过。

## 产物与命名（重要）

Release 标签 = 上游版本号（如 `8.0.6`），资产固定两个名字：

- `v2rayN-windows-64.zip`（约 160MB）
- `v2rayN-windows-64.zip.sha256`

这样客户端内置的更新逻辑（`/releases/download/{版本}/v2rayN-windows-64.zip`）和自定义更新器都能直接命中，不用改代码。

## 额度

- 公开仓库：Actions 完全免费，不限分钟数
- 私有仓库：免费 2000 分钟/月，一次构建约 8~10 分钟

## 维护

上游改了补丁涉及的代码结构时，`git apply` 会失败（工作流失败并推 PushPlus 提醒），需要更新 `auto-realping.patch`：
克隆上游 → 手工改好 → `git diff > auto-realping.patch`（新增文件要先 `git add -N`）。

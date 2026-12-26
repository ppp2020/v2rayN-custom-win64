# v2rayN 定制版自动编译（GitHub Actions）

在 GitHub 云端（windows-latest）自动把上游 [2dust/v2rayN](https://github.com/2dust/v2rayN) 编译成 Windows exe，并打上「后台每 10 秒自动测试全部节点真连接延迟」的补丁。

本仓库只放两样东西：

- `.github/workflows/build-custom-win64.yml` —— 工作流：读上游版本 → 克隆源码 → 应用补丁 → 编译 → 组装官方内核 → 发 Release → PushPlus 通知
- `auto-realping.patch` —— 定制补丁（5 个文件、109 行）

## 触发方式

| 方式 | 说明 |
| --- | --- |
| 定时 | 每周一 09:00（北京时间，cron `0 1 * * 1`）自动跑 |
| 手动 | Actions → build-custom-win64 → Run workflow，可指定上游 ref（默认 master，也可填 tag） |

同一版本只会编译一次：若已经存在 `custom-<版本>` 的 Release，工作流直接跳过，不会重复烧额度。

## 产物

Release 标签 `custom-<版本>`，内含：

- `v2rayN-<版本>-custom-win64.zip`（约 160MB，官方内核 + 定制 exe）
- `.sha256` 校验文件

解压后直接运行 `v2rayN.exe`。工具栏上新增一个秒表按钮，可开关自动测速；默认开启，10 秒一轮，测的是当前列表里的全部节点。

## 额度

- 公开仓库：Actions 完全免费，不限分钟数
- 私有仓库：免费 2000 分钟/月，一次构建约 8~10 分钟

## 维护

上游改了这几处代码结构时，`git apply` 会失败（工作流会失败并推 PushPlus 提醒），需要更新 `auto-realping.patch`。
重新生成补丁的方法：克隆上游 → 手工改好后 `git diff > auto-realping.patch`。

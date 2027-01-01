import os
import sys

"""
编译前增强 CustomUpdater.cs（幂等，纯英文输出，避免 Windows runner 编码问题）：
1) 优先走本机 v2rayN HTTP 代理端口（默认 10101，环境变量 V2RAYN_UPD_PROXY 指定），
   探测不到就直连；下载超时放宽到 600 秒；
2) 下载顺序：实测快的镜像（单流）→ 本机代理（8 线程分段并发）→ 直连（8 线程）；
3) 校验 ZIP 魔数，防止镜像返回错误页被当成安装包。
"""

PATH = "v2rayN/ServiceLib/Services/CustomUpdater.cs"
PORT = os.environ.get("V2RAYN_UPD_PROXY", "10101")

if not os.path.exists(PATH):
    print("tweak: CustomUpdater.cs not found, skip")
    sys.exit(0)

src = open(PATH, encoding="utf-8").read()
orig = src
report = []

# ---- 1) using System.Net.Sockets ----
if "using System.Net.Sockets;" not in src:
    if "using System.Net;" in src:
        src = src.replace("using System.Net;", "using System.Net;\nusing System.Net.Sockets;", 1)
        report.append("sockets-using")
    else:
        print("tweak: no 'using System.Net;' anchor, abort")
        sys.exit(1)

# ---- 2) HttpClient 构造 -> CreateHttp() ----
old_ctor = "using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(120) };"
if old_ctor in src:
    src = src.replace(old_ctor, "using var http = CreateHttp();")
    report.append("http-client")

# ---- 3) 插入 CreateHttp ----
if "private static HttpClient CreateHttp" not in src:
    helper = '''    /// <summary>custom: prefer local v2rayN HTTP proxy port, fall back to direct.</summary>
    private static HttpClient CreateHttp()
    {
        var handler = new HttpClientHandler();
        var port = %s;
        try
        {
            var env = Environment.GetEnvironmentVariable("V2RAYN_UPD_PROXY_PORT");
            if (!string.IsNullOrWhiteSpace(env) && int.TryParse(env, out var p) && p > 0)
            {
                port = p;
            }
        }
        catch
        {
        }
        try
        {
            using var probe = new TcpClient();
            var task = probe.ConnectAsync("127.0.0.1", port);
            if (task.Wait(800) && probe.Connected)
            {
                handler.Proxy = new WebProxy("http://127.0.0.1:" + port) { BypassProxyOnLocal = true };
                handler.UseProxy = true;
                Logging.SaveLog("CustomUpdater: using local proxy port " + port);
            }
        }
        catch
        {
        }
        return new HttpClient(handler) { Timeout = TimeSpan.FromSeconds(600) };
    }

''' % PORT
    anchor = "    public static async Task<bool> CheckAndUpdateAsync()"
    if anchor in src:
        src = src.replace(anchor, helper + anchor, 1)
        report.append("create-http")
    else:
        print("tweak: anchor CheckAndUpdateAsync not found, abort")
        sys.exit(1)

# ---- 3b) 修 robocopy 路径引号：StartupPath 带尾部反斜杠，拼进 "路径\" 会把引号转义 ----
old_app = "var appDir = Utils.StartupPath();"
new_app = "var appDir = Utils.StartupPath().TrimEnd('\\\\', '/');"
if old_app in src:
    src = src.replace(old_app, new_app, 1)
    report.append("trim-appdir")

# ---- 4) 下载逻辑改为多源 + 多线程 ----
old_dl = '''        var zipPath = Path.Combine(workDir, usePatch ? patchName : ZipAssetName);
        await using (var fs = File.Create(zipPath))
        {
            using var resp = await http.GetAsync(usePatch ? patchUrl : zipUrl, HttpCompletionOption.ResponseHeadersRead);
            resp.EnsureSuccessStatusCode();
            await resp.Content.CopyToAsync(fs);
        }
'''
new_dl = '''        var zipPath = Path.Combine(workDir, usePatch ? patchName : ZipAssetName);
        var dlUrl = (usePatch ? patchUrl : zipUrl) ?? string.Empty;
        if (!await DownloadFromMirrorsAsync(http, dlUrl, zipPath))
        {
            Logging.SaveLog("CustomUpdater: all download sources failed");
            NoticeManager.Instance.Enqueue("update download failed, will retry later");
            return false;
        }
'''
if old_dl in src:
    src = src.replace(old_dl, new_dl, 1)
    report.append("multi-source-download")
elif "DownloadFromMirrorsAsync" not in src:
    print("tweak: download block not matched, abort")
    sys.exit(1)

# ---- 5) 插入多源 + 多线程下载实现 ----
if "DownloadFromMirrorsAsync(HttpClient" not in src:
    dl_impl = '''    /// <summary>custom: fast mirrors measured from China, single stream (mirrors limit parallel ranges).</summary>
    private static readonly string[] MirrorPrefixes =
    {
        "https://cdn.gh-proxy.com/",
        "https://gh-proxy.cc/",
    };

    private static async Task<bool> DownloadFromMirrorsAsync(HttpClient http, string url, string dest)
    {
        var t0 = DateTime.UtcNow;
        foreach (var prefix in MirrorPrefixes)
        {
            try
            {
                using var mc = new HttpClient { Timeout = TimeSpan.FromSeconds(300) };
                if (await DownloadOneAsync(mc, prefix + url, dest, 1))
                {
                    Logging.SaveLog("CustomUpdater: downloaded via mirror " + prefix + " in " + (DateTime.UtcNow - t0).TotalSeconds.ToString("0.0") + "s");
                    return true;
                }
            }
            catch (Exception ex)
            {
                Logging.SaveLog("CustomUpdater: mirror failed " + prefix + " " + ex.Message);
            }
        }
        try
        {
            if (await DownloadOneAsync(http, url, dest, 8))
            {
                Logging.SaveLog("CustomUpdater: downloaded via local proxy in " + (DateTime.UtcNow - t0).TotalSeconds.ToString("0.0") + "s");
                return true;
            }
        }
        catch (Exception ex)
        {
            Logging.SaveLog("CustomUpdater: proxy download failed " + ex.Message);
        }
        try
        {
            using var direct = new HttpClient { Timeout = TimeSpan.FromSeconds(300) };
            if (await DownloadOneAsync(direct, url, dest, 8))
            {
                Logging.SaveLog("CustomUpdater: downloaded via direct in " + (DateTime.UtcNow - t0).TotalSeconds.ToString("0.0") + "s");
                return true;
            }
        }
        catch (Exception ex)
        {
            Logging.SaveLog("CustomUpdater: direct download failed " + ex.Message);
        }
        return false;
    }

    /// <summary>custom: single stream when threads less than 2, otherwise HTTP Range parallel chunks.</summary>
    private static async Task<bool> DownloadOneAsync(HttpClient client, string url, string dest, int threads)
    {
        long total = -1;
        try
        {
            using var probe = new HttpRequestMessage(HttpMethod.Get, url);
            probe.Headers.Range = new System.Net.Http.Headers.RangeHeaderValue(0, 0);
            using var pr = await client.SendAsync(probe, HttpCompletionOption.ResponseHeadersRead);
            if (pr.IsSuccessStatusCode && pr.Content.Headers.ContentRange != null && pr.Content.Headers.ContentRange.Length.HasValue)
            {
                total = pr.Content.Headers.ContentRange.Length.Value;
            }
        }
        catch
        {
        }
        if (total < 1024 * 1024 || threads <= 1)
        {
            using var resp = await client.GetAsync(url, HttpCompletionOption.ResponseHeadersRead);
            resp.EnsureSuccessStatusCode();
            await using var fs = File.Create(dest);
            await resp.Content.CopyToAsync(fs);
        }
        else
        {
            var part = (total + threads - 1) / threads;
            await using var fs = File.Create(dest);
            fs.SetLength(total);
            var tasks = new Task[threads];
            for (var i = 0; i < threads; i++)
            {
                var from = i * part;
                var to = Math.Min(from + part - 1, total - 1);
                tasks[i] = Task.Run(async () =>
                {
                    using var req = new HttpRequestMessage(HttpMethod.Get, url);
                    req.Headers.Range = new System.Net.Http.Headers.RangeHeaderValue(from, to);
                    using var resp = await client.SendAsync(req, HttpCompletionOption.ResponseHeadersRead);
                    resp.EnsureSuccessStatusCode();
                    await using var s = await resp.Content.ReadAsStreamAsync();
                    var buf = new byte[262144];
                    var pos = from;
                    int n;
                    while ((n = await s.ReadAsync(buf, 0, buf.Length)) > 0)
                    {
                        lock (fs)
                        {
                            fs.Position = pos;
                            fs.Write(buf, 0, n);
                            fs.Flush();
                        }
                        pos += n;
                    }
                });
            }
            await Task.WhenAll(tasks);
        }
        var len = new FileInfo(dest).Length;
        if (len < 1024)
        {
            Logging.SaveLog("CustomUpdater: file too small " + len);
            return false;
        }
        await using (var check = File.OpenRead(dest))
        {
            var magic = new byte[4];
            var got = await check.ReadAsync(magic, 0, 4);
            if (got < 4 || magic[0] != 0x50 || magic[1] != 0x4B)
            {
                Logging.SaveLog("CustomUpdater: not a zip");
                return false;
            }
        }
        return true;
    }

'''
    anchor2 = "    public static async Task<bool> CheckAndUpdateAsync()"
    src = src.replace(anchor2, dl_impl + anchor2, 1)
    report.append("mirror-impl")

# ---- 6) 内置 sing-box 内核自动升级 ----
if "CoreUpdateLoopAsync" not in src:
    core_impl = r'''    // ===== custom: built-in sing-box core auto upgrade =====
    private const string SingBoxRepo = "SagerNet/sing-box";
    private static int _coreBusy;

    private static async Task CoreUpdateLoopAsync()
    {
        try
        {
            await Task.Delay(TimeSpan.FromSeconds(90));
            while (true)
            {
                var wait = TimeSpan.FromHours(2);
                try
                {
                    if (await TryUpdateSingBoxAsync())
                    {
                        return;
                    }
                }
                catch (HttpRequestException hex) when (hex.StatusCode == HttpStatusCode.Forbidden
                                                        || hex.StatusCode == HttpStatusCode.TooManyRequests)
                {
                    wait = TimeSpan.FromMinutes(62);
                    Logging.SaveLog("CustomUpdater: sing-box check rate limited by GitHub, retry later");
                }
                catch (Exception ex)
                {
                    Logging.SaveLog(_tag, ex);
                }
                await Task.Delay(wait);
            }
        }
        catch (Exception ex)
        {
            Logging.SaveLog(_tag, ex);
        }
    }

    private static async Task<string> GetLocalSingBoxVersionAsync()
    {
        try
        {
            var exe = Path.Combine(Utils.GetBinPath("", "sing_box").TrimEnd('\\', '/'), "sing-box.exe");
            if (!File.Exists(exe))
            {
                return string.Empty;
            }
            var psi = new ProcessStartInfo(exe, "version")
            {
                RedirectStandardOutput = true,
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            using var proc = Process.Start(psi);
            if (proc == null)
            {
                return string.Empty;
            }
            var output = await proc.StandardOutput.ReadToEndAsync();
            if (!proc.WaitForExit(5000))
            {
                try { proc.Kill(); } catch { }
            }
            var m = Regex.Match(output ?? string.Empty, @"sing-box version\s+v?(\d+\.\d+\.\d+)");
            return m.Success ? m.Groups[1].Value : string.Empty;
        }
        catch (Exception ex)
        {
            Logging.SaveLog(_tag, ex);
            return string.Empty;
        }
    }

    private static async Task<bool> TryUpdateSingBoxAsync()
    {
        if (Interlocked.Exchange(ref _coreBusy, 1) == 1)
        {
            return false;
        }
        try
        {
            var cur = await GetLocalSingBoxVersionAsync();
            if (cur.IsNullOrEmpty())
            {
                return false;
            }

            using var http = CreateHttp();
            http.DefaultRequestHeaders.UserAgent.ParseAdd("v2rayN-custom-updater/1.0");
            var json = await http.GetStringAsync($"https://api.github.com/repos/{SingBoxRepo}/releases/latest");
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return false;
            }
            var tag = root.TryGetProperty("tag_name", out var tagEl) ? tagEl.GetString() ?? "" : "";
            var vm = Regex.Match(tag, @"\d+\.\d+\.\d+");
            if (!vm.Success)
            {
                return false;
            }
            var remote = vm.Value;
            if (CompareVersion(remote, cur) <= 0)
            {
                return false;
            }

            string? url = null;
            if (root.TryGetProperty("assets", out var assets) && assets.ValueKind == JsonValueKind.Array)
            {
                foreach (var asset in assets.EnumerateArray())
                {
                    var name = asset.TryGetProperty("name", out var nameEl) ? nameEl.GetString() ?? "" : "";
                    if (name.EndsWith("-windows-amd64.zip", StringComparison.OrdinalIgnoreCase))
                    {
                        url = asset.TryGetProperty("browser_download_url", out var urlEl) ? urlEl.GetString() : null;
                        break;
                    }
                }
            }
            if (url.IsNullOrEmpty())
            {
                return false;
            }

            Logging.SaveLog($"CustomUpdater: found sing-box {remote} (current {cur}), auto upgrading");
            NoticeManager.Instance.Enqueue($"发现 sing-box 核心新版本 v{remote}，正在后台下载…");

            var workDir = Path.Combine(Path.GetTempPath(), "v2rayN-custom-core-update");
            try
            {
                if (Directory.Exists(workDir))
                {
                    Directory.Delete(workDir, true);
                }
            }
            catch (Exception ex)
            {
                Logging.SaveLog(_tag, ex);
            }
            Directory.CreateDirectory(workDir);

            var zipPath = Path.Combine(workDir, "sing-box.zip");
            if (!await DownloadFromMirrorsAsync(http, url!, zipPath))
            {
                Logging.SaveLog("CustomUpdater: sing-box download failed, retry later");
                return false;
            }

            var stage = Path.Combine(workDir, "stage");
            Directory.CreateDirectory(stage);
            using (var zip = ZipFile.OpenRead(zipPath))
            {
                foreach (var entry in zip.Entries)
                {
                    if (entry.Length == 0 || entry.Name.Contains("geo"))
                    {
                        continue;
                    }
                    entry.ExtractToFile(Path.Combine(stage, entry.Name), true);
                }
            }
            try { File.Delete(zipPath); } catch { }
            if (!File.Exists(Path.Combine(stage, "sing-box.exe")))
            {
                Logging.SaveLog("CustomUpdater: sing-box package content invalid, cancelled");
                return false;
            }

            var coreDir = Utils.GetBinPath("", "sing_box").TrimEnd('\\', '/');
            var exePath = Utils.GetExePath();
            var exeName = Path.GetFileName(exePath);
            var appDirCore = Path.GetDirectoryName(exePath)?.TrimEnd('\\', '/') ?? string.Empty;
            var restartLog = Path.Combine(appDirCore, "guiLogs", "update-restart.log");
            var cmdPath = Path.Combine(workDir, "apply-core-update.cmd");
            var script = $"""
                @echo off
                cd /d "{appDirCore}"
                ping -n 4 127.0.0.1 >nul
                robocopy "{stage}" "{coreDir}" /E /R:5 /W:2 /NFL /NDL /NJH /NJS
                echo [%date% %time%] core robocopy rc=%errorlevel% >> "{restartLog}"
                rmdir /s /q "{stage}"
                tasklist /FI "IMAGENAME eq {exeName}" | find /I "{exeName}" >nul
                if errorlevel 1 (
                    echo [%date% %time%] core start attempt >> "{restartLog}"
                    start "" /D "{appDirCore}" "{exePath}"
                    ping -n 7 127.0.0.1 >nul
                    tasklist /FI "IMAGENAME eq {exeName}" | find /I "{exeName}" >nul
                    if errorlevel 1 (
                        echo [%date% %time%] core start retry >> "{restartLog}"
                        start "" /D "{appDirCore}" "{exePath}"
                    )
                )
                echo [%date% %time%] core restart done >> "{restartLog}"
                del /f /q "%~f0"
                """;
            await File.WriteAllTextAsync(cmdPath, script, Encoding.Default);

            NoticeManager.Instance.Enqueue($"sing-box 核心 v{remote} 已下载，正在重启完成升级…");
            Process.Start(new ProcessStartInfo("cmd.exe", "/c \"" + cmdPath + "\"")
            {
                UseShellExecute = true,
                CreateNoWindow = true,
            });
            await Task.Delay(1500);
            await AppManager.Instance.AppExitAsync(true);
            return true;
        }
        finally
        {
            Interlocked.Exchange(ref _coreBusy, 0);
        }
    }

'''
    anchor3 = "    public static async Task<bool> CheckAndUpdateAsync()"
    if anchor3 not in src:
        print("tweak: anchor3 CheckAndUpdateAsync not found, abort")
        sys.exit(1)
    src = src.replace(anchor3, core_impl + anchor3, 1)
    src = src.replace("        _ = Task.Run(RunLoopAsync);", "        _ = Task.Run(RunLoopAsync);\n        _ = Task.Run(CoreUpdateLoopAsync);", 1)
    report.append("core-auto-update")

# ---- 7) ProfileExManager: 连续失败计数，宽限期内不写入负延迟（节点保持显示） ----
PEM = "v2rayN/ServiceLib/Manager/ProfileExManager.cs"
if os.path.exists(PEM):
    pem = open(PEM, encoding="utf-8").read()
    if "GetFailStreak" not in pem:
        old_method = '''    public void SetTestDelay(string indexId, int delay)
    {
        var profileEx = GetProfileExItem(indexId);

        profileEx.Delay = delay;
        IndexIdEnqueue(indexId);
    }
'''
        new_method = '''    // custom: consecutive-failure counters; a node that passed before stays visible until it fails 3 times in a row
    private readonly object _streakLock = new();
    private readonly Dictionary<string, int> _failStreak = new();

    /// <summary>custom: number of consecutive failed tests (0 = last test passed).</summary>
    public int GetFailStreak(string indexId)
    {
        lock (_streakLock)
        {
            return _failStreak.TryGetValue(indexId ?? string.Empty, out var v) ? v : 0;
        }
    }

    public void SetTestDelay(string indexId, int delay)
    {
        indexId ??= string.Empty;
        var profileEx = GetProfileExItem(indexId);
        if (delay < 0)
        {
            int prevStreak;
            lock (_streakLock)
            {
                prevStreak = _failStreak.TryGetValue(indexId, out var s) ? s : 0;
                _failStreak[indexId] = prevStreak + 1;
            }
            // custom: grace period - keep the previous positive delay so the node stays visible,
            // the background loop keeps testing it; only the 3rd consecutive failure writes -1.
            if (Handler.Data.ConfigTextHandler.Config?.SpeedTestItem?.HideFailedNodes == true
                && profileEx.Delay > 0 && prevStreak + 1 < 3)
            {
                return;
            }
        }
        else
        {
            lock (_streakLock)
            {
                _failStreak.Remove(indexId);
            }
        }

        profileEx.Delay = delay;
        IndexIdEnqueue(indexId);
    }
'''
        if old_method in pem:
            pem = pem.replace(old_method, new_method, 1)
            open(PEM, "w", encoding="utf-8", newline="\n").write(pem)
            report.append("pem-fail-streak")
        else:
            print("tweak: ProfileExManager SetTestDelay anchor not found, abort")
            sys.exit(1)

# ---- 8) ProfilesViewModel: 测速结果处理兼容宽限期 ----
PVM = "v2rayN/ServiceLib/ViewModels/ProfilesViewModel.cs"
if os.path.exists(PVM):
    pvm = open(PVM, encoding="utf-8").read()
    if "inGrace" not in pvm:
        old_result = '''            var oldDelay = item.Delay;
            item.Delay = result.Delay.ToInt();
            item.DelayVal = result.Delay ?? string.Empty;

            // 定制：由可用变成不可用，需要刷新列表把它隐藏掉
            if (_config.SpeedTestItem.HideFailedNodes && oldDelay >= 0 && item.Delay < 0)
            {
                _needRefreshServers = true;
            }
            // 定制：正在使用的节点测速失败，自动切到下一个可用节点
            TryAutoFailover(result, item.Delay);
'''
        new_result = '''            var oldDelay = item.Delay;
            var newDelay = result.Delay.ToInt();

            // 定制：上次测试成功（延迟>0）的节点失败时进入宽限期：保留旧延迟继续显示，后台下一轮继续测试，连续 3 次失败才隐藏
            var inGrace = _config.SpeedTestItem.HideFailedNodes
                          && oldDelay > 0
                          && newDelay < 0
                          && ProfileExManager.Instance.GetFailStreak(result.IndexId) < 3;

            if (inGrace)
            {
                item.Delay = oldDelay;
                item.DelayVal = oldDelay.ToString();
            }
            else
            {
                item.Delay = newDelay;
                item.DelayVal = result.Delay ?? string.Empty;

                // 定制：由可用变成不可用，需要刷新列表把它隐藏掉
                if (_config.SpeedTestItem.HideFailedNodes && oldDelay >= 0 && item.Delay < 0)
                {
                    _needRefreshServers = true;
                }
            }

            // 定制：正在使用的节点测速失败（按真实测试结果判断，宽限期不影响切换），自动切到下一个可用节点
            TryAutoFailover(result, newDelay);
'''
        if old_result in pvm:
            pvm = pvm.replace(old_result, new_result, 1)
            open(PVM, "w", encoding="utf-8", newline="\n").write(pvm)
            report.append("pvm-grace-hide")
        else:
            print("tweak: ProfilesViewModel result block anchor not found, abort")
            sys.exit(1)

# ---- 8b) ProfilesViewModel: 修复自动故障转移取不到延迟/排序 + 退出时停止自动测速循环 ----
if os.path.exists(PVM):
    pvm = open(PVM, encoding="utf-8").read()
    changed = False

    if "dicEx" not in pvm:
        old_failover = '''            var ordered = lstAll.Where(t => t != null).OrderBy(t => t.Sort).ToList();
            var pos = ordered.FindIndex(t => t.IndexId == failedIndexId);
            var start = pos < 0 ? 0 : pos;

            ProfileItemModel? next = null;
            for (var step = 1; step <= ordered.Count; step++)
            {
                var cand = ordered[(start + step) % ordered.Count];
                if (cand.IndexId == failedIndexId || IsExcludeRealPing(cand.IndexId))
                {
                    continue;
                }
                if (cand.Delay > 0)
                {
                    next = cand;
                    break;
                }
            }
'''
        new_failover = '''            // custom fix: ProfileModels rows carry no Delay/Sort (those live in ProfileExManager), join them in
            var dicEx = new Dictionary<string, ProfileExItem>();
            foreach (var exItem in await ProfileExManager.Instance.GetProfileExs())
            {
                dicEx[exItem.IndexId ?? string.Empty] = exItem;
            }
            var ordered = lstAll.Where(t => t != null)
                .OrderBy(t => dicEx.TryGetValue(t.IndexId ?? string.Empty, out var exSort) ? exSort.Sort : 0)
                .ToList();
            var pos = ordered.FindIndex(t => t.IndexId == failedIndexId);
            var start = pos < 0 ? 0 : pos;

            ProfileItemModel? next = null;
            for (var step = 1; step <= ordered.Count; step++)
            {
                var cand = ordered[(start + step) % ordered.Count];
                if (cand.IndexId == failedIndexId || IsExcludeRealPing(cand.IndexId))
                {
                    continue;
                }
                if (dicEx.TryGetValue(cand.IndexId ?? string.Empty, out var exCand) && exCand.Delay > 0)
                {
                    next = cand;
                    break;
                }
            }
'''
        if old_failover in pvm:
            pvm = pvm.replace(old_failover, new_failover, 1)
            report.append("pvm-failover-join")
            changed = True
        else:
            print("tweak: AutoFailover anchor not found, abort")
            sys.exit(1)

    if "StopAutoRealPing());" not in pvm:
        old_start = '''        StartAutoRealPing();

        _ = Init();'''
        new_start = '''        StartAutoRealPing();
        AppEvents.AppExitRequested.AsObservable().Subscribe(_ => StopAutoRealPing());

        _ = Init();'''
        if old_start in pvm:
            pvm = pvm.replace(old_start, new_start, 1)
            report.append("pvm-stop-loop-on-exit")
            changed = True
        else:
            print("tweak: StartAutoRealPing anchor not found, abort")
            sys.exit(1)

    if changed:
        open(PVM, "w", encoding="utf-8", newline="\n").write(pvm)

# ---- 9) 应用更新重启脚本加固：cd /d + ping 等待 + 启动校验重试 + 日志 ----
if "exeNameApp" not in src:
    old_script = '''        var script = $"""
            @echo off
            timeout /t 3 /nobreak >nul
            robocopy "{srcDir}" "{appDir}" /E /XF guiNConfig.json *.db *.db-shm *.db-wal /R:5 /W:2 /NFL /NDL /NJH /NJS >nul
            start "" "{exePath}"
            del /f /q "%~f0"
            """;'''
    new_script = '''        var exeNameApp = Path.GetFileName(exePath);
        var restartLogApp = Path.Combine(appDir, "guiLogs", "update-restart.log");
        var script = $"""
            @echo off
            cd /d "{appDir}"
            ping -n 4 127.0.0.1 >nul
            robocopy "{srcDir}" "{appDir}" /E /XF guiNConfig.json *.db *.db-shm *.db-wal /R:5 /W:2 /NFL /NDL /NJH /NJS
            echo [%date% %time%] app robocopy rc=%errorlevel% >> "{restartLogApp}"
            tasklist /FI "IMAGENAME eq {exeNameApp}" | find /I "{exeNameApp}" >nul
            if errorlevel 1 (
                echo [%date% %time%] app start attempt >> "{restartLogApp}"
                start "" /D "{appDir}" "{exePath}"
                ping -n 7 127.0.0.1 >nul
                tasklist /FI "IMAGENAME eq {exeNameApp}" | find /I "{exeNameApp}" >nul
                if errorlevel 1 (
                    echo [%date% %time%] app start retry >> "{restartLogApp}"
                    start "" /D "{appDir}" "{exePath}"
                )
            )
            echo [%date% %time%] app restart done >> "{restartLogApp}"
            del /f /q "%~f0"
            """;'''
    if old_script in src:
        src = src.replace(old_script, new_script, 1)
        report.append("app-restart-hardening")
    else:
        print("tweak: app restart script anchor not found, abort")
        sys.exit(1)

if src != orig:
    open(PATH, "w", encoding="utf-8", newline="\n").write(src)
    report.append("custom-updater")

if report:
    print("tweak: applied ->", ",".join(report))
else:
    print("tweak: no change (already patched)")

import re as _re

FORENSIC_CS = r'''using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;

namespace ServiceLib;

public static class ExitForensics
{
    private static readonly object _sync = new object();
    private static int _started;
    private static Timer? _timer;

    private static string LogPath()
    {
        return Path.Combine(AppContext.BaseDirectory, "guiLogs", "exit-forensics.log");
    }

    public static void Log(string msg)
    {
        try
        {
            lock (_sync)
            {
                string p = LogPath();
                string? d = Path.GetDirectoryName(p);
                if (!string.IsNullOrEmpty(d)) Directory.CreateDirectory(d);
                string line = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff")
                    + " [pid=" + Environment.ProcessId + "] " + msg + "\r\n";
                File.AppendAllText(p, line, Encoding.UTF8);
            }
        }
        catch { }
    }

    public static void Start()
    {
        lock (_sync)
        {
            if (_started != 0) return;
            _started = 1;
        }
        Log("=== FORENSICS START cmd=" + Environment.CommandLine + " baseDir=" + AppContext.BaseDirectory + " ===");

        AppDomain.CurrentDomain.ProcessExit += (s, e) =>
        {
            Log("PROCESS_EXIT fired, ExitCode=" + Environment.ExitCode);
        };
        AppDomain.CurrentDomain.UnhandledException += (s, e) =>
        {
            Log("FATAL DomainUnhandledException terminating=" + e.IsTerminating + " ex=" + (e.ExceptionObject != null ? e.ExceptionObject.ToString() : "null"));
        };
        TaskScheduler.UnobservedTaskException += (s, e) =>
        {
            Log("Task.UnobservedTaskException: " + e.Exception.ToString());
        };

        _timer = new Timer(_ =>
        {
            try
            {
                using Process p = Process.GetCurrentProcess();
                Process[] sb = Process.GetProcessesByName("sing-box");
                int sbn = sb.Length;
                foreach (Process x in sb) x.Dispose();
                Log("HEARTBEAT threads=" + p.Threads.Count + " handles=" + p.HandleCount + " wsMB=" + (p.WorkingSet64 / 1048576) + " singbox=" + sbn);
            }
            catch { }
        }, null, TimeSpan.FromSeconds(10), TimeSpan.FromSeconds(30));
        Log("Timer scheduled ok");
    }
}
'''

ef_path = "v2rayN/ServiceLib/Services/ExitForensics.cs"
open(ef_path, "w", encoding="utf-8", newline="\n").write(FORENSIC_CS)

app_path = "v2rayN/v2rayN.Windows/App.xaml.cs"
if os.path.exists(app_path):
    ac = open(app_path, encoding="utf-8").read()
    if "ExitForensics.Start()" not in ac:
        ac = ac.replace(
            "        TaskScheduler.UnobservedTaskException += TaskScheduler_UnobservedTaskException;",
            "        TaskScheduler.UnobservedTaskException += TaskScheduler_UnobservedTaskException;\n        global::ServiceLib.ExitForensics.Start();",
            1)
        old_dup = "            ProgramStarted.Set();\n            Environment.Exit(0);"
        if old_dup in ac:
            ac = ac.replace(old_dup,
                "            ProgramStarted.Set();\n            global::ServiceLib.ExitForensics.Log(\"Environment.Exit(0) duplicate-instance branch\");\n            Environment.Exit(0);", 1)
        old_init = "            Environment.Exit(0);\n            return;\n        }\n\n        AppManager.Instance.WindowDialog"
        if old_init in ac:
            ac = ac.replace(old_init,
                "            global::ServiceLib.ExitForensics.Log(\"Environment.Exit(0) InitApp returned false\");\n" + old_init, 1)
        old_disp = '        Logging.SaveLog("App_DispatcherUnhandledException", e.Exception);'
        if old_disp in ac:
            ac = ac.replace(old_disp,
                old_disp + '\n        global::ServiceLib.ExitForensics.Log("App_DispatcherUnhandledException (Handled=true): " + e.Exception.ToString());', 1)
        old_dom = "    private void CurrentDomain_UnhandledException(object sender, UnhandledExceptionEventArgs e)\n    {"
        if old_dom in ac:
            ac = ac.replace(old_dom,
                old_dom + '\n        global::ServiceLib.ExitForensics.Log("CurrentDomain_UnhandledException: " + (e.ExceptionObject != null ? e.ExceptionObject.ToString() : "null"));', 1)
        old_onexit = '        Logging.SaveLog("OnExit");'
        if old_onexit in ac:
            ac = ac.replace(old_onexit,
                old_onexit + '\n        global::ServiceLib.ExitForensics.Log("WPF OnExit called, ApplicationExitCode=" + e.ApplicationExitCode);', 1)
        open(app_path, "w", encoding="utf-8", newline="\n").write(ac)

app_mgr_path = "v2" + "ray" + "N/ServiceLib/Manager/AppManager.cs"
if os.path.exists(app_mgr_path):
    mg = open(app_mgr_path, encoding="utf-8").read()
    if "ExitForensics" not in mg:
        old_b = '            Logging.SaveLog("AppExitAsync Begin");'
        if old_b in mg:
            mg = mg.replace(old_b, old_b + '\n            global::ServiceLib.ExitForensics.Log("AppExitAsync Begin needShutdown=" + needShutdown + " stack:\\n" + new System.Diagnostics.StackTrace(1, false).ToString());', 1)
        old_s = "    public void Shutdown(bool byUser)\n    {"
        if old_s in mg:
            mg = mg.replace(old_s, old_s + '\n        global::ServiceLib.ExitForensics.Log("Shutdown(byUser=" + byUser + ") stack:\\n" + new System.Diagnostics.StackTrace(1, false).ToString());', 1)
        open(app_mgr_path, "w", encoding="utf-8", newline="\n").write(mg)

if os.path.exists(PATH):
    cu = open(PATH, encoding="utf-8").read()
    if "CustomUpdater -> AppExitAsync" not in cu:
        cu = _re.sub(
            r'(?m)^([ \t]*)await AppManager\.Instance\.AppExitAsync\(true\);',
            lambda m: m.group(1) + 'global::ServiceLib.ExitForensics.Log("CustomUpdater -> AppExitAsync(true)");\n' + m.group(1) + 'await AppManager.Instance.AppExitAsync(true);',
            cu)
        open(PATH, "w", encoding="utf-8", newline="\n").write(cu)

sp_path = "v2" + "ray" + "N/ServiceLib/Services/SpeedtestService.cs"
if os.path.exists(sp_path):
    sp = open(sp_path, encoding="utf-8").read()
    if "processService?.Dispose();" not in sp:
        sp = sp.replace("await processService?.StopAsync();", "await processService?.StopAsync();\n                processService?.Dispose();")
        open(sp_path, "w", encoding="utf-8", newline="\n").write(sp)

print("tweak: ExitForensics hooks applied")

# ---- 11) 统计持久化：每 30 秒落库 + 退出第一步先存统计（防关机/强杀丢总下载） ----
stat_path = "v2" + "ray" + "N/ServiceLib/Manager/StatisticsManager.cs"
if os.path.exists(stat_path):
    st = open(stat_path, encoding="utf-8").read()
    if "StartAutoSave" not in st:
        old_fields = "    private Func<ServerSpeedItem, Task>? _updateFunc;"
        if old_fields not in st:
            print("tweak: StatisticsManager fields anchor not found, abort")
            sys.exit(1)
        st = st.replace(old_fields,
            old_fields + "\n    private System.Threading.Timer? _saveTimer;\n    private int _saving;", 1)

        old_save = '''    public async Task SaveTo()
    {
        try
        {
            if (_lstServerStat != null)
            {
                await SQLiteHelper.Instance.UpdateAllAsync(_lstServerStat);
            }
        }
        catch (Exception ex)
        {
            Logging.SaveLog(_tag, ex);
        }
    }
'''
        new_save = '''    public async Task SaveTo() // custom: periodic flush + exit flush with reentrancy guard
    {
        if (System.Threading.Interlocked.Exchange(ref _saving, 1) == 1)
        {
            return;
        }
        try
        {
            if (_lstServerStat != null)
            {
                var snapshot = _lstServerStat.Select(t => new ServerStatItem
                {
                    IndexId = t.IndexId,
                    TotalUp = t.TotalUp,
                    TotalDown = t.TotalDown,
                    TodayUp = t.TodayUp,
                    TodayDown = t.TodayDown,
                    DateNow = t.DateNow,
                }).ToList();
                await SQLiteHelper.Instance.UpdateAllAsync(snapshot);
            }
        }
        catch (Exception ex)
        {
            Logging.SaveLog(_tag, ex);
        }
        finally
        {
            System.Threading.Interlocked.Exchange(ref _saving, 0);
        }
    }

    private void StartAutoSave()
    {
        try
        {
            _saveTimer?.Dispose();
            _saveTimer = new System.Threading.Timer(async _ =>
            {
                try
                {
                    await SaveTo();
                }
                catch
                {
                }
            }, null, TimeSpan.FromSeconds(30), TimeSpan.FromSeconds(30));
        }
        catch (Exception ex)
        {
            Logging.SaveLog(_tag, ex);
        }
    }
'''
        if old_save not in st:
            print("tweak: StatisticsManager SaveTo anchor not found, abort")
            sys.exit(1)
        st = st.replace(old_save, new_save, 1)

        old_close = '''    public void Close()
    {
        try
        {
            _statisticsXray?.Close();'''
        new_close = '''    public void Close()
    {
        try
        {
            _saveTimer?.Dispose();
            _saveTimer = null;
            _statisticsXray?.Close();'''
        if old_close not in st:
            print("tweak: StatisticsManager Close anchor not found, abort")
            sys.exit(1)
        st = st.replace(old_close, new_close, 1)

        old_initdata = "        _lstServerStat = await SQLiteHelper.Instance.TableAsync<ServerStatItem>().ToListAsync();\n    }"
        new_initdata = "        _lstServerStat = await SQLiteHelper.Instance.TableAsync<ServerStatItem>().ToListAsync();\n        StartAutoSave();\n    }"
        if old_initdata not in st:
            print("tweak: StatisticsManager InitData anchor not found, abort")
            sys.exit(1)
        st = st.replace(old_initdata, new_initdata, 1)

        open(stat_path, "w", encoding="utf-8", newline="\n").write(st)
        print("tweak: StatisticsManager auto-save patched")
    else:
        print("tweak: StatisticsManager already patched")

app_mgr2 = "v2" + "ray" + "N/ServiceLib/Manager/AppManager.cs"
if os.path.exists(app_mgr2):
    mg2 = open(app_mgr2, encoding="utf-8").read()
    if "custom: flush stats first" not in mg2:
        old_sys = '''            await SysProxyHandler.UpdateSysProxy(CurrentConfig, true);
            AppEvents.AppExitRequested.Publish();'''
        new_sys = '''            await StatisticsManager.Instance.SaveTo(); // custom: flush stats first on exit/shutdown
            await SysProxyHandler.UpdateSysProxy(CurrentConfig, true);
            AppEvents.AppExitRequested.Publish();'''
        if old_sys not in mg2:
            print("tweak: AppManager SysProxy anchor not found, abort")
            sys.exit(1)
        mg2 = mg2.replace(old_sys, new_sys, 1)
        open(app_mgr2, "w", encoding="utf-8", newline="\n").write(mg2)
        print("tweak: AppManager early stats flush patched")
    else:
        print("tweak: AppManager already patched")

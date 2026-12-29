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

if src != orig:
    open(PATH, "w", encoding="utf-8", newline="\n").write(src)
    print("tweak: applied ->", ",".join(report))
else:
    print("tweak: no change (already patched)")
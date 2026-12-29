import os
import sys

"""
编译前增强 CustomUpdater.cs（幂等，纯英文输出，避免 Windows runner 编码问题）：
1) 走本机 v2rayN HTTP 代理端口（默认 10101，可用 V2RAYN_UPD_PROXY 指定）探测，
   探测不到就直连；下载超时放宽到 600 秒；
2) 下载换用实测最快的加速镜像（cdn.gh-proxy.com / gh-proxy.cc），
   镜像直连、不走代理，失败自动回退直连；
3) 校验下载内容的 ZIP 魔数，防止镜像返回错误页被当成安装包。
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

# ---- 4) 下载逻辑改为多源镜像 ----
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
    report.append("multi-mirror-download")
elif "DownloadFromMirrorsAsync" not in src:
    print("tweak: download block not matched, abort")
    sys.exit(1)

# ---- 5) 插入多源下载实现 ----
if "DownloadFromMirrorsAsync(HttpClient" not in src:
    dl_impl = '''    /// <summary>custom: download sources, tried in order. "proxy:" = via local v2rayN proxy, "" = direct github.</summary>
    private static readonly string[] DownloadSources =
    {
        "https://cdn.gh-proxy.com/",
        "https://gh-proxy.cc/",
        "proxy:",
        "",
    };

    private static async Task<bool> DownloadFromMirrorsAsync(HttpClient http, string url, string dest)
    {
        foreach (var prefix in DownloadSources)
        {
            HttpClient client;
            var target = url;
            var disposable = false;
            if (prefix == "proxy:")
            {
                client = http;
            }
            else
            {
                client = new HttpClient { Timeout = TimeSpan.FromSeconds(240) };
                disposable = true;
                if (prefix.Length > 0)
                {
                    target = prefix + url;
                }
            }
            try
            {
                using (var resp = await client.GetAsync(target, HttpCompletionOption.ResponseHeadersRead))
                {
                    resp.EnsureSuccessStatusCode();
                    await using var fs = File.Create(dest);
                    await resp.Content.CopyToAsync(fs);
                    await fs.FlushAsync();
                }
                var len = new FileInfo(dest).Length;
                if (len < 1024)
                {
                    Logging.SaveLog("CustomUpdater: source too small " + prefix + " bytes=" + len);
                    continue;
                }
                await using (var check = File.OpenRead(dest))
                {
                    var magic = new byte[4];
                    var got = await check.ReadAsync(magic, 0, 4);
                    if (got < 4 || magic[0] != 0x50 || magic[1] != 0x4B)
                    {
                        Logging.SaveLog("CustomUpdater: source not a zip " + prefix);
                        continue;
                    }
                }
                Logging.SaveLog("CustomUpdater: downloaded via " + (string.IsNullOrEmpty(prefix) ? "github-direct" : prefix) + " bytes=" + len);
                return true;
            }
            catch (Exception ex)
            {
                Logging.SaveLog("CustomUpdater: source failed " + prefix + " " + ex.Message);
            }
            finally
            {
                if (disposable)
                {
                    client.Dispose();
                }
            }
        }
        return false;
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

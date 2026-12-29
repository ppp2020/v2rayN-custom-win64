import os
import sys

"""
编译前对 CustomUpdater.cs 做增强（幂等）：
1) 优先通过本机 v2rayN 的 HTTP 代理端口（127.0.0.1:10101）访问 GitHub，
   探测不到就退回直连，避免国内直连太慢导致下载超时、更新静默失败；
2) 下载超时从 120 秒放宽到 600 秒，整包更新也能下完。
可用环境变量 V2RAYN_UPD_PROXY 指定端口。
"""

PATH = "v2rayN/ServiceLib/Services/CustomUpdater.cs"
PORT = os.environ.get("V2RAYN_UPD_PROXY", "10101")

if not os.path.exists(PATH):
    print("tweak: 未找到 %s，跳过" % PATH)
    sys.exit(0)

src = open(PATH, encoding="utf-8").read()
orig = src

if "using System.Net.Sockets;" not in src:
    src = src.replace("using System.Net;", "using System.Net;\nusing System.Net.Sockets;", 1)

old_ctor = "using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(120) };"
if old_ctor in src:
    src = src.replace(old_ctor, "using var http = CreateHttp();")

if "private static HttpClient CreateHttp" not in src:
    helper = '''    /// <summary>定制：优先走本机 v2rayN 的 HTTP 代理，探测不到就直连。</summary>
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
                Logging.SaveLog("CustomUpdater: 通过本机代理端口 " + port + " 访问 GitHub");
            }
        }
        catch
        {
            // 代理不可用就走直连
        }
        return new HttpClient(handler) { Timeout = TimeSpan.FromSeconds(600) };
    }

''' % PORT
    anchor = "    public static async Task<bool> CheckAndUpdateAsync()"
    if anchor in src:
        src = src.replace(anchor, helper + anchor, 1)
    else:
        print("tweak: 未找到 CheckAndUpdateAsync 锚点，不做注入")
        src = orig

if src != orig:
    open(PATH, "w", encoding="utf-8", newline="\n").write(src)
    print("tweak: 已注入代理支持，端口 %s" % PORT)
else:
    print("tweak: 无改动（可能已注入过）")

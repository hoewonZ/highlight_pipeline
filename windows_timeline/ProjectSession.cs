using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Text;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace WindowsTimeline;

internal sealed class ProjectSession : IDisposable
{
    private readonly Process process;
    private readonly HttpClient http;
    public Uri Address => http.BaseAddress!;

    private ProjectSession(Process process, Uri address)
    {
        this.process = process;
        http = new HttpClient { BaseAddress = address, Timeout = TimeSpan.FromMinutes(6) };
    }

    public static async Task<ProjectSession> Open(string root, string python, string result, string? video)
    {
        var start = BackendRuntime.StartInfo(root, python);
        start.RedirectStandardInput = false;
        start.StandardInputEncoding = null;
        start.Environment["PYTHONUNBUFFERED"] = "1";
        foreach (string arg in new[] { "-m", "pipeline.preview", "--serve", "--dir", result, "--port", "0" })
            start.ArgumentList.Add(arg);
        if (!string.IsNullOrEmpty(video))
        {
            start.ArgumentList.Add("--video");
            start.ArgumentList.Add(video);
        }
        var process = Process.Start(start) ?? throw new IOException("无法启动项目数据服务");
        var stderr = process.StandardError.ReadToEndAsync();
        try
        {
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(20));
            while (await process.StandardOutput.ReadLineAsync(timeout.Token) is { } line)
            {
                var match = Regex.Match(line, @"http://127\.0\.0\.1:\d+/");
                if (match.Success)
                {
                    _ = process.StandardOutput.ReadToEndAsync();
                    return new ProjectSession(process, new Uri(match.Value));
                }
            }
            throw new IOException("项目数据服务启动失败" + Environment.NewLine + await stderr);
        }
        catch
        {
            Stop(process);
            throw;
        }
    }

    public Task<JsonObject> Read(string route, string? arrayKey = null) => Request(HttpMethod.Get, route, null, arrayKey);
    public Task<JsonObject> Save(string route, JsonObject data) => Request(HttpMethod.Post, route, data);
    public Task<byte[]> ReadMedia(string route) => http.GetByteArrayAsync(route);

    private async Task<JsonObject> Request(HttpMethod method, string route, JsonObject? data, string? arrayKey = null)
    {
        using var request = new HttpRequestMessage(method, route);
        if (data != null)
            request.Content = new StringContent(data.ToJsonString(), Encoding.UTF8, "application/json");
        using var response = await http.SendAsync(request);
        var body = await response.Content.ReadAsStringAsync();
        if (!response.IsSuccessStatusCode)
        {
            string? message = null;
            try { message = JsonNode.Parse(body)?["error"]?.ToString(); }
            catch (System.Text.Json.JsonException) { }
            throw new IOException(message ?? $"读取 {route} 失败（HTTP {(int)response.StatusCode}）");
        }
        var item = JsonNode.Parse(body);
        if (arrayKey != null && item is JsonArray list)
            return new JsonObject { [arrayKey] = list };
        return item as JsonObject ?? throw new IOException($"读取 {route} 得到无效响应");
    }

    private static void Stop(Process child)
    {
        using (child)
        {
            try { if (!child.HasExited) child.Kill(entireProcessTree: true); }
            catch (InvalidOperationException) { }
            catch (System.ComponentModel.Win32Exception) { }
        }
    }

    public void Dispose()
    {
        http.Dispose();
        Stop(process);
    }
}

using System.Diagnostics;
using System.IO;
using System.Text.Json.Nodes;

namespace WindowsTimeline;

internal sealed class PipelineBridge(string root, string python)
{
    private Process? process;

    public async Task Read(JsonObject request, Action<JsonObject> receive, bool configureMedia = true)
    {
        var start = BackendRuntime.StartInfo(root, python, configureMedia);
        start.ArgumentList.Add("-u");
        start.ArgumentList.Add("-m");
        start.ArgumentList.Add("pipeline.native_pipeline");
        using var child = Process.Start(start) ?? throw new IOException("无法启动 Python 流水线。");
        process = child;
        var errors = child.StandardError.ReadToEndAsync();
        try
        {
            await child.StandardInput.WriteLineAsync(request.ToJsonString());
            await child.StandardInput.FlushAsync();
            while (await child.StandardOutput.ReadLineAsync() is { } line)
            {
                if (JsonNode.Parse(line) is JsonObject message)
                    receive(message);
            }
            await child.WaitForExitAsync();
            if (child.ExitCode != 0)
                throw new IOException($"Python 进程退出（{child.ExitCode}）\n{await errors}");
        }
        finally
        {
            process = null;
            if (!child.HasExited)
                child.Kill(entireProcessTree: true);
        }
    }

    public async Task Stop()
    {
        if (process is not { HasExited: false } child)
            return;
        await child.StandardInput.WriteLineAsync("stop");
        await child.StandardInput.FlushAsync();
    }
}

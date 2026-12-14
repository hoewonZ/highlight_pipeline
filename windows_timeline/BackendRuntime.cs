using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace WindowsTimeline;

internal static class BackendRuntime
{
    public static string Python(string root, string? launchOverride = null, bool fallbackForMissingPath = false)
    {
        string configured = string.IsNullOrWhiteSpace(launchOverride)
            ? ReadSettings(root).Str("py") : launchOverride;
        if (!string.IsNullOrWhiteSpace(configured))
        {
            string executable = Environment.ExpandEnvironmentVariables(configured.Trim());
            if (!executable.Contains('/') && !executable.Contains('\\'))
                return executable;
            string path = Path.GetFullPath(executable, root);
            if (!fallbackForMissingPath || File.Exists(path))
                return path;
        }
        foreach (string relative in new[] { "runtime/python/python.exe", ".venv-gpu/Scripts/python.exe" })
        {
            string candidate = Path.Combine(root, relative);
            if (File.Exists(candidate))
                return candidate;
        }
        return "python";
    }

    public static ProcessStartInfo StartInfo(string root, string python, bool configureMedia = true)
    {
        var start = new ProcessStartInfo(python)
        {
            WorkingDirectory = root,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardInputEncoding = new UTF8Encoding(false),
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        start.Environment["PYTHONIOENCODING"] = "utf-8";
        if (!configureMedia)
            return start;
        string configured = ReadSettings(root).Str("ffmpeg_dir").Trim();
        string bundled = Path.Combine(root, "runtime", "ffmpeg", "bin");
        string tools = configured.Length > 0
            ? Path.GetFullPath(Environment.ExpandEnvironmentVariables(configured), root) : bundled;
        if (Directory.Exists(tools))
        {
            start.Environment.TryGetValue("PATH", out string? path);
            start.Environment["PATH"] = string.IsNullOrEmpty(path) ? tools : tools + Path.PathSeparator + path;
        }
        else if (configured.Length > 0)
            throw new DirectoryNotFoundException($"FFmpeg 工具目录不存在：{tools}");
        return start;
    }

    private static JsonObject ReadSettings(string root)
    {
        string path = WorkbenchStorage.SettingsPath(root);
        try
        {
            return JsonNode.Parse(File.ReadAllText(path, Encoding.UTF8)) as JsonObject ?? new();
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException)
        {
            return new();
        }
    }
}

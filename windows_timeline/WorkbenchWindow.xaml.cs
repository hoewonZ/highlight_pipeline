using Microsoft.Win32;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;

namespace WindowsTimeline;

internal static class WorkbenchStorage
{
    public static string SettingsPath(string root) => Path.GetFullPath(
        Environment.GetEnvironmentVariable("HIGHLIGHT_SETTINGS_FILE") is { Length: > 0 } path
            ? path : ".gui_settings.json", root);

    public static JsonObject ReadObject(string path) => Read(path) switch
    {
        null => new(),
        JsonObject values => values,
        _ => throw new JsonException($"配置应为 JSON 对象：{path}")
    };

    public static JsonNode? Read(string path)
    {
        try { return JsonNode.Parse(File.ReadAllText(path)); }
        catch (Exception error) when (error is FileNotFoundException or DirectoryNotFoundException) { return null; }
    }

    public static void Write(string path, JsonObject values)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        string temporary = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            File.WriteAllText(temporary, values.ToJsonString(new JsonSerializerOptions { WriteIndented = true }),
                new UTF8Encoding(false));
            File.Move(temporary, path, overwrite: true);
        }
        finally { File.Delete(temporary); }
    }
}

public partial class WorkbenchWindow : Window
{
    private static readonly string[] ResultFiles = ["scenes.json", "speech.json", "game_sound.json"];
    private static readonly string[] TaskFiles = ["preview_tracks.json", "task_settings.json", "phase3_settings.json"];
    private readonly string root;
    private readonly string historyPath;
    private readonly string receiptDirectory;
    private TaskEntry[] recent = [];
    private sealed record TaskEntry(string Result, string Video);

    public WorkbenchWindow(string root)
    {
        this.root = root;
        string state = Path.GetDirectoryName(WorkbenchStorage.SettingsPath(root))!;
        historyPath = Path.Combine(state, ".workbench_recent.json");
        receiptDirectory = Path.Combine(state, ".workbench_tasks");
        InitializeComponent();
        Refresh();
        Activated += (_, _) => Refresh();
    }

    private string Workspace()
    {
        string configured = WorkbenchStorage.ReadObject(WorkbenchStorage.SettingsPath(root)).Str("workspace_root").Trim();
        if (configured.Length == 0)
            configured = Environment.GetEnvironmentVariable("HIGHLIGHT_WORKSPACE_ROOT") ?? "";
        return ConfiguredPath(root, configured);
    }

    internal static string ConfiguredPath(string root, string value)
    {
        if (value.StartsWith("~/") || value.StartsWith("~" + Path.DirectorySeparatorChar))
            value = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), value[2..]);
        return string.IsNullOrWhiteSpace(value) ? root : Path.GetFullPath(Environment.ExpandEnvironmentVariables(value), root);
    }

    private static DateTime Updated(string result)
    {
        string work = Path.GetFileName(result).Equals("result", StringComparison.OrdinalIgnoreCase)
            ? Path.GetDirectoryName(result)! : result;
        return ResultFiles.Select(name => Path.Combine(result, name))
            .Concat(TaskFiles.Select(name => Path.Combine(work, name)))
            .Where(File.Exists).Select(File.GetLastWriteTimeUtc).DefaultIfEmpty(DateTime.MinValue).Max();
    }

    private (List<TaskEntry> Entries, HashSet<string> Removed) ReadHistory()
    {
        var data = WorkbenchStorage.Read(historyPath);
        var entries = (data is JsonArray legacy ? legacy : (data as JsonObject)?["recent"] as JsonArray) ?? [];
        var removed = (data as JsonObject)?["removed"] as JsonArray ?? [];
        return (entries.OfType<JsonObject>().Where(row => row.Str("result").Length > 0)
            .Select(row => new TaskEntry(ConfiguredPath(root, row.Str("result")), row.Str("video"))).ToList(),
            removed.OfType<JsonValue>().Select(item => ConfiguredPath(root, item.ToString())).ToHashSet(StringComparer.OrdinalIgnoreCase));
    }

    private void WriteHistory(IEnumerable<TaskEntry> entries, HashSet<string> removed)
    {
        var rows = new JsonArray();
        foreach (var entry in entries.DistinctBy(item => item.Result, StringComparer.OrdinalIgnoreCase).Take(8))
            rows.Add(new JsonObject { ["result"] = entry.Result, ["video"] = entry.Video.Length == 0 ? null : entry.Video });
        WorkbenchStorage.Write(historyPath, new JsonObject
        {
            ["recent"] = rows, ["removed"] = new JsonArray(removed.Select(item => (JsonNode?)JsonValue.Create(item)).ToArray())
        });
    }

    private void Remember(string result, string? video)
    {
        if (Updated(result) == DateTime.MinValue)
            return;
        var (entries, removed) = ReadHistory();
        removed.Remove(result);
        WriteHistory(new[] { new TaskEntry(result, video ?? "") }.Concat(entries), removed);
    }

    private void Refresh() => WithNotice(() =>
    {
        if (Directory.Exists(receiptDirectory))
        {
            foreach (string path in Directory.EnumerateFiles(receiptDirectory, "*.json"))
            {
                var receipt = WorkbenchStorage.ReadObject(path);
                string result = receipt.Str("result");
                if (result.Length > 0 && Updated(result) != DateTime.MinValue)
                {
                    Remember(result, receipt.Str("video"));
                    File.Delete(path);
                }
            }
        }
        var (entries, removed) = ReadHistory();
        var discovered = new[] { Workspace(), root }.Distinct(StringComparer.OrdinalIgnoreCase).Where(Directory.Exists)
            .SelectMany(path => Directory.EnumerateDirectories(path))
            .Select(path => Path.Combine(path, "result"))
            .Select(path => (Path: path, Updated: Updated(path)))
            .Where(item => item.Updated != DateTime.MinValue)
            .OrderByDescending(item => item.Updated)
            .Select(item => new TaskEntry(item.Path, ""));
        recent = entries.Concat(discovered).Where(item => !removed.Contains(item.Result) && Updated(item.Result) != DateTime.MinValue)
            .DistinctBy(item => item.Result, StringComparer.OrdinalIgnoreCase).Take(8).ToArray();
        RecentTasks.Children.Clear();
        if (recent.Length == 0)
            RecentTasks.Children.Add(new TextBlock { Text = "暂无最近任务", Foreground = Notice.Foreground, Margin = new Thickness(8) });
        foreach (var entry in recent)
        {
            var row = new DockPanel { Margin = new Thickness(0, 1, 0, 1) };
            var remove = new Button { Content = "×", ToolTip = "从最近任务移除", Padding = new Thickness(8, 4, 8, 4) };
            remove.Click += (_, _) => WithNotice(() =>
            {
                var (saved, hidden) = ReadHistory();
                hidden.Add(entry.Result);
                WriteHistory(saved.Where(item => !hidden.Contains(item.Result)), hidden);
                Refresh();
            });
            DockPanel.SetDock(remove, Dock.Right);
            row.Children.Add(remove);
            string name = Path.GetFileName(entry.Result);
            if (name.Equals("result", StringComparison.OrdinalIgnoreCase))
                name = Path.GetFileName(Path.GetDirectoryName(entry.Result)) ?? entry.Result;
            var open = new Button { Content = name, ToolTip = entry.Result, HorizontalContentAlignment = HorizontalAlignment.Left,
                Padding = new Thickness(8, 4, 8, 4) };
            open.Click += (_, _) => WithNotice(() => OpenEditor(entry.Result, entry.Video));
            row.Children.Add(open);
            RecentTasks.Children.Add(row);
        }
    });

    private void WithNotice(Action action)
    {
        try { Notice.Text = ""; action(); }
        catch (Exception error) { Notice.Text = error.Message; }
    }

    private void CreateTask(object sender, RoutedEventArgs e) => WithNotice(() => OpenEditor(null, null));

    private void OpenTask(object sender, RoutedEventArgs e) => WithNotice(() =>
    {
        string workspace = Workspace();
        var picker = new OpenFolderDialog { Title = "选择任务工作目录或 result 目录",
            InitialDirectory = Directory.Exists(workspace) ? workspace : root };
        if (picker.ShowDialog(this) != true)
            return;
        string result = Path.TrimEndingDirectorySeparator(picker.FolderName);
        if (!Path.GetFileName(result).Equals("result", StringComparison.OrdinalIgnoreCase)
            && !ResultFiles.Any(name => File.Exists(Path.Combine(result, name))))
            result = Path.Combine(result, "result");
        if (Updated(result) == DateTime.MinValue)
            throw new IOException("请选择包含任务设置、分析结果或预览轨道的任务目录。");
        OpenEditor(result, recent.FirstOrDefault(item => StringComparer.OrdinalIgnoreCase.Equals(item.Result, result))?.Video);
    });

    private void OpenEditor(string? result, string? video)
    {
        var editor = new TimelineWindow(root, BackendRuntime.Python(root, fallbackForMissingPath: true), result,
            File.Exists(video) ? video : null, fromWorkbench: true);
        editor.ProjectOpened += (path, source) => WithNotice(() => Remember(path, source));
        editor.Closed += (_, _) => { Show(); Activate(); };
        editor.Show();
        Hide();
    }

    private void OpenSettings(object sender, RoutedEventArgs e) => WithNotice(() =>
    {
        new WorkbenchSettingsWindow(root) { Owner = this }.ShowDialog();
        Refresh();
    });
}

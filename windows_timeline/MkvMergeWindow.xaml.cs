using System.Collections.ObjectModel;
using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Win32;

namespace WindowsTimeline;

public partial class MkvMergeWindow : Window
{
    private readonly string root;
    private readonly string python;
    private readonly ObservableCollection<string> paths = [];
    private PipelineBridge? process;
    private bool cancelling;

    public MkvMergeWindow(string root, string python)
    {
        this.root = root;
        this.python = python;
        InitializeComponent();
        Files.ItemsSource = paths;
        Closing += (_, e) =>
        {
            if (process == null)
                return;
            e.Cancel = true;
            Status.Text = "请先取消合并，等待任务结束后再关闭。";
        };
    }

    private void Add(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog { Title = "选择要合并的视频", Filter = "MKV 视频|*.mkv|所有文件|*.*", Multiselect = true };
        if (dialog.ShowDialog(this) == true)
            foreach (string file in dialog.FileNames)
                if (!paths.Contains(file, StringComparer.OrdinalIgnoreCase))
                    paths.Add(file);
    }

    private void Remove(object sender, RoutedEventArgs e)
    {
        foreach (string path in Files.SelectedItems.OfType<string>().ToArray())
            paths.Remove(path);
    }

    private void Move(object sender, RoutedEventArgs e)
    {
        int direction = ((Button)sender).Tag?.ToString() == "-1" ? -1 : 1;
        var selected = Files.SelectedItems.OfType<string>().Select(paths.IndexOf).Order().ToArray();
        if (selected.Length == 0 || selected[0] + direction < 0 || selected[^1] + direction >= paths.Count)
            return;
        foreach (int index in direction < 0 ? selected : selected.Reverse())
            paths.Move(index, index + direction);
    }

    private void PickOutput(object sender, RoutedEventArgs e)
    {
        var dialog = new SaveFileDialog { Title = "保存合并视频", Filter = "MKV 视频|*.mkv", DefaultExt = ".mkv",
            AddExtension = true, OverwritePrompt = false };
        if (dialog.ShowDialog(this) == true)
            Output.Text = dialog.FileName;
    }

    private async void StartClick(object sender, RoutedEventArgs e)
    {
        string output = Output.Text.Trim();
        if (paths.Count < 2 || output.Length == 0)
        {
            Status.Text = "请至少选择两个视频并指定输出文件。";
            return;
        }
        if (File.Exists(output) || Directory.Exists(output))
        {
            Status.Text = "输出文件已存在，请选择其他文件名。";
            return;
        }
        process = new PipelineBridge(root, python);
        cancelling = false;
        Files.IsEnabled = Options.IsEnabled = Start.IsEnabled = false;
        Cancel.IsEnabled = true;
        Details.Text = "";
        Progress.Value = 0;
        Progress.IsIndeterminate = true;
        Status.Text = "正在检查轨道和编码参数…";
        try
        {
            await process.Read(new JsonObject { ["action"] = "merge", ["output"] = output,
                ["paths"] = new JsonArray(paths.Select(path => (JsonNode?)JsonValue.Create(path)).ToArray()) }, Receive);
        }
        catch (Exception error)
        {
            Status.Text = "合并未完成。";
            Details.Text = error.Message;
        }
        finally
        {
            process = null;
            Progress.IsIndeterminate = false;
            Files.IsEnabled = Options.IsEnabled = Start.IsEnabled = true;
            Cancel.IsEnabled = false;
        }
    }

    private void Receive(JsonObject message)
    {
        switch (message.Str("kind"))
        {
            case "detail":
                Details.Text = message.Str("value");
                if (!cancelling)
                    Status.Text = "正在合并…";
                break;
            case "progress":
                Progress.IsIndeterminate = false;
                Progress.Value = message.Num("value");
                if (!cancelling)
                    Status.Text = $"正在合并… {Progress.Value:0.0}%";
                break;
            case "done":
                Progress.Value = 100;
                Status.Text = $"合并完成。文件已保存到 {message.Str("value")}";
                break;
            case "error":
                Status.Text = "合并未完成。";
                Details.Text = message.Str("value");
                break;
        }
    }

    private async void CancelClick(object sender, RoutedEventArgs e)
    {
        if (process == null)
            return;
        cancelling = true;
        Cancel.IsEnabled = false;
        Status.Text = "正在取消…";
        try { await process.Stop(); }
        catch (IOException error) { Details.Text = $"取消失败：{error.Message}"; }
    }
}

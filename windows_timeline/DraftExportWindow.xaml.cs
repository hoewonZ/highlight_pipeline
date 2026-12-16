using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media.Imaging;

namespace WindowsTimeline;

internal static class DraftExportBackend
{
    public static async Task<JsonObject> Request(string root, string python, JsonObject request,
        IProgress<string>? progress = null)
    {
        var start = BackendRuntime.StartInfo(root, python);
        start.ArgumentList.Add("-m");
        start.ArgumentList.Add("pipeline.draft_export");
        using var process = Process.Start(start) ?? throw new IOException("无法启动草稿生成服务。");
        var output = process.StandardOutput.ReadToEndAsync();
        var errors = ReadDiagnostics(process.StandardError, progress);
        // The caller hands over a private request snapshot; avoid encoding it on the UI thread.
        var payload = await Task.Run(() => request.ToJsonString());
        await process.StandardInput.WriteAsync(payload);
        process.StandardInput.Close();
        await process.WaitForExitAsync();
        string response = await output;
        string diagnostics = await errors;
        if (process.ExitCode != 0 || string.IsNullOrWhiteSpace(response))
            throw new IOException("草稿生成服务未返回结果。" + Environment.NewLine + diagnostics);
        var result = JsonNode.Parse(response) as JsonObject ?? throw new IOException("草稿生成服务返回了无效结果。");
        if (result.Str("error") is { Length: > 0 } message)
            throw new IOException(message);
        return result;
    }
    private static async Task<string> ReadDiagnostics(StreamReader reader, IProgress<string>? progress)
    {
        const string prefix = "[draft-progress] ";
        var diagnostics = new StringBuilder();
        while (await reader.ReadLineAsync().ConfigureAwait(false) is { } line)
        {
            if (line.StartsWith(prefix, StringComparison.Ordinal))
                progress?.Report(line[prefix.Length..]);
            else if (diagnostics.Length < 16000)
                diagnostics.AppendLine(line);
        }
        return diagnostics.ToString();
    }

}

public partial class DraftExportWindow : Window
{
    private sealed record Choice(string Id, string Name);
    private sealed record TrackChoice(JsonObject Track, string Name, int Number);
    private sealed record PlayerOption(string Id, string Name, bool Companion, bool Flip);

    private readonly string root;
    private readonly string python;
    private readonly string workspace;
    private readonly string video;
    private readonly JsonObject preview;
    private readonly JsonObject speech;
    private readonly JsonObject info;
    private readonly double cursor;
    private readonly Dictionary<string, JsonObject> layoutEdits = new();
    private string? layoutSavedTrack;
    private readonly Dictionary<string, JsonObject> coverEdits = new();
    private JsonObject parameters = new();
    private JsonObject selectedStreams = new();
    private string coverFont;
    private string suggestedTitle = "";
    private string overwriteTarget = "";
    private string? complete;
    private bool working;
    private int coverRevision;
    private int playerOptionsRevision;
    private int exportRevision;
    private JsonObject? coverPreview;
    private Task<JsonObject>? videoPreviewInfo;
    private Task<JsonObject>? layoutFrame;

    internal DraftExportWindow(string root, string python, string workspace, string video, JsonObject preview,
        JsonObject speech, JsonObject info, string activeTrack, double cursor)
    {
        (this.root, this.python, this.workspace, this.video, this.preview, this.speech, this.info, this.cursor) =
            (root, python, workspace, video, preview, speech, info, cursor);
        InitializeComponent();
        var settings = (JsonObject)info["settings"]!;
        coverFont = settings.Str("cover_default_font");
        DraftName.TextChanged += (_, _) => UpdateTargetPath();
        var sources = info.Objects("streams").ToArray();
        selectedStreams = new JsonObject { ["game"] = sources.ElementAtOrDefault(0).Str("id"),
            ["mic"] = sources.ElementAtOrDefault(1).Str("id"), ["mixed"] = sources.ElementAtOrDefault(0).Str("id") };
        UseDefaults.IsChecked = info.Flag("use_defaults");
        var profiles = info.Objects("player_profiles")
            .Select(item => new Choice(item.Str("id"), item.Str("name"))).ToArray();
        PlayerProfiles.ItemsSource = profiles;
        PlayerProfiles.SelectedItem = profiles.FirstOrDefault();
        UsePlayerProfile.IsEnabled = profiles.Length > 0;
        if (profiles.Length == 0)
            UsePlayerProfile.ToolTip = "请先在全局设置的「玩家配置」中创建一套配置。";
        var tracks = preview.Objects("tracks").Select((track, index) =>
            new TrackChoice(track, track.Str("name", "未命名预览"), index + 1)).ToArray();
        Tracks.ItemsSource = tracks;
        Tracks.SelectedItem = tracks.FirstOrDefault(t => t.Track.Str("id") == activeTrack)
            ?? tracks.FirstOrDefault(t => t.Track.Str("id") == info.Str("track_id")) ?? tracks.FirstOrDefault();
        Closing += (_, e) => e.Cancel = working;
        Loaded += (_, _) => _ = RefreshCover();
    }

    private JsonObject Settings()
    {
        var values = (JsonObject)info["settings"]!.DeepClone();
        values["cover_default_font"] = coverFont;
        var overrides = UseDefaults.IsChecked == true ? (JsonObject)info["defaults"]! : parameters;
        foreach (var (key, value) in overrides)
            values[key] = value?.DeepClone();
        if (UseDefaults.IsChecked == true && info.Flag("project_layout_mode"))
            values["classic_layout"] = info["settings"]!["classic_layout"]?.DeepClone();
        return values;
    }

    private void EditDefaultsClick(object sender, RoutedEventArgs e)
    {
        var before = Settings();
        var dialog = new DraftParametersWindow(info, before, selectedStreams) { Owner = this };
        if (dialog.ShowDialog() != true)
            return;
        parameters = dialog.Parameters;
        selectedStreams = dialog.SelectedStreams;
        UseDefaults.IsChecked = false;
        if (parameters.Flag("classic_layout") != before.Flag("classic_layout") &&
            Tracks.SelectedItem is TrackChoice track && layoutEdits.TryGetValue(track.Track.Str("id"), out var edit))
            edit["classic_layout"] = parameters.Flag("classic_layout");
        _ = RefreshCover();
    }

    private void DefaultsChanged(object sender, RoutedEventArgs e) => _ = RefreshCover();

    private void PlayerProfileChanged(object sender, RoutedEventArgs e)
    {
        PlayerProfiles.Visibility = UsePlayerProfile.IsChecked == true ? Visibility.Visible : Visibility.Collapsed;
        _ = RefreshPlayerOptions();
    }

    private void PlayerProfileSelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (IsLoaded)
            _ = RefreshPlayerOptions();
    }

    private async Task RefreshPlayerOptions()
    {
        int revision = ++playerOptionsRevision;
        PlayerRows.ItemsSource = null;
        PlayerOptions.Visibility = Visibility.Collapsed;
        if (UsePlayerProfile.IsChecked != true || PlayerProfiles.SelectedItem is not Choice ||
            Tracks.SelectedItem is not TrackChoice track)
            return;

        PlayerOptions.Visibility = Visibility.Visible;
        PlayerOptionsStatus.Text = "正在读取玩家配置…";
        try
        {
            var request = Request("player-options", track);
            request["settings"] = Settings();
            request["speech"] = speech.DeepClone();
            var result = await DraftExportBackend.Request(root, python, request);
            if (revision != playerOptionsRevision || !IsVisible)
                return;
            var rows = result.Objects("people").Select(item => new PlayerOption(
                item.Str("id"), item.Str("name"), item.Flag("companion"), item.Flag("flip_horizontal"))).ToArray();
            PlayerRows.ItemsSource = rows;
            PlayerOptionsStatus.Text = rows.Length == 0 ? "当前预览轨没有玩家对白。" : "";
        }
        catch (Exception error)
        {
            if (revision == playerOptionsRevision && IsVisible)
                PlayerOptionsStatus.Text = error.Message.Split('\n')[0];
        }
    }

    private void PlayerOptionChanged(object sender, RoutedEventArgs e)
    {
        if (sender is not CheckBox { DataContext: PlayerOption player, Tag: string key } check ||
            Tracks.SelectedItem is not TrackChoice track)
            return;
        string id = track.Track.Str("id");
        if (!layoutEdits.TryGetValue(id, out var edits))
            layoutEdits[id] = edits = new JsonObject();
        if (edits["people"] is not JsonObject people)
            edits["people"] = people = new JsonObject();
        if (people[player.Id] is not JsonObject options)
            people[player.Id] = options = new JsonObject();
        options[key] = check.IsChecked == true;
    }

    private void TrackChanged(object sender, SelectionChangedEventArgs e)
    {
        if (Tracks.SelectedItem is not TrackChoice track)
            return;
        UpdateLayoutStatus(track);
        if (string.IsNullOrWhiteSpace(DraftName.Text) || DraftName.Text == suggestedTitle)
        {
            string safe = string.Concat(track.Name.Select(c => Path.GetInvalidFileNameChars().Contains(c) ? '_' : c)).Trim(' ', '.');
            suggestedTitle = $"{info.Str("title")} - 轨道{track.Number} {(safe.Length == 0 ? "未命名预览" : safe)}";
            DraftName.Text = suggestedTitle;
        }
        if (IsLoaded)
        {
            _ = RefreshCover();
            _ = RefreshPlayerOptions();
        }
    }

    private void UpdateTargetPath()
    {
        string folder = info["settings"].Str("draft_root").Trim();
        string name = DraftName.Text.Trim();
        if (folder == "~" || folder.StartsWith("~/") || folder.StartsWith("~\\"))
            folder = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile) + folder[1..];
        string path = "";
        if (folder.Length > 0 && name.Length > 0 && !name.EndsWith('.') &&
            name.IndexOfAny(Path.GetInvalidFileNameChars()) < 0)
        {
            try
            {
                path = Path.GetFullPath(Path.Combine(folder, name), Path.GetFullPath(root));
            }
            catch (Exception error) when (error is ArgumentException or NotSupportedException or IOException)
            {
                // The backend reports invalid paths when the user tries to export.
            }
        }
        TargetPath.Text = path.Length > 0 ? $"保存到 {path}" : "";
        string existing = Directory.Exists(path) ? path : "";
        if (!string.Equals(existing, overwriteTarget, StringComparison.OrdinalIgnoreCase))
            OverwriteDraft.IsChecked = false;
        overwriteTarget = existing;
        OverwriteDraft.Visibility = existing.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
    }

    private JsonObject CoverFor(TrackChoice track)
    {
        if (coverEdits.TryGetValue(track.Track.Str("id"), out var saved))
            return (JsonObject)saved.DeepClone();
        if (info["draft_cover_selections"] is JsonObject savedCovers &&
            savedCovers[track.Track.Str("id")] is JsonObject savedCover)
            return (JsonObject)savedCover.DeepClone();
        string path = info.Str("cover_image");
        if (path.Length > 0 && !Path.IsPathRooted(path))
            path = Path.Combine(workspace, path);
        var binding = track.Track["cover"];
        string candidate = binding.Str("selected_id");
        string source = info.Str("cover_mode") switch
        {
            "image" when File.Exists(path) => "file",
            "custom" when info.Flag("has_custom_cover") => "custom",
            _ when candidate.Length > 0 => "candidate:" + candidate,
            _ => "first"
        };
        return new JsonObject { ["id"] = source, ["path"] = path, ["seconds"] = Math.Max(0, cursor) };
    }

    private async void EditCoverClick(object sender, RoutedEventArgs e)
    {
        if (working || Tracks.SelectedItem is not TrackChoice track)
            return;
        working = true;
        Inputs.IsEnabled = Confirm.IsEnabled = Cancel.IsEnabled = false;
        try
        {
            var contextRequest = Request("cover-context", track);
            var settings = Settings();
            contextRequest["settings"] = settings.DeepClone();
            var context = await DraftExportBackend.Request(root, python, contextRequest);
            var editor = new DraftCoverWindow(video, workspace, context, settings, CoverFor(track), coverPreview,
                GetVideoPreviewInfo, async (action, cover) =>
            {
                var request = Request(action, track);
                request["settings"] = settings.DeepClone();
                request["cover"] = cover.DeepClone();
                if (action == "cover-font")
                    request["font"] = cover.Str("font");
                return await DraftExportBackend.Request(root, python, request);
            }) { Owner = this };
            if (editor.ShowDialog() == true)
            {
                var saveRequest = Request("save-cover-selection", track);
                saveRequest["cover"] = editor.Selection.DeepClone();
                await DraftExportBackend.Request(root, python, saveRequest);
                coverEdits[track.Track.Str("id")] = editor.Selection;
                if (editor.DefaultFont is { Length: > 0 } defaultFont)
                    coverFont = defaultFont;
                _ = RefreshCover();
            }
        }
        catch (Exception error)
        {
            MessageBox.Show(this, error.Message, "编辑封面", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
        finally
        {
            working = false;
            Inputs.IsEnabled = Confirm.IsEnabled = Cancel.IsEnabled = true;
        }
    }

    private void UpdateLayoutStatus(TrackChoice track)
    {
        string key = track.Track.Str("id");
        LayoutStatus.Text = layoutSavedTrack == key ? "已保存为项目布局。" :
            layoutEdits.ContainsKey(key) ? "已应用本次草稿的布局修改。" : "";
    }

    private Task<JsonObject> VideoRequest(string action) => DraftExportBackend.Request(root, python, new JsonObject
    {
        ["action"] = action, ["workspace"] = workspace, ["video"] = video, ["seconds"] = Math.Max(0, cursor)
    });

    private Task<JsonObject> GetVideoPreviewInfo()
    {
        if (videoPreviewInfo == null || videoPreviewInfo.IsFaulted)
            videoPreviewInfo = VideoRequest("preview-video-info");
        return videoPreviewInfo;
    }

    private Task<JsonObject> GetLayoutFrame()
    {
        if (layoutFrame == null || layoutFrame.IsFaulted)
            layoutFrame = VideoRequest("layout-frame");
        return layoutFrame;
    }

    private async void EditLayoutClick(object sender, RoutedEventArgs e)
    {
        if (working || Tracks.SelectedItem is not TrackChoice track)
            return;
        working = true;
        Inputs.IsEnabled = Confirm.IsEnabled = Cancel.IsEnabled = false;
        LayoutStatus.Text = "正在读取画布和人物配置…";
        try
        {
            var request = Request("layout", track);
            request["settings"] = Settings();
            request["speech"] = speech.DeepClone();
            var info = await DraftExportBackend.Request(root, python, request);
            string key = track.Track.Str("id");
            var editor = new DraftLayoutWindow(info, layoutEdits.GetValueOrDefault(key), root,
                GetVideoPreviewInfo, GetLayoutFrame) { Owner = this };
            if (editor.ShowDialog() == true)
            {
                if (editor.Edits.Count > 0)
                {
                    layoutEdits[key] = editor.Edits;
                    if (layoutSavedTrack == key)
                        layoutSavedTrack = null;
                }
                if (editor.SaveToProject)
                {
                    var save = Request("save-project-layout", track);
                    save["settings"] = Settings();
                    save["speech"] = speech.DeepClone();
                    save["visual_layout"] = editor.Edits.DeepClone();
                    var result = await DraftExportBackend.Request(root, python, save);
                    var layout = (JsonObject)result["layout"]!;
                    var projectSettings = (JsonObject)info["settings"]!;
                    foreach (var (name, value) in layout)
                        projectSettings[name] = value?.DeepClone();
                    if (parameters.ContainsKey("classic_layout"))
                        parameters["classic_layout"] = layout["classic_layout"]?.DeepClone();
                    info["project_layout_mode"] = true;
                    layoutSavedTrack = key;
                }
                _ = RefreshPlayerOptions();
            }
        }
        catch (Exception error)
        {
            MessageBox.Show(this, error.Message, "编辑布局", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
        finally
        {
            working = false;
            Inputs.IsEnabled = Confirm.IsEnabled = Cancel.IsEnabled = true;
            UpdateLayoutStatus(track);
        }
    }

    private JsonObject Request(string action, TrackChoice track)
    {
        var selectedPreview = new JsonObject();
        foreach (var item in preview.Where(item => item.Key != "tracks"))
            selectedPreview[item.Key] = item.Value?.DeepClone();
        selectedPreview["tracks"] = new JsonArray(track.Track.DeepClone());
        var request = new JsonObject
        {
            ["action"] = action, ["workspace"] = workspace, ["video"] = video, ["preview"] = selectedPreview,
            ["track_id"] = track.Track.Str("id"), ["name"] = DraftName.Text,
            ["cover"] = CoverFor(track)
        };
        if (layoutEdits.TryGetValue(track.Track.Str("id"), out var edits))
            request["visual_layout"] = edits.DeepClone();
        if (UsePlayerProfile.IsChecked == true && PlayerProfiles.SelectedItem is Choice profile)
            request["player_profile_id"] = profile.Id;
        return request;
    }

    private async Task RefreshCover()
    {
        if (Tracks.SelectedItem is not TrackChoice track)
            return;
        int revision = ++coverRevision;
        coverPreview = null;
        CoverImage.Source = null;
        CoverMessage.Text = "正在读取封面…";
        // Collapse quick track changes before starting another Python/FFmpeg preview.
        await Task.Delay(180);
        if (revision != coverRevision || !IsVisible || working)
            return;
        try
        {
            var request = Request("cover", track);
            var settings = Settings();
            request["settings"] = new JsonObject
            {
                ["cover_default_font"] = settings.Str("cover_default_font"),
                ["cut_outside"] = settings.Flag("cut_outside")
            };
            var result = await DraftExportBackend.Request(root, python, request);
            if (revision != coverRevision || !IsVisible)
                return;
            using var stream = new MemoryStream(Convert.FromBase64String(result.Str("image")));
            var bitmap = new BitmapImage();
            bitmap.BeginInit();
            bitmap.StreamSource = stream;
            bitmap.CacheOption = BitmapCacheOption.OnLoad;
            bitmap.EndInit();
            CoverMessage.Text = "";
            CoverImage.Source = bitmap;
            coverPreview = result;
        }
        catch (Exception error)
        {
            if (revision == coverRevision)
                CoverMessage.Text = error.Message.Split('\n')[0];
        }
    }

    private async void ExportClick(object sender, RoutedEventArgs e)
    {
        if (working || Tracks.SelectedItem is not TrackChoice track)
            return;
        UpdateTargetPath();
        bool overwrite = OverwriteDraft.IsVisible && OverwriteDraft.IsChecked == true;
        if (OverwriteDraft.IsVisible && !overwrite)
        {
            Status.Text = "请勾选覆盖现有草稿，或改用其他名称。";
            OverwriteDraft.BringIntoView();
            OverwriteDraft.Focus();
            return;
        }
        working = true;
        Inputs.IsEnabled = Confirm.IsEnabled = Cancel.IsEnabled = false;
        Progress.Visibility = Visibility.Visible;
        Status.Text = "正在准备导出…";
        BusyHint.Visibility = Visibility.Visible;
        int revision = ++exportRevision;
        try
        {
            var request = Request("export", track);
            request["settings"] = Settings();
            request["speech"] = speech.DeepClone();
            request["audio"] = selectedStreams.DeepClone();
            request["overwrite"] = overwrite;
            request["progress"] = true;
            var progress = new Progress<string>(stage =>
            {
                if (working && revision == exportRevision)
                    Status.Text = $"{stage}…";
            });
            var result = await DraftExportBackend.Request(root, python, request, progress);
            complete = result.Str("output");
            string label = result.Flag("overwritten") ? "已覆盖现有草稿" : "草稿已生成";
            var latestSource = TimeSpan.FromMilliseconds(result.Num("latest_source_end_us") / 1000);
            Status.Text = $"{label} · {TimeSpan.FromMilliseconds(result.Num("duration") / 1000):g} · "
                + $"{result.Num("picture_segments"):0} 段画面 · 最晚原片 {latestSource:hh\\:mm\\:ss} · {result.Num("dialogues"):0} 条对白"
                + (result.Num("skipped") > 0 ? $" · 跳过 {result.Num("skipped"):0} 条时间异常对白" : "");
            OpenOutput.Visibility = Visibility.Visible;
            Confirm.Visibility = Visibility.Collapsed;
            Cancel.Content = "关闭";
        }
        catch (Exception error)
        {
            Status.Text = "导出失败";
            OverwriteDraft.IsChecked = false;
            UpdateTargetPath();
            MessageBox.Show(this, error.Message, Title, MessageBoxButton.OK, MessageBoxImage.Warning);
            Inputs.IsEnabled = Confirm.IsEnabled = true;
        }
        finally
        {
            working = false;
            Cancel.IsEnabled = true;
            Progress.Visibility = Visibility.Collapsed;
            BusyHint.Visibility = Visibility.Collapsed;
        }
    }

    private void OpenOutputClick(object sender, RoutedEventArgs e)
    {
        string? executable = new[]
        {
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Jianying_Pro", "剪映专业版.exe"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Jianying_Pro", "JianyingPro.exe"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86), "Jianying_Pro", "剪映专业版.exe")
        }.FirstOrDefault(File.Exists);
        if (executable == null)
        {
            MessageBox.Show(this, "找不到剪映启动程序。", Title, MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }
        Process.Start(new ProcessStartInfo(executable) { UseShellExecute = true });
    }

    private void CancelClick(object sender, RoutedEventArgs e) => Close();
}

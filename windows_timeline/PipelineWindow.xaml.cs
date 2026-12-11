using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;
using Microsoft.Win32;

namespace WindowsTimeline;

public partial class PipelineWindow : Window
{
    private sealed record Choice(string Id, string Name);
    private sealed record PhaseRow(CheckBox Selected, ProgressBar Bar, TextBlock Status);

    private static readonly string[] PhaseNames =
        ["阶段1 场景检测", "阶段2 VLM 画面分类", "阶段3 音频分析"];
    private readonly string root;
    private readonly string python;
    private readonly string? initialVideo;
    private readonly string? initialResult;
    private readonly Dictionary<string, FrameworkElement> fields = [];
    private readonly List<FrameworkElement> gameControls = [];
    private readonly List<PhaseRow> stages = [];
    private readonly HashSet<int> active = [];
    private readonly StringBuilder pendingLog = new();
    private readonly Stopwatch elapsed = new();
    private readonly DispatcherTimer pulse = new() { Interval = TimeSpan.FromMilliseconds(100) };
    private JsonObject defaults = new();
    private string? taskResult;
    private PipelineBridge? process;
    private ComboBox mixedMode = null!;
    private ComboBox sourceTrack = null!;
    private ComboBox gameTrack = null!;
    private ComboBox voiceTrack = null!;
    private int trackCount;
    private int probeRevision;
    private bool probing;
    private bool stopping;
    private bool ready;
    private bool loadingSettings;
    private bool savingSettings;
    private bool hasTaskSettings;
    private bool gameVoiceEnabled;
    private bool vlogVoiceEnabled;
    private int maxPlayers;
    private bool usesParaformer;
    private string finalStatus = "";
    internal string? ResultDirectory { get; private set; }
    internal string? ResultVideo { get; private set; }

    public PipelineWindow(string root, string python, string? video, string? result)
    {
        this.root = root;
        this.python = python;
        initialVideo = video;
        initialResult = result;
        InitializeComponent();
        VideoPath.Text = video ?? "";
        BuildProgress();
        pulse.Tick += (_, _) =>
        {
            FlushLog();
            if (process != null && !stopping && finalStatus.Length == 0 && active.Count > 0)
                RunStatus.Text = string.Join("、", active.Order().Select(n => PhaseNames[n - 1]))
                    + $" · 已用 {(int)elapsed.Elapsed.TotalMinutes}m{elapsed.Elapsed.Seconds:00}s";
        };
        Loaded += async (_, _) => await LoadDefaults();
        Closing += (_, e) =>
        {
            if (savingSettings)
            {
                e.Cancel = true;
                return;
            }
            if (process == null)
                return;
            e.Cancel = true;
            RunStatus.Text = "流水线仍在运行，请先停止，等待结束后再关闭。";
        };
        Closed += (_, _) => pulse.Stop();
    }

    private async Task LoadDefaults()
    {
        try
        {
            await ReadSettings();
            if (!IsVisible)
                return;
            BuildParameters();
            ready = true;
            Inputs.IsEnabled = true;
            RunStatus.Text = SettingsStatus;
            await ProbeTracks();
        }
        catch (Exception error)
        {
            RunStatus.Text = $"读取默认配置失败：{error.Message}";
        }
    }

    private string SettingsStatus => hasTaskSettings ? "已载入任务配置" : "使用全局默认配置";

    private JsonObject TaskRequest(string action) => new()
    {
        ["action"] = action,
        ["video"] = VideoPath.Text,
        ["result"] = action == "defaults"
            ? (string.Equals(VideoPath.Text, initialVideo, StringComparison.OrdinalIgnoreCase) ? initialResult : null)
            : taskResult,
    };

    private Task ReadSettings() => new PipelineBridge(root, python).Read(TaskRequest("defaults"), message =>
    {
        if (message.Str("kind") == "error")
            throw new IOException(message.Str("value"));
        defaults = (JsonObject)message["values"]!;
        hasTaskSettings = message.Flag("task_saved");
        taskResult = message.Str("result");
        maxPlayers = (int)message.Num("max_players");
        usesParaformer = message.Str("asr_backend") == "paraformer";
    });

    private void BuildProgress()
    {
        for (int index = 0; index < PhaseNames.Length; index++)
        {
            string name = PhaseNames[index];
            var choose = new CheckBox { Content = name, Margin = new Thickness(0, 0, 12, 0) };
            choose.Click += UpdateOptions;
            Phases.Children.Add(choose);
            var grid = new Grid { Margin = new Thickness(0, 1, 0, 1) };
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(160) });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(190) });
            var bar = new ProgressBar { Height = 9, Maximum = 100, Margin = new Thickness(0, 0, 10, 0) };
            var status = new TextBlock { Text = "等待", TextTrimming = TextTrimming.CharacterEllipsis };
            grid.Children.Add(new TextBlock { Text = name });
            Grid.SetColumn(bar, 1);
            grid.Children.Add(bar);
            Grid.SetColumn(status, 2);
            grid.Children.Add(status);
            ProgressRows.Children.Add(grid);
            stages.Add(new PhaseRow(choose, bar, status));
        }
    }

    private void BuildParameters()
    {
        foreach (var panel in new[] { CommonParameters, SceneParameters, ClassificationParameters,
                                      AudioParameters, SpeechParameters, AdvancedParameters })
            panel.Children.Clear();
        fields.Clear();
        gameControls.Clear();
        gameVoiceEnabled = defaults.Flag("player_voice_game");
        vlogVoiceEnabled = defaults.Flag("player_voice_vlog");
        Choices(PlayerVoiceCount, defaults.Str("player_voice_count"), Enumerable.Range(1, maxPlayers)
            .Select(number => new Choice(number.ToString(), number.ToString())).ToArray());
        fields.Add("player_voice_count", PlayerVoiceCount);
        Choices(VideoType, defaults.Str("video_type"), new("game", "游戏"), new("vlog", "Vlog"));
        Choices(Reuse, defaults.Str("reuse"), new("reuse", "校验设置并续跑"), new("redo", "强制重跑"));
        for (int index = 0; index < stages.Count; index++)
            stages[index].Selected.IsChecked = defaults.Flag($"p{index + 1}");

        var audio = AudioParameters;
        mixedMode = new ComboBox();
        Choices(mixedMode, defaults.Flag("mixed") ? "mixed" : "split", new("split", "已分轨"), new("mixed", "混合音轨"));
        mixedMode.SelectionChanged += UpdateOptions;
        AddField(audio, "音轨模式", mixedMode);
        gameTrack = new ComboBox();
        voiceTrack = new ComboBox();
        sourceTrack = new ComboBox();
        AddField(audio, "游戏轨", gameTrack);
        AddField(audio, "人声轨", voiceTrack);
        AddField(audio, "混合源轨", sourceTrack);

        var common = CommonParameters;
        Toggle(common, "parallel", "并行执行可并行的阶段");
        Field(common, "device", "推理设备", "cuda", "cpu");
        var scenes = SceneParameters;
        Field(scenes, "scene_sample_fps", "采样频率（帧/秒）");
        Field(scenes, "scene_min_sec", "最短场景（秒）");
        Field(scenes, "scene_max_sec", "最长区间（秒，0 关闭）");
        Field(scenes, "scene_image_count", "每场景图片数", "1", "2", "4");
        Field(scenes, "scene_thumbnail_workers", "截图提取线程");
        Toggle(scenes, "scene_adapt_sampling", "按采样频率自适应场景检测");
        gameControls.Add(Toggle(scenes, "scene_black_enabled", "补充分割持续黑屏"));
        var death = new StackPanel { Margin = new Thickness(6, 1, 6, 4) };
        var deathSection = new GroupBox { Header = "游戏 · 死亡检测", Content = death,
            Margin = new Thickness(0, 4, 0, 0) };
        scenes.Children.Add(deathSection);
        gameControls.Add(deathSection);
        Toggle(death, "death", "启用死亡检测");
        Field(death, "death_sat", "红色饱和度下限");
        Toggle(death, "death_glyph", "CPU 字形检测");
        Field(death, "death_glyph_threshold", "字形阈值");
        Toggle(death, "death_gpu", "将疑似场景交给阶段 2 确认");

        var vlm = ClassificationParameters;
        Field(vlm, "vlm_batch", "推理批大小");
        Field(vlm, "vlm_tokens", "最多输出 tokens");
        Toggle(vlm, "vlm_4bit", "4-bit 量化");
        Toggle(vlm, "scene_dedup_enabled", "相似图片去重");
        Field(vlm, "scene_dedup_threshold", "去重相似度阈值");
        Field(vlm, "scene_dedup_workers", "去重线程");

        Toggle(audio, "voice_sep", "Demucs 人声分离");
        Toggle(audio, "aec_enabled", "分轨回声消除");
        var speech = SpeechParameters;
        Field(speech, "asr_lang", "识别语言");
        Field(speech, "asr_batch", "转写批大小");
        Field(speech, "asr_beam", "搜索束宽");
        Field(speech, "fa_device", "对齐设备", "cpu", "cuda");
        Field(speech, "fa_batch", "对齐批大小");
        fields["asr_batch"].IsEnabled = fields["asr_beam"].IsEnabled = !usesParaformer;
        fields["fa_device"].IsEnabled = fields["fa_batch"].IsEnabled = usesParaformer;
        var extra = Field(AdvancedParameters, "extra", "每行一个 --set 覆盖");
        extra.AcceptsReturn = true;
        extra.MinHeight = 70;
        RefreshOptions();
    }

    private static void AddField(StackPanel parent, string label, FrameworkElement control)
    {
        System.Windows.Automation.AutomationProperties.SetName(control, label);
        var row = new DockPanel { Margin = new Thickness(0, 1, 0, 1) };
        var caption = new TextBlock { Text = label, Width = 142, VerticalAlignment = VerticalAlignment.Center,
            TextWrapping = TextWrapping.Wrap };
        DockPanel.SetDock(caption, Dock.Left);
        row.Children.Add(caption);
        row.Children.Add(control);
        parent.Children.Add(row);
    }

    private TextBox Field(StackPanel parent, string key, string label)
    {
        var field = new TextBox { Text = defaults.Str(key) };
        fields.Add(key, field);
        AddField(parent, label, field);
        return field;
    }

    private void Field(StackPanel parent, string key, string label, params string[] options)
    {
        var combo = new ComboBox();
        var choices = options.Concat([defaults.Str(key)]).Distinct().Select(value => new Choice(value, value)).ToArray();
        Choices(combo, defaults.Str(key), choices);
        fields.Add(key, combo);
        AddField(parent, label, combo);
    }

    private CheckBox Toggle(StackPanel parent, string key, string label)
    {
        var check = new CheckBox { Content = label, IsChecked = defaults.Flag(key), Margin = new Thickness(0, 3, 0, 2) };
        fields.Add(key, check);
        parent.Children.Add(check);
        return check;
    }

    private static void Choices(ComboBox combo, string selected, params Choice[] choices)
    {
        combo.DisplayMemberPath = nameof(Choice.Name);
        combo.ItemsSource = choices;
        combo.SelectedItem = choices.FirstOrDefault(choice => choice.Id == selected) ?? choices.FirstOrDefault();
    }

    private static string Id(ComboBox combo) => (combo.SelectedItem as Choice)?.Id ?? "";

    private async void PickVideo(object sender, RoutedEventArgs e)
    {
        var chooser = new OpenFileDialog
        {
            Title = "选择要分析的视频",
            Filter = "视频文件|*.mkv;*.mp4;*.mov;*.avi;*.flv;*.ts;*.webm;*.wmv;*.m4v|所有文件|*.*"
        };
        if (chooser.ShowDialog(this) == true &&
            (!ready || !string.Equals(VideoPath.Text, chooser.FileName, StringComparison.OrdinalIgnoreCase)))
        {
            VideoPath.Text = chooser.FileName;
            loadingSettings = true;
            Inputs.IsEnabled = false;
            RefreshOptions();
            try
            {
                await ReadSettings();
                BuildParameters();
                RunStatus.Text = SettingsStatus;
                await ProbeTracks();
                ready = true;
            }
            catch (Exception error)
            {
                ready = false;
                RunStatus.Text = $"读取任务配置失败：{error.Message}";
            }
            finally
            {
                loadingSettings = false;
                Inputs.IsEnabled = true;
                RefreshOptions();
            }
        }
    }

    private async Task ProbeTracks()
    {
        int revision = ++probeRevision;
        trackCount = 0;
        bool hasVideo = VideoPath.Text.Length > 0;
        AudioStatus.Text = hasVideo ? "正在检测音轨…" : "";
        probing = hasVideo;
        RefreshOptions();
        if (!hasVideo)
            return;
        try
        {
            await new PipelineBridge(root, python).Read(new JsonObject { ["action"] = "tracks", ["video"] = VideoPath.Text },
                message =>
                {
                    if (!IsVisible || revision != probeRevision)
                        return;
                    if (message.Str("kind") == "error")
                        throw new IOException(message.Str("value"));
                    var labels = (JsonArray)message["tracks"]!;
                    var tracks = labels.Select((name, index) => new Choice(index.ToString(), name?.ToString() ?? "")).ToArray();
                    trackCount = tracks.Length;
                    Choices(sourceTrack, defaults.Str("source_track"), tracks);
                    Choices(gameTrack, defaults.Str("game_track"), tracks);
                    Choices(voiceTrack, defaults.Str("voice_track", "1"), tracks);
                    if (trackCount > 1 && gameTrack.SelectedIndex == voiceTrack.SelectedIndex)
                        voiceTrack.SelectedIndex = gameTrack.SelectedIndex == 0 ? 1 : 0;
                    AudioStatus.Text = trackCount == 0 ? "这个视频没有音轨。" : $"检测到 {trackCount} 条音轨。";
                    if (trackCount == 1)
                        AudioStatus.Text += " 使用第 1 轨作为混合音轨。";
                });
        }
        catch (Exception error)
        {
            if (revision == probeRevision)
                AudioStatus.Text = $"音轨检测失败：{error.Message}";
        }
        finally
        {
            if (revision == probeRevision)
            {
                probing = false;
                RefreshOptions();
            }
        }
    }

    private bool Mixed => trackCount == 1 || Id(VideoType) == "vlog" || Id(mixedMode) == "mixed";

    private void UpdateOptions(object sender, RoutedEventArgs e) => RefreshOptions();

    private void ChangePlayerVoice(object sender, RoutedEventArgs e)
    {
        bool enabled = PlayerVoiceEnabled.IsChecked == true;
        if (Id(VideoType) == "vlog")
            vlogVoiceEnabled = enabled;
        else
            gameVoiceEnabled = enabled;
        PlayerVoiceCount.IsEnabled = enabled;
    }

    private void RefreshOptions()
    {
        if (mixedMode == null || sourceTrack == null)
            return;
        bool vlog = Id(VideoType) == "vlog";
        bool voiceEnabled = vlog ? vlogVoiceEnabled : gameVoiceEnabled;
        PlayerVoiceCount.IsEnabled = voiceEnabled;
        PlayerVoiceEnabled.IsChecked = voiceEnabled;
        bool usable = trackCount > 0 && (!vlog || trackCount == 1);
        mixedMode.IsEnabled = usable && trackCount > 1;
        sourceTrack.IsEnabled = usable && Mixed;
        gameTrack.IsEnabled = voiceTrack.IsEnabled = usable && !Mixed;
        foreach (var control in gameControls)
            control.Visibility = vlog ? Visibility.Collapsed : Visibility.Visible;
        bool canConfigure = ready && !loadingSettings && !savingSettings && process == null && File.Exists(VideoPath.Text);
        SaveTask.IsEnabled = canConfigure && !probing;
        Start.IsEnabled = canConfigure && stages.Any(row => row.Selected.IsChecked == true)
            && (stages[2].Selected.IsChecked != true || !probing);
    }

    private JsonObject Values()
    {
        var values = new JsonObject { ["video"] = VideoPath.Text, ["video_type"] = Id(VideoType), ["reuse"] = Id(Reuse),
            ["mixed"] = Id(mixedMode) == "mixed", ["source_track"] = Id(sourceTrack),
            ["game_track"] = Id(gameTrack), ["voice_track"] = Id(voiceTrack),
            ["player_voice_game"] = gameVoiceEnabled, ["player_voice_vlog"] = vlogVoiceEnabled };
        for (int index = 0; index < stages.Count; index++)
            values[$"p{index + 1}"] = stages[index].Selected.IsChecked == true;
        foreach (var (key, control) in fields)
            values[key] = control switch
            {
                CheckBox check => JsonValue.Create(check.IsChecked == true),
                TextBox text => JsonValue.Create(text.Text),
                ComboBox list => JsonValue.Create(Id(list)),
                _ => null
            };
        return values;
    }

    private async void SaveTaskClick(object sender, RoutedEventArgs e)
    {
        var request = TaskRequest("save-task");
        request["values"] = Values();
        request["track_count"] = trackCount;
        savingSettings = true;
        Inputs.IsEnabled = false;
        RefreshOptions();
        try
        {
            await new PipelineBridge(root, python).Read(request, message =>
            {
                if (message.Str("kind") == "error")
                    throw new IOException(message.Str("value"));
                hasTaskSettings = true;
                RunStatus.Text = $"已保存任务配置：{message.Str("path")}";
            });
        }
        catch (Exception error)
        {
            RunStatus.Text = $"保存任务配置失败：{error.Message}";
        }
        finally
        {
            savingSettings = false;
            Inputs.IsEnabled = true;
            RefreshOptions();
        }
    }

    private async void StartClick(object sender, RoutedEventArgs e)
    {
        var request = TaskRequest("run");
        request["values"] = Values();
        request["track_count"] = trackCount;
        process = new PipelineBridge(root, python);
        stopping = false;
        finalStatus = "";
        active.Clear();
        Log.Clear();
        elapsed.Restart();
        pulse.Start();
        Inputs.IsEnabled = Start.IsEnabled = SaveTask.IsEnabled = false;
        Stop.IsEnabled = true;
        RunStatus.Text = "运行中…";
        try
        {
            await process.Read(request, Receive);
        }
        catch (Exception error)
        {
            finalStatus = $"执行失败：{error.Message}";
            pendingLog.AppendLine(finalStatus);
        }
        finally
        {
            RunStatus.Text = finalStatus.Length > 0 ? finalStatus : "执行已结束。";
            FlushLog();
            pulse.Stop();
            process = null;
            Inputs.IsEnabled = true;
            Stop.IsEnabled = false;
            RefreshOptions();
        }
    }

    private void Receive(JsonObject message)
    {
        switch (message.Str("kind"))
        {
            case "log":
                pendingLog.Append(message.Str("text"));
                break;
            case "phase":
                int phase = (int)message.Num("phase");
                var row = stages[phase - 1];
                row.Status.Text = message.Str("text");
                row.Status.ToolTip = row.Status.Text;
                row.Bar.IsIndeterminate = message.Flag("indeterminate");
                row.Bar.Value = message.Num("value");
                if (row.Bar.IsIndeterminate || row.Bar.Value is > 0 and < 100)
                    active.Add(phase);
                else if (row.Status.Text.StartsWith("完成") || row.Status.Text is "失败" or "中断" or "已停止")
                    active.Remove(phase);
                break;
            case "status":
                finalStatus = message.Str("text");
                break;
            case "done":
                ResultDirectory = message.Str("result");
                ResultVideo = message.Str("video");
                break;
            case "error":
                finalStatus = $"执行失败：{message.Str("value")}";
                pendingLog.AppendLine(finalStatus);
                break;
        }
    }

    private void FlushLog()
    {
        if (pendingLog.Length == 0)
            return;
        bool follow = Log.VerticalOffset + 20 >= Log.ExtentHeight - Log.ViewportHeight;
        Log.AppendText(pendingLog.ToString());
        pendingLog.Clear();
        if (follow)
            Log.ScrollToEnd();
    }

    private async void StopClick(object sender, RoutedEventArgs e)
    {
        if (process == null)
            return;
        stopping = true;
        Stop.IsEnabled = false;
        RunStatus.Text = "正在停止…";
        try { await process.Stop(); }
        catch (IOException error) { pendingLog.AppendLine($"停止失败：{error.Message}"); }
    }
}

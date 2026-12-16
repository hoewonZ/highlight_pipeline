using System.ComponentModel;
using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;
using Microsoft.Win32;

namespace WindowsTimeline;

public partial class TimelineWindow : Window
{
    private readonly string root;
    private readonly string python;
    private readonly bool fromWorkbench;
    private readonly string? audioRoleVideo;
    private readonly int? gameAudioTrack;
    private readonly int? voiceAudioTrack;
    private readonly DispatcherTimer timer = new() { Interval = TimeSpan.FromMilliseconds(40) };
    private readonly LinkedList<(string Key, JsonObject Snapshot)> history = new();
    private readonly Dictionary<string, LinkedList<JsonObject>> previewHistory = new();
    private readonly HashSet<string> selectedPreviewClips = [];
    private readonly HashSet<string> dirty = [];
    private ProjectSession? session;
    private string? result;
    private string? videoPath;
    internal event Action<string, string?>? ProjectOpened;
    private JsonObject sceneState = new();
    private JsonObject savedScenes = new();
    private JsonObject speechState = new();
    private JsonObject savedSpeech = new();
    private JsonObject previews = new();
    private JsonObject savedPreviews = new();
    private JsonObject zones = new();
    private JsonObject events = new();
    private bool busy;
    private bool updating;
    private List<TimelineRow> allRows = [];
    private double sourceDuration = 1;
    private string emotionFilter = "";
    private string speakerFilter = "";
    private string dialogueStateFilter = "";
    private double minimumVolume = -120;
    private HashSet<TrackCategory>? categorySelection;
    private string? displayedRowsView;
    private string? lastOpenedTrack;
    private string ViewKey => (Track.SelectedItem as TimelineView)?.Key ?? "all";
    private JsonObject Scenes => (JsonObject)sceneState["document"]!;
    private JsonObject Speech => (JsonObject)speechState["document"]!;
    private JsonObject? CurrentPreview => previews.Objects("tracks").FirstOrDefault(t => t.Str("id") == ViewKey);

    public TimelineWindow(string root, string python, string? initialResult, string? initialVideo,
        int? gameAudioTrack = null, int? voiceAudioTrack = null, bool fromWorkbench = false)
    {
        this.root = root;
        this.python = python;
        this.fromWorkbench = fromWorkbench;
        audioRoleVideo = initialVideo;
        this.gameAudioTrack = gameAudioTrack;
        this.voiceAudioTrack = voiceAudioTrack;
        InitializeComponent();
        UpdateProjectChrome();
        ScoreChart.Seek += time => LocateScore(time);
        Chart.ViewportChanged += SyncTimelineScrollbar;
        Chart.Seek += SeekChart;
        Chart.ActivateClip += ActivateTimelineClip;
        Chart.SelectRegion += (rows, additive, point) =>
        {
            ApplyTimelineSelection(rows, additive);
            SetFitAnchor(point);
        };
        Chart.ToggleRow += (row, point) =>
        {
            var changed = Rows.SelectedItems.OfType<TimelineRow>().Where(item => item != row).ToList();
            if (!Rows.SelectedItems.Contains(row))
                changed.Add(row);
            ApplyTimelineSelection(changed, false);
            SetFitAnchor(point);
        };
        Chart.FitAnchorChanged += SetFitAnchor;
        Chart.MoveEdge += ResizeClip;
        Chart.MoveDialogue += ShiftPreviewDialogue;
        Chart.DialogueMoveLimits = DialogueMoveLimits;
        Chart.TrimLimits = (row, left) =>
        {
            double edge = left ? row.Start : row.End;
            if (busy)
                return (edge, edge);
            if (playing)
                Pause();
            return TrimLimits(row, left);
        };
        Chart.OffsetDrag += AdjustWaveformOffset;
        Chart.DropClip += row =>
        {
            if (!busy && CurrentPreview is { } target)
                AddToPreview([row], target: target);
        };
        Chart.ContextClip += OpenTimelineContext;
        Chart.EditDialogueText += EditTimelineDialogueText;
        Chart.EditOffsetPoint += OpenOffsetEditor;
        Chart.VerticalPan += offset => TimelineScroll.ScrollToVerticalOffset(Math.Clamp(offset, 0, TimelineScroll.ScrollableHeight));
        Chart.LanePlaybackRequested += PlayLane;
        SourceInitialized += (_, _) => AttachTimelineMouseHook();
        Video.BufferingStarted += (_, _) => { buffering = true; SyncAudio(false); };
        Video.BufferingEnded += (_, _) => { buffering = false; SyncAudio(true); };
        timer.Tick += PlaybackTick;
        timer.Start();
        Loaded += async (_, _) =>
        {
            if (initialResult != null)
                await Run(() => LoadProject(initialResult, initialVideo));
            else if (fromWorkbench)
                Status.Text = "点击「执行…」选择视频并开始分析。";
        };
        Closing += OnClosing;
        Activated += async (_, _) => await RefreshSavedDialogueOnFocus();
        Closed += (_, _) =>
        {
            timer.Stop();
            CloseAlternateAudio();
            session?.Dispose();
            session = null;
        };
        PreviewKeyDown += OnKey;
        DragOver += (_, e) =>
        {
            e.Effects = e.Data.GetDataPresent(DataFormats.FileDrop) ? DragDropEffects.Copy : DragDropEffects.None;
            e.Handled = true;
        };
        Drop += async (_, e) =>
        {
            if (e.Data.GetData(DataFormats.FileDrop) is not string[] { Length: > 0 } paths || !CanDiscard())
                return;
            if (Directory.Exists(paths[0]))
                await Run(() => LoadProject(paths[0], paths.Skip(1).FirstOrDefault(File.Exists)));
            else
                await Run(() => LoadProject(result ?? FindResultForVideo(paths[0]), paths[0]));
        };
    }

    private async Task Run(Func<Task> action)
    {
        if (busy)
            return;
        busy = true;
        try { await action(); }
        catch (Exception ex) { Status.Text = ex.Message; }
        finally { busy = false; }
    }

    private bool CanDiscard()
    {
        // Undo and edit-then-revert paths can leave a stale dirty marker. Decide
        // from the actual in-memory documents and their last-saved snapshots.
        SetDirtyState("scenes", !JsonNode.DeepEquals(Scenes, savedScenes));
        SetDirtyState("voice", !JsonNode.DeepEquals(Speech, savedSpeech));
        SetDirtyState("previews", !JsonNode.DeepEquals(previews, savedPreviews));
        return dirty.Count == 0 || MessageBox.Show(this,
            "当前有未保存的修改。放弃修改并继续？", Title, MessageBoxButton.YesNo, MessageBoxImage.Warning) == MessageBoxResult.Yes;
    }

    private void SetDirtyState(string key, bool modified)
    {
        if (modified)
            dirty.Add(key);
        else
            dirty.Remove(key);
    }

    private async void OpenPipeline(object sender, RoutedEventArgs e)
    {
        if (busy)
            return;
        if (playing)
            Pause();
        var panel = new PipelineWindow(root, python, videoPath, result) { Owner = this };
        panel.ShowDialog();
        if (panel.ResultDirectory is { } folder && CanDiscard())
            await Run(() => LoadProject(folder, panel.ResultVideo));
    }

    private void OpenMkvMerge(object sender, RoutedEventArgs e)
    {
        if (!busy)
            new MkvMergeWindow(root, python) { Owner = this }.ShowDialog();
    }

    private void OnClosing(object? sender, CancelEventArgs e)
    {
        e.Cancel = busy || !CanDiscard();
    }

    private async void OpenProject(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFolderDialog { Title = "选择工作目录或 result 目录", InitialDirectory = result ?? root };
        if (!busy && dialog.ShowDialog(this) == true && CanDiscard())
            await Run(() => LoadProject(dialog.FolderName, null));
    }

    private async void OpenVideo(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog
        {
            Title = "选择视频",
            Filter = "视频|*.mp4;*.mkv;*.mov;*.avi;*.wmv;*.webm;*.m4v|所有文件|*.*"
        };
        if (!busy && dialog.ShowDialog(this) == true && CanDiscard())
            await Run(() => LoadProject(result ?? FindResultForVideo(dialog.FileName), dialog.FileName));
    }

    private static string FindResultForVideo(string path) =>
        Path.Combine(Path.GetDirectoryName(path)!, Path.GetFileNameWithoutExtension(path), "result");

    private async void Reload(object sender, RoutedEventArgs e)
    {
        if (result != null && CanDiscard())
            await Run(() => LoadProject(result, videoPath));
    }

    private async Task LoadProject(string folder, string? video)
    {
        string target = Path.GetFullPath(folder);
        if (!Path.GetFileName(target.TrimEnd(Path.DirectorySeparatorChar)).Equals("result", StringComparison.OrdinalIgnoreCase)
            && !File.Exists(Path.Combine(target, "scenes.json"))
            && !File.Exists(Path.Combine(target, "speech.json"))
            && !File.Exists(Path.Combine(target, "game_sound.json")))
            target = Path.Combine(target, "result");

        if (string.IsNullOrEmpty(video))
        {
            string previewPath = Path.Combine(Path.GetDirectoryName(target)!, "preview_tracks.json");
            string stored = File.Exists(previewPath) ? JsonNode.Parse(await File.ReadAllTextAsync(previewPath)).Str("video") : "";
            if (stored != "")
                video = stored;
            else
            {
                string work = Path.GetDirectoryName(target)!;
                string settingsPath = Path.Combine(work, "task_settings.json");
                if (!File.Exists(settingsPath))
                    settingsPath = Path.Combine(work, "phase3_settings.json");
                if (File.Exists(settingsPath))
                    video = JsonNode.Parse(await File.ReadAllTextAsync(settingsPath)).Str("video");
                if (string.IsNullOrEmpty(video) && Directory.Exists(work))
                    video = Directory.EnumerateFiles(work).FirstOrDefault(path =>
                        new[] { ".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".wmv" }.Contains(Path.GetExtension(path).ToLowerInvariant()));
            }
        }
        Status.Text = "正在读取项目…";
        var next = await ProjectSession.Open(root, python, target, video);
        JsonObject[] loaded;
        try
        {
            var soundPath = Path.Combine(target, "game_sound.json");
            Task<JsonObject> sound = File.Exists(soundPath) ? next.Read("data/game_sound.json") : Task.FromResult(new JsonObject());
            loaded = await Task.WhenAll(next.Read("scene-document"), next.Read("speech-document"),
                next.Read("preview-tracks"), next.Read("event-catalog", "events"), sound);
        }
        catch
        {
            next.Dispose();
            throw;
        }

        ResetMedia();
        session?.Dispose();
        session = next;
        ResetExpressions();
        globalPlayers = new JsonObject();
        selectedPlayerProfile = "";
        globalPlayerIds.Clear();
        result = target;
        videoPath = video;
        (sceneState, speechState, previews, events, zones) = (loaded[0], loaded[1], loaded[2], loaded[3], loaded[4]);
        selectedPreviewClips.Clear();
        foreach (var track in previews.Objects("tracks"))
            foreach (var clip in track.Objects("clips").Where(clip => clip.Flag("selected")))
                selectedPreviewClips.Add(PreviewSelectionKey(track.Str("id"), clip.Str("src")));
        savedPreviews = (JsonObject)previews.DeepClone();
        savedScenes = (JsonObject)Scenes.DeepClone();
        savedSpeech = (JsonObject)Speech.DeepClone();
        sourceDuration = Math.Max(Scenes["stats"].Num("duration_sec"),
            SourceRows().Select(row => row.End).DefaultIfEmpty(1).Max());
        dirty.Clear();
        history.Clear();
        previewHistory.Clear();
        Chart.CancelSplit();
        categorySelection = null;
        Chart.ClearRange();
        lastOpenedTrack = null;
        RefreshViews("all");
        UpdatePosition();
        ProjectLabel.Text = target;
        VideoPathLabel.Text = string.IsNullOrWhiteSpace(video) ? "选择视频…" : video;
        Chart.Waveform([], []);
        Chart.ResetProjectLanes();
        if (!string.IsNullOrEmpty(video) && File.Exists(video))
        {
            Video.Source = new Uri(Path.GetFullPath(video));
            Video.Play();
            Video.Pause();
        }
        Status.Text = "已加载项目";
        ProjectOpened?.Invoke(target, video);
        _ = ReadAudioChoices(next);
        await ReadGlobalPlayerSettings(next);
    }

    private void RefreshViews(string preferred)
    {
        if (preferred != ViewKey)
        {
            categorySelection = null;
            Chart.ClearRange();
            Chart.CancelSplit();
        }
        var views = new List<TimelineView>
        {
            new("all", "原始轨道"), new("scenes", "原始场景"), new("voice", "识别对白"),
            new("zones", "场景音"), new("events", "事件")
        };
        views.AddRange(previews.Objects("tracks").Select(t => new TimelineView(t.Str("id"), t.Str("name"))));
        updating = true;
        Track.ItemsSource = views;
        Track.SelectedItem = views.FirstOrDefault(view => view.Key == preferred) ?? views[0];
        updating = false;
        ShowTrack();
    }

    private void ShowTrack()
    {
        bool switched = lastOpenedTrack != ViewKey;
        bool restoreCompact = Compact.IsChecked == true && HasPreviewScenes();
        lastOpenedTrack = ViewKey;
        if (switched)
        {
            updatingDialoguePane = true;
            updating = true;
            bool preview = CurrentPreview != null;
            if (preview)
                PreviewDialogues.IsChecked = true;
            else
                SourceDialogues.IsChecked = true;
            DialogueSearch.Clear();
            DialogueVolume.Value = -120;
            Compact.IsChecked = restoreCompact;
            updating = false;
            updatingDialoguePane = false;
        }
        RefreshRows();
        if (switched)
        {
            TimelineScroll.ScrollToTop();
            if (queue.Length > 0)
                StopPlayback(this, new RoutedEventArgs());
            if (restoreCompact)
            {
                if (playing)
                    Pause();
                Chart.Fit();
                SeekTo(Chart.CompactSourceTime(cursor));
            }
            if (CurrentPreview is { } track)
                ShowPreviewSummary(track);
        }
    }

    private bool HasPreviewScenes() => CurrentPreview.Objects("clips").Any(clip =>
        clip.Str("track") == "scenes" && clip.Num("end") > clip.Num("start"));

    private IEnumerable<TimelineRow> SourceRows()
    {
        foreach (var scene in Scenes.Objects("scenes"))
        {
            string category = scene.Str("category", "unknown");
            yield return new TimelineRow("sc" + scene.Str("idx"), "scenes", category,
                $"#{scene.Str("idx")} · {scene.Str("subtype", category)} {scene.Str("reason")}", scene);
        }
        int index = 0;
        var players = Speech.Objects("players").GroupBy(player => player.Str("id"))
            .ToDictionary(group => group.Key, group => group.First());
        bool grouped = Speech["player_voice"].Num("count") > 0;
        foreach (var line in Speech.Objects("speech"))
        {
            var player = players.GetValueOrDefault(line.Str("player_id"));
            string speaker = line.Str("speaker", "other");
            yield return new TimelineRow("sp" + index++, "voice", speaker, line.Str("text"), line,
                playerName: player.Str("name"), playerColor: player.Str("color"),
                sourceCanAssign: !grouped || speaker is "player" or "player_unknown" || TimelineRow.IsVoiceGroup(speaker));
        }
        index = 0;
        foreach (var sound in zones.Objects("zones"))
            yield return new TimelineRow("zn" + index++, "zones", sound.Str("type", "unknown"), sound.Str("ast_raw", sound.Str("type")), sound);
        foreach (var item in events.Objects("events"))
            yield return new TimelineRow("ev:" + item.Str("id"), "events", item.Str("type", item.Str("category", "unknown")),
                item.Str("title", item.Str("label", item.Str("subtype"))), item);
    }

    private static List<TimelineRow> OrderedScenes(IEnumerable<TimelineRow> clips, JsonObject? preview)
    {
        var source = clips.Where(row => row.Kind == "scenes").OrderBy(row => row.Start).ToList();
        if (preview?["play_order"] is JsonArray playOrder)
        {
            var rank = playOrder.Select((item, index) => (Id: item?.ToString() ?? "", index))
                .GroupBy(item => item.Id).ToDictionary(group => group.Key, group => group.First().index);
            source = source.OrderBy(row => rank.GetValueOrDefault(row.Id, int.MaxValue)).ToList();
        }
        return source;
    }

    private static List<PicturePart> Picture(IEnumerable<TimelineRow> clips, JsonObject? preview)
    {
        var parts = new List<PicturePart>();
        double offset = 0;
        foreach (var row in OrderedScenes(clips, preview))
        {
            if (parts.LastOrDefault() is { } last && row.Start >= last.Start && row.Start <= last.SourceEnd)
            {
                parts[^1] = last with { SourceEnd = Math.Max(last.SourceEnd, row.End) };
                offset = parts[^1].End;
            }
            else
            {
                parts.Add(new PicturePart(row.Start, row.End, offset));
                offset += row.End - row.Start;
            }
        }
        return parts;
    }

    private void RefreshRows()
    {
        if (session == null)
            return;
        var viewport = displayedRowsView == ViewKey ? FindGridScrollViewer(Rows) : null;
        double vertical = viewport?.VerticalOffset ?? 0, horizontal = viewport?.HorizontalOffset ?? 0;
        displayedRowsView = ViewKey;
        var preview = CurrentPreview;
        if (lineStyleRow is { } styled && !ReferenceEquals(PreviewDialogueTrack(styled), lineStyleTrack))
            CloseLineStyle();
        var source = preview == null || ShowSource.IsChecked == true || ShowEventScores.IsChecked == true
            ? SourceRows().Where(row => preview == null
                ? ViewKey == "all" || row.Kind == ViewKey || ShowEventScores.IsChecked == true && row.Kind == "events"
                : ShowSource.IsChecked == true || row.Kind == "events" && row.Score is >= 0) : [];
        var clips = preview.Objects("clips").Select(c => new TimelineRow(c.Str("src"), c.Str("track"), c.Str("sub"), c.Str("label"), c, true));
        allRows = source.Concat(clips)
            .Where(row => row.Start >= 0 && (row.End > row.Start || row.Kind == "events" && row.End == row.Start))
            .OrderBy(row => row.Start).ThenBy(row => row.End).ToList();
        QuickDialogueColumn.Visibility = allRows.Any(row => row.IsDialogue) ? Visibility.Visible : Visibility.Collapsed;

        var previous = Category.SelectedItem as TrackCategory;
        var categories = TrackCategories().Prepend(new TrackCategory("", "")).ToArray();
        updating = true;
        Category.ItemsSource = categories;
        Category.SelectedItem = categories.Contains(previous) ? previous : categories[0];
        updating = false;
        ApplyFilter();
        SetSubtitleCues(preview);
        if (viewport != null)
        {
            var items = Rows.ItemsSource;
            Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
            {
                if (ReferenceEquals(items, Rows.ItemsSource))
                {
                    viewport.ScrollToVerticalOffset(vertical);
                    viewport.ScrollToHorizontalOffset(horizontal);
                }
            }));
        }
    }

    private static ScrollViewer? FindGridScrollViewer(DependencyObject root)
    {
        for (int i = 0; i < System.Windows.Media.VisualTreeHelper.GetChildrenCount(root); i++)
        {
            var child = System.Windows.Media.VisualTreeHelper.GetChild(root, i);
            if (child is ScrollViewer scroll)
                return scroll;
            if (FindGridScrollViewer(child) is { } nested)
                return nested;
        }
        return null;
    }

    private void ApplyFilter()
    {
        if (updating || session == null)
            return;
        var selection = Category.SelectedItem as TrackCategory;
        string query = Search.Text.Trim();
        var filterHidden = (CurrentPreview?["hidden"] as JsonArray ?? []).Select(value => value?.ToString()).ToHashSet();
        var filtered = allRows.Where(row =>
            (selection is null or { Kind.Length: 0 } || selection == row.FilterCategory) &&
            (categorySelection == null || categorySelection.Contains(row.FilterCategory)) &&
            (!row.IsPreview || !filterHidden.Contains(row.Kind + ":" + row.Category)) &&
            (row.Label.Contains(query, StringComparison.OrdinalIgnoreCase) ||
             row.Details.Contains(query, StringComparison.OrdinalIgnoreCase) ||
             row.CategoryLabel.Contains(query, StringComparison.OrdinalIgnoreCase) ||
             row.Category.Contains(query, StringComparison.OrdinalIgnoreCase))).ToArray();
        updating = true;
        try
        {
            Rows.ItemsSource = filtered;
            foreach (var row in filtered.Where(r => r.IsPreview && IsPreviewClipSelected(r)))
                Rows.SelectedItems.Add(row);
        }
        finally
        {
            updating = false;
        }
        var activePreview = CurrentPreview;
        RefreshDialogueCards();
        RefreshLibrary();
        RefreshScores();
        compactPicture = Compact.IsChecked == true && activePreview != null
            ? Picture(allRows.Where(row => row.IsPreview), activePreview) : [];
        if (Compact.IsChecked == true && compactPicture.Count == 0 && activePreview != null)
        {
            updating = true;
            Compact.IsChecked = false;
            updating = false;
        }
        Chart.Display(filtered, Duration, compactPicture,
            activePreview != null && ShowSource.IsChecked == true,
            activePreview != null && HasSync ? AudioWindows(0, Duration).ToArray() : [], activePreview != null);
        Chart.Select(Rows.SelectedItems.OfType<TimelineRow>());
        RefreshCompactPlayback();
        UpdatePosition();
        UpdateSelectionControls();
        Chart.SetOffsetMarkers(previews.Objects("audio_sync_points").Select(item => (long)item.Num("time_ms")).ToArray());
        PlaceFitButton();
        if (dirty.Contains("scenes") && JsonNode.DeepEquals(Scenes, savedScenes))
            dirty.Remove("scenes");
        SaveSceneButton.IsEnabled = dirty.Contains("scenes");
        UndoSceneButton.IsEnabled = history.Any(entry => entry.Key == "scenes");
        SaveDialogueButton.IsEnabled = dirty.Contains("voice");
    }

    private void ChangeView(object sender, SelectionChangedEventArgs e)
    {
        if (updating || session == null)
            return;
        emotionFilter = speakerFilter = dialogueStateFilter = "";
        minimumVolume = -120;
        categorySelection = null;
        Chart.ClearRange();
        Chart.CancelSplit();
        Search.Clear();
        ShowTrack();
    }

    private void ChangeFilter(object sender, TextChangedEventArgs e) => ApplyFilter();
    private void ChangeCategory(object sender, SelectionChangedEventArgs e)
    {
        if (updating)
            return;
        categorySelection = null;
        ApplyFilter();
        if (queue.Length > 0)
            StopPlayback(sender, e);
        TimelineScroll.ScrollToTop();
    }
    private void ChangeCompact(object sender, RoutedEventArgs e)
    {
        if (updating || session == null)
            return;
        if (Compact.IsChecked == true && !HasPreviewScenes())
        {
            updating = true;
            Compact.IsChecked = false;
            updating = false;
            Status.Text = "请先打开含有场景的预览轨，再开启紧凑模式";
            return;
        }
        if (queue.Length > 0)
            StopPlayback(sender, e);
        else if (playing)
            Pause();
        Chart.CancelSplit();
        Chart.ClearRange();
        ApplyFilter();
        Chart.Fit();
        if (Compact.IsChecked == true)
            SeekTo(Chart.CompactSourceTime(cursor));
    }
    private void ChangeSourceOverlay(object sender, RoutedEventArgs e)
    {
        RefreshRows();
        TimelineScroll?.ScrollToTop();
    }

    private void LocateScore(double time)
    {
        if (Compact.IsChecked == true && CurrentPreview is { } preview &&
            !Picture(allRows.Where(row => row.IsPreview), preview).Any(part => time >= part.Start && time < part.SourceEnd))
            Compact.IsChecked = false;
        SeekTo(time);
        Chart.LocateTime(time);
    }
    private void FitTimeline(object sender, RoutedEventArgs e) => Chart.Fit();
    private void FocusPreview(object sender, RoutedEventArgs e)
    {
        if (CurrentPreview is not { } preview)
        {
            Status.Text = "请先选择预览轨";
            return;
        }
        var clips = allRows.Where(row => row.IsPreview).ToArray();
        if (clips.Length == 0)
            return;
        var pictures = Compact.IsChecked == true ? Picture(clips, preview) : [];
        if (pictures.Count > 0)
        {
            Chart.Fit();
            Chart.Zoom(Math.Min(1, 90 / pictures[^1].End), 0);
        }
        else
        {
            double start = clips.Min(row => row.Start);
            Chart.Fit(start, Math.Min(clips.Max(row => row.End), start + 90));
        }
    }
    private void FitSelection(object sender, RoutedEventArgs e)
    {
        if (Chart.FitCurrentSelection())
            ClearSelection(sender, e);
    }

    private void ClearSelection(object sender, RoutedEventArgs e)
    {
        Chart.ClearRange();
        ApplyTimelineSelection([], false);
    }

    private TrackCategory[] TrackCategories() => allRows.Select(row => row.FilterCategory)
        .Distinct().OrderBy(category => category.Label, StringComparer.CurrentCulture).ToArray();

    private void ChooseCategories(object sender, RoutedEventArgs e)
    {
        var categories = TrackCategories();
        if (categories.Length == 0)
            return;
        var list = new ListBox { ItemsSource = categories, DisplayMemberPath = nameof(TrackCategory.Label),
            SelectionMode = SelectionMode.Multiple, MinHeight = 120 };
        foreach (var category in categories.Where(category => categorySelection?.Contains(category) ?? true))
            list.SelectedItems.Add(category);
        var window = new Window
        {
            Owner = this, Title = "筛选轨道分类", Width = 390, Height = 440,
            WindowStartupLocation = WindowStartupLocation.CenterOwner, ShowInTaskbar = false
        };
        var panel = new DockPanel { Margin = new Thickness(12) };
        var buttons = new StackPanel { Orientation = Orientation.Horizontal };
        DockPanel.SetDock(buttons, Dock.Bottom);
        var apply = new Button { Content = "应用", IsDefault = true };
        apply.Click += (_, _) => window.DialogResult = true;
        var all = new Button { Content = "全选" };
        all.Click += (_, _) => list.SelectAll();
        var none = new Button { Content = "清空" };
        none.Click += (_, _) => list.UnselectAll();
        foreach (var item in new[] { apply, all, none })
            buttons.Children.Add(item);
        panel.Children.Add(buttons);
        panel.Children.Add(list);
        window.Content = panel;
        if (window.ShowDialog() != true)
            return;
        updating = true;
        Category.SelectedIndex = 0;
        categorySelection = list.SelectedItems.Count == categories.Length ? null : list.SelectedItems.Cast<TrackCategory>().ToHashSet();
        updating = false;
        if (categorySelection != null)
            Chart.ExpandCategoryGroups(categorySelection.Select(category => category.Kind));
        ApplyFilter();
    }
    private void ZoomIn(object sender, RoutedEventArgs e) => Chart.Zoom(.6);
    private void ZoomOut(object sender, RoutedEventArgs e) => Chart.Zoom(1.67);

    private void SelectRows(TimelineRow[] rows)
        => ApplyTimelineSelection(rows, Keyboard.Modifiers.HasFlag(ModifierKeys.Control));

    private void ApplyTimelineSelection(IEnumerable<TimelineRow> requested, bool additive)
    {
        if (busy)
            return;
        var rows = requested.ToArray();
        var previous = Rows.SelectedItems.OfType<TimelineRow>().ToArray();
        updating = true;
        try
        {
            if (!additive)
                Rows.SelectedItems.Clear();
            foreach (var row in rows.Where(Rows.Items.Contains))
                if (!Rows.SelectedItems.Contains(row))
                    Rows.SelectedItems.Add(row);
        }
        finally
        {
            updating = false;
        }
        StorePreviewSelection((additive ? previous : allRows.Where(row => row.IsPreview && IsPreviewClipSelected(row)))
            .Concat(previous).Concat(rows));
        Chart.Select(Rows.SelectedItems.OfType<TimelineRow>());
        UpdateSelectionControls();
        if (rows.FirstOrDefault() is { } first && Rows.Items.Contains(first))
            Rows.ScrollIntoView(first);
    }

    private static string PreviewSelectionKey(string trackId, string clipId) => $"{trackId}\0{clipId}";

    private bool IsPreviewClipSelected(TimelineRow row) =>
        CurrentPreview is { } track && selectedPreviewClips.Contains(PreviewSelectionKey(track.Str("id"), row.Id));

    private void SeekChart(double time, TimelineRow? row)
    {
        if (activeLane != null || compactPlaybackRanges != null)
        {
            int index = Array.FindIndex(queue, range => range.Start <= time && time < range.End);
            if (index >= 0)
            {
                queueIndex = index;
                PositionMedia(time);
                return;
            }
        }
        SeekTo(time);
    }

    private void ActivateTimelineClip(TimelineRow row)
    {
        if (busy)
            return;
        Chart.FocusClip(row);
        ApplyTimelineSelection([row], false);
        SetFitAnchor(null);
    }

    private void LocateRow(object sender, MouseButtonEventArgs e)
    {
        if (Rows.SelectedItem is TimelineRow row &&
            !(Rows.CurrentColumn == DialogueTextColumn && row is { IsPreview: true, IsDialogue: true }))
            SeekTo(PlaybackRanges(row).FirstOrDefault((row.Start, row.End)).Start);
    }

    private void RowSelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (updating)
            return;
        Chart.Select(Rows.SelectedItems.OfType<TimelineRow>());
        UpdateSelectionControls();
        StorePreviewSelection(e.RemovedItems.OfType<TimelineRow>().Concat(e.AddedItems.OfType<TimelineRow>()));
        if (Mouse.LeftButton == MouseButtonState.Pressed && Chart.SelectionBounds() != null)
            SetFitAnchor(Mouse.GetPosition(Chart));
        if (Rows.SelectedItem is TimelineRow row)
        {
            string detail = row.Data.Str("tip", row.Label);
            int extra = Rows.SelectedItems.Count - 1;
            Status.Text = extra > 0 ? $"已选 {extra + 1} 个片段" : detail.Split('\n')[0];
        }
    }

    private void OnKey(object sender, KeyEventArgs e)
    {
        if (Keyboard.FocusedElement is TextBox { Tag: TimelineRow } && e.Key is Key.Enter or Key.Escape)
            return;
        if (e.Key == Key.S && Keyboard.Modifiers.HasFlag(ModifierKeys.Control))
            SaveCurrent(sender, e);
        else if (e.Key == Key.Z && Keyboard.Modifiers.HasFlag(ModifierKeys.Control) && Keyboard.FocusedElement is not TextBox)
            Undo(sender, e);
        // A focused button otherwise consumes Space to invoke itself again. Keep
        // the timeline playback shortcut available after clicking Save.
        else if (e.Key == Key.Space && Keyboard.FocusedElement is not (TextBox or ComboBoxItem))
            TogglePlayback(sender, e);
        else if (e.Key == Key.Escape && LineStylePanel.IsKeyboardFocusWithin)
            CloseLineStyle();
        else if (e.Key == Key.Escape && Chart.CancelClipEdit())
            e.Handled = true;
        else if (e.Key == Key.Escape && Chart.Splitting)
            Chart.CancelSplit();
        else if (Chart.Splitting && e.Key == Key.Enter)
            Chart.ConfirmSplit();
        else if (Chart.Splitting && e.Key is Key.Left or Key.Right)
            Chart.NudgeSplit((e.Key == Key.Left ? -1 : 1) * (Keyboard.Modifiers.HasFlag(ModifierKeys.Shift) ? 10 : 1));
        else if (e.Key == Key.Escape && fullscreen)
            ToggleFullscreen(sender, e);
        else
            return;
        e.Handled = true;
    }
}

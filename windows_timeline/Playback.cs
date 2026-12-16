using System.Globalization;
using System.Diagnostics;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace WindowsTimeline;

public partial class TimelineWindow
{
    private MediaPlayer altAudio = new();
    private long audioRequest;
    private bool audioReady;
    private bool altRunning;
    private bool mediaReady;
    private bool playing;
    private bool buffering;
    private bool fullscreen;
    private bool updatingVideoSeek;
    private bool mutedByUser;
    private double audibleVolume = .65;
    private long lastPlaybackTick;
    private WindowState previousWindowState;
    private double cursor;
    private double playbackStart;
    private double rate = 1;
    private (double Start, double End)[] queue = [];
    private IReadOnlyList<PicturePart> compactPicture = [];
    private Func<IEnumerable<(double Start, double End)>>? compactPlaybackRanges;
    private JsonObject? compactPlaybackTrack;
    private TimelineSurface.LaneKey? activeLane;
    private bool playbackAnchored;
    private int queueIndex;
    private bool originalAudition;
    private (long Time, long Delta)? auditionOffset;
    private double lastAppliedOffset = double.NaN;
    private double waveReference;
    private double Duration => mediaReady && Video.NaturalDuration.HasTimeSpan
        ? Video.NaturalDuration.TimeSpan.TotalSeconds
        : Math.Max(1, sourceDuration);

    private void ResetMedia()
    {
        CloseOffsetEditor();
        auditionOffset = null;
        playing = mediaReady = originalAudition = buffering = false;
        cursor = playbackStart = 0;
        queue = [];
        compactPicture = [];
        activeLane = null;
        playbackAnchored = false;
        CloseAlternateAudio();
        Audio.ItemsSource = null;
        Video.Close();
        Video.Source = null;
        Video.Volume = Volume.Value;
        ApplyMute();
        VideoPlaceholder.Visibility = Visibility.Visible;
        UpdatePlayButton();
        UpdatePosition();
    }

    private void VideoOpened(object sender, RoutedEventArgs e)
    {
        mediaReady = true;
        VideoPlaceholder.Visibility = Visibility.Collapsed;
        Video.SpeedRatio = rate;
        UpdateStageSize();
        ResizeOverlay(sender, e);
        Video.Position = TimeSpan.FromSeconds(Math.Min(cursor, Duration));
        ApplyFilter();
        UpdatePosition();
    }

    private void VideoEnded(object sender, RoutedEventArgs e)
    {
        Pause();
        queue = [];
        cursor = Duration;
        UpdatePosition();
        UpdateSelectionControls();
    }

    private void VideoFailed(object sender, ExceptionRoutedEventArgs e)
    {
        Pause();
        mediaReady = false;
        VideoPlaceholder.Visibility = Visibility.Visible;
        Status.Text = "Windows 无法解码该视频。" + (e.ErrorException?.Message ?? "");
    }

    private void ChangeSpeed(object sender, SelectionChangedEventArgs e)
    {
        if (sender is not ComboBox { SelectedItem: ComboBoxItem item }
            || !double.TryParse(item.Tag?.ToString(), CultureInfo.InvariantCulture, out rate))
            return;
        if (Video != null)
            Video.SpeedRatio = rate;
        if (audioReady)
            altAudio.SpeedRatio = rate;
    }

    private void ChangeVolume(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (Video != null)
            Video.Volume = e.NewValue;
        altAudio.Volume = e.NewValue;
        if (e.NewValue > 0)
        {
            audibleVolume = e.NewValue;
            mutedByUser = false;
        }
        ApplyMute();
    }

    private void ToggleMute(object sender, RoutedEventArgs e)
    {
        if (Volume.Value == 0)
            Volume.Value = audibleVolume;
        else
            mutedByUser = !mutedByUser;
        ApplyMute();
    }

    private void ApplyMute()
    {
        if (Video != null)
            Video.IsMuted = mutedByUser || audioReady;
        altAudio.IsMuted = mutedByUser || !audioReady && altAudio.Source != null;
        if (MuteButton == null || MuteMark == null || SoundWaves == null)
            return;
        bool silent = mutedByUser || Volume.Value == 0;
        MuteButton.ToolTip = silent ? "取消静音" : "静音";
        MuteMark.Visibility = silent ? Visibility.Visible : Visibility.Collapsed;
        SoundWaves.Visibility = silent ? Visibility.Collapsed : Visibility.Visible;
    }

    private void VideoClick(object sender, MouseButtonEventArgs e)
    {
        if (e.ClickCount == 2)
            ToggleFullscreen(sender, e);
    }

    private void ToggleFullscreen(object sender, RoutedEventArgs e)
    {
        fullscreen = !fullscreen;
        var visibility = fullscreen ? Visibility.Collapsed : Visibility.Visible;
        foreach (var element in new FrameworkElement[] { PreviewLibrary, ListPanel, TimelineSplitter, TimelinePanel })
            element.Visibility = visibility;
        UpdateProjectChrome();
        Viewer.RowDefinitions[1].Height = new GridLength(fullscreen ? 0 : 9);
        Viewer.RowDefinitions[2].Height = fullscreen ? new GridLength(0) : new GridLength(1, GridUnitType.Star);
        if (fullscreen)
            PlayerHeight.Height = new GridLength(1, GridUnitType.Star);
        ApplyLayoutSizes();
        RefreshScores();
        if (fullscreen)
        {
            previousWindowState = WindowState;
            WindowStyle = WindowStyle.None;
            WindowState = WindowState.Maximized;
        }
        else
        {
            WindowStyle = WindowStyle.SingleBorderWindow;
            WindowState = previousWindowState;
        }
        FullscreenButton.ToolTip = fullscreen ? "退出全屏" : "全屏";
    }

    private async Task ReadAudioChoices(ProjectSession active)
    {
        try
        {
            var info = await active.Read("audio-info");
            if (session != active)
                return;
            var inputs = info.Objects("source_tracks").ToArray();
            var namedTracks = info.Flag("configured")
                ? info.Objects("tracks").Select(track => new AudioChoice(track.Str("index"), track.Str("label"))).ToList()
                : [];
            if (string.Equals(videoPath, audioRoleVideo, StringComparison.OrdinalIgnoreCase) &&
                gameAudioTrack is int game && voiceAudioTrack is int voice && game != voice &&
                game >= 0 && voice >= 0 && game < inputs.Length && voice < inputs.Length)
            {
                namedTracks.RemoveAll(choice => choice.Label is "游戏音" or "麦克风");
                namedTracks.InsertRange(0, [new AudioChoice(inputs[game].Str("index"), "游戏音"),
                    new AudioChoice(inputs[voice].Str("index"), "麦克风")]);
            }
            var sourceTracks = inputs.Select((track, index) =>
            {
                string label = track.Str("label");
                string source = $"源音轨 {index + 1}";
                return new AudioChoice(track.Str("index"), label == $"音轨 {index + 1}" || label.Length == 0
                    ? source : $"{source} · {label}");
            });
            Audio.ItemsSource = new[] { new AudioChoice("default", "原视频默认音轨") }.Concat(namedTracks).Concat(sourceTracks).ToArray();
            Audio.SelectedIndex = 0;
        }
        catch (Exception ex)
        {
            if (session == active)
                Status.Text = ex.Message;
        }
    }

    private string AudioKey => (Audio.SelectedItem as AudioChoice)?.Key ?? "default";
    private bool HasSync => previews.Objects("audio_sync_ranges").Any() || previews.Objects("audio_sync_points").Any();
    private async void ChangeAudio(object sender, SelectionChangedEventArgs e) => await ApplyAudio();

    private async Task ApplyAudio()
    {
        if (session == null || Audio.SelectedItem is not AudioChoice choice)
            return;
        CloseAlternateAudio();
        long request = audioRequest;
        var active = session;
        ApplyMute();
        if (choice.Key == "default" && !HasSync && offsetEditor?.IsOpen != true)
            return;
        try
        {
            Status.Text = "正在准备音轨…";
            var response = await active.Read("prepare-audio/" + choice.Key);
            if (request != audioRequest)
                return;
            if (response.Str("url") == "")
            {
                Status.Text = "没有可用的音轨";
                return;
            }
            altAudio = new MediaPlayer { Volume = Volume.Value, IsMuted = true };
            altAudio.MediaOpened += AlternateOpened;
            altAudio.MediaFailed += AlternateFailed;
            altAudio.Open(new Uri(active.Address, response.Str("url")));
        }
        catch (Exception ex)
        {
            if (request == audioRequest)
            {
                CloseAlternateAudio();
                ApplyMute();
                Status.Text = ex.Message;
            }
        }
    }

    private void CloseAlternateAudio()
    {
        audioRequest++;
        audioReady = altRunning = false;
        lastAppliedOffset = double.NaN;
        altAudio.MediaOpened -= AlternateOpened;
        altAudio.MediaFailed -= AlternateFailed;
        altAudio.Close();
    }

    private void AlternateOpened(object? sender, EventArgs e)
    {
        if (!ReferenceEquals(sender, altAudio) || altAudio.Source == null)
            return;
        // WPF can start a newly opened MediaPlayer when its speed is set before it is paused.
        altAudio.Pause();
        altAudio.SpeedRatio = rate;
        audioReady = true;
        SyncAudio(true);
        ApplyMute();
        Status.Text = (Audio.SelectedItem as AudioChoice)?.Label ?? "已加载音轨";
    }

    private void AlternateFailed(object? sender, ExceptionEventArgs e)
    {
        if (!ReferenceEquals(sender, altAudio) || altAudio.Source == null)
            return;
        CloseAlternateAudio();
        ApplyMute();
        Status.Text = e.ErrorException?.Message ?? "Windows 无法播放所选音轨";
    }

    private double AudioOffset(double pictureTime, (long Time, long Delta)? trial = null) =>
        (previews.Objects("audio_sync_ranges").FirstOrDefault(r =>
            pictureTime >= r.Num("start") && pictureTime < r.Num("end")).Num("offset_ms")
         + previews.Objects("audio_sync_points").TakeWhile(p => p.Num("time_ms") <= pictureTime * 1000)
             .Where(point => trial == null || point.Num("time_ms") != trial.Value.Time)
             .Sum(p => p.Num("delta_ms"))
         + (trial is { } edit && edit.Time <= pictureTime * 1000 ? edit.Delta : 0)) / 1000;

    private IEnumerable<(double Start, double End, double Offset)> AudioWindows(double start, double end) => AudioWindows(start, end, null);

    private IEnumerable<(double Start, double End, double Offset)> AudioWindows(double start, double end,
        (long Time, long Delta)? trial)
    {
        var boundaries = previews.Objects("audio_sync_ranges").SelectMany(range => new[] { range.Num("start"), range.Num("end") })
            .Concat(previews.Objects("audio_sync_points").Select(point => point.Num("time_ms") / 1000))
            .Concat(trial is { } edit ? [edit.Time / 1000d] : [])
            .Where(time => time > start && time < end).Append(start).Append(end).Distinct().Order().ToArray();
        return boundaries.Zip(boundaries.Skip(1)).Select(pair =>
            (pair.First, pair.Second, AudioOffset(pair.First + (pair.Second - pair.First) / 2, trial)));
    }

    private IEnumerable<(double Start, double End)> MapAudioRange(double start, double end)
    {
        foreach (var (left, right, offset) in AudioWindows(0, Duration))
        {
            double first = Math.Max(start + offset, left), last = Math.Min(end + offset, right);
            if (first < last)
                yield return (first, last);
        }
    }

    private IEnumerable<(double Start, double End)> PlaybackRanges(TimelineRow row) =>
        row.IsPreview && row.Kind == "voice" && HasSync ? MapAudioRange(row.Start, row.End) : [(row.Start, row.End)];

    private void SyncAudio(bool force)
    {
        if (!audioReady)
            return;
        double offset = PlaybackOffset(cursor);
        double time = cursor - offset;
        bool inRange = time >= 0 && (!altAudio.NaturalDuration.HasTimeSpan || time < altAudio.NaturalDuration.TimeSpan.TotalSeconds);
        bool shouldPlay = playing && !buffering && inRange;
        if (!shouldPlay && altRunning)
            PauseAlternateAudio();
        if (inRange && (force || lastAppliedOffset != offset || shouldPlay &&
                (!altRunning || Math.Abs(time - altAudio.Position.TotalSeconds) > .22)))
            altAudio.Position = TimeSpan.FromSeconds(time);
        lastAppliedOffset = offset;
        if (shouldPlay && !altRunning)
        {
            altAudio.Play();
            altRunning = true;
        }
    }

    private void PauseAlternateAudio()
    {
        if (audioReady)
            altAudio.Pause();
        altRunning = false;
    }

    private double PlaybackOffset(double time) => originalAudition ? 0 : AudioOffset(time, auditionOffset);

    private void SeekTo(double time)
    {
        originalAudition = false;
        auditionOffset = null;
        queue = [];
        playbackStart = time;
        playbackAnchored = true;
        PositionMedia(time);
        UpdateSelectionControls();
        if (playing && compactPicture.Count > 0)
            StartCompactQueue();
    }

    private void PositionMedia(double time)
    {
        cursor = Math.Clamp(time, 0, Duration);
        if (mediaReady)
            Video.Position = TimeSpan.FromSeconds(cursor);
        SyncAudio(true);
        UpdatePosition();
    }

    private void UpdatePosition(bool followPlayback = false)
    {
        bool compact = compactPicture.Count > 0;
        double timelineEnd = compact ? compactPicture[^1].End : Duration;
        double timelinePosition = compact ? Chart.ToTimelineTime(cursor) : cursor;
        Clock.Text = compact
            ? $"成片 {FormatVideoTime(timelinePosition)} / {FormatVideoTime(timelineEnd)} · 原片 {FormatVideoTime(cursor)}"
            : $"{FormatVideoTime(cursor)} / {FormatVideoTime(Duration)}";
        Clock.ToolTip = compact ? $"原片 {TimelineRow.Format(cursor)} / {TimelineRow.Format(Duration)}" : null;
        updatingVideoSeek = true;
        VideoSeek.Maximum = timelineEnd;
        VideoSeek.Value = timelinePosition;
        updatingVideoSeek = false;
        Chart.Position(cursor, followPlayback);
        if (followPlayback && CurrentPreview != null && queue.Length > 0)
            Chart.LocatePlaybackTime(cursor);
        RenderSubtitles();
        FollowCurrentDialogue();
    }

    private static string FormatVideoTime(double seconds)
    {
        var time = TimeSpan.FromSeconds(Math.Floor(Math.Max(0, seconds)));
        return time.TotalHours >= 1 ? $"{(int)time.TotalHours}:{time.Minutes:00}:{time.Seconds:00}" : $"{time.Minutes}:{time.Seconds:00}";
    }

    private void SeekVideoFromProgress(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (!updatingVideoSeek && session != null)
            SeekChart(Chart.ToSourceTime(e.NewValue), null);
    }

    private void UpdatePlayButton()
    {
        PlayButton.Content = playing ? "Ⅱ" : "▶";
        PlayButton.ToolTip = playing ? "暂停" : "播放";
    }

    private void Pause()
    {
        playing = false;
        PauseAlternateAudio();
        if (mediaReady)
            Video.Pause();
        UpdatePlayButton();
        UpdateSelectionControls();
    }

    private void Play()
    {
        if (session == null)
        {
            Status.Text = "请先打开项目";
            return;
        }
        if (queue.Length == 0 && compactPicture.Count > 0 && !StartCompactQueue())
            return;
        if (cursor >= Duration)
            PositionMedia(0);
        if (mediaReady)
            Video.Play();
        else
            Status.Text = "仅播放时间轴，当前没有可播放的视频";
        lastPlaybackTick = Stopwatch.GetTimestamp();
        playing = true;
        SyncAudio(true);
        UpdatePlayButton();
        UpdateSelectionControls();
    }

    private void TogglePlayback(object sender, RoutedEventArgs e)
    {
        if (playing)
            Pause();
        else
            Play();
    }

    private void StopPlayback(object sender, RoutedEventArgs e)
    {
        Pause();
        originalAudition = false;
        auditionOffset = null;
        queue = [];
        playbackAnchored = false;
        PositionMedia(playbackStart);
        UpdateSelectionControls();
    }

    private void PlaySelected(object sender, RoutedEventArgs e)
    {
        var selection = Rows.SelectedItems.OfType<TimelineRow>().ToArray();
        if (selection.Length > 0)
            PlayTimelineRows(selection, false);
    }

    private void UpdateSelectionControls()
    {
        if (queue.Length == 0)
        {
            activeLane = null;
            compactPlaybackRanges = null;
            compactPlaybackTrack = null;
        }
        Chart.SetLanePlayback(activeLane, playing);
        PlaySelectionButton.Visibility = Rows.SelectedItems.Count == 0 ? Visibility.Collapsed : Visibility.Visible;
        ClearSelectionButton.Visibility = Chart.SelectionBounds() == null ? Visibility.Collapsed : Visibility.Visible;
        StopSequenceButton.Visibility = queue.Length == 0 || activeLane != null ? Visibility.Collapsed : Visibility.Visible;
    }

    private void PlayRulerRange(object sender, RoutedEventArgs e)
    {
        var ranges = Chart.RulerRanges();
        if (compactPicture.Count > 0)
            PlayIntervals(ProjectIntoCompactPicture(ranges), compactRanges: () => ProjectIntoCompactPicture(ranges));
        else
            PlayIntervals(ranges);
    }

    private void PlayCurrentTrack(object sender, RoutedEventArgs e) => PlayTimelineRows(
        Rows.Items.OfType<TimelineRow>().Where(row => CurrentPreview == null || row.IsPreview), true);

    private void PlayTimelineRows(IEnumerable<TimelineRow> selected, bool wholeTrack)
    {
        if (compactPicture.Count > 0)
        {
            var selection = selected.Select(row => row.Data).ToHashSet(ReferenceEqualityComparer.Instance);
            IEnumerable<(double Start, double End)> Ranges() => wholeTrack ? CompactSceneRanges() :
                ProjectIntoCompactPicture(allRows.Where(row => selection.Contains(row.Data)).SelectMany(PlaybackRanges));
            PlayIntervals(Ranges(), compactRanges: Ranges);
            return;
        }
        var preview = CurrentPreview;
        var picture = Picture(selected, preview);
        bool orderedPreview = preview?["play_order"] is JsonArray { Count: > 0 } && selected.All(row => row.IsPreview);
        PlayIntervals(preview != null && picture.Count > 0 && (wholeTrack || orderedPreview)
            ? picture.Select(part => (part.Start, part.SourceEnd))
            : selected.SelectMany(PlaybackRanges).OrderBy(range => range.Start));
    }

    private void PlayLane(TimelineSurface.LaneKey lane, bool stop)
    {
        if (busy || session == null)
            return;
        if (stop)
        {
            if (activeLane != lane)
                return;
            Pause();
            queue = [];
            playbackAnchored = false;
            UpdateSelectionControls();
            return;
        }
        if (activeLane == lane && queue.Length > 0)
        {
            TogglePlayback(this, new RoutedEventArgs());
            return;
        }

        var visible = Chart.LanePlaybackRows(lane);
        var selected = visible.Where(Rows.SelectedItems.Contains).Select(row => row.Data)
            .ToHashSet(ReferenceEqualityComparer.Instance);
        IEnumerable<TimelineRow> LaneClips() => selected.Count == 0
            ? Chart.LanePlaybackRows(lane)
            : Chart.LanePlaybackRows(lane).Where(row => selected.Contains(row.Data));
        IEnumerable<(double Start, double End)> CompactLaneRanges() =>
            ProjectIntoCompactPicture(LaneClips().SelectMany(PlaybackRanges));

        var preview = CurrentPreview;
        var clips = LaneClips().ToArray();
        var sequence = (compactPicture.Count > 0 ? CompactLaneRanges() :
            lane.Preview && clips.All(row => row.Kind == "scenes") && preview?["play_order"] is JsonArray { Count: > 0 }
                ? OrderedScenes(clips, preview).Select(row => (row.Start, row.End))
                : clips.SelectMany(PlaybackRanges).OrderBy(range => range.Start)).ToArray();
        bool inside = sequence.Any(range => cursor >= range.Start && cursor < range.End);
        double? start = playbackAnchored && (selected.Count == 0 || inside) ? cursor : null;
        PlayIntervals(sequence, lane: lane, startAt: start,
            compactRanges: compactPicture.Count > 0 ? CompactLaneRanges : null);
    }

    private IEnumerable<(double Start, double End)> CompactSceneRanges() =>
        compactPicture.Select(part => (part.Start, part.SourceEnd));

    private IEnumerable<(double Start, double End)> ProjectIntoCompactPicture(IEnumerable<(double Start, double End)> ranges)
    {
        var sorted = ranges.OrderBy(range => range.Start).ToArray();
        return compactPicture.SelectMany(part => MergeLaneRanges(sorted.Select(range =>
            (Math.Max(range.Start, part.Start), Math.Min(range.End, part.SourceEnd)))));
    }

    private static IEnumerable<(double Start, double End)> MergeLaneRanges(IEnumerable<(double Start, double End)> ranges)
    {
        (double Start, double End)? pending = null;
        foreach (var range in ranges.Where(range => range.End > range.Start))
        {
            if (pending is { } previous)
            {
                if (range.Start <= previous.End)
                {
                    pending = (previous.Start, Math.Max(previous.End, range.End));
                    continue;
                }
                yield return previous;
            }
            pending = range;
        }
        if (pending is { } last)
            yield return last;
    }

    private void PlayIntervals(IEnumerable<(double Start, double End)> intervals, bool unshifted = false,
        (long Time, long Delta)? trial = null, TimelineSurface.LaneKey? lane = null, double? startAt = null,
        Func<IEnumerable<(double Start, double End)>>? compactRanges = null)
    {
        var next = PlaybackQueue(intervals);
        if (next.Length == 0)
            return;
        int index = 0;
        if (startAt is double position)
        {
            index = LaneStartIndex(next, position);
            if (index < 0)
            {
                Status.Text = "当前位置之后没有可播放的片段";
                return;
            }
        }
        queue = next;
        compactPlaybackRanges = compactRanges;
        compactPlaybackTrack = compactRanges != null ? CurrentPreview : null;
        activeLane = lane;
        playbackAnchored = lane != null;
        originalAudition = unshifted;
        auditionOffset = trial;
        queueIndex = index;
        playbackStart = Math.Max(queue[index].Start, startAt ?? queue[index].Start);
        PositionMedia(playbackStart);
        Play();
    }

    private (double Start, double End)[] PlaybackQueue(IEnumerable<(double Start, double End)> ranges) =>
        ranges.Where(range => range.End > range.Start && range.Start < Duration)
            .Select(range => (range.Start, Math.Min(range.End, Duration))).ToArray();

    private bool StartCompactQueue()
    {
        var next = PlaybackQueue(CompactSceneRanges());
        if (next.Length == 0)
        {
            Pause();
            return false;
        }
        double start = playbackAnchored ? Chart.CompactSourceTime(cursor) : next[0].Start;
        int index = LaneStartIndex(next, start);
        if (index < 0 || start == next[^1].End && !next.Any(range => range.Start <= start && start < range.End))
        {
            index = 0;
            start = next[0].Start;
        }
        queue = next;
        queueIndex = index;
        compactPlaybackRanges = CompactSceneRanges;
        compactPlaybackTrack = CurrentPreview;
        playbackStart = Math.Max(next[index].Start, start);
        PositionMedia(playbackStart);
        return true;
    }

    private void RefreshCompactPlayback()
    {
        if (compactPlaybackRanges == null || !ReferenceEquals(compactPlaybackTrack, CurrentPreview))
            return;
        var next = PlaybackQueue(compactPlaybackRanges());
        if (queue.SequenceEqual(next))
            return;

        double position = Chart.CompactSourceTime(cursor);
        int index = LaneStartIndex(next, position);
        if (index < 0)
        {
            queue = [];
            Pause();
            if (next.Length > 0)
                PositionMedia(next[^1].End);
            return;
        }
        queue = next;
        queueIndex = index;
        playbackStart = next[0].Start;
        double start = Math.Max(position, next[index].Start);
        if (start != cursor)
            PositionMedia(start);
    }

    private static int LaneStartIndex((double Start, double End)[] ranges, double position)
    {
        int index = Array.FindIndex(ranges, range => range.Start <= position && position < range.End);
        return index >= 0 ? index : Array.FindIndex(ranges, range => range.Start > position);
    }

    private void PlaybackTick(object? sender, EventArgs e)
    {
        if (!playing)
            return;
        long now = Stopwatch.GetTimestamp();
        cursor = mediaReady ? Video.Position.TotalSeconds : Math.Min(Duration,
            cursor + Stopwatch.GetElapsedTime(lastPlaybackTick, now).TotalSeconds * rate);
        lastPlaybackTick = now;
        if (queue.Length > 0 && cursor >= queue[queueIndex].End)
        {
            if (queueIndex + 1 == queue.Length)
            {
                Pause();
                originalAudition = false;
                auditionOffset = null;
                PositionMedia(queue[queueIndex].End);
                queue = [];
                UpdateSelectionControls();
            }
            else
            {
                queueIndex++;
                PositionMedia(queue[queueIndex].Start);
            }
        }
        if (queue.Length == 0 && cursor >= Duration)
            Pause();
        SyncAudio(false);
        UpdatePosition(followPlayback: true);
    }

    private async void AudioTools(object sender, RoutedEventArgs e)
    {
        if (session == null || videoPath == null)
            return;
        await Run(async () =>
        {
            var options = new[] { "查看波形", "添加或修改偏移点", "删除偏移点", "试听校准结果", "试听原始音频", "查看已保存的偏移点" };
            var values = Form("波形与音画校准", [
                new("操作", options[0], options),
                new("原片时间（秒）", cursor.ToString("F3", CultureInfo.InvariantCulture)),
                new("增量偏移（毫秒）", "0")
            ]);
            if (values == null)
                return;
            double start = ParseNumber(values[1]);
            if (start < 0 || start >= Duration)
                throw new InvalidOperationException("时间必须落在视频内");
            switch (values[0])
            {
                case "查看波形":
                    await ShowWaveform(start);
                    break;
                case "试听校准结果":
                    PlayIntervals([(Math.Max(0, start - 1), start + 4)]);
                    break;
                case "试听原始音频":
                    PlayIntervals([(Math.Max(0, start - 1), start + 4)], unshifted: true);
                    break;
                case "查看已保存的偏移点":
                    var pointsView = previews.Objects("audio_sync_points").ToArray();
                    if (pointsView.Length == 0)
                    {
                        Status.Text = "项目没有偏移点";
                        break;
                    }
                    var pointNames = pointsView.Select(point =>
                        $"{TimelineRow.Format(point.Num("time_ms") / 1000)} · {point.Num("delta_ms"):+0;-0} 毫秒").ToArray();
                    var selection = Form("音画偏移点", [new("偏移点", pointNames[0], pointNames)], "定位");
                    if (selection != null)
                        SeekTo(pointsView[System.Array.IndexOf(pointNames, selection[0])].Num("time_ms") / 1000);
                    break;
                default:
                    long pointTime = (long)Math.Round(start * 1000);
                    long delta = values[0] == "删除偏移点" ? 0 : long.Parse(values[2], CultureInfo.InvariantCulture);
                    await SetOffsetPoint(pointTime, delta);
                    break;
            }
        });
    }

    private async Task SetOffsetPoint(long time, long delta)
    {
        var points = savedPreviews.Objects("audio_sync_points").Where(p => p.Num("time_ms") != time)
            .Select(p => (JsonObject)p.DeepClone()).ToList();
        if (delta != 0)
            points.Add(new JsonObject { ["time_ms"] = time, ["delta_ms"] = delta });
        var revised = (JsonObject)savedPreviews.DeepClone();
        revised["audio_sync_points"] = new JsonArray(points.OrderBy(p => p.Num("time_ms")).ToArray());
        var response = await session!.Save("preview-tracks", revised);
        revised["revision"] = response.Str("revision");
        previews["revision"] = response.Str("revision");
        previews["audio_sync_points"] = revised["audio_sync_points"]!.DeepClone();
        savedPreviews = revised;
        RefreshPreviewDirtyState();
        ApplyFilter();
        if (!audioReady || !HasSync && offsetEditor?.IsOpen != true)
            await ApplyAudio();
        else
            SyncAudio(true);
        Status.Text = "音画偏移已保存到 preview_tracks.json";
    }

    private async void AdjustWaveformOffset(double seconds)
    {
        if (session == null || videoPath == null)
            return;
        await Run(async () =>
        {
            long time = (long)Math.Round(waveReference * 1000);
            long old = (long)previews.Objects("audio_sync_points").FirstOrDefault(p => p.Num("time_ms") == time).Num("delta_ms");
            long delta = (long)Math.Round(seconds * 1000);
            if (delta != 0)
            {
                await SetOffsetPoint(time, old + delta);
                await ShowWaveform(waveReference);
            }
        });
    }

    private async Task ShowWaveform(double start)
    {
        double end = Math.Min(Duration, start + 20);
        var (original, shifted) = await ReadWaveforms(start, end, null);
        waveReference = start;
        Chart.Waveform(original, shifted);
        Compact.IsChecked = false;
        SeekTo(start);
        Chart.Fit(start, end);
    }

    private async Task<((double Time, double Min, double Max)[] Original, (double Time, double Min, double Max)[] Shifted)>
        ReadWaveforms(double start, double end, (long Time, long Delta)? trial)
    {
        var active = session!;
        string audioKey = AudioKey;
        async Task<(double Time, double Min, double Max)[]> Read(double left, double right, double offset)
        {
            double audioStart = Math.Max(0, left - offset), audioEnd = right - offset;
            if (audioEnd <= audioStart)
                return [];
            var wave = await active.Read(FormattableString.Invariant($"audio-waveform/{audioKey}?start={audioStart}&end={audioEnd}"));
            double step = wave.Num("step");
            return (wave["peaks"] as JsonArray ?? []).OfType<JsonArray>()
                .Select((pair, index) => (audioStart + offset + step * index,
                    pair[0]!.GetValue<double>(), pair[1]!.GetValue<double>())).ToArray();
        }
        var original = await Read(start, end, 0);
        var shifted = new List<(double Time, double Min, double Max)>();
        foreach (var (left, right, offset) in AudioWindows(start, end, trial))
        {
            if (offset == 0)
                shifted.AddRange(original.Where(peak => peak.Time >= left && peak.Time < right));
            else
                shifted.AddRange(await Read(left, right, offset));
        }
        return (original, shifted.ToArray());
    }

    private async void ScanDrops(object sender, RoutedEventArgs e)
    {
        if (session == null || videoPath == null)
            return;
        await Run(async () =>
        {
            Status.Text = "正在扫描音轨电平…";
            var response = await session.Read("audio-levels/" + AudioKey);
            var levels = (response["levels"] as JsonArray ?? []).Select(level => level!.GetValue<double>()).ToArray();
            var matches = FindDrops(levels).SelectMany(match => MapAudioRange(match.Start, match.End).Select(range =>
                (range.Start, range.End, match.Drop))).ToArray();
            if (matches.Length == 0)
            {
                Status.Text = "没有检测到疑似掉音";
                return;
            }
            var captions = matches.Select(match =>
                $"{TimelineRow.Format(match.Start)} – {TimelineRow.Format(match.End)} · 下降 {match.Drop:F0} dB").ToArray();
            var selected = Form("疑似掉音（原片时间）", [new("区间", captions[0], captions)], "试听");
            if (selected != null)
            {
                var match = matches[System.Array.IndexOf(captions, selected[0])];
                PlayIntervals([(Math.Max(0, match.Start - 1), match.End + 1)]);
            }
        });
    }

    private static IEnumerable<(double Start, double End, double Drop)> FindDrops(double[] level)
    {
        static double Median(double[] window) => window.Order().ElementAt(window.Length / 2);
        for (int start = 5; start + 3 <= level.Length; start++)
        {
            double low = level[start];
            if (low > -32 || level[start - 1] - low < 8)
                continue;
            double before = Median(level[(start - 5)..start]);
            if (before < -50 || before - low < 12)
                continue;
            int end = start + 1;
            while (end < level.Length && level[end] < Math.Min(-30, before - 9))
                end++;
            if (end - start < 3)
                continue;
            if (end == level.Length || level.Length - end >= 3)
            {
                double reference = end == level.Length ? before : Math.Min(before, Median(level[end..Math.Min(end + 5, level.Length)]));
                double drop = reference - Median(level[start..end]);
                if (reference >= -50 && drop >= 12)
                    yield return (start / 10d, end / 10d, drop);
            }
            start = end - 1;
        }
    }
}

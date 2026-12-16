using System.Globalization;
using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;
using Microsoft.Win32;

namespace WindowsTimeline;

public partial class TimelineWindow
{
    private sealed record Field(string Label, string Value, string[]? Choices = null, bool PlayerColor = false);

    private string[]? Form(string title, Field[] fields, string accept = "确定")
    {
        var panel = new StackPanel { Margin = new Thickness(19) };
        var window = new Window
        {
            Title = title, Owner = this, WindowStartupLocation = WindowStartupLocation.CenterOwner,
            Width = 465, SizeToContent = SizeToContent.Height, MaxHeight = 600,
            ResizeMode = ResizeMode.NoResize, ShowInTaskbar = false, Background = Brushes.White,
            Content = new ScrollViewer { Content = panel, Background = Brushes.White, VerticalScrollBarVisibility = ScrollBarVisibility.Auto }
        };
        var read = new List<Func<string>>();
        foreach (var field in fields)
        {
            panel.Children.Add(new TextBlock { Text = field.Label, Margin = new Thickness(0, 0, 0, 4) });
            FrameworkElement input;
            if (field.Choices != null)
            {
                var item = new ComboBox { ItemsSource = field.Choices, SelectedItem = field.Value };
                read.Add(() => item.SelectedItem?.ToString() ?? "");
                input = item;
            }
            else if (field.PlayerColor)
            {
                var picker = new ColorField { Palette = "Player", Value = field.Value };
                read.Add(() => picker.Value);
                input = picker;
            }
            else
            {
                var box = new TextBox { Text = field.Value, TextWrapping = TextWrapping.Wrap };
                read.Add(() => box.Text.Trim());
                input = box;
            }
            input.Margin = new Thickness(0, 0, 0, 11);
            input.MinHeight = 27;
            panel.Children.Add(input);
        }
        var actions = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
        var ok = new Button { Content = accept, IsDefault = true, MinWidth = 72 };
        ok.Click += (_, _) => window.DialogResult = true;
        actions.Children.Add(ok);
        actions.Children.Add(new Button { Content = "取消", IsCancel = true, MinWidth = 72 });
        panel.Children.Add(actions);
        if (panel.Children.OfType<Control>().FirstOrDefault() is { } firstInput)
            window.ContentRendered += (_, _) => firstInput.Focus();
        return window.ShowDialog() == true ? read.Select(get => get()).ToArray() : null;
    }

    private static double ParseNumber(string value)
    {
        if (!double.TryParse(value, NumberStyles.Float, CultureInfo.InvariantCulture, out double result)
            || !double.IsFinite(result))
            throw new InvalidOperationException("请输入有效数字，使用小数点分隔");
        return Math.Round(result, 3);
    }

    private JsonObject Snapshot(string key) => key switch
    {
        "scenes" => Scenes,
        "voice" => Speech,
        "audio" => new JsonObject
        {
            ["audio_sync_points"] = previews["audio_sync_points"]?.DeepClone(),
            ["audio_sync_ranges"] = previews["audio_sync_ranges"]?.DeepClone()
        },
        _ => throw new ArgumentOutOfRangeException(nameof(key))
    };

    private void Capture(string key)
    {
        history.AddFirst((key, (JsonObject)Snapshot(key).DeepClone()));
        if (history.Count > 24)
            history.RemoveLast();
        dirty.Add(key == "audio" ? "previews" : key);
    }

    private void CapturePreview(JsonObject? track = null)
    {
        track ??= CurrentPreview ?? throw new InvalidOperationException("请先打开预览轨道");
        string id = track.Str("id");
        if (!previewHistory.TryGetValue(id, out var checkpoints))
            previewHistory[id] = checkpoints = new LinkedList<JsonObject>();
        checkpoints.AddFirst((JsonObject)track.DeepClone());
        if (checkpoints.Count > 24)
            checkpoints.RemoveLast();
        dirty.Add("previews");
    }

    private void Undo(object sender, RoutedEventArgs e)
    {
        if (busy)
            return;
        if (CurrentPreview is { } track)
        {
            UndoPreview(track);
            return;
        }
        UndoSourceChange(ViewKey is "scenes" or "voice" ? ViewKey : null);
    }

    private void UndoSceneChanges(object sender, RoutedEventArgs e)
    {
        if (!busy)
            UndoSourceChange("scenes");
    }

    private void UndoSourceChange(string? sourceKey)
    {
        var latest = history.First;
        while (latest != null && sourceKey != null && latest.Value.Key != sourceKey)
            latest = latest.Next;
        if (latest == null)
            return;
        var entry = latest.Value;
        history.Remove(latest);
        switch (entry.Key)
        {
            case "scenes": sceneState["document"] = entry.Snapshot; break;
            case "voice": speechState["document"] = entry.Snapshot; break;
            case "audio":
                foreach (string key in new[] { "audio_sync_points", "audio_sync_ranges" })
                    if (entry.Snapshot[key] is JsonNode value)
                        previews[key] = value.DeepClone();
                    else
                        previews.Remove(key);
                RefreshPreviewDirtyState();
                _ = ApplyAudio();
                break;
        }
        if (entry.Key is "scenes" or "voice")
            dirty.Add(entry.Key);
        RefreshViews(ViewKey);
        Status.Text = "已撤销上一次修改";
    }

    private void UndoPreview(JsonObject track)
    {
        string id = track.Str("id");
        if (!previewHistory.TryGetValue(id, out var checkpoints) || checkpoints.First is not { } latest)
        {
            Status.Text = "当前预览没有可撤销的编辑";
            return;
        }
        checkpoints.RemoveFirst();
        var tracks = previews.Array("tracks");
        tracks[tracks.IndexOf(track)] = latest.Value;
        RefreshPreviewDirtyState();
        StopPlayback(this, new RoutedEventArgs());
        RefreshViews(id);
        Status.Text = $"已撤销「{latest.Value.Str("name")}」上一次编辑";
    }

    private async void SaveCurrent(object sender, RoutedEventArgs e) => await SaveChanges();

    private async void SaveSceneChanges(object sender, RoutedEventArgs e) => await SaveChanges("scenes");

    private async void SaveDialogueChanges(object sender, RoutedEventArgs e) => await SaveChanges("voice");

    private async Task SaveChanges(string? key = null)
    {
        if (session == null || dirty.Count == 0)
            return;
        await Run(async () =>
        {
            EditingEnabled(false);
            try
            {
                if ((key is null or "scenes") && dirty.Contains("scenes"))
                {
                    sceneState = await SaveSource("scene-document", sceneState);
                    savedScenes = (JsonObject)Scenes.DeepClone();
                    dirty.Remove("scenes");
                }
                if ((key is null or "voice") && dirty.Contains("voice"))
                {
                    speechState = await SaveSource("speech-document", speechState);
                    savedSpeech = (JsonObject)Speech.DeepClone();
                    dirty.Remove("voice");
                }
                if (key == null && dirty.Contains("previews"))
                {
                    var saved = await session.Save("preview-tracks", previews);
                    previews["revision"] = saved.Str("revision");
                    savedPreviews = (JsonObject)previews.DeepClone();
                    previewHistory.Clear();
                    dirty.Remove("previews");
                }
                Status.Text = "已保存到项目";
            }
            finally
            {
                RefreshRows();
                EditingEnabled(true);
            }
        });
    }

    private Task<JsonObject> SaveSource(string route, JsonObject state) => session!.Save(route, new JsonObject
    {
        ["document"] = state["document"]!.DeepClone(),
        ["revision"] = state.Str("revision")
    });

    private void EditingEnabled(bool enabled) => Workspace.IsEnabled = enabled;

    private void NewPreview(object sender, RoutedEventArgs e)
    {
        if (session == null || busy)
            return;
        CreatePreview();
    }

    private JsonObject? CreatePreview()
    {
        var values = Form("新建预览轨道", [new("名称", $"预览 {previews.Objects("tracks").Count() + 1}")]);
        if (values == null || values[0] == "")
            return null;
        dirty.Add("previews");
        var track = new JsonObject
        {
            ["id"] = "pv" + Guid.NewGuid().ToString("N"), ["name"] = values[0],
            ["clips"] = new JsonArray(), ["hidden"] = new JsonArray(), ["expanded"] = new JsonArray(),
            ["dialogue_hash"] = speechState.Str("dialogue_hash")
        };
        previews.Array("tracks").Add(track);
        RefreshViews(track.Str("id"));
        return track;
    }

    private async void ManagePreview(object sender, RoutedEventArgs e)
    {
        if (CurrentPreview is not { } track || busy)
            return;
        await Run(async () =>
        {
            string[] actions = ["重命名", "复制", "保存此预览", "关闭预览视图", "显示或隐藏分类", "删除", "同步对白属性"];
            var values = Form("管理预览轨道", [new("操作", actions[0], actions), new("名称", track.Str("name"))]);
            if (values == null)
                return;
            await ApplyPreviewAction(track, values[0], values[1]);
        });
    }

    private async Task ApplyPreviewAction(JsonObject track, string action, string name)
    {
            switch (action)
            {
                case "重命名":
                    if (name == "")
                        return;
                    CapturePreview(track);
                    track["name"] = name;
                    break;
                case "复制":
                    var copy = (JsonObject)track.DeepClone();
                    copy["id"] = "pv" + Guid.NewGuid().ToString("N");
                    copy["name"] = name == track.Str("name") || name == "" ? track.Str("name") + " 副本" : name;
                    dirty.Add("previews");
                    previews.Array("tracks").Add(copy);
                    RefreshViews(copy.Str("id"));
                    return;
                case "关闭预览视图":
                    await ClosePreviewView(track);
                    return;
                case "保存此预览":
                    await SaveOnePreview(track);
                    Status.Text = $"已保存「{track.Str("name")}」";
                    return;
                case "显示或隐藏分类":
                    TogglePreviewCategory(track);
                    break;
                case "删除":
                    if (MessageBox.Show(this, $"删除预览「{track.Str("name")}」？", Title,
                        MessageBoxButton.YesNo, MessageBoxImage.Warning) != MessageBoxResult.Yes)
                        return;
                    dirty.Add("previews");
                    previews.Array("tracks").Remove(track);
                    previewHistory.Remove(track.Str("id"));
                    break;
                default:
                    await SyncDialogueAttributes(track);
                    break;
            }
            RefreshViews(action == "删除" ? ViewKey : track.Str("id"));
    }

    private async Task SaveOnePreview(JsonObject track)
    {
        var disk = (JsonObject)savedPreviews.DeepClone();
        var tracks = disk.Array("tracks");
        string id = track.Str("id");
        var previous = tracks.OfType<JsonObject>().FirstOrDefault(item => item.Str("id") == id);
        if (previous == null)
            tracks.Add(track.DeepClone());
        else
            tracks[tracks.IndexOf(previous)] = track.DeepClone();
        var saved = await session!.Save("preview-tracks", disk);
        disk["revision"] = saved.Str("revision");
        previews["revision"] = saved.Str("revision");
        savedPreviews = disk;
        previewHistory.Remove(id);
        RefreshPreviewDirtyState();
        RefreshLibrary();
    }

    private async Task ClosePreviewView(JsonObject track)
    {
        var previous = savedPreviews.Objects("tracks").FirstOrDefault(item => item.Str("id") == track.Str("id"));
        if (!JsonNode.DeepEquals(track, previous))
        {
            var choice = MessageBox.Show(this, $"保存「{track.Str("name")}」中的修改再关闭？",
                Title, MessageBoxButton.YesNoCancel, MessageBoxImage.Question);
            if (choice == MessageBoxResult.Cancel)
                return;
            if (choice == MessageBoxResult.Yes)
                await SaveOnePreview(track);
            else
            {
                var tracks = previews.Array("tracks");
                if (previous == null)
                    tracks.Remove(track);
                else
                    tracks[tracks.IndexOf(track)] = previous.DeepClone();
                previewHistory.Remove(track.Str("id"));
                RefreshPreviewDirtyState();
            }
        }
        RefreshViews("all");
    }

    private void RefreshPreviewDirtyState()
    {
        if (JsonNode.DeepEquals(previews, savedPreviews))
            dirty.Remove("previews");
        else
            dirty.Add("previews");
    }

    private void TogglePreviewCategory(JsonObject track)
    {
        var categories = track.Objects("clips").Select(c => c.Str("track") + ":" + c.Str("sub")).Distinct().Order().ToArray();
        if (categories.Length == 0)
            return;
        var hidden = (track["hidden"] as JsonArray ?? []).Select(value => value?.ToString() ?? "").ToHashSet();
        var labels = categories.Select(category => (hidden.Contains(category) ? "隐藏 · " : "显示 · ") + category).ToArray();
        var values = Form("显示或隐藏分类", [new("分类", labels[0], labels)], "切换");
        if (values == null)
            return;
        string key = categories[System.Array.IndexOf(labels, values[0])];
        CapturePreview(track);
        if (!hidden.Remove(key))
            hidden.Add(key);
        track["hidden"] = new JsonArray(hidden.Order().Select(value => (JsonNode?)JsonValue.Create(value)).ToArray());
    }

    private void ShowPreviewSummary(JsonObject track)
    {
        string status = track.Str("name");
        if (track.Objects("clips").Any(clip => clip.Str("track") == "voice") &&
            track.Str("dialogue_hash") != speechState.Str("dialogue_hash"))
            status += " · 源对白版本与预览不同";
        if (track["scoring"] is JsonObject scoring)
        {
            static long Microseconds(double seconds) => (long)Math.Floor(seconds * 1_000_000 + .5);
            var clipProjection = new JsonArray(track.Objects("clips").Where(c => c.Str("track") is "scenes" or "voice")
                .OrderBy(c => c.Str("track"), StringComparer.Ordinal).ThenBy(c => c.Str("src"), StringComparer.Ordinal)
                .ThenBy(c => Microseconds(c.Num("start"))).ThenBy(c => Microseconds(c.Num("end")))
                .Select(c => new JsonArray(c.Str("track"), c.Str("src"), Microseconds(c.Num("start")), Microseconds(c.Num("end")))).ToArray());
            var sourceProjection = new JsonObject
            {
                ["scenes"] = new JsonArray(Scenes.Objects("scenes").Select(s => new JsonArray(
                    s["idx"]?.DeepClone(), Microseconds(s.Num("start")), Microseconds(s.Num("end")), s["category"]?.DeepClone())).ToArray()),
                ["zones"] = new JsonArray(zones.Objects("zones").Select(z => new JsonArray(
                    Microseconds(z.Num("start")), Microseconds(z.Num("end")), z["type"]?.DeepClone())).ToArray()),
                ["dialogue_hash"] = speechState.Str("dialogue_hash")
            };
            bool current = JsonNode.DeepEquals(scoring["clip_projection"], clipProjection) &&
                JsonNode.DeepEquals(scoring["source_projection"], sourceProjection) &&
                !dirty.Contains("voice") && !dirty.Contains("scenes");
            status += current ? " · 综合" : " · 上次综合（待更新）";
            status += $" {scoring.Num("total", scoring.Num("final")):F2} · 场景 {scoring["scene"].Num("score"):F2}" +
                $" · 玩家对白 {scoring["dialogue"].Num("score"):F2} · 声音 {scoring["sound"].Num("score"):F2} · 叙事 {scoring["narrative"].Num("score"):F2}";
        }
        Status.Text = status;
    }

    private async Task SyncDialogueAttributes(JsonObject track)
    {
        if (dirty.Contains("voice"))
            throw new InvalidOperationException("请先保存源对白标注");
        var latest = await session!.Read("speech-document");
        if (latest.Str("revision") != speechState.Str("revision"))
            SetSavedSpeech(latest);
        var sources = SourceRows().Where(row => row.Kind == "voice").ToDictionary(row => row.Id);
        var clips = track.Objects("clips").Where(c => c.Str("track") == "voice").ToList();
        if (clips.Any(clip => !sources.ContainsKey(clip.Str("src"))))
            throw new InvalidOperationException("预览中有对白找不到来源，请核对当前转写版本");
        var options = ConfirmDialogueSync(track.Str("name"), clips.Count);
        if (options is not { } selection)
            return;
        if ((await session.Read("speech-document")).Str("revision") != latest.Str("revision"))
            throw new InvalidOperationException("源对白在确认期间发生变化，请重新核对");
        CapturePreview(track);
        foreach (var clip in clips)
        {
            var source = sources[clip.Str("src")];
            if (selection.Players)
                SetPlayer(clip, Speech.Objects("players").FirstOrDefault(player => player.Str("id") == source.Data.Str("player_id")), true);
            if (selection.Emotions)
                clip["emotion"] = source.Data["emotion"]?.DeepClone();
            if (selection.Text)
            {
                string old = clip.Str("label");
                if (old.Length > 0 && clip.Str("tip").Contains(old, StringComparison.Ordinal))
                    clip["tip"] = clip.Str("tip").Replace(old, source.Label, StringComparison.Ordinal);
                clip["label"] = source.Label;
            }
        }
        track["dialogue_hash"] = speechState.Str("dialogue_hash");
    }

    private (bool Players, bool Emotions, bool Text)? ConfirmDialogueSync(string name, int count)
    {
        var panel = new StackPanel { Margin = new Thickness(18) };
        panel.Children.Add(new TextBlock
        {
            Text = $"将源对白中选定的属性覆盖到「{name}」的 {count} 句预览对白。",
            TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 0, 0, 12)
        });
        var players = new CheckBox { Content = "玩家", IsChecked = true };
        var emotions = new CheckBox { Content = "表情" };
        var text = new CheckBox { Content = "对白文字" };
        var window = new Window { Owner = this, Title = "同步对白属性", Width = 410, SizeToContent = SizeToContent.Height,
            WindowStartupLocation = WindowStartupLocation.CenterOwner, ShowInTaskbar = false, Content = panel };
        var confirm = new Button { Content = "同步", IsDefault = true };
        confirm.Click += (_, _) =>
        {
            if (players.IsChecked == true || emotions.IsChecked == true || text.IsChecked == true)
                window.DialogResult = true;
        };
        foreach (var box in new[] { players, emotions, text })
        {
            box.Margin = new Thickness(0, 0, 0, 8);
            panel.Children.Add(box);
        }
        var actions = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
        actions.Children.Add(confirm);
        actions.Children.Add(new Button { Content = "取消", IsCancel = true });
        panel.Children.Add(actions);
        return window.ShowDialog() == true ? (players.IsChecked == true, emotions.IsChecked == true, text.IsChecked == true) : null;
    }

    private async void ImportPreview(object sender, RoutedEventArgs e)
    {
        if (session == null || busy)
            return;
        var dialog = new OpenFileDialog { Filter = "预览轨道 JSON|*.json" };
        if (dialog.ShowDialog(this) != true)
            return;
        await Run(async () =>
        {
            var imported = JsonNode.Parse(await File.ReadAllTextAsync(dialog.FileName))?.AsObject();
            if (imported?.Num("schema_version") != 1 || imported["tracks"] is not JsonArray tracks)
                throw new IOException("预览文件格式不支持");
            await session.Save("preview-tracks/validate", imported);
            var merged = (JsonObject)previews.DeepClone();
            var ids = merged.Objects("tracks").Select(track => track.Str("id")).ToHashSet();
            foreach (var track in imported.Objects("tracks"))
            {
                var copy = (JsonObject)track.DeepClone();
                if (!ids.Add(copy.Str("id")))
                    copy["id"] = "pv" + Guid.NewGuid().ToString("N");
                merged.Array("tracks").Add(copy);
            }
            var ranges = merged.Objects("audio_sync_ranges").Select(range =>
                (Start: range.Num("start"), End: range.Num("end"), Offset: range.Num("offset_ms"))).ToList();
            foreach (var range in imported.Objects("audio_sync_ranges"))
            {
                double start = range.Num("start"), end = range.Num("end");
                var remaining = new List<(double Start, double End, double Offset)>();
                foreach (var span in ranges)
                {
                    if (span.Start < start)
                        remaining.Add((span.Start, Math.Min(span.End, start), span.Offset));
                    if (span.End > end)
                        remaining.Add((Math.Max(span.Start, end), span.End, span.Offset));
                }
                remaining.Add((start, end, range.Num("offset_ms")));
                ranges = remaining;
            }
            merged["audio_sync_ranges"] = new JsonArray(ranges.OrderBy(range => range.Start)
                .Select(range => new JsonObject { ["start"] = range.Start, ["end"] = range.End, ["offset_ms"] = range.Offset }).ToArray());
            merged["audio_sync_points"] = new JsonArray(merged.Objects("audio_sync_points")
                .Concat(imported.Objects("audio_sync_points"))
                .GroupBy(point => point.Num("time_ms")).OrderBy(group => group.Key)
                .Select(group => group.Last().DeepClone()).ToArray());
            await session.Save("preview-tracks/validate", merged);
            dirty.Add("previews");
            previews = merged;
            RefreshViews("all");
            await ApplyAudio();
            Status.Text = $"已导入 {tracks.Count} 条预览轨道，使用「保存」写入项目";
        });
    }

    private async void ExportPreview(object sender, RoutedEventArgs e)
    {
        if (session == null || busy)
            return;
        var dialog = new SaveFileDialog { FileName = "preview_tracks.json", Filter = "预览轨道 JSON|*.json" };
        if (dialog.ShowDialog(this) != true)
            return;
        await Run(async () =>
        {
            string file = dialog.FileName;
            string canonical = Path.Combine(Path.GetDirectoryName(result!)!, "preview_tracks.json");
            if (Path.GetFullPath(file).Equals(canonical, StringComparison.OrdinalIgnoreCase))
                throw new IOException("请使用「保存」写入当前项目的 preview_tracks.json");
            string content = previews.ToJsonString(new JsonSerializerOptions { WriteIndented = true });
            await File.WriteAllTextAsync(file, content);
            Status.Text = "已导出 " + file;
        });
    }

    private void AddToPreview(TimelineRow[] selected, bool? confirmTiming = null, JsonObject? target = null,
        bool keepCurrentView = false)
    {
        if (session == null || busy)
            return;
        var eligible = selected.Where(row => row.Kind != "events" &&
            (confirmTiming.HasValue || row.IsPreview || row.Kind != "voice" || !UnresolvedTiming(row.Data))).ToArray();
        if (eligible.Length == 0)
        {
            Status.Text = "请使用「加入待复核对白」入口，或先试听并确认对白时间";
            return;
        }
        if (target == null)
        {
            var tracks = previews.Objects("tracks").ToArray();
            var labels = tracks.Select(track => $"{track.Str("name")} · {track.Str("id")[..Math.Min(10, track.Str("id").Length)]}")
                .Append("新建预览").ToArray();
            var values = Form("加入预览轨道", [new("目标轨道", labels[0], labels)]);
            if (values == null)
                return;
            int index = System.Array.IndexOf(labels, values[0]);
            target = index == tracks.Length ? CreatePreview() : tracks[index];
        }
        if (target == null)
            return;
        var existing = target.Objects("clips").Select(clip => clip.Str("src")).ToHashSet();
        var additions = eligible.Where(row => existing.Add(row.Id)).ToArray();
        if (additions.Length > 0)
            CapturePreview(target);
        foreach (var row in additions)
        {
            var clip = ClipFrom(row);
            if (confirmTiming == true)
                clip["timing_confirmation"] = new JsonObject { ["start"] = row.Start, ["end"] = row.End };
            selectedPreviewClips.Add(PreviewSelectionKey(target.Str("id"), clip.Str("src")));
            AddPreviewClip(target, clip);
            if (target["hidden"] is JsonArray hidden)
                foreach (var item in hidden.Where(item => item?.ToString() == row.Kind + ":" + row.Category).ToArray())
                    hidden.Remove(item);
        }
        RefreshViews(keepCurrentView ? ViewKey : target.Str("id"));
        Status.Text = $"已加入 {additions.Length} 个片段" +
            (selected.Length > eligible.Length ? $"，跳过 {selected.Length - eligible.Length} 个待复核或事件片段" : "");
    }

    private static void AddPreviewClip(JsonObject track, JsonObject clip)
    {
        var clips = track.Array("clips");
        if (clip.Str("track") == "scenes" && track["play_order"] is JsonArray { Count: > 0 } order)
        {
            var scenes = clips.OfType<JsonObject>().Where(item => item.Str("track") == "scenes")
                .ToLookup(item => item.Str("src"));
            var anchors = order.Select((id, index) => (Index: index, Scene: scenes[id?.ToString() ?? ""].FirstOrDefault()))
                .Where(anchor => anchor.Scene != null)
                .OrderBy(anchor => anchor.Scene.Num("start")).ToArray();
            // Use the source-time neighbor without reordering any existing cuts.
            int previous = System.Array.FindLastIndex(anchors, anchor => anchor.Scene.Num("start") <= clip.Num("start"));
            int index = previous >= 0 ? anchors[previous].Index + 1 :
                anchors.Length > 0 ? anchors[0].Index : order.Count;
            order.Insert(index, JsonValue.Create(clip.Str("src")));
        }
        clips.Add(clip);
    }

    private JsonObject ClipFrom(TimelineRow row)
    {
        if (row.IsPreview)
            return (JsonObject)row.Data.DeepClone();
        var clip = new JsonObject
        {
            ["src"] = row.Id, ["track"] = row.Kind, ["sub"] = row.Category,
            ["start"] = row.Start, ["end"] = row.End, ["label"] = row.Label,
            ["color"] = ((SolidColorBrush)row.Brush).Color.ToString().Remove(1, 2), ["tip"] = row.Label
        };
        if (row.Kind == "voice")
        {
            var dialogue = SavedDialogue(row.Id) ?? row.Data;
            clip["emotion"] = dialogue["emotion"]?.DeepClone();
            if (dialogue["timing"] != null)
                clip["timing"] = dialogue["timing"]!.DeepClone();
            SetPlayer(clip, savedSpeech.Objects("players").FirstOrDefault(player => player.Str("id") == dialogue.Str("player_id")), true);
        }
        return clip;
    }


    private void EditCategory(TimelineRow row)
    {
        string[] categories = ["gameplay", "game_ui", "non_game_ui", "cutscene", "dialogue", "loading", "death",
            "black", "unknown", "talking", "food", "travel", "shopping", "scenery", "daily", "social"];
        string[] captions = ["玩法", "游戏界面", "非游戏界面", "过场", "对白", "加载", "身死", "黑屏",
            "未知", "讲话", "美食", "旅行", "购物", "风景", "日常", "社交"];
        var choices = categories.Zip(captions).Select(choice => new TimelineView(choice.First, $"{choice.Second} ({choice.First})")).ToArray();
        var category = new ComboBox { ItemsSource = choices, DisplayMemberPath = "Name", MinWidth = 180 };
        var subtype = new ComboBox { MinWidth = 180 };
        string previous = row.Data.Str("subtype", "general");
        category.SelectionChanged += (_, _) =>
        {
            string value = (category.SelectedItem as TimelineView)?.Key ?? "unknown";
            string[] subtypes = value switch
            {
                "game_ui" => ["settings", "equipment", "inventory", "map", "skillbar", "menu", "store", "general"],
                "non_game_ui" => ["steam", "ps", "system", "streaming", "general"],
                _ => ["general"]
            };
            if (value == row.Category && !subtypes.Contains(previous))
                subtypes = [..subtypes, previous];
            subtype.ItemsSource = subtypes;
            subtype.SelectedItem = value == row.Category ? previous : subtypes[0];
        };
        category.SelectedItem = choices.FirstOrDefault(item => item.Key == row.Category) ?? choices[8];
        var panel = new StackPanel { Margin = new Thickness(15) };
        var dialog = new Window { Owner = this, Title = "重新标记场景 #" + row.Data.Str("idx"),
            Width = 310, SizeToContent = SizeToContent.Height, Content = panel, ShowInTaskbar = false,
            WindowStartupLocation = WindowStartupLocation.CenterOwner };
        panel.Children.Add(new Label { Content = "类别", Target = category });
        panel.Children.Add(category);
        panel.Children.Add(new Label { Content = "子类", Target = subtype });
        panel.Children.Add(subtype);
        var buttons = new WrapPanel { Margin = new Thickness(0, 9, 0, 0) };
        var apply = new Button { Content = "应用", IsDefault = true };
        apply.Click += (_, _) => dialog.DialogResult = true;
        buttons.Children.Add(apply);
        buttons.Children.Add(new Button { Content = "取消", IsCancel = true });
        panel.Children.Add(buttons);
        if (dialog.ShowDialog() != true || category.SelectedItem is not TimelineView selected)
            return;
        Capture("scenes");
        row.Data["category"] = selected.Key;
        row.Data["subtype"] = subtype.SelectedItem as string ?? "general";
        if (row.Data["manual_previous_reason"] == null)
            row.Data["manual_previous_reason"] = row.Data["reason"]?.DeepClone();
        row.Data["reason"] = "预览页手动标记";
        row.Data["manual_classification"] = true;
        foreach (string key in new[] { "death", "black_screen", "death_review", "death_visual_evidence", "death_reclassification", "vlm_frame_results" })
            row.Data.Remove(key);
        foreach (var candidate in Scenes.Objects("death_candidates").Where(item => item.Num("scene_idx") == row.Data.Num("idx")))
        {
            candidate["category"] = selected.Key;
            candidate["subtype"] = row.Data.Str("subtype");
            candidate["reason"] = row.Data.Str("reason");
        }
        var source = SourceRows().First(item => item.Id == row.Id);
        var updated = ClipFrom(source);
        foreach (var track in previews.Objects("tracks"))
        {
            var linked = track.Objects("clips").Where(item => item.Str("track") == "scenes" && item.Str("src") == row.Id).ToArray();
            if (linked.Length == 0)
                continue;
            CapturePreview(track);
            foreach (var clip in linked)
                foreach (string key in new[] { "sub", "label", "color", "tip" })
                    clip[key] = updated[key]?.DeepClone();
        }
        RefreshRows();
    }

    private static (double Min, double Max) SplitBounds(TimelineRow row) =>
        (Math.Ceiling(row.Start * 1000 + 1 - 1e-7) / 1000, Math.Floor(row.End * 1000 - 1 + 1e-7) / 1000);

    private static bool CanSplitClip(TimelineRow row)
    {
        var (min, max) = SplitBounds(row);
        return min <= max;
    }

    private double SuggestedCut(TimelineRow row, double? target)
    {
        double point = target ?? cursor;
        return point > row.Start && point < row.End ? point : (row.Start + row.End) / 2;
    }

    private void SplitScene(TimelineRow row, double? target)
    {
        double suggested = SuggestedCut(row, target);
        var values = Form("分割场景", [new("分割点（原片秒数）", suggested.ToString("F3", CultureInfo.InvariantCulture))]);
        if (values == null)
            return;
        SplitSceneAt(row, ParseNumber(values[0]));
    }

    private void StartSceneSplit(TimelineRow row, double? target)
    {
        var (min, max) = SplitBounds(row);
        if (min > max)
            return;
        Status.Text = "点击落刀，← → 微调 1 毫秒，Shift 加方向键微调 10 毫秒，Enter 确认，Esc 取消";
        Chart.BeginSplit(min, max, SuggestedCut(row, target), time =>
        {
            if (busy || !allRows.Any(item => ReferenceEquals(item.Data, row.Data)))
                return;
            try { SplitSceneAt(row, Math.Round(time, 3)); }
            catch (InvalidOperationException error) { Status.Text = error.Message; }
        });
    }

    private void SplitSceneAt(TimelineRow row, double cut)
    {
        ValidateSplitPoint(row, cut);
        if (row.IsPreview)
            CapturePreview();
        else
            Capture("scenes");
        if (row.IsPreview)
            ReplacePreviewScene(row.Data, [(row.Start, cut), (cut, row.End)]);
        else
        {
            var scenes = Scenes.Array("scenes");
            var used = scenes.OfType<JsonObject>().Select(s => (long)s.Num("idx")).Concat(
                previews.Objects("tracks").SelectMany(track => track.Objects("clips")).SelectMany(clip =>
                    new[] { clip.Str("src"), clip["scene_split"].Str("source") }).Select(source =>
                    source.StartsWith("sc") && long.TryParse(source.AsSpan(2), out long index) ? index : 0));
            long next = Math.Max((long)Scenes.Num("next_scene_idx", 1), used.DefaultIfEmpty().Max() + 1);
            var original = (JsonObject)row.Data.DeepClone();
            SetSceneHalf(original, row.Data, (long)original.Num("idx"), row.Start, cut, cut);
            var right = (JsonObject)original.DeepClone();
            SetSceneHalf(original, right, next, cut, original.Num("end"), cut);
            Scenes["next_scene_idx"] = next + 1;
            scenes.Insert(scenes.IndexOf(row.Data) + 1, right);
            foreach (var candidate in Scenes.Objects("death_candidates").Where(candidate =>
                         candidate.Num("scene_idx") == original.Num("idx") &&
                         candidate.Num("frame_time") >= cut && candidate.Num("frame_time") < original.Num("end")))
                candidate["scene_idx"] = next;
        }
        RefreshRows();
    }

    private static void SetSceneHalf(JsonObject original, JsonObject scene, long index, double start, double end, double cut)
    {
        scene["idx"] = index;
        scene["start"] = start;
        scene["end"] = end;
        scene["source_scene"] = original["source_scene"]?.DeepClone() ?? new JsonObject
            { ["idx"] = original.Num("idx"), ["start"] = original.Num("start"), ["end"] = original.Num("end") };
        scene["manual_split"] = new JsonObject { ["scene_idx"] = original.Num("idx"), ["time"] = cut };
        scene["split_source"] = "manual";
        scene["split_boundary"] = "manual_time";
        var frames = original["frames"] as JsonArray;
        var times = original["frame_times"] as JsonArray;
        var roles = original["frame_roles"] as JsonArray;
        var results = original["vlm_frame_results"] as JsonArray;
        var retained = frames != null && times?.Count == frames.Count
            ? Enumerable.Range(0, frames.Count).Where(i => times[i] is JsonValue v &&
                v.TryGetValue<double>(out double time) && start <= time && time < end).ToArray() : [];
        scene["frames"] = new JsonArray(retained.Select(i => frames![i]?.DeepClone()).ToArray());
        scene["frame_times"] = new JsonArray(retained.Select(i => times![i]?.DeepClone()).ToArray());
        scene["frame_roles"] = new JsonArray(retained.Select(i => roles != null && i < roles.Count
            ? roles[i]?.DeepClone() ?? JsonValue.Create("sample") : JsonValue.Create("sample")).ToArray());
        if (frames != null && results?.Count == frames.Count && times?.Count == frames.Count)
            scene["vlm_frame_results"] = new JsonArray(retained.Select(i => results[i]?.DeepClone()).ToArray());
        else
            scene.Remove("vlm_frame_results");
        if (scene["frame_time"] != null && (scene.Num("frame_time") < start || scene.Num("frame_time") >= end))
            scene.Remove("frame_time");
    }

    private List<JsonObject> ReplacePreviewScene(JsonObject scene, IEnumerable<(double Start, double End)> ranges)
    {
        var track = CurrentPreview!;
        var clips = track.Array("clips");
        string id = scene.Str("src");
        string source = scene["scene_split"].Str("source", id);
        int index = clips.IndexOf(scene);
        clips.RemoveAt(index);
        var pieces = new List<JsonObject>();
        foreach (var (start, end) in ranges)
        {
            var piece = (JsonObject)scene.DeepClone();
            SetPreviewScenePiece(piece, source, start, end);
            double originalStart = Math.Max(start, scene["scene_alignment"].Num("original_start", start));
            double originalEnd = Math.Min(end, scene["scene_alignment"].Num("original_end", end));
            piece["scene_alignment"] = originalEnd > originalStart && (originalStart != start || originalEnd != end)
                ? new JsonObject { ["original_start"] = originalStart, ["original_end"] = originalEnd } : null;
            clips.Insert(index++, piece);
            pieces.Add(piece);
        }
        if (track["play_order"] is JsonArray order && order.FirstOrDefault(item => item?.ToString() == id) is { } anchor)
        {
            int orderIndex = order.IndexOf(anchor);
            if (clips.OfType<JsonObject>().Any(clip => clip.Str("src") == id))
                orderIndex++;
            else
                order.RemoveAt(orderIndex);
            foreach (var piece in pieces)
                order.Insert(orderIndex++, JsonValue.Create(piece.Str("src")));
        }
        return pieces;
    }

    private static void SetPreviewScenePiece(JsonObject clip, string source, double start, double end)
    {
        clip["src"] = "preview-split:" + Guid.NewGuid().ToString("D");
        clip["start"] = start;
        clip["end"] = end;
        clip["scene_split"] = new JsonObject { ["source"] = source, ["start"] = start, ["end"] = end };
    }

    private static void ValidateSplitPoint(TimelineRow row, double cut)
    {
        var (min, max) = SplitBounds(row);
        if (!double.IsFinite(cut) || cut < min || cut > max)
            throw new InvalidOperationException("分割点须位于片段内部，两侧各至少保留 1 毫秒");
    }

    private void AddPreviewDialogue(JsonObject track, double time, string category, TimelineRow? player)
    {
        var values = Form("添加预览对白", [new("对白文字", "")], "添加");
        if (values == null)
            return;
        string text = values[0].Trim();
        if (text.Length is 0 or > 10000)
            throw new InvalidOperationException("对白文字不能为空且不能超过 10000 字");
        if (time < 0 || time >= Duration)
            return;
        double rounded = Math.Round(time, 3);
        double start = rounded < Duration ? rounded : time;
        var range = new JsonObject { ["start"] = start, ["end"] = Math.Min(start + 1, Duration) };
        string speaker = player?.Category ?? (category.Length > 0 ? category : "player");
        var row = new TimelineRow("preview-voice:" + Guid.NewGuid().ToString("D"), "voice", speaker, text, range);
        var clip = ClipFrom(row);
        if (player != null)
        {
            clip["player_id"] = player.Data["player_id"]?.DeepClone();
            clip["player_name"] = player.AssignedPlayerName;
            clip["player_color"] = player.Data.Str("player_color", player.PlayerColor);
        }
        CapturePreview(track);
        track.Array("clips").Add(clip);
        if (track["hidden"] is JsonArray hidden)
            foreach (var item in hidden.Where(item => item?.ToString() == "voice:" + speaker).ToArray())
                hidden.Remove(item);
        RefreshRows();
    }

    private void SplitPreviewDialogue(TimelineRow row, double? time)
    {
        var (min, max) = SplitBounds(row);
        if (min > max)
            return;
        // Use the same in-timeline split cursor as scene splitting. The context-menu
        // location is deliberately ignored: the current playhead is the initial cut.
        double initial = Math.Clamp(Math.Round(cursor, 3), min, max);
        Status.Text = "点击落刀，← → 微调 1 毫秒，Shift 加方向键微调 10 毫秒，Enter 确认，Esc 取消";
        Chart.BeginSplit(min, max, initial, cut =>
        {
            if (busy || !allRows.Any(item => ReferenceEquals(item.Data, row.Data)) || CurrentPreview == null)
                return;
            try { SplitPreviewDialogueAt(row, Math.Round(cut, 3)); }
            catch (InvalidOperationException error) { Status.Text = error.Message; }
        });
    }

    private void SplitPreviewDialogueAt(TimelineRow row, double cut)
    {
        ValidateSplitPoint(row, cut);
        var track = CurrentPreview!;
        var clips = track.Array("clips");
        var left = row.Data;
        var right = (JsonObject)left.DeepClone();
        string rightId = "preview-voice:" + Guid.NewGuid().ToString("D");
        right["src"] = rightId;
        var source = SavedDialogue(row.Id);
        if (source?["timing"] is { } sourceTiming && (right["timing"] == null || NeedsReview(source)))
            right["timing"] = sourceTiming.DeepClone();
        if (source != null && source.Num("start") <= row.Start && source.Num("end") >= row.End)
            foreach (string key in new[] { "rms_dbfs", "peak_dbfs" })
                right[key] ??= source[key]?.DeepClone();

        bool confirmed = left["timing_confirmation"].Num("start", -1) == row.Start &&
            left["timing_confirmation"].Num("end", -1) == row.End;
        CapturePreview(track);
        left["end"] = cut;
        right["start"] = cut;
        foreach (var clip in new[] { left, right })
        {
            if (confirmed)
                clip["timing_confirmation"] = new JsonObject { ["start"] = clip.Num("start"), ["end"] = clip.Num("end") };
            else
                clip.Remove("timing_confirmation");
        }
        clips.Insert(clips.IndexOf(left) + 1, right);

        foreach (var scene in track.Objects("clips").Where(clip => clip.Flag("virtual_scene") &&
                     clip.Str("virtual_voice_src") == row.Id).ToArray())
        {
            double start = scene.Num("start"), end = scene.Num("end");
            if (start >= cut)
                scene["virtual_voice_src"] = rightId;
            else if (end > cut)
                ReplacePreviewScene(scene, [(start, cut), (cut, end)])[1]["virtual_voice_src"] = rightId;
        }
        RefreshRows();
    }

    private JsonObject? SavedDialogue(string source)
    {
        if (source.StartsWith("sp", StringComparison.Ordinal) && int.TryParse(source.AsSpan(2), out int index) &&
            savedSpeech["speech"] is JsonArray rows && index >= 0 && index < rows.Count)
            return rows[index] as JsonObject;
        return null;
    }

    private static bool NeedsReview(JsonObject? row)
    {
        var timing = row?["timing"];
        var reasons = (timing?["reasons"] as JsonArray ?? []).Select(reason => reason?.ToString()).ToHashSet();
        return timing.Str("range_kind") == "review_only" || reasons.Contains("invalid_segment_bounds") ||
            timing.Str("status") == "review" && (timing?["words"] as JsonArray)?.Count is null or 0 &&
            reasons.Overlaps(["missing_words", "invalid_word_bounds", "alignment_failed", "missing_timestamps"]);
    }

    private bool RequiresTimingReview(JsonObject clip) => NeedsReview(clip) || NeedsReview(SavedDialogue(clip.Str("src")));

    private bool UnresolvedTiming(JsonObject clip)
    {
        var confirmed = clip["timing_confirmation"];
        return RequiresTimingReview(clip) && (confirmed.Num("start", -1) != clip.Num("start") || confirmed.Num("end", -1) != clip.Num("end"));
    }

    private void AlignScene(TimelineRow row, bool outer, bool left = true, bool right = true, bool all = false, bool restore = false)
    {
        if (row.Data.Flag("virtual_scene"))
            return;
        var track = CurrentPreview!;
        var targets = all ? track.Objects("clips").Where(c => c.Str("track") == "scenes" && !c.Flag("virtual_scene")).ToArray()
            : [row.Data];
        var voices = track.Objects("clips").Where(c => c.Str("track") == "voice" && !UnresolvedTiming(c)).ToArray();
        var edits = new List<(JsonObject Clip, double Start, double End, double OriginalStart, double OriginalEnd)>();
        foreach (var target in targets)
        {
            double start = target.Num("start"), end = target.Num("end");
            double originalStart = target["scene_alignment"].Num("original_start", start);
            double originalEnd = target["scene_alignment"].Num("original_end", end);
            double nextStart = start, nextEnd = end;
            if (restore)
            {
                if (left) nextStart = originalStart;
                if (right) nextEnd = originalEnd;
            }
            else
            {
                var matches = voices.Where(voice => outer ? voice.Num("start") < end && voice.Num("end") > start
                    : voice.Num("start") >= start && voice.Num("end") <= end).ToArray();
                if (matches.Length == 0)
                    continue;
                if (left)
                    nextStart = outer ? Math.Max(target["scene_split"].Num("start"), Math.Min(start, matches.Min(v => v.Num("start"))))
                        : matches.Min(v => v.Num("start"));
                if (right)
                    nextEnd = outer ? Math.Min(target["scene_split"].Num("end", double.PositiveInfinity), Math.Max(end, matches.Max(v => v.Num("end"))))
                        : matches.Max(v => v.Num("end"));
            }
            if (nextEnd > nextStart && (nextStart != start || nextEnd != end))
                edits.Add((target, nextStart, nextEnd, originalStart, originalEnd));
        }
        if (edits.Count == 0)
        {
            Status.Text = "所选边界没有可应用的调整";
            return;
        }
        CapturePreview();
        foreach (var edit in edits)
        {
            edit.Clip["start"] = edit.Start;
            edit.Clip["end"] = edit.End;
            edit.Clip["scene_alignment"] = edit.OriginalStart == edit.Start && edit.OriginalEnd == edit.End
                ? null : new JsonObject { ["original_start"] = edit.OriginalStart, ["original_end"] = edit.OriginalEnd };
        }
        RefreshRows();
        Status.Text = $"已调整 {edits.Count} 个场景";
    }

    private void CutDialogueGaps(TimelineRow[] selected)
    {
        var voices = selected.Where(row => row.Kind == "voice").ToArray();
        if (voices.Length < 2 || voices.Any(row => UnresolvedTiming(row.Data)))
            throw new InvalidOperationException("请先核对至少两条选中对白的时间");
        var clips = CurrentPreview!.Objects("clips").ToArray();
        double start = voices.Min(row => row.Start), end = voices.Max(row => row.End), position = start;
        var gaps = new List<(double Start, double End)>();
        foreach (var voice in clips.Where(clip => clip.Str("track") == "voice" && clip.Num("start") < end
                     && clip.Num("end") > start).OrderBy(clip => clip.Num("start")))
        {
            if (voice.Num("start") > position)
                gaps.Add((position, voice.Num("start")));
            position = Math.Max(position, voice.Num("end"));
        }
        var edits = clips.Where(clip => clip.Str("track") == "scenes" &&
            gaps.Any(gap => gap.Start < clip.Num("end") && gap.End > clip.Num("start"))).ToArray();
        if (edits.Length == 0)
            return;
        CapturePreview();
        foreach (var scene in edits)
        {
            position = scene.Num("start");
            end = scene.Num("end");
            var keep = new List<(double Start, double End)>();
            foreach (var gap in gaps.Where(gap => gap.Start < end && gap.End > position))
            {
                if (gap.Start > position)
                    keep.Add((position, gap.Start));
                position = gap.End;
            }
            if (position < end)
                keep.Add((position, end));
            ReplacePreviewScene(scene, keep);
        }
        RefreshRows();
    }

    private void EditRange(TimelineRow row)
    {
        var values = Form("裁剪预览片段", [
            new("原片起点（秒）", row.Start.ToString("F3", CultureInfo.InvariantCulture)),
            new("原片终点（秒）", row.End.ToString("F3", CultureInfo.InvariantCulture))
        ]);
        if (values != null)
            SetRange(row, ParseNumber(values[0]), ParseNumber(values[1]));
    }

    private void ResizeClip(TimelineRow row, bool left, double time)
    {
        if (busy)
            return;
        try
        {
            time = Math.Round(time, 3);
            if (left)
                SetRange(row, time, row.End);
            else
                SetRange(row, row.Start, time);
            if (compactPicture.Count == 0)
            {
                queue = [];
                UpdateSelectionControls();
            }
            Status.Text = $"已调整预览边界 · {row.StartText} – {row.EndText} · Ctrl+S 保存";
        }
        catch (Exception ex) { Status.Text = ex.Message; }
    }

    private (double Min, double Max) DialogueMoveLimits(TimelineRow row)
    {
        if (busy)
            return (0, 0);
        var (min, max) = TrimBounds(row);
        return (Math.Min(0, min - row.Start), Math.Max(0, max - row.End));
    }

    private void ShiftPreviewDialogue(TimelineRow row, double shift)
    {
        if (busy || shift == 0 || !CurrentPreview.Objects("clips").Any(clip => ReferenceEquals(clip, row.Data)))
            return;
        try
        {
            if (playing)
                Pause();
            SetRange(row, row.Start + shift, row.End + shift);
            if (compactPicture.Count == 0)
            {
                queue = [];
                UpdateSelectionControls();
            }
            Status.Text = $"已移动预览对白 · {row.StartText} – {row.EndText} · Ctrl+S 保存";
        }
        catch (Exception ex) { Status.Text = ex.Message; }
    }

    private (double Min, double Max) TrimBounds(TimelineRow row)
    {
        var bounds = row.Data["scene_split"];
        string sourceId = bounds.Str("source", row.Id);
        bool voice = row.Kind == "voice";
        bool review = voice && RequiresTimingReview(row.Data);
        var source = !voice || review ? SourceRows().FirstOrDefault(s => s.Id == sourceId) : null;
        double min = !voice || review ? source?.Start ?? row.Start : 0;
        double max = !voice || review ? source?.End ?? row.End : Duration;
        if (review)
        {
            var reviewRange = (row.Data["timing"]?["review_range"] ?? SavedDialogue(sourceId)?["timing"]?["review_range"]) as JsonArray;
            if (reviewRange is { Count: 2 } && reviewRange[0] is JsonValue left && left.TryGetValue<double>(out double reviewStart) &&
                reviewRange[1] is JsonValue right && right.TryGetValue<double>(out double reviewEnd))
            {
                min = Math.Min(min, reviewStart);
                max = Math.Max(max, reviewEnd);
            }
        }
        if (bounds is JsonObject)
        {
            min = Math.Min(min, bounds.Num("start"));
            max = Math.Max(max, bounds.Num("end"));
            foreach (var neighbor in CurrentPreview!.Objects("clips").Where(c => c != row.Data && c.Str("track") == "scenes"))
            {
                if (neighbor.Num("start") < row.Start)
                    min = Math.Max(min, Math.Min(row.Start, neighbor.Num("end")));
                if (neighbor.Num("end") > row.End)
                    max = Math.Min(max, Math.Max(row.End, neighbor.Num("start")));
            }
        }
        min = Math.Clamp(Math.Min(min, row.Start), 0, Duration);
        max = Math.Clamp(Math.Max(max, row.End), min, Duration);
        return (min, max);
    }

    private (double Min, double Max) TrimLimits(TimelineRow row, bool left)
    {
        var (min, max) = TrimBounds(row);
        double minimumLength = Math.Min(row.End - row.Start, .001);
        return left ? (Math.Min(min, row.Start), Math.Max(row.Start, row.End - minimumLength))
            : (Math.Min(row.End, row.Start + minimumLength), Math.Max(max, row.End));
    }

    private void SetRange(TimelineRow row, double start, double end)
    {
        var (min, max) = TrimBounds(row);
        var bounds = row.Data["scene_split"];
        if (start < min - .0005 || end > max + .0005 || end <= start)
            throw new InvalidOperationException($"区间须位于 {min:F3} – {max:F3} 秒内");
        start = Math.Max(start, min);
        end = Math.Min(end, max);
        if (start == row.Start && end == row.End)
            return;
        CapturePreview();
        row.Data["start"] = start;
        row.Data["end"] = end;
        row.Data.Remove("timing_confirmation");
        row.Data.Remove("scene_alignment");
        if (bounds is JsonObject split)
        {
            split["start"] = Math.Min(start, split.Num("start"));
            split["end"] = Math.Max(end, split.Num("end"));
        }
        if (row.Kind == "voice")
            foreach (var linked in CurrentPreview!.Objects("clips").Where(c =>
                         c.Flag("virtual_scene") && c["scene_split"] == null && c.Str("virtual_voice_src") == row.Id))
            {
                linked["start"] = start;
                linked["end"] = end;
            }
        RefreshRows();
    }

    private void RemoveClips(TimelineRow[] selection, bool confirmation = true)
    {
        if (CurrentPreview is not { } track || confirmation && MessageBox.Show(this, $"从当前预览移除 {selection.Length} 个所选片段？",
                Title, MessageBoxButton.YesNo, MessageBoxImage.Question) != MessageBoxResult.Yes)
            return;
        CapturePreview(track);
        var ids = selection.Select(row => row.Id).ToHashSet();
        var clips = track.Array("clips");
        foreach (var clip in clips.OfType<JsonObject>().Where(c => ids.Contains(c.Str("src")) ||
                     ids.Contains(c.Str("virtual_voice_src"))).ToArray())
        {
            ids.Add(clip.Str("src"));
            clips.Remove(clip);
        }
        if (track["play_order"] is JsonArray order)
            foreach (var item in order.Where(item => ids.Contains(item?.ToString() ?? "")).ToArray())
                order.Remove(item);
        RefreshRows();
    }

    private void AddAdjacent(TimelineRow row, bool left, int count)
    {
        if (count is < 1 or > 100)
            throw new InvalidOperationException("数量须为 1–100");
        var track = CurrentPreview!;
        var hidden = (track["hidden"] as JsonArray ?? []).Select(value => value?.ToString()).ToHashSet();
        var scenes = SourceRows().Where(s => s.Kind == "scenes" && s.Id != row.Data["scene_split"].Str("source", row.Id) &&
            !hidden.Contains("scenes:" + s.Category));
        scenes = left ? scenes.Where(s => s.End <= row.Start).OrderByDescending(s => s.End)
            : scenes.Where(s => s.Start >= row.End).OrderBy(s => s.Start);
        var additions = NewAssociationSources(track, scenes.Take(count));
        if (additions.Length > 0)
        {
            CapturePreview(track);
            foreach (var scene in additions)
                AddPreviewClip(track, ClipFrom(scene));
            RefreshRows();
        }
        Status.Text = $"已加入 {additions.Length} 个相邻场景";
    }

    private void AddSceneAtTime(JsonObject track, double time)
    {
        if (!ReferenceEquals(track, CurrentPreview) || time < 0 || time >= Duration)
            return;
        var sources = SourceRows().Where(row => row.Kind == "scenes" && row.Start <= time && time < row.End)
            .OrderByDescending(row => row.Start).ToArray();
        var occupied = track.Objects("clips").Where(clip => clip.Str("track") == "scenes")
            .Select(clip => (Start: clip.Num("start"), End: clip.Num("end")))
            .OrderBy(range => range.Start).ToArray();
        var additions = new List<JsonObject>();
        var usedIds = track.Objects("clips").Select(clip => clip.Str("src")).ToHashSet();

        foreach (var source in sources)
        {
            var available = new List<(double Start, double End)> { (source.Start, source.End) };
            foreach (var range in occupied)
            {
                available = available.SelectMany(interval =>
                {
                    if (range.End <= interval.Start || range.Start >= interval.End)
                        return [interval];
                    var pieces = new List<(double Start, double End)>();
                    if (range.Start > interval.Start)
                        pieces.Add((interval.Start, range.Start));
                    if (range.End < interval.End)
                        pieces.Add((range.End, interval.End));
                    return pieces;
                }).ToList();
            }

            foreach (var interval in available.Where(range => range.End - range.Start >= .001))
            {
                var clip = ClipFrom(source);
                if (interval.Start != source.Start || interval.End != source.End || !usedIds.Add(source.Id))
                    SetPreviewScenePiece(clip, source.Id, interval.Start, interval.End);
                additions.Add(clip);
                occupied = occupied.Append(interval).OrderBy(range => range.Start).ToArray();
            }
        }

        if (additions.Count > 0)
        {
            CapturePreview(track);
            foreach (var clip in additions)
                AddPreviewClip(track, clip);
            RefreshRows();
        }
        Status.Text = additions.Count > 0 ? $"已引用当前场景，可用区间共 {additions.Count} 段" : "当前位置没有可补入的场景区间";
    }

    private void AddOverlappingSources(TimelineRow row)
    {
        var target = CurrentPreview!;
        var hidden = (target["hidden"] as JsonArray ?? []).Select(item => item?.ToString()).ToHashSet();
        var candidates = SourceRows().Where(source => source.Kind != row.Kind && source.Kind != "events" &&
            source.Start < row.End && source.End > row.Start && !hidden.Contains(source.Kind + ":" + source.Category)
            && (source.Kind != "voice" || !UnresolvedTiming(source.Data)));
        var additions = NewAssociationSources(target, candidates, row);
        if (additions.Length > 0)
        {
            CapturePreview(target);
            foreach (var source in additions)
                AddPreviewClip(target, ClipFrom(source));
            RefreshRows();
        }
        Status.Text = $"已加入 {additions.Length} 个相关片段";
    }

    private TimelineRow[] NewAssociationSources(JsonObject track, IEnumerable<TimelineRow> candidates, TimelineRow? anchor = null)
    {
        var clips = track.Objects("clips").ToArray();
        var ids = clips.Select(clip => clip.Str("src")).ToHashSet();
        var roots = new Dictionary<string, string>();
        foreach (var scene in Scenes.Objects("scenes"))
        {
            string parent = scene["source_scene"].Str("idx");
            if (parent.Length > 0)
                roots["sc" + scene.Str("idx")] = "sc" + parent;
        }

        string Root(string id) => roots.GetValueOrDefault(id, id);
        var sceneCopies = clips.Where(clip => clip.Str("track") == "scenes" && !clip.Flag("virtual_scene"))
            .Select(clip => (Root: Root(clip["scene_split"].Str("source", clip.Str("src"))),
                Start: clip.Num("start"), End: clip.Num("end"))).ToList();
        var virtualScenes = clips.Where(clip => clip.Str("track") == "scenes" && clip.Flag("virtual_scene"))
            .Select(clip => (Start: clip.Num("start"), End: clip.Num("end"))).ToArray();
        var additions = new List<TimelineRow>();
        foreach (var source in candidates)
        {
            if (ids.Contains(source.Id))
                continue;
            if (source.Kind == "scenes")
            {
                string root = Root(source.Id);
                if (sceneCopies.Any(copy => copy.Root == root && copy.Start < source.End && copy.End > source.Start))
                    continue;
                double start = Math.Max(source.Start, anchor?.Start ?? source.Start);
                double end = Math.Min(source.End, anchor?.End ?? source.End);
                if (end > start && virtualScenes.Any(scene => scene.Start <= start && scene.End >= end))
                    continue;
                sceneCopies.Add((root, source.Start, source.End));
            }
            ids.Add(source.Id);
            additions.Add(source);
        }
        return additions.ToArray();
    }

    private (JsonObject Track, JsonObject[] Clips)[] PreviewAssociations(string source)
    {
        var tracks = previews.Objects("tracks").ToArray();
        var matches = tracks.SelectMany(track => track.Objects("clips")).Where(clip => clip.Str("src") == source).ToArray();
        return tracks.Select(track =>
        {
            var clips = track.Objects("clips").ToArray();
            var related = clips.Where(clip => clip.Str("src") == source || matches.Any(other =>
                other.Str("track") != clip.Str("track") && other.Num("start") < clip.Num("end") &&
                other.Num("end") > clip.Num("start"))).ToHashSet();
            var voices = related.Where(clip => clip.Str("track") == "voice").Select(clip => clip.Str("src")).ToHashSet();
            foreach (var virtualClip in related.Where(clip => clip.Str("src") == source && clip.Flag("virtual_scene")).ToArray())
                foreach (var voice in clips.Where(clip => clip.Str("track") == "voice" && clip.Str("src") == virtualClip.Str("virtual_voice_src")))
                {
                    related.Add(voice);
                    voices.Add(voice.Str("src"));
                }
            related.UnionWith(clips.Where(clip => clip.Flag("virtual_scene") && voices.Contains(clip.Str("virtual_voice_src"))));
            return (Track: track, Clips: related.ToArray());
        }).Where(group => group.Clips.Length > 0).ToArray();
    }

    private void RemoveSourceAssociations(TimelineRow row)
    {
        var updates = PreviewAssociations(row.Id);
        int count = updates.Sum(group => group.Clips.Length);
        if (count < 2)
            return;

        MessageBoxResult response;
        Chart.HighlightAssociationRemoval(updates.SelectMany(group => group.Clips));
        try
        {
            // Let WPF render the highlighted clips before opening the modal confirmation.
            response = Dispatcher.Invoke(() => MessageBox.Show(this,
                $"将在预览轨道库的 {updates.Length} 条受影响预览轨中，移除共 {count} 个与当前片段关联的预览片段。\n只移除片段，不会删除预览轨或预览文件；可在各受影响预览轨中撤销。",
                Title, MessageBoxButton.YesNo, MessageBoxImage.Question), DispatcherPriority.Loaded);
        }
        finally
        {
            Chart.HighlightAssociationRemoval([]);
        }
        if (response != MessageBoxResult.Yes)
            return;
        foreach (var (track, remove) in updates)
        {
            CapturePreview(track);
            var ids = remove.Select(clip => clip.Str("src")).ToHashSet();
            foreach (var clip in remove)
                track.Array("clips").Remove(clip);
            if (track["play_order"] is JsonArray order)
                foreach (var item in order.Where(item => ids.Contains(item?.ToString() ?? "")).ToArray())
                    order.Remove(item);
        }
        RefreshRows();
    }

    private void SetPlayOrder()
    {
        var track = CurrentPreview!;
        var clips = OrderedScenes(allRows.Where(row => row.IsPreview), track).Select(row => row.Id).Distinct().ToArray();
        var values = Form("设置场景播放顺序", [new("按播放顺序填写场景编号，使用逗号分隔", string.Join(", ", clips))]);
        if (values == null)
            return;
        var order = values[0].Split(',', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries);
        if (order.Length != clips.Length || !order.ToHashSet().SetEquals(clips))
            throw new InvalidOperationException("请为每个场景填写一次编号");
        CapturePreview(track);
        track["play_order"] = new JsonArray(order.Select(id => (JsonNode?)JsonValue.Create(id)).ToArray());
        RefreshRows();
    }

    private async void WriteBackText(TimelineRow row)
    {
        await Run(async () =>
        {
            if (dirty.Contains("voice"))
                throw new InvalidOperationException("请先保存源对白标注");
            var source = SourceRows().FirstOrDefault(s => s.Id == row.Id && s.Kind == "voice");
            if (source == null || MessageBox.Show(this, $"将以下文字写回源对白？\n\n{row.Label}", Title,
                    MessageBoxButton.YesNo, MessageBoxImage.Question) != MessageBoxResult.Yes)
                return;
            speechState = await session!.Save("speech-document", new JsonObject
            {
                ["revision"] = speechState.Str("revision"),
                ["text_updates"] = new JsonArray(new JsonObject { ["src"] = row.Id, ["text"] = row.Label, ["expected_text"] = source.Label })
            });
            savedSpeech = (JsonObject)Speech.DeepClone();
            // Old source snapshots contain the previous transcription and cannot be replayed.
            for (var node = history.First; node != null;)
            {
                var next = node.Next;
                if (node.Value.Key == "voice")
                    history.Remove(node);
                node = next;
            }
            CapturePreview();
            row.Data.Remove("text_pending");
            RefreshRows();
        });
    }

    private void ConfirmTiming(TimelineRow row)
    {
        if (MessageBox.Show(this, $"确认已试听并核对 {row.StartText} – {row.EndText} 的对白起止？",
                Title, MessageBoxButton.YesNo, MessageBoxImage.Question) != MessageBoxResult.Yes)
            return;
        CapturePreview();
        row.Data["timing_confirmation"] = new JsonObject { ["start"] = row.Start, ["end"] = row.End };
        RefreshRows();
    }

    private void AddVirtualScene(TimelineRow row)
    {
        var track = CurrentPreview!;
        if (UnresolvedTiming(row.Data))
            throw new InvalidOperationException("请先试听并确认这条对白的时间");
        if (track.Objects("clips").Any(clip => clip.Str("track") == "scenes" &&
                clip.Num("start") < row.End && clip.Num("end") > row.Start))
            throw new InvalidOperationException("已有场景覆盖这条对白");
        CapturePreview(track);
        AddPreviewClip(track, new JsonObject
        {
            ["src"] = "virtual-scene:" + Guid.NewGuid().ToString("D"), ["track"] = "scenes",
            ["sub"] = "dialogue", ["label"] = "对白画面 · " + row.Label, ["color"] = "#185fa5", ["tip"] = row.Label,
            ["start"] = row.Start, ["end"] = row.End, ["virtual_scene"] = true, ["virtual_voice_src"] = row.Id
        });
        RefreshRows();
    }

    private static void SetPlayer(JsonObject row, JsonObject? player, bool preview)
    {
        row["player_id"] = player?["id"]?.DeepClone();
        if (preview)
        {
            row["player_name"] = player.Str("name");
            row["player_color"] = player.Str("color");
        }
    }

    private void Annotate(TimelineRow row)
    {
        var players = AvailablePlayers().ToArray();
        var names = players.Select(player => player.Str("name")).Prepend("未分配").ToArray();
        string player = players.FirstOrDefault(p => p.Str("id") == row.Data.Str("player_id")).Str("name", names[0]);
        var entries = Emotions.OrderByDescending(entry => entry.Value.Flag("common")).ToArray();
        string[] emotions = entries.Select(entry => entry.Value.Str("label")).Prepend("无标记").ToArray();
        string[] keys = entries.Select(entry => entry.Key).Prepend("").ToArray();
        int current = System.Array.IndexOf(keys, row.Data.Str("emotion"));
        bool canAssign = CanAssignPlayer(row);
        var values = Form("标注对白", [new("玩家", player, canAssign ? names : [player]),
            new("表情", emotions[Math.Max(0, current)], emotions)]);
        if (values == null)
            return;
        CaptureDialogueEdit(row);
        if (canAssign && values[0] != player)
            AssignDialoguePlayer(row, players.FirstOrDefault(p => p.Str("name") == values[0]));
        int emotion = System.Array.IndexOf(emotions, values[1]);
        row.Data["emotion"] = emotion <= 0 ? null : JsonValue.Create(keys[emotion]);
        RefreshRows();
    }

    private void ManagePlayer()
    {
        var players = Speech.Objects("players").ToArray();
        var choices = players.Select(player => player.Str("name")).Prepend("新建玩家").ToArray();
        var pick = Form("项目玩家", [new("玩家", choices[0], choices)]);
        if (pick == null)
            return;
        var player = players.FirstOrDefault(p => p.Str("name") == pick[0]);
        var values = Form("设置玩家", [new("名称", player.Str("name")),
            new("玩家颜色", player.Str("color", "#185fa5"), PlayerColor: true)]);
        if (values == null)
            return;
        if (values[0].Length is 0 or > 80 || players.Any(p => p != player && p.Str("name") == values[0])
            || !Regex.IsMatch(values[1], "^#[0-9a-fA-F]{6}$"))
            throw new InvalidOperationException("请填写唯一的玩家名称和有效颜色");
        Capture("voice");
        if (player == null)
        {
            player = new JsonObject { ["id"] = (long)players.Select(p => p.Num("id")).DefaultIfEmpty(0).Max() + 1 };
            Speech.Array("players").Add(player);
        }
        player["name"] = values[0];
        player["color"] = values[1].ToLowerInvariant();
        RefreshRows();
        Status.Text = "玩家设置已修改，使用「保存」写入项目";
    }

    private void BindPlayerVoiceGroup(JsonObject player, string[] assigned, string group)
    {
        Capture("voice");
        if (Speech["voice_bindings"] is not JsonObject bindings)
            Speech["voice_bindings"] = bindings = new JsonObject();
        foreach (string previous in assigned.Where(previous => previous != group))
            bindings.Remove(previous);
        if (group.Length > 0)
        {
            RegisterPlayer(player);
            bindings[group] = player["id"]!.DeepClone();
        }

        var changed = assigned.Append(group).Where(key => key.Length > 0).ToHashSet();
        foreach (var row in Speech.Objects("speech").Where(row => changed.Contains(row.Str("speaker"))))
            row["player_id"] = EffectiveGroupPlayer(row)?.DeepClone();
        RefreshRows();
    }

    private JsonNode? EffectiveGroupPlayer(JsonObject row) =>
        row.ContainsKey("player_override_id") ? row["player_override_id"] :
        (Speech["voice_bindings"] as JsonObject)?[row.Str("speaker")] ?? row["manual_player_id"];
}

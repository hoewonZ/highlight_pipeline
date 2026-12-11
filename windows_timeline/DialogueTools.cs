using System.Globalization;
using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media.Imaging;

namespace WindowsTimeline;

public partial class TimelineWindow
{
    private JsonObject? emotionMap;
    private TimelineRow? highlightedDialogue;
    private TimelineRow[] followingRows = [];
    private double[] followingMaxEnds = [];
    private bool refreshingSpeech;
    private JsonObject globalPlayers = new();
    private string selectedPlayerProfile = "";
    private bool updatingPlayerProfiles;
    private readonly Dictionary<string, long> globalPlayerIds = new(StringComparer.Ordinal);
    private JsonObject Emotions => emotionMap ??= JsonNode.Parse(
        File.ReadAllText(Path.Combine(root, "pipeline", "emotions.json")))!.AsObject();

    private async Task RefreshSavedDialogueOnFocus()
    {
        if (refreshingSpeech || busy || session is not { } active)
            return;
        refreshingSpeech = true;
        try
        {
            await ReadGlobalPlayerSettings(active);
            if (active != session || busy || dirty.Contains("voice"))
                return;
            var loaded = await active.Read("speech-document");
            if (active != session || busy || dirty.Contains("voice") || loaded.Str("revision") == speechState.Str("revision"))
                return;
            SetSavedSpeech(loaded);
            RefreshRows();
            Status.Text = "已读取更新后的源对白";
        }
        catch (Exception error)
        {
            if (active == session)
                Status.Text = error.Message;
        }
        finally
        {
            refreshingSpeech = false;
        }
    }

    private void SetSavedSpeech(JsonObject loaded)
    {
        speechState = loaded;
        savedSpeech = (JsonObject)Speech.DeepClone();
        for (var node = history.First; node != null;)
        {
            var next = node.Next;
            if (node.Value.Key == "voice")
                history.Remove(node);
            node = next;
        }
    }

    private void SetDialogueFollowRows(IEnumerable<TimelineRow> rows)
    {
        if (highlightedDialogue != null)
            highlightedDialogue.IsCurrentDialogue = false;
        highlightedDialogue = null;
        followingRows = rows.ToArray();
        followingMaxEnds = new double[followingRows.Length];
        double maximum = 0;
        for (int i = 0; i < followingRows.Length; i++)
            followingMaxEnds[i] = maximum = Math.Max(maximum, followingRows[i].End);
    }

    private void FollowCurrentDialogue()
    {
        double time = cursor - (dialogueView != "source" && audioReady ? PlaybackOffset(cursor) : 0);
        TimelineRow? current = null;
        int lo = 0, hi = followingRows.Length;
        while (lo < hi)
        {
            int mid = lo + (hi - lo) / 2;
            if (followingRows[mid].Start <= time)
                lo = mid + 1;
            else
                hi = mid;
        }
        for (int i = lo - 1; i >= 0 && followingMaxEnds[i] > time; i--)
            if (followingRows[i].End > time)
            {
                current = followingRows[i];
                break;
            }
        if (ReferenceEquals(current, highlightedDialogue))
            return;
        if (highlightedDialogue != null)
            highlightedDialogue.IsCurrentDialogue = false;
        highlightedDialogue = current;
        if (current != null)
        {
            current.IsCurrentDialogue = true;
            if (FollowDialogue.IsChecked == true && System.Windows.Input.Keyboard.FocusedElement is not TextBox)
                DialogueCards.ScrollIntoView(current);
        }
    }

    private bool DialogueMatches(TimelineRow row)
    {
        if (row.Kind != "voice")
            return true;
        if (speakerFilter == "玩家" && !row.Category.StartsWith("player", StringComparison.Ordinal) ||
            speakerFilter == "NPC" && row.Category != "npc" ||
            speakerFilter == "其他" && (row.Category.StartsWith("player", StringComparison.Ordinal) || row.Category == "npc") ||
            speakerFilter.StartsWith("玩家 · ", StringComparison.Ordinal) && row.PlayerCaption != speakerFilter[5..])
            return false;
        if (emotionFilter != "" && row.Data.Str("emotion", "无标记") != emotionFilter)
            return false;
        if (dialogueStateFilter == "文字待确认" && !row.Data.Flag("text_pending") ||
            dialogueStateFilter == "时间待复核" && !UnresolvedTiming(row.Data))
            return false;
        return minimumVolume <= -120 || row.IsPreview || !row.Category.StartsWith("player", StringComparison.Ordinal) ||
            row.Data["rms_dbfs"] == null || row.Data.Num("rms_dbfs", -120) >= minimumVolume;
    }

    private void FilterDialogues()
    {
        var labels = new[] { "不限表情", "无标记" }.Concat(Emotions.Select(entry => entry.Value.Str("label"))).ToArray();
        var roles = new[] { "全部", "玩家", "NPC", "其他" }.Concat(allRows.Where(row => row.IsDialogue &&
                (row.PlayerName.Length > 0 || row.Data.Str("player_name").Length > 0))
            .Select(row => "玩家 · " + row.PlayerCaption).Distinct().Order()).ToArray();
        string[] states = ["不限状态", "文字待确认", "时间待复核"];
        var values = Form("筛选对白", [
            new("对白类型", roles.Contains(speakerFilter) ? speakerFilter : roles[0], roles),
            new("表情", emotionFilter == "" ? labels[0] : emotionFilter == "无标记" ? labels[1] : Emotions[emotionFilter].Str("label"), labels),
            new("识别对白最低音量（dBFS）", minimumVolume.ToString(CultureInfo.InvariantCulture)),
            new("复核状态", dialogueStateFilter == "" ? states[0] : dialogueStateFilter, states)
        ]);
        if (values == null)
            return;
        double minimum = ParseNumber(values[2]);
        if (minimum is < -120 or > 0)
            throw new InvalidOperationException("最低音量须在 -120 到 0 dBFS 内");
        speakerFilter = values[0] == "全部" ? "" : values[0];
        emotionFilter = values[1] == labels[0] ? "" : values[1] == labels[1] ? "无标记"
            : Emotions.First(entry => entry.Value.Str("label") == values[1]).Key;
        minimumVolume = minimum;
        dialogueStateFilter = values[3] == states[0] ? "" : values[3];
        RefreshDialogueCards(resetScroll: true);
    }

    private void Overlaps()
    {
        if (CurrentPreview == null)
        {
            Status.Text = "请先打开一条预览轨道";
            return;
        }
        var voices = allRows.Where(row => row.IsPreview && row.Kind == "voice").ToArray();
        var pairs = new List<(TimelineRow First, TimelineRow Second)>();
        for (int i = 0; i < voices.Length; i++)
            for (int j = i + 1; j < voices.Length && voices[j].Start < voices[i].End; j++)
                pairs.Add((voices[i], voices[j]));
        if (pairs.Count == 0)
        {
            Status.Text = "当前预览未发现对白时间重叠";
            return;
        }
        var labels = pairs.Select((pair, index) =>
            $"{index + 1}. {pair.Second.StartText} · {pair.First.Label} / {pair.Second.Label}").ToArray();
        var values = Form("预览对白重叠检查", [new("重叠区间", labels[0], labels)], "定位");
        if (values == null)
            return;
        var selected = pairs[System.Array.IndexOf(labels, values[0])];
        SeekTo(selected.Second.Start);
        SelectRows([selected.First, selected.Second]);
    }

    private void BatchDialogues()
    {
        var selected = DialoguePane.Visibility == Visibility.Visible
            ? DialogueCards.Items.OfType<TimelineRow>().Where(row => row.IsPreview).ToArray()
            : Rows.SelectedItems.Cast<TimelineRow>().Where(row => row.IsPreview && row.Kind == "voice").ToArray();
        if (selected.Length == 0)
            selected = Rows.Items.OfType<TimelineRow>().Where(row => row.IsPreview && row.Kind == "voice").ToArray();
        if (selected.Length == 0)
        {
            Status.Text = "当前视图没有预览对白";
            return;
        }
        var values = Form("批量编辑预览对白",
            selected.Select((row, index) => new Field($"{index + 1}. {row.StartText} · {row.Data.Str("player_name", row.Category)}", row.Label)).ToArray());
        if (values == null)
            return;
        if (values.Any(text => text.Length is 0 or > 10000))
            throw new InvalidOperationException("对白文字不能为空且不能超过 10000 字");
        var changes = selected.Zip(values).Where(pair => pair.First.Label != pair.Second).ToArray();
        if (changes.Length == 0)
            return;
        CapturePreview();
        foreach (var (row, text) in changes)
            row.Data["label"] = text;
        RefreshRows();
        Status.Text = $"已修改 {changes.Length} 句预览对白";
    }

    private async Task ReadGlobalPlayerSettings(ProjectSession active)
    {
        try
        {
            string route = "player-settings" + (selectedPlayerProfile.Length == 0 ? "" :
                "?profile=" + Uri.EscapeDataString(selectedPlayerProfile));
            var loaded = await active.Read(route);
            if (active == session && !JsonNode.DeepEquals(globalPlayers, loaded))
            {
                globalPlayers = loaded;
                updatingPlayerProfiles = true;
                try
                {
                    var profiles = loaded.Objects("profiles").Select(p => new TimelineView(p.Str("slot"), p.Str("name"))).ToArray();
                    PlayerProfilePicker.ItemsSource = profiles;
                    PlayerProfilePicker.SelectedItem = profiles.FirstOrDefault(p => p.Key == loaded.Str("profile_slot"));
                }
                finally { updatingPlayerProfiles = false; }
                ResetExpressions();
                ResizeOverlay(this, new RoutedEventArgs());
                RefreshDialogueCards();
            }
        }
        catch (Exception error) when (error is IOException or System.Net.Http.HttpRequestException or
                                      OperationCanceledException or ObjectDisposedException or System.Text.Json.JsonException)
        {
            if (active == session)
                Status.Text = $"全局玩家配置读取失败：{error.Message}";
        }
    }

    private async void ChangePlayerProfile(object sender, SelectionChangedEventArgs e)
    {
        if (updatingPlayerProfiles || session is not { } active || PlayerProfilePicker.SelectedItem is not TimelineView profile)
            return;
        selectedPlayerProfile = profile.Key;
        await ReadGlobalPlayerSettings(active);
    }

    private IEnumerable<JsonObject> AvailablePlayers()
    {
        var players = Speech.Objects("players").ToArray();
        var names = players.Select(player => player.Str("name")).ToHashSet();
        var ids = players.Select(player => player.Str("id")).ToHashSet();
        long next = Math.Max((long)players.Select(player => player.Num("id")).DefaultIfEmpty().Max(),
            globalPlayerIds.Values.DefaultIfEmpty().Max()) + 1;
        foreach (var player in players)
            yield return player;
        foreach (var profile in globalPlayers.Objects("players"))
        {
            string name = profile.Str("name").Trim();
            if (name.Length == 0 || !names.Add(name))
                continue;
            if (!globalPlayerIds.TryGetValue(name, out long id) || ids.Contains(id.ToString(CultureInfo.InvariantCulture)))
                globalPlayerIds[name] = id = next++;
            ids.Add(id.ToString(CultureInfo.InvariantCulture));
            yield return new JsonObject { ["id"] = id, ["name"] = name, ["color"] = profile.Str("color") };
        }
    }

    private void RegisterPlayer(JsonObject? player)
    {
        if (player != null && player.Parent == null)
            Speech.Array("players").Add(player);
    }

    private void ShowSceneFrame(TimelineRow row)
    {
        var scene = row.IsPreview ? SourceRows().FirstOrDefault(s =>
            s.Id == row.Data["scene_split"].Str("source", row.Id))?.Data : row.Data;
        if (scene == null)
            return;
        var names = (scene["frames"] as JsonArray)?.Select(name => name?.ToString() ?? "").ToArray()
            ?? [$"scene_{(long)scene.Num("idx"):000}.jpg"];
        string frameDirectory = Path.Combine(Path.GetDirectoryName(result!)!, "tmp", "frames");
        var images = names.Select(name => Path.Combine(frameDirectory, Path.GetFileName(name)))
            .Where(path => File.Exists(path) && new[] { ".jpg", ".jpeg", ".png", ".webp" }.Contains(Path.GetExtension(path).ToLowerInvariant()))
            .Select(path =>
            {
                var bitmap = new BitmapImage();
                bitmap.BeginInit();
                bitmap.DecodePixelWidth = 640;
                bitmap.CacheOption = BitmapCacheOption.OnLoad;
                bitmap.UriSource = new Uri(path);
                bitmap.EndInit();
                return new Image { Source = bitmap, MaxHeight = 340, Margin = new Thickness(0, 0, 0, 8) };
            }).ToArray();
        if (images.Length == 0)
        {
            Status.Text = "项目中没有这个场景的参考帧";
            return;
        }
        var panel = new StackPanel { Margin = new Thickness(12) };
        panel.Children.Add(new TextBlock { Text = row.Label, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 0, 0, 8) });
        foreach (var image in images)
            panel.Children.Add(image);
        new Window
        {
            Owner = this, Title = "场景参考帧", Width = 660, Height = 440, ShowInTaskbar = false,
            WindowStartupLocation = WindowStartupLocation.CenterOwner,
            Content = new ScrollViewer { Content = panel, VerticalScrollBarVisibility = ScrollBarVisibility.Auto }
        }.ShowDialog();
    }
}

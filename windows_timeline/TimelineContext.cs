using System.Globalization;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Threading;

namespace WindowsTimeline;

public partial class TimelineWindow
{
    private int adjacentCount = 1;

    private void OpenTimelineContext(TimelineRow? row, bool selectionOnly, double time, bool ruler, TimelineSurface.LaneKey? dialogueLane)
    {
        if (busy || session == null)
            return;
        Chart.CancelSplit();
        var menu = new ContextMenu { PlacementTarget = Chart, Placement = PlacementMode.MousePoint };
        if (row is { IsDialogue: true })
        {
            var overlap = Chart.OverlappingDialoguesAt(Mouse.GetPosition(Chart));
            if (overlap.Length > 1)
            {
                var choose = new MenuItem { Header = "重叠对白 · 选择片段" };
                foreach (var clip in overlap)
                    AddContext(choose, $"{clip.StartText} – {clip.EndText}  {clip.Label}", () => ActivateTimelineClip(clip));
                menu.Items.Add(choose);
            }
        }
        if (row is { IsPreview: true } || selectionOnly)
            PreviewContext(menu, row, time);
        else if (row is { Kind: "scenes" })
            SourceSceneContext(menu, row, time);
        if (dialogueLane is { } lane && CurrentPreview is { } track && time >= 0 && time < Duration)
            AddContext(menu, "添加对白…", () =>
            {
                var player = Chart.DialogueLanePlayer(lane);
                menu.IsOpen = false;
                Dispatcher.Invoke(() => AddPreviewDialogue(track, time, lane.Category, player), DispatcherPriority.Loaded);
            });
        if (ruler && time >= 0 && time < Duration && videoPath != null)
        {
            long point = (long)Math.Round(time * 1000);
            bool exists = previews.Objects("audio_sync_points").Any(item => item.Num("time_ms") == point);
            AddContext(menu, exists ? "编辑偏移" : "添加偏移", () => OpenOffsetEditor(point));
        }
        if (menu.Items.Count > 0)
            menu.IsOpen = true;
    }

    private void OpenRowMenu(object sender, ContextMenuEventArgs e)
    {
        bool dialogue = ReferenceEquals(sender, DialogueCards);
        var host = dialogue ? (Selector)DialogueCards : Rows;
        var menu = host.ContextMenu;
        menu.Items.Clear();
        if (!busy && session != null && host.SelectedItem is TimelineRow row)
        {
            Chart.CancelSplit();
            if (row.IsDialogue)
                DialogueContext(menu, row);
            else if (row.IsPreview)
                PreviewContext(menu, row);
            else if (row.Kind == "scenes")
                SourceSceneContext(menu, row);
            if (!dialogue)
            {
                AddContext(menu, "试听此片段", () => PlayIntervals(PlaybackRanges(row)));
                if (row.IsPreview && row.IsDialogue)
                    AddContext(menu, "输入裁剪区间…", () => EditRange(row));
                if (row.Kind == "scenes")
                    AddContext(menu, "查看参考帧…", () => ShowSceneFrame(row));
            }
        }
        if (menu.Items.Count == 0)
            e.Handled = true;
    }

    private void SourceSceneContext(ContextMenu menu, TimelineRow row, double? time = null)
    {
        AddSplitCommands(menu, row, time);
        AddContext(menu, "重新标记分类…", () => EditCategory(row));
    }

    private void AddSplitCommands(ContextMenu menu, TimelineRow row, double? time)
    {
        bool canSplit = CanSplitClip(row);
        AddContext(menu, "分割区间", () => StartSceneSplit(row, time), canSplit);
        AddContext(menu, "输入精确分割点…", () => SplitScene(row, time), canSplit);
    }

    private void PreviewContext(ContextMenu menu, TimelineRow? row, double? time = null)
    {
        var chosen = Rows.SelectedItems.OfType<TimelineRow>().Where(item => item.IsPreview).ToArray();
        if (chosen.Length > 0 && (row == null || chosen.Contains(row)))
        {
            AddContext(menu, $"删除选中片段（{chosen.Length}）", () => RemoveClips(chosen, false));
            if ((row == null || row.IsDialogue) && chosen.Count(item => item.IsDialogue) >= 2)
                AddContext(menu, "切掉选中语音之间的空白", () => CutDialogueGaps(chosen));
            if (row != null)
                menu.Items.Add(new Separator());
        }
        if (row == null)
        {
            if (time is double blankTime && CurrentPreview is { } preview && ViewKey == preview.Str("id"))
                AddContext(menu, "引用当前场景", () => AddSceneAtTime(preview, blankTime));
            return;
        }
        AddContext(menu, "关联", () => AddOverlappingSources(row));
        if (row.Kind == "scenes")
            AddSplitCommands(menu, row, time);
        if (row.IsDialogue)
        {
            AddContext(menu, "单句字幕样式", () => EditLineSubtitle(row));
            AddDialogueSplitCommand(menu, row, time);
        }
        if (row.Kind is "scenes" or "voice")
            AddContext(menu, "输入裁剪区间…", () => EditRange(row));
        AddContext(menu, "仅移除当前片段", () => RemoveClips([row], false));
        if (row.IsDialogue && RequiresTimingReview(row.Data))
            AddContext(menu, "试听后确认当前对白时间", () => ConfirmTiming(row));
        int associated = PreviewAssociations(row.Id).Sum(group => group.Clips.Length);
        if (associated > 1)
        {
            menu.Items.Add(new Separator());
            AddContext(menu, $"删除关联（{associated}）", () => RemoveSourceAssociations(row));
        }
        if (row.IsDialogue)
        {
            menu.Items.Add(new Separator());
            AddContext(menu, "补充虚拟场景", () => AddVirtualScene(row));
        }
        if (row.Kind != "scenes" || row.Data.Flag("virtual_scene"))
            return;
        menu.Items.Add(new Separator());
        AddContext(menu, "全场景外对齐", () => AlignScene(row, true, all: true));
        AddContext(menu, "向外对齐（左右）", () => AlignScene(row, true));
        AddContext(menu, "向内对齐（左右）", () => AlignScene(row, false));
        var side = new MenuItem { Header = "单侧对齐" };
        AddContext(side, "左外对齐", () => AlignScene(row, true, right: false));
        AddContext(side, "右外对齐", () => AlignScene(row, true, left: false));
        AddContext(side, "左内对齐", () => AlignScene(row, false, right: false));
        AddContext(side, "右内对齐", () => AlignScene(row, false, left: false));
        menu.Items.Add(side);
        if (row.Data["scene_alignment"] is JsonObject original)
        {
            menu.Items.Add(new Separator());
            if (row.Start != original.Num("original_start"))
                AddContext(menu, "恢复左侧原始边界", () => AlignScene(row, true, right: false, restore: true));
            if (row.End != original.Num("original_end"))
                AddContext(menu, "恢复右侧原始边界", () => AlignScene(row, true, left: false, restore: true));
            AddContext(menu, "恢复场景原始区间", () => AlignScene(row, true, restore: true));
        }
        menu.Items.Add(new Separator());
        var countField = new TextBox { Text = adjacentCount.ToString(CultureInfo.InvariantCulture), Width = 45, MaxLength = 3 };
        var panel = new StackPanel { Orientation = Orientation.Horizontal };
        panel.Children.Add(new Label { Content = "临近场景数量", Target = countField, Padding = new Thickness(0, 2, 8, 2) });
        panel.Children.Add(countField);
        menu.Items.Add(new MenuItem { Header = panel, StaysOpenOnClick = true, Focusable = false });
        void Adjacent(bool left)
        {
            if (!int.TryParse(countField.Text, out int count) || count is < 1 or > 100)
                throw new InvalidOperationException("临近场景数量须为 1–100");
            adjacentCount = count;
            AddAdjacent(row, left, count);
        }
        AddContext(menu, "关联左侧临近场景", () => Adjacent(true));
        AddContext(menu, "关联右侧临近场景", () => Adjacent(false));
    }


    private void DialogueContext(ContextMenu menu, TimelineRow row)
    {
        if (row.IsPreview)
        {
            AddContext(menu, "单句字幕样式", () => EditLineSubtitle(row));
            AddDialogueSplitCommand(menu, row);
            if (RequiresTimingReview(row.Data))
                AddContext(menu, "试听后确认当前对白时间", () => ConfirmTiming(row));
            if (HasSync)
                AddContext(menu, "试听偏移后对白", () => PlayIntervals(PlaybackRanges(row)));
            if (row.Category.StartsWith("player", StringComparison.Ordinal) && SavedDialogue(row.Id) != null)
                AddContext(menu, "同步文字到源文件", () => WriteBackText(row));
            AddContext(menu, row.Data.Flag("text_pending") ? "取消文本待定" : "标记为文本待定", () =>
            {
                CapturePreview();
                if (row.Data.Flag("text_pending"))
                    row.Data.Remove("text_pending");
                else
                    row.Data["text_pending"] = true;
                RefreshRows();
            });
        }
        bool review = !row.IsPreview && UnresolvedTiming(row.Data);
        var tracks = previews.Objects("tracks").ToArray();
        if (tracks.Length == 0)
        {
            if (review)
            {
                AddContext(menu, "已试听，按当前时间确认并加入新预览轨", () => AddToPreview([row], true));
                AddContext(menu, "加入新预览轨待复核编辑", () => AddToPreview([row], false));
            }
            else
                AddContext(menu, "新建预览轨道并加入", () => AddToPreview([row]));
        }
        var current = CurrentPreview;
        var otherTracks = new MenuItem
        {
            Header = row.IsPreview ? "复制到其他预览轨" : current is null ? "加入预览轨" : "加入其他预览轨"
        };
        foreach (var track in tracks)
        {
            bool added = track.Objects("clips").Any(clip => clip.Str("src") == row.Id);
            bool active = current?.Str("id") == track.Str("id");
            string trackName = "「" + track.Str("name") + "」";
            if (row.IsPreview && active)
                continue; // Already editing this track; there is nothing to add to it.

            // Put the common action at the top level. Secondary destinations
            // no longer make the context menu grow with the number of previews.
            bool primary = !row.IsPreview && (active || tracks.Length == 1);
            ItemsControl destination = primary ? menu : otherTracks;
            string name = active ? "当前预览轨 " + trackName : trackName;
            if (review)
            {
                AddContext(destination, $"已试听，按当前时间确认并加入{name}", () => AddToPreview([row], true, track), !added);
                AddContext(destination, $"加入{name}待复核编辑", () => AddToPreview([row], false, track), !added);
            }
            else
                AddContext(destination, (row.IsPreview ? "复制到" : "加入") + name
                           + (added ? "（已添加）" : ""), () => AddToPreview([row], target: track, keepCurrentView: row.IsPreview), !added);
        }
        if (otherTracks.Items.Count > 0)
            menu.Items.Add(otherTracks);
        if (CanAssignPlayer(row))
        {
            var players = new MenuItem { Header = "分配玩家" };
            if (row.IsGroupedSourceDialogue)
                AddFollowVoiceGroupOption(players, row);
            void Assign(JsonObject? player)
            {
                CaptureDialogueEdit(row);
                AssignDialoguePlayer(row, player);
                RefreshRows();
            }
            AddContext(players, "不分配玩家", () => Assign(null), check: row.Data.Str("player_id") == "");
            foreach (var player in AvailablePlayers())
                AddContext(players, player.Str("name"), () => Assign(player), check: row.Data.Str("player_id") == player.Str("id"));
            menu.Items.Add(players);
        }
        var emotions = new MenuItem { Header = "表情（单选）" };
        void Mark(string? emotion)
        {
            CaptureDialogueEdit(row);
            row.Data["emotion"] = emotion ?? (!row.IsPreview && Speech["player_voice"].Num("count") > 0 ? "playing" : null);
            RefreshRows();
        }
        AddContext(emotions, "默认表情（Playing）", () => Mark(null), check: row.Data.Str("emotion") == "");
        foreach (var emotion in Emotions)
            AddContext(emotions, emotion.Value.Str("name") + " · " + emotion.Value.Str("label"),
                () => Mark(emotion.Key), check: row.Data.Str("emotion", "playing") == emotion.Key);
        menu.Items.Add(emotions);
    }

    private void AddDialogueSplitCommand(ContextMenu menu, TimelineRow row, double? time = null) =>
        AddContext(menu, "分割对白…", () => SplitPreviewDialogue(row, time), CanSplitClip(row));

    private void AddContext(ItemsControl parent, string label, Action handler, bool enabled = true, bool? check = null)
    {
        var item = new MenuItem { Header = label, IsEnabled = enabled, IsCheckable = check.HasValue, IsChecked = check == true };
        item.Click += (_, _) =>
        {
            if (busy)
                return;
            try { handler(); }
            catch (Exception error) { Status.Text = error.Message; }
        };
        parent.Items.Add(item);
    }
}

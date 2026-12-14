using System.Globalization;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace WindowsTimeline;

public partial class TimelineWindow
{
    private sealed record DialoguePlayerChip(JsonObject Profile, string Name, string Badge, SolidColorBrush Brush, Brush Ink);
    private string dialogueView = "source";
    private bool updatingDialoguePane;

    private void ShowDialoguePane(object sender, RoutedEventArgs e)
    {
        SegmentFilters.Visibility = Rows.Visibility = Visibility.Collapsed;
        DialoguePane.Visibility = Visibility.Visible;
        RefreshDialogueCards();
    }

    private void ShowSegmentPane(object sender, RoutedEventArgs e)
    {
        DialoguePane.Visibility = Visibility.Collapsed;
        SegmentFilters.Visibility = Rows.Visibility = Visibility.Visible;
    }

    private void SwitchDialogueView(object sender, RoutedEventArgs e)
    {
        if (sender is RadioButton { Tag: string view })
            dialogueView = view;
        if (updatingDialoguePane || session == null || DialogueCards == null)
            return;
        updatingDialoguePane = true;
        DialogueSearch.Clear();
        DialogueSpeaker.SelectedItem = null;
        DialogueEmotion.SelectedItem = null;
        emotionFilter = speakerFilter = dialogueStateFilter = "";
        minimumVolume = -120;
        DialogueVolume.Value = -120;
        updatingDialoguePane = false;
        RefreshDialogueCards(resetScroll: true);
    }

    private void ChangeDialogueFilters(object sender, RoutedEventArgs e)
    {
        if (!updatingDialoguePane && session != null)
            RefreshDialogueCards(resetScroll: true);
    }

    private void RefreshDialogueCards(bool resetScroll = false)
    {
        if (session == null || DialogueCards == null)
            return;
        var scroller = FindGridScrollViewer(DialogueCards);
        double oldOffset = resetScroll ? 0 : scroller?.VerticalOffset ?? 0;
        var current = CurrentPreview;
        bool usePreview = dialogueView != "source";
        SaveDialogueButton.Visibility = usePreview ? Visibility.Collapsed : Visibility.Visible;
        SavePreviewDialogueButton.Visibility = usePreview ? Visibility.Visible : Visibility.Collapsed;
        var rows = (usePreview ? allRows.Where(row => row.IsPreview && row.IsDialogue) :
            ViewKey == "all" || ViewKey == "voice" ? allRows.Where(row => !row.IsPreview && row.IsDialogue) :
            SourceRows().Where(row => row.IsDialogue)).OrderBy(row => row.Start).ThenBy(row => row.End).ToArray();
        int overlapCount = 0;
        if (dialogueView == "overlaps")
        {
            var overlapping = new HashSet<TimelineRow>();
            for (int i = 0; i < rows.Length; i++)
                for (int j = i + 1; j < rows.Length && rows[j].Start < rows[i].End; j++)
                {
                    overlapping.Add(rows[i]);
                    overlapping.Add(rows[j]);
                    overlapCount++;
                }
            rows = rows.Where(overlapping.Contains).ToArray();
        }
        string role = DialogueSpeaker.SelectedItem as string ?? "全部对白";
        string emotion = (DialogueEmotion.SelectedItem as TimelineView)?.Key ?? "";
        var roles = rows.Select(row => row.DialogueRole).Distinct().Order(StringComparer.CurrentCulture)
            .Prepend("所有玩家").Prepend("全部对白").ToArray();
        var emotions = new[] { new TimelineView("", "全部表情"), new TimelineView("unmarked", "未标注") }
            .Concat(Emotions.Select(pair => new TimelineView(pair.Key, pair.Value.Str("label")))).ToArray();
        updatingDialoguePane = true;
        try
        {
            DialogueSpeaker.ItemsSource = roles;
            DialogueSpeaker.SelectedItem = role = roles.Contains(role) ? role : roles[0];
            DialogueEmotion.ItemsSource = emotions;
            DialogueEmotion.SelectedItem = emotions.FirstOrDefault(option => option.Key == emotion) ?? emotions[0];
        }
        finally
        {
            updatingDialoguePane = false;
        }
        string query = DialogueSearch.Text.Trim();
        var visible = rows.Where(row => (role == "全部对白" || role == "所有玩家" &&
                row.Kind == "voice" && row.Category.StartsWith("player", StringComparison.Ordinal) ||
                role != "所有玩家" && row.DialogueRole == role)
            && (emotion == "" || (emotion == "unmarked" ? row.Data.Str("emotion") == "" :
                row.Data.Str("emotion", "playing") == emotion))
            && row.Label.Contains(query, StringComparison.OrdinalIgnoreCase) && DialogueMatches(row)).ToArray();
        var players = AvailablePlayers().ToArray();
        RefreshDialoguePlayerRoster(players, usePreview);
        DialogueCards.Tag = players.Select(profile =>
        {
            string name = profile.Str("name");
            string badge = name.Length > 0 ? StringInfo.GetNextTextElement(name) : "•";
            var swatch = new TimelineRow("", "voice", "player", "", profile, playerColor: profile.Str("color"));
            return new DialoguePlayerChip(profile, name, badge, swatch.Brush, swatch.Ink);
        }).ToArray();
        DialogueCards.ItemsSource = visible;
        DialogueVolume.IsEnabled = rows.Any(row => row.IsDialogue && !row.IsPreview &&
            row.Category.StartsWith("player", StringComparison.Ordinal) && row.Data["rms_dbfs"] != null);
        DialogueCount.Text = usePreview && current == null ? "请先选择预览轨" : dialogueView == "overlaps"
            ? $"{overlapCount} 组重叠" : $"{visible.Length} / {rows.Length} 句";
        SetDialogueFollowRows(visible);
        if (scroller != null && oldOffset > 0)
            Dispatcher.BeginInvoke(DispatcherPriority.Loaded, () =>
            {
                if (ReferenceEquals(DialogueCards.ItemsSource, visible))
                    scroller.ScrollToVerticalOffset(oldOffset);
            });
    }

    private void LocateCard(TimelineRow row)
    {
        var range = PlaybackRanges(row).FirstOrDefault((row.Start, row.End));
        if (CurrentPreview is { } preview && Compact.IsChecked == true &&
            !Picture(allRows.Where(item => item.IsPreview), preview).Any(part => part.Start <= range.Start && range.Start < part.SourceEnd))
            Compact.IsChecked = false;
        DialogueCards.SelectedItem = row;
        var onChart = Rows.Items.OfType<TimelineRow>().FirstOrDefault(item => ReferenceEquals(item.Data, row.Data));
        if (onChart != null)
            Chart.RevealRow(onChart);
        SeekTo(range.Start);
        Chart.LocateTime(cursor);
    }

    private void LocateDialogueCard(object sender, RoutedEventArgs e)
    {
        if (sender is FrameworkElement { DataContext: TimelineRow row })
            LocateCard(row);
    }

    private void ClickDialogueCard(object sender, MouseButtonEventArgs e)
    {
        if (sender is not Border { DataContext: TimelineRow row } card)
            return;
        TextBlock? text = null;
        for (var element = e.OriginalSource as DependencyObject; element != null && element != card;
             element = element is Visual ? VisualTreeHelper.GetParent(element) : LogicalTreeHelper.GetParent(element))
        {
            if (element is ButtonBase or TextBoxBase)
                return;
            if (element is TextBlock { Parent: Grid })
                text = (TextBlock)element;
        }
        LocateCard(row);
        if (e.ClickCount == 2 && !busy && PreviewDialogueTrack(row) != null &&
            text?.Parent is Grid grid && grid.Children.OfType<TextBox>().FirstOrDefault() is { } editor)
        {
            e.Handled = true;
            Pause();
            text.Visibility = Visibility.Collapsed;
            BeginInlineDialogueEdit(editor, row);
        }
    }

    private void EditTimelineDialogueText(TimelineRow row, Rect bounds)
    {
        if (busy || PreviewDialogueTrack(row) == null)
            return;
        Pause();
        var point = Chart.TranslatePoint(bounds.TopLeft, SelectionOverlay);
        var editor = new TextBox
        {
            MaxLength = 10000, Height = 25,
            Width = Math.Clamp(bounds.Width, 130, Math.Max(130, SelectionOverlay.ActualWidth)),
            VerticalContentAlignment = VerticalAlignment.Center
        };
        editor.PreviewKeyDown += FinishDialogueCardEdit;
        editor.LostKeyboardFocus += LeaveDialogueCardEdit;
        Canvas.SetLeft(editor, Math.Clamp(point.X, 0, Math.Max(0, SelectionOverlay.ActualWidth - editor.Width)));
        Canvas.SetTop(editor, Math.Clamp(point.Y, 0, Math.Max(0, SelectionOverlay.ActualHeight - editor.Height)));
        SelectionOverlay.Children.Add(editor);
        BeginInlineDialogueEdit(editor, row);
    }

    private static void BeginInlineDialogueEdit(TextBox editor, TimelineRow row)
    {
        editor.Text = row.Label;
        editor.Tag = row;
        editor.Visibility = Visibility.Visible;
        editor.Focus();
        editor.SelectAll();
    }

    private void FinishDialogueCardEdit(object sender, KeyEventArgs e)
    {
        if (sender is TextBox editor && e.Key is Key.Enter or Key.Escape)
        {
            e.Handled = true;
            CompleteInlineDialogueEdit(editor, e.Key == Key.Enter);
        }
    }

    private void LeaveDialogueCardEdit(object sender, KeyboardFocusChangedEventArgs e)
    {
        if (sender is TextBox editor)
            CompleteInlineDialogueEdit(editor, true);
    }

    private void CompleteInlineDialogueEdit(TextBox editor, bool commit)
    {
        if (editor.Tag is not TimelineRow row)
            return;
        editor.Tag = null;
        if (editor.Parent is Canvas canvas)
            canvas.Children.Remove(editor);
        else if (editor.Parent is Grid grid)
        {
            editor.Visibility = Visibility.Collapsed;
            foreach (var text in grid.Children.OfType<TextBlock>())
                text.Visibility = Visibility.Visible;
        }
        if (!commit || busy || PreviewDialogueTrack(row) == null)
            return;
        try
        {
            if (StorePreviewDialogueText(row, editor.Text.Trim()))
                Dispatcher.BeginInvoke(DispatcherPriority.Background, new Action(RefreshRows));
        }
        catch (InvalidOperationException error) { Status.Text = error.Message; }
    }

    private void ChooseDialogueForMenu(object sender, MouseButtonEventArgs e)
    {
        if (e.OriginalSource is FrameworkElement { DataContext: TimelineRow row })
            DialogueCards.SelectedItem = row;
        else
            DialogueCards.SelectedItem = null;
    }

    private void AssignDialogueChip(object sender, RoutedEventArgs e)
    {
        if (busy || sender is not Button { DataContext: DialoguePlayerChip chip, Tag: TimelineRow row })
            return;
        if (!CanAssignPlayer(row))
            return;
        CaptureDialogueEdit(row);
        AssignDialoguePlayer(row, !row.IsGroupedSourceDialogue && chip.Profile.Str("id") == row.Data.Str("player_id")
            ? null : chip.Profile);
        RefreshRows();
    }

    private void EditDialogueCardMarks(object sender, RoutedEventArgs e)
    {
        if (busy || sender is not FrameworkElement { DataContext: TimelineRow row } target)
            return;
        var menu = new ContextMenu { PlacementTarget = target, Placement = PlacementMode.Bottom };
        foreach (var (emotion, info) in Emotions.Where(entry => !entry.Value.Flag("common")))
        {
            var option = new MenuItem { Header = $"{info.Str("name")} · {info.Str("label")}", IsCheckable = true,
                IsChecked = row.Data.Str("emotion") == emotion };
            option.Click += (_, _) => SetDialogueEmotion(row, emotion);
            menu.Items.Add(option);
        }
        menu.IsOpen = true;
    }

    private void RefreshDialoguePlayerRoster(JsonObject[] players, bool usePreview)
    {
        DialoguePlayerRoster.Children.Clear();
        var groups = usePreview || Speech["player_voice"].Num("count") == 0 ? [] :
            Speech.Objects("speech").Select(row => row.Str("speaker"))
                .Where(TimelineRow.IsVoiceGroup).Distinct().OrderBy(group => long.Parse(group.AsSpan(6))).ToArray();
        var bindings = Speech["voice_bindings"];
        foreach (var player in players)
        {
            string name = player.Str("name");
            string id = player.Str("id");
            var item = new StackPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 0, 10, 3) };
            item.Children.Add(new TextBlock { Text = name, VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(0, 0, 5, 0) });
            if (groups.Length > 0)
            {
                var assigned = groups.Where(group => bindings.Str(group) == id).ToArray();
                var options = groups.Select(group =>
                {
                    string owner = players.FirstOrDefault(candidate => candidate.Str("id") == bindings.Str(group)).Str("name");
                    return new TimelineView(group, owner.Length == 0 || bindings.Str(group) == id ? group : $"{group} · {owner}");
                }).Prepend(new TimelineView("", "待绑定")).ToList();
                if (assigned.Length > 1)
                    options.Add(new TimelineView("multiple", string.Join("、", assigned)));
                var picker = new ComboBox { ItemsSource = options, DisplayMemberPath = nameof(TimelineView.Name), MinWidth = 80,
                    ToolTip = $"为 {name} 绑定声纹组" };
                picker.SelectedItem = options.First(option => option.Key ==
                    (assigned.Length > 1 ? "multiple" : assigned.FirstOrDefault() ?? ""));
                picker.SelectionChanged += (_, _) =>
                {
                    if (!busy && picker.SelectedItem is TimelineView option && option.Key != "multiple")
                        BindPlayerVoiceGroup(player, assigned, option.Key);
                };
                item.Children.Add(picker);
            }
            DialoguePlayerRoster.Children.Add(item);
        }
    }
}

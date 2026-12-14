using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Interop;

namespace WindowsTimeline;

public partial class TimelineWindow
{
    private sealed record LibraryCard(string Id, string Name, string Summary, bool IsOpen, bool IsModified);

    private bool dialogueCollapsed;
    private bool libraryCollapsed;
    private double? requestedPlayerHeight;
    private HashSet<string>? scoreTypes;

    private void WorkspaceSizeChanged(object sender, SizeChangedEventArgs e) => ApplyLayoutSizes();

    private void ApplyLayoutSizes()
    {
        if (Workspace == null || TimelinePanel == null)
            return;
        double width = Workspace.ActualWidth;
        DialogueColumn.Width = new GridLength(fullscreen ? 0 : dialogueCollapsed ? 42 : width <= 760 ? Math.Min(270, width * .39) : 330);
        LibraryColumn.Width = new GridLength(fullscreen ? 0 : libraryCollapsed ? 42 :
            width <= 760 ? Math.Min(200, width * .28) : width <= 1050 ? 200 : 270);
        double height = Workspace.ActualHeight;
        if (!fullscreen && height > 0)
            PlayerHeight.Height = new GridLength(Math.Clamp(requestedPlayerHeight ?? height * .30, 150, Math.Max(150, Math.Min(height * .72, height - 140))));
        UpdateStageSize();
    }

    private void StageSizeChanged(object sender, SizeChangedEventArgs e) => UpdateStageSize();

    private void UpdateProjectChrome()
    {
        ProjectHeader.Visibility = !fullscreen && !fromWorkbench ? Visibility.Visible : Visibility.Collapsed;
        WorkbenchHeader.Visibility = WorkbenchStatus.Visibility =
            !fullscreen && fromWorkbench ? Visibility.Visible : Visibility.Collapsed;
    }

    private void UpdateStageSize()
    {
        if (Video == null || SourcesColumn == null || PlayerPanel.ActualWidth <= 0)
            return;
        if (fullscreen)
        {
            ScoreColumn.Width = SourcesColumn.Width = new GridLength(0);
            PictureColumn.Width = new GridLength(1, GridUnitType.Star);
            return;
        }
        double width = PlayerPanel.ActualWidth;
        double scoreMin = Math.Min(130, width * .12), sourceMin = Math.Min(220, width * .22);
        double ratio = Video.NaturalVideoWidth > 0 && Video.NaturalVideoHeight > 0
            ? (double)Video.NaturalVideoWidth / Video.NaturalVideoHeight : 16d / 9;
        double picture = Math.Min(PlayerPanel.ActualHeight * ratio, width - scoreMin - sourceMin);
        double side = width - picture;
        double score = Math.Clamp(side / 2, scoreMin, Math.Max(scoreMin, side - sourceMin));
        ScoreColumn.Width = new GridLength(score);
        PictureColumn.Width = new GridLength(1, GridUnitType.Star);
        SourcesColumn.Width = new GridLength(side - score);
    }

    private void PlayerResizeCompleted(object sender, DragCompletedEventArgs e)
    {
        requestedPlayerHeight = PlayerHeight.ActualHeight;
        ApplyLayoutSizes();
    }

    private void CollapseDialogue(object sender, RoutedEventArgs e)
    {
        dialogueCollapsed = !dialogueCollapsed;
        DialogueContent.Visibility = DialogueHeading.Visibility = DialogueCount.Visibility =
            dialogueCollapsed ? Visibility.Collapsed : Visibility.Visible;
        SegmentFilters.Visibility = !dialogueCollapsed && Rows.Visibility == Visibility.Visible
            ? Visibility.Visible : Visibility.Collapsed;
        DialogueCollapseButton.Content = dialogueCollapsed ? "▶" : "◀";
        ApplyLayoutSizes();
    }

    private void CollapseLibrary(object sender, RoutedEventArgs e)
    {
        libraryCollapsed = !libraryCollapsed;
        LibraryBody.Visibility = LibraryHeading.Visibility = LibraryActionsButton.Visibility =
            libraryCollapsed ? Visibility.Collapsed : Visibility.Visible;
        LibraryCollapseButton.Content = libraryCollapsed ? "◀" : "▶";
        ApplyLayoutSizes();
    }

    private void ShowLayoutMenu(object sender, params (string Label, RoutedEventHandler Action)[] actions)
    {
        if (sender is not FrameworkElement target)
            return;
        var menu = new ContextMenu { PlacementTarget = target, Placement = PlacementMode.Bottom };
        foreach (var (label, action) in actions)
        {
            var item = new MenuItem { Header = label };
            item.Click += action;
            menu.Items.Add(item);
        }
        menu.IsOpen = true;
    }

    private void ShowLibraryActions(object sender, RoutedEventArgs e) => ShowLayoutMenu(sender,
        ("导出 JSON", ExportPreview), ("导入 JSON", ImportPreview), ("＋预览轨", NewPreview));

    private void AddPlayerFromPane(object sender, RoutedEventArgs e)
    {
        if (session == null || busy)
            return;
        try { ManagePlayer(); RefreshDialogueCards(); }
        catch (InvalidOperationException error) { Status.Text = error.Message; }
    }

    private void BatchDialogueFromPane(object sender, RoutedEventArgs e)
    {
        if (session == null || busy)
            return;
        try { BatchDialogues(); }
        catch (InvalidOperationException error) { Status.Text = error.Message; }
    }

    private void RefreshLibrary()
    {
        var saved = savedPreviews.Objects("tracks").ToDictionary(track => track.Str("id"));
        var cards = previews.Objects("tracks").Select(track =>
        {
            string id = track.Str("id");
            bool open = id == ViewKey, modified = !JsonNode.DeepEquals(track, saved.GetValueOrDefault(id));
            string summary = (open ? "已打开" : "已关闭") + (modified ? " · 未保存" : " · 已保存");
            if (track["scoring"] is JsonObject score)
                summary += $" · 综合 {score.Num("total", score.Num("final")):F2}";
            return new LibraryCard(id, track.Str("name"), summary, open, modified);
        }).ToArray();
        LibraryCards.ItemsSource = cards;
        EmptyLibrary.Visibility = cards.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
        var active = cards.FirstOrDefault(card => card.IsOpen);
        ActivePreviewActions.DataContext = active;
        SavePreviewDialogueButton.DataContext = active;
        ActivePreviewActions.Visibility = active == null ? Visibility.Collapsed : Visibility.Visible;
    }

    private JsonObject? LibraryTrack(object sender) => sender is FrameworkElement { DataContext: LibraryCard card }
        ? previews.Objects("tracks").FirstOrDefault(track => track.Str("id") == card.Id) : null;

    private async void OpenLibraryTrack(object sender, RoutedEventArgs e)
    {
        if (busy || LibraryTrack(sender) is not { } track)
            return;
        string id = track.Str("id");
        if (id == ViewKey)
            await Run(() => ClosePreviewView(track));
        else
            RefreshViews(id);
    }

    private async void SaveLibraryTrack(object sender, RoutedEventArgs e)
    {
        if (busy || session == null || LibraryTrack(sender) is not { } track)
            return;
        await Run(async () =>
        {
            await SaveOnePreview(track);
            Status.Text = $"已保存「{track.Str("name")}」";
        });
    }

    private void UndoLibraryTrack(object sender, RoutedEventArgs e)
    {
        if (!busy && LibraryTrack(sender) is { } track)
            UndoPreview(track);
    }

    private async void LibraryTrackAction(object sender, RoutedEventArgs e)
    {
        if (busy || sender is not Button { Tag: string action } || LibraryTrack(sender) is not { } track)
            return;
        string name = track.Str("name");
        if (action == "重命名")
        {
            var values = Form("重命名预览轨道", [new("名称", name)]);
            if (values == null || values[0] == name)
                return;
            name = values[0];
        }
        await Run(() => ApplyPreviewAction(track, action, name));
    }

    private void RefreshScores()
    {
        var points = EventScorePoint.Read(events);
        ScoreArea.Visibility = !fullscreen && points.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        var picture = Picture(allRows.Where(row => row.IsPreview), CurrentPreview);
        ScoreChart.Display(points.Select(point => point with
        {
            Visible = scoreTypes == null || scoreTypes.Contains(point.Type),
            Included = picture.Any(part => point.Start < part.SourceEnd &&
                (point.Start == point.End ? point.Start >= part.Start : point.End > part.Start))
        }).ToArray(), EventScorePoint.ColorOrder(events, points));
    }

    private bool syncingTimelineScrollbar;

    private void SyncTimelineScrollbar(double left, double maximum, double viewport)
    {
        if (TimelinePan == null)
            return;
        syncingTimelineScrollbar = true;
        TimelinePan.Maximum = maximum;
        TimelinePan.ViewportSize = viewport;
        TimelinePan.SmallChange = 40;
        TimelinePan.LargeChange = viewport * .875;
        TimelinePan.Value = left;
        syncingTimelineScrollbar = false;
    }

    private void MoveTimelineScrollbar(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (!syncingTimelineScrollbar)
            Chart?.PanToHorizontalOffset(e.NewValue);
    }

    private void WheelOnTimelinePanel(object sender, MouseWheelEventArgs e)
    {
        Point point = e.GetPosition(TimelineViewport);
        ApplyTimelineWheel(point, e.Delta, Keyboard.Modifiers);
        e.Handled = true;
    }

    private void WheelOnVideoPreview(object sender, MouseWheelEventArgs e)
    {
        if (TimelinePanel.IsVisible && session != null && Keyboard.Modifiers.HasFlag(ModifierKeys.Shift))
        {
            Chart.ScrollHorizontally(-e.Delta);
            e.Handled = true;
        }
    }

    private void ApplyTimelineWheel(Point viewportPoint, int delta, ModifierKeys modifiers)
    {
        if (modifiers.HasFlag(ModifierKeys.Shift))
        {
            Chart.ScrollHorizontally(-delta);
            return;
        }

        if (new Rect(TimelineViewport.RenderSize).Contains(viewportPoint))
        {
            Point trackPoint = TimelineViewport.TranslatePoint(viewportPoint, Chart);
            if (Chart.TryZoomFromWheel(trackPoint, delta, modifiers.HasFlag(ModifierKeys.Control)))
                return;
        }

        double offset = TimelineScroll.VerticalOffset - delta / 120d * 48;
        TimelineScroll.ScrollToVerticalOffset(Math.Clamp(offset, 0, TimelineScroll.ScrollableHeight));
    }

    private void ScrollTimelineRows(object sender, ScrollChangedEventArgs e) => Chart?.SetRulerOffset(e.VerticalOffset);

    private Point? fitAnchor;

    private void SetFitAnchor(Point? point)
    {
        fitAnchor = point is Point offset ? Chart.TranslatePoint(offset, SelectionOverlay) : null;
        PlaceFitButton();
        UpdateSelectionControls();
    }

    private void ResizeFitOverlay(object sender, SizeChangedEventArgs e) => PlaceFitButton();

    private void PlaceFitButton()
    {
        if (SelectionFit == null || SelectionOverlay == null)
            return;
        if (fitAnchor is not Point anchor || Chart.SelectionBounds() == null)
        {
            SelectionFit.Visibility = Visibility.Collapsed;
            return;
        }
        SelectionFit.Visibility = Visibility.Visible;
        SelectionFit.Measure(new Size(double.PositiveInfinity, double.PositiveInfinity));
        double maxX = Math.Max(5, SelectionOverlay.ActualWidth - SelectionFit.DesiredSize.Width - 5);
        double maxY = Math.Max(5, SelectionOverlay.ActualHeight - SelectionFit.DesiredSize.Height - 5);
        Canvas.SetLeft(SelectionFit, Math.Clamp(anchor.X + 10 <= maxX ? anchor.X + 10 : anchor.X - 10 - SelectionFit.DesiredSize.Width, 5, maxX));
        Canvas.SetTop(SelectionFit, Math.Clamp(anchor.Y + 10 <= maxY ? anchor.Y + 10 : anchor.Y - 10 - SelectionFit.DesiredSize.Height, 5, maxY));
    }

    private void AttachTimelineMouseHook()
    {
        if (HwndSource.FromHwnd(new WindowInteropHelper(this).Handle) is { } source)
            source.AddHook((IntPtr window, int message, IntPtr wParam, IntPtr lParam, ref bool handled) =>
            {
                const int MouseHorizontalWheel = 0x020E;
                if (message != MouseHorizontalWheel || !TimelinePanel.IsVisible || session == null)
                    return IntPtr.Zero;

                long position = lParam.ToInt64();
                var screenPoint = new Point(unchecked((short)position), unchecked((short)(position >> 16)));
                if (IsOver(TimelinePanel) || IsOver(VideoPreview))
                {
                    Chart.ScrollHorizontally(unchecked((short)(wParam.ToInt64() >> 16)));
                    handled = true;
                }
                return IntPtr.Zero;

                bool IsOver(FrameworkElement element) =>
                    element.IsVisible && new Rect(element.RenderSize).Contains(element.PointFromScreen(screenPoint));
            });
    }

    private void ChangeDialogueVolume(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (DialogueVolumeValue == null)
            return;
        minimumVolume = e.NewValue;
        DialogueVolumeValue.Text = minimumVolume > -120 ? $"≥ {minimumVolume:0} dBFS" : "全部";
        if (!updatingDialoguePane)
            RefreshDialogueCards(resetScroll: true);
    }

    private void ChooseScoreTypes(object sender, RoutedEventArgs e)
    {
        var types = EventScorePoint.Read(events).Select(point => point.Type).Distinct().ToArray();
        var choices = types.Select(type =>
            ((scoreTypes == null || scoreTypes.Contains(type) ? "✓ " : "　") + EventScorePoint.TypeName(type), (RoutedEventHandler)((_, _) =>
            {
                scoreTypes ??= types.ToHashSet();
                if (!scoreTypes.Remove(type))
                    scoreTypes.Add(type);
                RefreshScores();
            }))).ToList();
        choices.Insert(0, ("全选", (_, _) => { scoreTypes = null; RefreshScores(); }));
        ShowLayoutMenu(sender, choices.ToArray());
    }
}

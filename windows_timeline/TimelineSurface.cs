using System.Globalization;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

namespace WindowsTimeline;

public sealed class TimelineSurface : FrameworkElement
{
    private const double DefaultLabelWidth = 151;
    private const double RulerHeight = 26;
    private const double LaneHeight = 44;
    private static readonly string[] Kinds = ["scenes", "voice", "zones", "events"];
    private static readonly string[] Labels = ["场景", "对白", "场景音", "事件"];
    private static readonly double[] TickIntervals = [.001, .002, .005, .01, .02, .05, .1, .2, .5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600];
    private sealed record ClipHit(Rect Rect, TimelineRow Row, bool LeftEdge, bool RightEdge, int Lane, double Start, double End);
    private sealed record ClipDrag(ClipHit Hit, bool Left, double X, double Time, double Scale, double Min, double Max);
    private sealed record DialogueDrag(double Origin, double Min, double Max);
    private readonly List<ClipHit> hits = [];
    private readonly HashSet<TimelineRow> selected = [];
    private readonly HashSet<JsonObject> associationRemoval = new(ReferenceEqualityComparer.Instance);
    private TimelineRow? locatedRow;
    private ClipDrag? trim;
    private DialogueDrag? dialogueDrag;
    private double trimTime;
    private double waveformEditTop = double.PositiveInfinity;
    private double waveformEditBottom;
    private bool previewActive;
    private double rulerOffset;
    private enum DragMode { Click, Lane, Ruler, Pan, Transfer, Waveform, MoveDialogue }
    private DragMode dragMode;
    private int selectionLane;
    private bool additiveDrag;
    private bool dragMoved;
    private double panLeft;
    private double panTop;
    private IReadOnlyList<TimelineRow> rows = [];
    private IReadOnlyList<PicturePart> picture = [];
    private IReadOnlyList<(double Time, double Min, double Max)> originalPeaks = [];
    private IReadOnlyList<(double Time, double Min, double Max)> shiftedPeaks = [];
    private double cursor;
    private double length = 1;
    private double left;
    private double span = 1;
    private double scale = 1;
    private double viewportWidth;
    private bool autoFit = true;
    private bool waitForPlayheadInView;
    private double? manualLabelWidth;
    private double Gutter => Math.Clamp(manualLabelWidth ?? DefaultLabelWidth, 112, Math.Max(112, Math.Min(600, ActualWidth - 100)));
    private double BodyWidth => Math.Max(1, ActualWidth - Gutter);
    private enum ResizeAxis { Label, Row, Time }
    internal readonly record struct LaneKey(int Kind, bool Preview, string Category = "", string Player = "")
    {
        public bool IsChild => Category.Length > 0 || Player.Length > 0;
    }
    private readonly record struct LaneLayout(LaneKey Key, double Top, double Height, string Title)
    {
        public double Bottom => Top + Height;
    }
    private sealed record ResizeDrag(ResizeAxis Axis, int Lane, Point Start, double Initial);
    private readonly Dictionary<LaneKey, double> rowHeights = [];
    private readonly Dictionary<LaneKey, bool> expandedGroups = [];
    private readonly HashSet<LaneKey> expandableGroups = [];
    private readonly Dictionary<TimelineRow, int> rowLanes = [];
    private LaneLayout[] lanes = [];
    private readonly Dictionary<LaneKey, TimelineRow[]> playableRows = [];
    private LaneKey? playingLane;
    private bool lanePlaying;
    private ResizeDrag? resizeDrag;
    private double WaveformTop => lanes.Length == 0 ? RulerHeight : lanes[^1].Bottom;
    private DrawingGroup? staticDrawing;
    private Size drawingSize;
    private double drawingLeft;
    private double drawingSpan;
    private bool sourceOverlay;
    private IReadOnlyList<(double Start, double End, double Offset)> audioWindows = [];
    private Point? dragStart;
    private Point dragEnd;
    private (double Start, double End)? rulerRange;
    private TimelineRow? pressed;
    private sealed record SplitCursor(double Min, double Max, double Time, Action<double> Commit);
    private SplitCursor? splitCursor;

    internal event Action<double, TimelineRow?>? Seek;
    internal event Action<TimelineRow[], bool, Point>? SelectRegion;
    internal event Action<TimelineRow, Point>? ToggleRow;
    internal event Action<TimelineRow>? ActivateClip;
    internal event Action<TimelineRow, Rect>? EditDialogueText;
    internal event Action<Point?>? FitAnchorChanged;
    internal event Action<TimelineRow, bool, double>? MoveEdge;
    internal event Action<TimelineRow, double>? MoveDialogue;
    internal event Action<double>? OffsetDrag;
    internal event Action<TimelineRow?, bool, double, bool, LaneKey?>? ContextClip;
    internal event Action<double, double, double>? ViewportChanged;
    internal event Action<double>? VerticalPan;
    internal event Action<LaneKey, bool>? LanePlaybackRequested;
    internal event Action<TimelineRow>? DropClip;
    internal event Action<long>? EditOffsetPoint;
    private IReadOnlyList<long> offsetExactTimes = [];
    private readonly List<(Rect Bounds, long Time)> offsetHits = [];
    internal Func<TimelineRow, bool, (double Min, double Max)>? TrimLimits { get; set; }
    internal Func<TimelineRow, (double Min, double Max)>? DialogueMoveLimits { get; set; }

    public TimelineSurface()
    {
        LayoutLanes();
        SizeChanged += (_, _) => RefreshViewportSize();
    }

    internal bool Splitting => splitCursor != null;

    internal void BeginSplit(double min, double max, double initial, Action<double> split)
    {
        splitCursor = new SplitCursor(min, max, Math.Clamp(Math.Round(initial, 3), min, max), split);
        Cursor = Cursors.Cross;
        Focus();
        InvalidateVisual();
    }

    internal void CancelSplit()
    {
        splitCursor = null;
        ClearValue(CursorProperty);
        InvalidateVisual();
    }

    internal void NudgeSplit(int milliseconds)
    {
        if (splitCursor is { } split)
        {
            SetSplitPoint(split.Time + milliseconds / 1000d);
            double point = DisplayTime(splitCursor!.Time);
            if (point < left || point > left + span)
                LocateTime(splitCursor.Time);
        }
    }

    private void SetSplitPoint(double time)
    {
        if (splitCursor is { } split)
        {
            splitCursor = split with { Time = Math.Clamp(Math.Round(time, 3), split.Min, split.Max) };
            InvalidateVisual();
        }
    }

    internal void ConfirmSplit()
    {
        if (splitCursor is not { } split)
            return;
        CancelSplit();
        split.Commit(split.Time);
    }

    internal void Display(IReadOnlyList<TimelineRow> items, double duration, IReadOnlyList<PicturePart> compact,
        bool compareSource, IReadOnlyList<(double Start, double End, double Offset)> audio, bool isPreview)
    {
        double oldOffset = left * scale;
        rows = items;
        if (locatedRow is { } previous)
            locatedRow = items.FirstOrDefault(row => ReferenceEquals(row.Data, previous.Data));
        picture = compact;
        sourceOverlay = compareSource;
        previewActive = isPreview;
        audioWindows = audio;
        LayoutLanes();
        length = Math.Max(.01, compact.Count > 0 ? compact[^1].End : duration);
        SetViewport(oldOffset);
        staticDrawing = null;
        InvalidateMeasure();
        RaiseViewport();
    }

    private void RefreshViewportSize()
    {
        if (viewportWidth == BodyWidth)
            return;
        SetViewport(left * scale);
        RaiseViewport();
    }

    private void SetViewport(double offsetPixels)
    {
        viewportWidth = BodyWidth;
        if (autoFit)
            scale = Math.Max(.001, viewportWidth / length);
        span = viewportWidth / scale;
        left = Math.Clamp(offsetPixels / scale, 0, Math.Max(0, length - span));
    }

    internal void PanToHorizontalOffset(double pixels)
    {
        double previous = left;
        SetHorizontalOffset(pixels);
        if (left != previous)
            waitForPlayheadInView = true;
    }

    private void SetHorizontalOffset(double pixels)
    {
        double next = Math.Clamp(pixels / scale, 0, Math.Max(0, length - span));
        if (next == left)
            return;
        left = next;
        RaiseViewport();
    }

    internal void SetOffsetMarkers(IReadOnlyList<long> markers)
    {
        offsetExactTimes = markers;
        InvalidateVisual();
    }
    internal void SetRulerOffset(double offset)
    {
        rulerOffset = offset;
        InvalidateVisual();
    }

    private void RaiseViewport()
    {
        ViewportChanged?.Invoke(left * scale, Math.Max(0, length - span) * scale, ActualWidth);
        InvalidateVisual();
    }

    internal void Select(IEnumerable<TimelineRow> rows)
    {
        selected.Clear();
        selected.UnionWith(rows);
        InvalidateVisual();
    }

    internal void HighlightAssociationRemoval(IEnumerable<JsonObject> clips)
    {
        associationRemoval.Clear();
        associationRemoval.UnionWith(clips);
        InvalidateVisual();
    }

    internal bool CancelClipEdit()
    {
        if (trim == null && dialogueDrag == null)
            return false;
        trim = null;
        dialogueDrag = null;
        dragStart = null;
        ReleaseMouseCapture();
        InvalidateVisual();
        return true;
    }

    internal void ClearRange()
    {
        rulerRange = null;
        FitAnchorChanged?.Invoke(null);
        InvalidateVisual();
    }

    internal (double Start, double End)? SelectionBounds()
    {
        if (rulerRange is { } range && range.End > range.Start)
            return range;
        return BoundsOf(selected);
    }

    private (double Start, double End)? BoundsOf(IEnumerable<TimelineRow> clips)
    {
        double first = double.PositiveInfinity, last = double.NegativeInfinity;
        void Include(double start, double end)
        {
            if (end > start)
            {
                first = Math.Min(first, start);
                last = Math.Max(last, end);
            }
        }
        foreach (var row in clips)
            foreach (var interval in VisualIntervals(row))
            {
                if (picture.Count == 0)
                    Include(interval.Start, interval.End);
                else
                    foreach (var part in picture)
                        Include(part.Offset + Math.Max(interval.Start, part.Start) - part.Start,
                            part.Offset + Math.Min(interval.End, part.SourceEnd) - part.Start);
            }
        return last > first ? (first, last) : null;
    }

    internal bool FitCurrentSelection()
    {
        if (SelectionBounds() is not { } range)
            return false;
        autoFit = false;
        scale = BodyWidth / (range.End - range.Start);
        SetViewport(range.Start * scale);
        RaiseViewport();
        return true;
    }

    internal (double Start, double End)[] RulerRanges()
    {
        if (rulerRange is not { } range)
            return [];
        if (picture.Count == 0)
            return [range];
        return picture.Where(part => part.Offset < range.End && part.End > range.Start)
            .Select(part => (part.Start + Math.Max(0, range.Start - part.Offset),
                part.Start + Math.Min(part.End, range.End) - part.Offset)).ToArray();
    }

    internal void Position(double value, bool follow)
    {
        cursor = value;
        double visible = DisplayTime(value);
        if (follow && waitForPlayheadInView)
        {
            waitForPlayheadInView = visible < left || (visible - left) * scale >= BodyWidth - 2;
            InvalidateVisual();
            return;
        }
        if (follow && trim == null && ActualWidth > Gutter && (visible - left) * scale >= BodyWidth - 2)
        {
            double next = Math.Min(visible - span / 2, length - span);
            if (next > left)
            {
                left = next;
                RaiseViewport();
                return;
            }
        }
        InvalidateVisual();
    }

    internal void LocateTime(double value)
    {
        waitForPlayheadInView = false;
        SetHorizontalOffset(DisplayTime(value) * scale - BodyWidth / 3);
    }

    internal void LocatePlaybackTime(double value)
    {
        double visible = DisplayTime(value);
        if (visible < left || visible >= left + span)
            SetHorizontalOffset(visible * scale - BodyWidth / 3);
        else
            InvalidateVisual();
    }

    internal double CompactSourceTime(double value) => SourceTime(DisplayTime(value));
    internal double ToTimelineTime(double sourceTime) => DisplayTime(sourceTime);
    internal double ToSourceTime(double timelineTime) => SourceTime(timelineTime);

    internal void Waveform(IReadOnlyList<(double Time, double Min, double Max)> original,
        IReadOnlyList<(double Time, double Min, double Max)> shifted)
    {
        originalPeaks = original;
        shiftedPeaks = shifted;
        staticDrawing = null;
        InvalidateMeasure();
        InvalidateVisual();
    }

    internal void Fit()
    {
        waitForPlayheadInView = false;
        autoFit = true;
        SetViewport(0);
        RaiseViewport();
    }

    internal void ResetProjectLanes()
    {
        rowHeights.Clear();
        expandedGroups.Clear();
        locatedRow = null;
        LayoutLanes();
        staticDrawing = null;
        InvalidateMeasure();
        Fit();
    }

    internal void Fit(double start, double end) => FitViewport(DisplayTime(start), DisplayTime(end));

    private void FitViewport(double a, double b)
    {
        double margin = Math.Max(.15, Math.Abs(b - a) * .04);
        autoFit = false;
        scale = BodyWidth / Math.Min(length, Math.Abs(b - a) + 2 * margin);
        SetViewport(Math.Max(0, Math.Min(a, b) - margin) * scale);
        RaiseViewport();
    }

    internal void Zoom(double factor, double? anchor = null)
    {
        double playhead = DisplayTime(cursor);
        double point = anchor ?? (playhead >= left && playhead <= left + span ? playhead : left + span / 2);
        double x = anchor.HasValue ? Math.Clamp((point - left) * scale, 0, BodyWidth) : BodyWidth / 2;
        SetScale(scale / factor, point, x);
    }

    private void SetScale(double requested, double anchor, double viewportX)
    {
        autoFit = false;
        double maximum = Math.Max(2000, Math.Max(BodyWidth / length * 64, scale));
        scale = Math.Clamp(requested, .001, maximum);
        SetViewport(Math.Max(0, anchor * scale - viewportX));
        RaiseViewport();
    }

    private double X(double time) => Gutter + (time - left) * scale;
    private double TimeAt(double x) => Math.Clamp(left + (x - Gutter) / scale, 0, length);

    private double DisplayTime(double time)
    {
        if (picture.Count == 0)
            return time;
        var containing = picture.FirstOrDefault(part => time >= part.Start && time < part.SourceEnd);
        if (containing != null)
            return containing.Offset + time - containing.Start;
        var nearest = picture.MinBy(part => Math.Min(Math.Abs(part.Start - time), Math.Abs(part.SourceEnd - time)))!;
        return time < nearest.Start ? nearest.Offset : nearest.End;
    }

    private double SourceTime(double time)
    {
        if (picture.Count == 0)
            return time;
        var part = picture.FirstOrDefault(part => time < part.End - 1e-9) ?? picture[^1];
        return Math.Clamp(part.Start + time - part.Offset, part.Start, part.SourceEnd);
    }

    private double ClickSourceTime(double x, TimelineRow? row) =>
        picture.Count == 0 && row is { IsPreview: false } ? row.Start : SourceTime(TimeAt(x));

    protected override void OnRender(DrawingContext drawing)
    {
        base.OnRender(drawing);
        if (staticDrawing == null || RenderSize != drawingSize || left != drawingLeft || span != drawingSpan)
        {
            staticDrawing = new DrawingGroup();
            using (var background = staticDrawing.Open())
                DrawTracks(background);
            staticDrawing.Freeze();
            drawingSize = RenderSize;
            drawingLeft = left;
            drawingSpan = span;
        }
        drawing.DrawDrawing(staticDrawing);
        if (ActualWidth <= Gutter || ActualHeight <= 36)
            return;
        drawing.PushClip(new RectangleGeometry(new Rect(Gutter, 0, ActualWidth - Gutter, ActualHeight)));
        if (selected.Count > 0)
        {
            foreach (var hit in hits.Where(hit => selected.Contains(hit.Row)))
            {
                DrawClip(drawing, hit);
                drawing.DrawRoundedRectangle(null, new Pen(Brushes.White, 3), hit.Rect, 3, 3);
                drawing.DrawRoundedRectangle(null, new Pen(Brushes.DodgerBlue, 1.5), hit.Rect, 3, 3);
            }
        }
        if (locatedRow is { } focus)
            foreach (var hit in hits.Where(hit => hit.Row == focus))
            {
                DrawClip(drawing, hit);
                drawing.DrawRoundedRectangle(null, new Pen(Brushes.DodgerBlue, 1) { DashStyle = DashStyles.Dash }, hit.Rect, 3, 3);
            }
        if (associationRemoval.Count > 0)
        {
            var outline = new Pen(Brushes.Crimson, 3);
            foreach (var hit in hits.Where(hit => hit.Row.IsPreview && associationRemoval.Contains(hit.Row.Data)))
                drawing.DrawRoundedRectangle(null, outline, hit.Rect, 3, 3);
        }
        if (rulerRange is { } selection)
            drawing.DrawRectangle(new SolidColorBrush(Color.FromArgb(34, 21, 92, 174)), null,
                new Rect(new Point(X(selection.Start), 0), new Point(X(selection.End), ActualHeight)));
        if (dragStart is Point from && dragMoved && dragMode is DragMode.Ruler or DragMode.Lane)
        {
            double top = dragMode == DragMode.Ruler ? 0 : lanes[selectionLane].Top;
            double bottom = dragMode == DragMode.Ruler ? ActualHeight : lanes[selectionLane].Bottom;
            var range = new Rect(new Point(from.X, top), new Point(dragEnd.X, bottom));
            drawing.DrawRectangle(new SolidColorBrush(Color.FromArgb(45, 26, 99, 181)),
                new Pen(Brushes.SteelBlue, 1), range);
        }
        double current = X(DisplayTime(cursor));
        drawing.DrawLine(new Pen(Brushes.OrangeRed, 1.75), new Point(current, 0), new Point(current, ActualHeight));
        if (trim is { } edit)
        {
            var clip = edit.Hit.Rect;
            double x = Math.Clamp((edit.Left ? clip.Left : clip.Right) + (trimTime - edit.Time) / edit.Scale, Gutter, ActualWidth);
            double other = edit.Left ? clip.Right : clip.Left;
            var rect = new Rect(new Point(Math.Min(x, other), clip.Top), new Point(Math.Max(x, other), clip.Bottom));
            drawing.DrawRoundedRectangle(Brushes.DodgerBlue, new Pen(Brushes.White, 1.5), rect, 3, 3);
            drawing.DrawLine(new Pen(Brushes.DeepSkyBlue, 1), new Point(x, 0), new Point(x, ActualHeight));
        }
        if (dragMoved && dialogueDrag is { } move && pressed is { } dialogue && rowLanes.TryGetValue(dialogue, out int lane))
        {
            var visibleParts = picture.Where(part => part.End >= left && part.Offset <= left + span).ToArray();
            var outline = new Pen(Brushes.White, 1.5);
            foreach (var interval in ProjectedIntervals(dialogue, visibleParts, DialogueShift(move, dragEnd.X)))
            {
                double start = Math.Max(Gutter, X(interval.Start)), end = Math.Min(ActualWidth, X(interval.End));
                if (end > start)
                    drawing.DrawRoundedRectangle(Brushes.DodgerBlue, outline,
                        new Rect(start, lanes[lane].Top + 7, end - start, Math.Max(1, lanes[lane].Height - 14)), 3, 3);
            }
        }
        if (splitCursor is { } split)
        {
            double guide = X(DisplayTime(split.Time));
            var pen = new Pen(Brushes.DarkSlateBlue, 1.5) { DashStyle = DashStyles.Dash };
            drawing.DrawLine(pen, new Point(guide, 0), new Point(guide, ActualHeight));
            const double width = 98;
            double labelX = Math.Clamp(guide + 6, Gutter, Math.Max(Gutter, ActualWidth - width));
            double labelY = rulerOffset + RulerHeight + 3;
            drawing.DrawRoundedRectangle(Brushes.DarkSlateBlue, null, new Rect(labelX, labelY, width, 21), 3, 3);
            Text(drawing, TimelineRow.Format(split.Time), labelX + 5, labelY + 2, Brushes.White);
        }
        drawing.Pop();
        DrawLanePlayback(drawing);
        DrawRuler(drawing);
    }

    private void LayoutLanes()
    {
        playableRows.Clear();
        rowLanes.Clear();
        expandableGroups.Clear();
        var groups = rows.GroupBy(row => new LaneKey(Array.IndexOf(Kinds, row.Kind), sourceOverlay ? row.IsPreview : previewActive))
            .ToDictionary(group => group.Key, group => group.ToArray());
        var layout = new List<LaneLayout>();
        double top = RulerHeight;
        foreach (bool preview in sourceOverlay ? new[] { true, false } : [previewActive])
        {
            for (int kind = 0; kind < Kinds.Length; kind++)
            {
                var key = new LaneKey(kind, preview);
                var clips = groups.GetValueOrDefault(key) ?? [];
                if (clips.Length == 0 && !(preview && kind < 2))
                    continue;

                bool expand = clips.Length > 0 && IsExpanded(key);
                var playable = clips.Where(row => VisualIntervals(row).Any(range => range.Start < range.End &&
                    (picture.Count == 0 || picture.Any(part => range.Start < part.SourceEnd && range.End > part.Start)))).ToArray();
                if (clips.Length > 0)
                    expandableGroups.Add(key);
                AddLane(key, clips, playable, drawClips: !expand);
                if (!expand)
                    continue;

                var playableSet = playable.ToHashSet();
                foreach (var child in CategoryLanes(key, clips).OrderBy(child => child.Title, StringComparer.CurrentCulture))
                {
                    AddLane(child.Key, child.Rows, child.Rows.Where(playableSet.Contains).ToArray(), drawClips: true, child.Title);
                }
            }
        }
        if (layout.Count == 0)
            AddLane(new LaneKey(0, previewActive), [], [], drawClips: false);
        lanes = layout.ToArray();

        void AddLane(LaneKey key, TimelineRow[] members, TimelineRow[] playable, bool drawClips, string? title = null)
        {
            double height = rowHeights.GetValueOrDefault(key, LaneHeight);
            if (drawClips)
                foreach (var row in members)
                    rowLanes[row] = layout.Count;
            layout.Add(new LaneLayout(key, top, height, title ?? (key.Kind == 3 ? "事件评分" :
                (key.Preview ? "预览 " : "原轨 ") + Labels[key.Kind])));
            playableRows[key] = playable;
            top += height;
        }
    }

    private static IEnumerable<(LaneKey Key, string Title, TimelineRow[] Rows)> CategoryLanes(LaneKey parent, TimelineRow[] clips)
    {
        // Older previews can carry the player's name without its ID. Only join it to an ID if the name is unambiguous.
        var playersByName = clips.Where(row => row.IsDialogue && row.AssignedPlayerId.Length > 0 && row.AssignedPlayerName.Length > 0)
            .GroupBy(row => row.AssignedPlayerName)
            .Select(group => (Name: group.Key, Ids: group.Select(row => row.AssignedPlayerId).Distinct().Take(2).ToArray()))
            .Where(group => group.Ids.Length == 1)
            .ToDictionary(group => group.Name, group => group.Ids[0]);

        LaneKey ChildKey(TimelineRow row)
        {
            if (row.IsDialogue)
            {
                string name = row.AssignedPlayerName;
                string id = row.AssignedPlayerId;
                if (id.Length == 0 && name.Length > 0)
                    id = playersByName.GetValueOrDefault(name, "");
                if (id.Length > 0)
                    return parent with { Player = "id:" + id };
                if (name.Length > 0)
                    return parent with { Player = "name:" + name };
            }
            return parent with { Category = row.Category.Length == 0 ? "unknown" : row.Category };
        }

        foreach (var group in clips.GroupBy(ChildKey))
        {
            var members = group.ToArray();
            string title = group.Key.Player.Length > 0
                ? members.Select(row => row.AssignedPlayerName).FirstOrDefault(name => name.Length > 0) ?? "玩家"
                : TrackCategory.CategoryLabel(Kinds[parent.Kind], group.Key.Category);
            yield return (group.Key, title, members);
        }
    }

    internal TimelineRow? DialogueLanePlayer(LaneKey lane) => lane.Player.Length == 0 ? null : rowLanes
        .Where(entry => lanes[entry.Value].Key == lane)
        .Select(entry => entry.Key)
        .OrderByDescending(row => row.AssignedPlayerId.Length > 0)
        .ThenByDescending(row => row.AssignedPlayerName.Length > 0)
        .FirstOrDefault();

    private bool IsExpanded(LaneKey key) => expandedGroups.GetValueOrDefault(key, key is { Kind: 1, Preview: true });

    internal void ExpandCategoryGroups(IEnumerable<string> kinds)
    {
        foreach (var name in kinds.Distinct())
        {
            int kind = Array.IndexOf(Kinds, name);
            if (kind >= 0)
            {
                expandedGroups[new LaneKey(kind, true)] = true;
                expandedGroups[new LaneKey(kind, false)] = true;
            }
        }
    }

    internal TimelineRow[] LanePlaybackRows(LaneKey key) => playableRows.GetValueOrDefault(key) ?? [];

    internal void SetLanePlayback(LaneKey? key, bool playing)
    {
        if (playingLane == key && lanePlaying == playing)
            return;
        playingLane = key;
        lanePlaying = playing;
        InvalidateVisual();
    }

    private Rect LaneControl(LaneLayout lane, bool stop) =>
        new(Gutter - (stop ? 31 : 56), lane.Top + (lane.Height - 20) / 2, 22, 20);

    private static Rect GroupControl(LaneLayout lane) => new(5, lane.Top + (lane.Height - 18) / 2, 16, 18);

    private LaneKey? GroupControlAt(Point point)
    {
        int index = point.X is >= 5 and <= 21 ? LaneAt(point) : -1;
        if (index < 0)
            return null;
        var lane = lanes[index];
        return expandableGroups.Contains(lane.Key) && GroupControl(lane).Contains(point) ? lane.Key : null;
    }

    private void ToggleLaneGroup(LaneKey key)
    {
        expandedGroups[key] = !IsExpanded(key);
        LayoutLanes();
        staticDrawing = null;
        InvalidateMeasure();
        InvalidateVisual();
    }

    private LaneKey? DisplayedPlaybackLane => playingLane is { } key && !playableRows.ContainsKey(key)
        ? new LaneKey(key.Kind, key.Preview) : playingLane;

    private (LaneKey Key, bool Stop)? LaneControlAt(Point point)
    {
        if (point.X < Gutter - 56 || point.X >= Gutter - 9)
            return null;
        int index = LaneAt(point);
        if (index < 0)
            return null;
        var lane = lanes[index];
        if (lane.Key.Kind == 3)
            return null;
        var active = DisplayedPlaybackLane == lane.Key ? playingLane : null;
        if (active is { } playing && LaneControl(lane, true).Contains(point))
            return (playing, true);
        return (active != null || LanePlaybackRows(lane.Key).Length > 0) && LaneControl(lane, false).Contains(point)
            ? (active ?? lane.Key, false) : null;
    }

    private void DrawLanePlayback(DrawingContext drawing)
    {
        var playbackLane = DisplayedPlaybackLane;
        foreach (var lane in lanes)
        {
            if (lane.Bottom <= rulerOffset + RulerHeight || lane.Key.Kind == 3)
                continue;
            bool active = playbackLane == lane.Key && lanePlaying;
            bool enabled = playbackLane == lane.Key || LanePlaybackRows(lane.Key).Length > 0;
            DrawButton(LaneControl(lane, false), active ? "Ⅱ" : "▶", active,
                enabled ? Brushes.DarkSlateGray : Brushes.LightGray);
            if (playbackLane == lane.Key)
                DrawButton(LaneControl(lane, true), "■", false, Brushes.DarkSlateGray);
        }

        void DrawButton(Rect bounds, string caption, bool active, Brush foreground)
        {
            drawing.DrawRoundedRectangle(active ? Brushes.RoyalBlue : Brushes.White,
                new Pen(active ? Brushes.RoyalBlue : Brushes.LightGray, 1), bounds, 2, 2);
            Text(drawing, caption, bounds.X + 5, bounds.Y + 2, active ? Brushes.White : foreground);
        }
    }

    private bool WaveformVisible => originalPeaks.Count > 0 && picture.Count == 0;

    protected override Size MeasureOverride(Size availableSize) => new(0,
        WaveformTop + (WaveformVisible ? 2 : 0) * LaneHeight);

    private bool OnRuler(Point point) => point.Y >= rulerOffset && point.Y < rulerOffset + RulerHeight;

    private int LaneAt(Point point)
    {
        return OnRuler(point) ? -1 : Array.FindIndex(lanes, lane => point.Y >= lane.Top && point.Y < lane.Bottom);
    }

    private bool PreviewLaneAt(Point point)
    {
        int lane = LaneAt(point);
        return lane >= 0 && lanes[lane].Key.Preview;
    }

    internal void RevealRow(TimelineRow row)
    {
        FocusClip(row);
        if (rowLanes.TryGetValue(row, out int lane))
            VerticalPan?.Invoke(Math.Max(0, lanes[lane].Top - RulerHeight));
    }

    internal void FocusClip(TimelineRow row)
    {
        locatedRow = row;
        InvalidateVisual();
    }

    private void DrawRuler(DrawingContext drawing)
    {
        offsetHits.Clear();
        double top = rulerOffset;
        drawing.DrawRectangle(new SolidColorBrush(Color.FromRgb(233, 233, 235)), null, new Rect(0, top, ActualWidth, RulerHeight));
        drawing.DrawLine(new Pen(Brushes.LightGray, 1), new Point(0, top + RulerHeight), new Point(ActualWidth, top + RulerHeight));
        Text(drawing, picture.Count > 0 ? "成片时间" : "时间", 8, top + 5, Brushes.MidnightBlue);
        drawing.PushClip(new RectangleGeometry(new Rect(Gutter, top, ActualWidth - Gutter, RulerHeight)));
        double step = TickStep();
        int decimals = step < 1 ? Math.Max(1, (int)Math.Ceiling(-Math.Log10(step))) : 0;
        string secondsFormat = decimals > 0 ? "00." + new string('0', decimals) : "00";
        foreach (double tick in Ticks(step))
        {
            double rounded = Math.Round(tick, decimals);
            int minutes = (int)(rounded / 60);
            string label = $"{minutes:00}:{(rounded - minutes * 60).ToString(secondsFormat, CultureInfo.InvariantCulture)}";
            Text(drawing, label, X(tick) + 3, top + 5);
        }
        double x = X(DisplayTime(cursor));
        drawing.DrawLine(new Pen(Brushes.OrangeRed, 1.75), new Point(x, top), new Point(x, top + RulerHeight));
        double end = X(length);
        if (end > Gutter && end - 10 < ActualWidth)
            drawing.DrawRectangle(new SolidColorBrush(Color.FromArgb(95, 24, 95, 165)), null,
                new Rect(Math.Max(Gutter, end - 10), top, Math.Min(10, end - Gutter), RulerHeight));
        foreach (long offset in offsetExactTimes)
        {
            double time = offset / 1000d;
            if (picture.Count > 0 && !picture.Any(part => time >= part.Start && time < part.SourceEnd))
                continue;
            double position = X(DisplayTime(time));
            if (position < Gutter || position > ActualWidth)
                continue;
            var marker = new Rect(position - 5, top, 11, 13);
            drawing.DrawRectangle(Brushes.SaddleBrown, null, marker);
            Text(drawing, "↔", marker.Left, top - 2, Brushes.White);
            offsetHits.Add((marker, offset));
        }
        if (trim is { } edit)
            Text(drawing, (edit.Left ? "起点 " : "终点 ") + TimelineRow.Format(trimTime),
                Math.Clamp(edit.X + 7, Gutter, Math.Max(Gutter, ActualWidth - 132)), top + 5, Brushes.MidnightBlue);
        drawing.Pop();
    }

    private double TickStep()
    {
        double pixelsPerSecond = Math.Max(1, ActualWidth - Gutter) / span;
        return TickIntervals.FirstOrDefault(interval => interval * pixelsPerSecond >= 70, 3600);
    }

    private IEnumerable<double> Ticks(double step)
    {
        int first = (int)Math.Ceiling(left / step);
        int last = (int)Math.Floor(Math.Min(length, left + span) / step);
        for (int index = first; index <= last; index++)
            yield return index * step;
    }

    private void DrawTracks(DrawingContext drawing)
    {
        drawing.DrawRectangle(Brushes.White, null, new Rect(RenderSize));
        hits.Clear();
        if (ActualWidth <= Gutter || ActualHeight <= 36)
            return;
        bool waveform = WaveformVisible;
        double waveformTop = WaveformTop;
        waveformEditTop = waveform ? waveformTop + LaneHeight : double.PositiveInfinity;
        waveformEditBottom = waveformEditTop + LaneHeight;
        for (int i = 0; i < lanes.Length; i++)
        {
            var (key, y, laneHeight, title) = lanes[i];
            drawing.DrawRectangle(i % 2 == 0 ? Brushes.WhiteSmoke : Brushes.White, null, new Rect(0, y, ActualWidth, laneHeight));
            drawing.DrawRectangle(key.Preview ? new SolidColorBrush(Color.FromRgb(243, 238, 250))
                    : new SolidColorBrush(Color.FromRgb(244, 246, 238)), null, new Rect(0, y, Gutter, laneHeight));
            if (key.Preview)
                drawing.DrawRectangle(Brushes.MediumPurple, null, new Rect(0, y, 3, laneHeight));
            drawing.DrawLine(new Pen(Brushes.LightGray, 1), new Point(Gutter - 1, y), new Point(Gutter - 1, y + laneHeight));
            drawing.DrawLine(new Pen(Brushes.LightSteelBlue, 1), new Point(0, y + laneHeight - 1), new Point(ActualWidth, y + laneHeight - 1));
            drawing.PushClip(new RectangleGeometry(new Rect(0, y, Math.Max(0, Gutter - 59), laneHeight)));
            bool hasChildren = expandableGroups.Contains(key);
            if (hasChildren)
            {
                Rect toggle = GroupControl(lanes[i]);
                Text(drawing, IsExpanded(key) ? "▾" : "▸", toggle.X + 2, toggle.Y + 1);
            }
            Text(drawing, title, hasChildren || key.IsChild ? 24 : 8, y + Math.Max(3, (laneHeight - 16) / 2),
                key.IsChild ? Brushes.MidnightBlue : null);
            drawing.Pop();
        }
        if (waveform)
        {
            Text(drawing, "原始音频", 10, waveformTop + 6);
            Text(drawing, "校准后", 10, waveformTop + LaneHeight + 6);
        }

        drawing.PushClip(new RectangleGeometry(new Rect(Gutter, 0, ActualWidth - Gutter, ActualHeight)));
        var grid = new Pen(Brushes.LightGray, 1);
        foreach (double tick in Ticks(TickStep()))
        {
            double x = X(tick);
            drawing.DrawLine(grid, new Point(x, RulerHeight), new Point(x, ActualHeight));
        }

        var visibleParts = picture.Where(part => part.End >= left && part.Offset <= left + span).ToArray();
        foreach (var row in rows)
        {
            if (!rowLanes.TryGetValue(row, out int lane))
                continue;
            foreach (var interval in ProjectedIntervals(row, visibleParts))
                Segment(drawing, row, interval.Start, interval.End, lane, interval.LeftEdge, interval.RightEdge);
        }
        if (waveform)
        {
            void DrawSamples(IReadOnlyList<(double Time, double Min, double Max)> peaks, Brush brush, double center)
            {
                var pen = new Pen(brush, 1);
                foreach (var peak in peaks)
                {
                    double x = X(peak.Time);
                    drawing.DrawLine(pen, new Point(x, center - peak.Max * LaneHeight / 2),
                        new Point(x, center - peak.Min * LaneHeight / 2));
                }
            }
            DrawSamples(originalPeaks, Brushes.SlateGray, waveformTop + LaneHeight * .5);
            DrawSamples(shiftedPeaks, Brushes.Teal, waveformTop + LaneHeight * 1.5);
        }

        DrawDialogueOverlaps(drawing);
        drawing.Pop();
    }

    private void DrawDialogueOverlaps(DrawingContext drawing)
    {
        foreach (var lane in hits.Where(hit => hit.Row.IsDialogue).GroupBy(hit => hit.Lane))
        {
            foreach (var overlap in OverlapRanges(lane.Select(hit => (hit.Start, hit.End))))
            {
                double start = Math.Max(Gutter, X(overlap.Start));
                double end = Math.Min(ActualWidth, X(overlap.End));
                if (end > start)
                    drawing.DrawRectangle(Brushes.DarkOrange, null, new Rect(start, lanes[lane.Key].Bottom - 5, end - start, 3));
            }
        }
    }

    private static IEnumerable<(double Start, double End)> OverlapRanges(IEnumerable<(double Start, double End)> spans)
    {
        int active = 0;
        double start = 0;
        foreach (var point in spans.Where(span => span.End > span.Start)
                     .SelectMany(span => new[] { (Time: span.Start, Delta: 1), (Time: span.End, Delta: -1) })
                     .GroupBy(point => point.Time).OrderBy(group => group.Key))
        {
            int next = active + point.Sum(change => change.Delta);
            if (active < 2 && next >= 2)
                start = point.Key;
            else if (active >= 2 && next < 2)
                yield return (start, point.Key);
            active = next;
        }
    }

    private IEnumerable<(double Start, double End, bool LeftEdge, bool RightEdge)> ProjectedIntervals(
        TimelineRow row, IReadOnlyList<PicturePart> visibleParts, double shift = 0)
    {
        foreach (var interval in VisualIntervals(row, shift))
        {
            if (picture.Count == 0)
            {
                yield return interval;
                continue;
            }
            foreach (var part in visibleParts)
            {
                double start = Math.Max(interval.Start, part.Start), end = Math.Min(interval.End, part.SourceEnd);
                if (start < end || row.Kind == "events" && interval.Start == interval.End &&
                    interval.Start >= part.Start && interval.Start < part.SourceEnd)
                    yield return (part.Offset + start - part.Start, part.Offset + end - part.Start,
                        interval.LeftEdge && Math.Abs(start - interval.Start) < .000001,
                        interval.RightEdge && Math.Abs(end - interval.End) < .000001);
            }
        }
    }

    private IEnumerable<(double Start, double End, bool LeftEdge, bool RightEdge)> VisualIntervals(TimelineRow row, double shift = 0)
    {
        double clipStart = row.Start + shift, clipEnd = row.End + shift;
        bool editable = row.IsPreview && (row.Kind == "voice" || row.Kind == "scenes" && !row.Data.Flag("virtual_scene"));
        if (audioWindows.Count == 0 || !row.IsPreview || row.Kind != "voice")
        {
            yield return (clipStart, clipEnd, editable, editable);
            yield break;
        }
        foreach (var (start, end, offset) in audioWindows)
        {
            double left = Math.Max(start, clipStart + offset), right = Math.Min(end, clipEnd + offset);
            if (left < right)
                yield return (left, right, editable && Math.Abs(left - (clipStart + offset)) < .000001,
                    editable && Math.Abs(right - (clipEnd + offset)) < .000001);
        }
    }

    private void Segment(DrawingContext drawing, TimelineRow row, double start, double end, int lane, bool leftEdge, bool rightEdge)
    {
        if (end < left || start > left + span)
            return;
        double x = Math.Max(Gutter, X(start));
        double height = lanes[lane].Height;
        double segmentHeight = row.Score is >= 0 and double score
            ? Math.Clamp(score, 0, 10) / 10 * Math.Max(1, height - 16) + 6 : height - 14;
        var rect = new Rect(x, lanes[lane].Bottom - segmentHeight - 7,
            Math.Max(2, Math.Min(ActualWidth, X(end)) - x), Math.Max(1, segmentHeight));
        var hit = new ClipHit(rect, row, leftEdge && X(start) >= Gutter - .5,
            rightEdge && X(end) <= ActualWidth + .5, lane, start, end);
        DrawClip(drawing, hit);
        hits.Add(hit);
    }

    private void DrawClip(DrawingContext drawing, ClipHit hit)
    {
        var (rect, row, _, _, _, _, _) = hit;
        drawing.DrawRoundedRectangle(row.Brush, row.IsPreview ? new Pen(Brushes.DarkSlateBlue, .8) : null, rect, 3, 3);
        if (rect.Width > 32 && rect.Height > 14)
        {
            drawing.PushClip(new RectangleGeometry(rect));
            double labelX = rect.X + (hit.LeftEdge ? 10 : 4);
            double labelY = rect.Y + Math.Max(2, (rect.Height - (rect.Height >= 38 ? 32 : 16)) / 2);
            Text(drawing, row.TimelineLabel, labelX, labelY, row.Ink);
            if (rect.Width >= 105 && rect.Height >= 38)
                Text(drawing, $"{row.End - row.Start:0.###} 秒", labelX, labelY + 16, row.Ink);
            drawing.Pop();
        }
        if (row.HasSubtitleOverride && rect.Width >= 12 && rect.Height >= 8)
            drawing.DrawEllipse(Brushes.Gold, null, new Point(rect.Right - 6, rect.Top + 4), 2, 2);
        var grip = new Pen(Brushes.White, 1.7);
        double inset = Math.Clamp(rect.Width / 5, 1, 4);
        if (rect.Height >= 8)
        {
            if (hit.LeftEdge)
                drawing.DrawLine(grip, new Point(rect.Left + inset, rect.Top + 4), new Point(rect.Left + inset, rect.Bottom - 4));
            if (hit.RightEdge)
                drawing.DrawLine(grip, new Point(rect.Right - inset, rect.Top + 4), new Point(rect.Right - inset, rect.Bottom - 4));
        }
    }

    private int HitPriority(TimelineRow row) => row == locatedRow ? 2 : selected.Contains(row) ? 1 : 0;

    private ClipHit? HitClip(Point point) => hits.AsEnumerable().Reverse().Where(hit => hit.Rect.Contains(point))
        .OrderByDescending(hit => HitPriority(hit.Row)).FirstOrDefault();

    internal TimelineRow[] OverlappingDialoguesAt(Point point) => OnRuler(point) ? [] : hits.AsEnumerable().Reverse()
        .Where(hit => hit.Row.IsDialogue && point.Y >= hit.Rect.Top && point.Y <= hit.Rect.Bottom &&
            TimeAt(point.X) >= hit.Start && TimeAt(point.X) < hit.End)
        .Select(hit => hit.Row).Distinct().ToArray();

    private (ClipHit Hit, bool Left)? HitEdge(Point point)
    {
        var front = HitClip(point);
        foreach (var hit in hits.Where(hit => (hit.LeftEdge || hit.RightEdge) && hit.Rect.Top <= point.Y && point.Y <= hit.Rect.Bottom &&
                         (front == null || HitPriority(front.Row) == 0 || front.Row == hit.Row) &&
                         hit.Rect.Left - 8 <= point.X && point.X <= hit.Rect.Right + 8)
                     .OrderByDescending(hit => HitPriority(hit.Row)).ThenByDescending(hit => hit.Rect.Contains(point))
                     .ThenBy(hit => hit.Rect.Width))
        {
            double tolerance = Math.Clamp(hit.Rect.Width / 3, 3, 8);
            double left = hit.LeftEdge ? Math.Abs(point.X - hit.Rect.Left) : double.PositiveInfinity;
            double right = hit.RightEdge ? Math.Abs(point.X - hit.Rect.Right) : double.PositiveInfinity;
            if (Math.Min(left, right) <= tolerance)
                return (hit, left <= right);
        }
        return null;
    }

    private void Text(DrawingContext drawing, string text, double x, double y, Brush? brush = null)
    {
        var formatted = new FormattedText(text, CultureInfo.CurrentUICulture, FlowDirection.LeftToRight,
            new Typeface("Microsoft YaHei UI"), 12, brush ?? Brushes.DimGray, VisualTreeHelper.GetDpi(this).PixelsPerDip);
        drawing.DrawText(formatted, new Point(x, y));
    }

    internal bool TryZoomFromWheel(Point point, int delta, bool forceZoom)
    {
        if (!new Rect(RenderSize).Contains(point) || (!forceZoom && (point.X < Gutter || LaneAt(point) < 0)))
            return false;
        if (trim != null || dialogueDrag != null || resizeDrag != null)
            return true;

        double x = Math.Clamp(point.X, Gutter + 1, Math.Max(Gutter + 1, ActualWidth));
        SetScale(scale * Math.Pow(1.2, delta / 120d), DisplayTime(SourceTime(TimeAt(x))), x - Gutter);
        return true;
    }

    internal void ScrollHorizontally(double delta)
    {
        if (delta == 0 || ActualWidth <= Gutter || length <= .01 || trim != null || dialogueDrag != null || resizeDrag != null)
            return;
        // A fully fitted timeline needs a wider content area before it can pan.
        if ((length - span) * scale < 1)
            Zoom(.8);
        waitForPlayheadInView = true;
        PanToHorizontalOffset(left * scale + delta / 120d * 48);
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        var point = e.GetPosition(this);
        if (!Splitting && GroupControlAt(point) is { } group)
        {
            Focus();
            ToggleLaneGroup(group);
            e.Handled = true;
            return;
        }
        if (!Splitting && LaneControlAt(point) is { } control)
        {
            Focus();
            LanePlaybackRequested?.Invoke(control.Key, control.Stop);
            e.Handled = true;
            return;
        }
        if (!Splitting && FindSizer(point) is { } sizer)
        {
            Focus();
            resizeDrag = sizer;
            FitAnchorChanged?.Invoke(null);
            Cursor = ResizeCursor(sizer.Axis);
            CaptureMouse();
            e.Handled = true;
            return;
        }
        if (point.X < Gutter)
            return;
        Focus();
        if (splitCursor is { } split)
        {
            double time = SourceTime(TimeAt(point.X));
            if (time >= split.Min - .001 && time <= split.Max + .001)
            {
                SetSplitPoint(time);
                ConfirmSplit();
            }
            e.Handled = true;
            return;
        }
        if (e.ClickCount == 2 && Keyboard.Modifiers == ModifierKeys.None && !OnRuler(point) &&
            HitClip(point) is { Row: { IsPreview: true, IsDialogue: true } dialogue } hit)
        {
            e.Handled = true;
            EditDialogueText?.Invoke(dialogue, hit.Rect);
            return;
        }
        var marker = offsetHits.FirstOrDefault(item => item.Bounds.Contains(point));
        if (marker.Bounds.Width > 0)
        {
            EditOffsetPoint?.Invoke(marker.Time);
            e.Handled = true;
            return;
        }
        if (!OnRuler(point) && (Keyboard.Modifiers & (ModifierKeys.Alt | ModifierKeys.Control | ModifierKeys.Shift)) == 0 &&
            HitEdge(point) is { } edge && TrimLimits is { } limits)
        {
            double time = edge.Left ? edge.Hit.Row.Start : edge.Hit.Row.End;
            var range = limits(edge.Hit.Row, edge.Left);
            trim = new ClipDrag(edge.Hit, edge.Left, point.X, time, span / Math.Max(1, ActualWidth - Gutter), range.Min, range.Max);
            trimTime = time;
            Cursor = Cursors.SizeWE;
            CaptureMouse();
            e.Handled = true;
            return;
        }
        var modifiers = Keyboard.Modifiers;
        selectionLane = LaneAt(point);
        pressed = OnRuler(point) ? null : HitClip(point)?.Row;
        additiveDrag = modifiers.HasFlag(ModifierKeys.Control);
        dragMode = OnRuler(point) ? DragMode.Ruler :
            point.Y >= waveformEditTop && point.Y <= waveformEditBottom ? DragMode.Waveform :
            selectionLane < 0 ? DragMode.Click :
            pressed == null && modifiers == ModifierKeys.Alt ? DragMode.Pan :
            pressed == null || modifiers.HasFlag(ModifierKeys.Shift) ? DragMode.Lane :
            additiveDrag || pressed.Kind == "events" ? DragMode.Click :
            modifiers == ModifierKeys.None && pressed is { IsPreview: true, IsDialogue: true } && DialogueMoveLimits != null
                ? DragMode.MoveDialogue : DragMode.Transfer;
        if (dragMode == DragMode.MoveDialogue)
        {
            var (min, max) = DialogueMoveLimits!(pressed!);
            dialogueDrag = new DialogueDrag(DialoguePointerTime(point.X), min, max);
        }
        panLeft = left * scale;
        panTop = rulerOffset;
        dragMoved = false;
        dragStart = dragEnd = point;
        CaptureMouse();
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        var point = e.GetPosition(this);
        if (resizeDrag is { } resizing)
        {
            ResizeAt(resizing, point);
            return;
        }
        if (trim is { } edit)
        {
            trimTime = ClipDragTime(edit, point.X);
            InvalidateVisual();
            return;
        }
        if (Splitting)
        {
            if (point.X >= Gutter)
                SetSplitPoint(SourceTime(TimeAt(point.X)));
            return;
        }
        if (dragStart == null)
        {
            var laneControl = LaneControlAt(point);
            var groupControl = GroupControlAt(point);
            var hovered = HitClip(point);
            Cursor = laneControl != null || groupControl != null ? Cursors.Hand : FindSizer(point) is { } sizer ? ResizeCursor(sizer.Axis) :
                HitEdge(point) != null || hovered?.Row is { IsPreview: true, IsDialogue: true } ? Cursors.SizeWE : Cursors.Arrow;
            string? tip = groupControl is { } group ? (IsExpanded(group) ? "收起" : "展开") + "分类子轨" : laneControl is { } control
                ? control.Stop ? "停止本轨播放" : playingLane == control.Key ? lanePlaying ? "暂停播放" : "继续播放"
                    : LanePlaybackRows(control.Key).Any(selected.Contains) ? "播放本轨选中片段" : "播放本轨全部可见片段"
                : hovered != null
                ? $"{hovered.Row.TimelineLabel}\n{hovered.Row.StartText} – {hovered.Row.EndText}" : null;
            if (!Equals(tip, ToolTip))
                ToolTip = tip;
            return;
        }
        var from = dragStart.Value;
        double dx = point.X - from.X, dy = point.Y - rulerOffset - (from.Y - panTop);
        if (!dragMoved && (dragMode is DragMode.Pan or DragMode.Transfer
                ? Math.Max(Math.Abs(dx), Math.Abs(dy)) : Math.Abs(dx)) >= 4)
        {
            dragMoved = true;
            FitAnchorChanged?.Invoke(null);
        }
        if (dragMoved && dragMode == DragMode.Pan)
        {
            Cursor = Cursors.SizeAll;
            PanToHorizontalOffset(panLeft - dx);
            VerticalPan?.Invoke(panTop - dy);
            return;
        }
        if (dragMoved && dragMode == DragMode.Transfer && pressed is { } row)
        {
            dragStart = null;
            ReleaseMouseCapture();
            DragDrop.DoDragDrop(this, new DataObject(typeof(TimelineRow), row), DragDropEffects.Copy);
            return;
        }
        dragEnd = point;
        InvalidateVisual();
    }

    protected override void OnMouseRightButtonUp(MouseButtonEventArgs e)
    {
        Point point = e.GetPosition(this);
        if (point.X < Gutter)
            return;
        var marker = offsetHits.FirstOrDefault(item => item.Bounds.Contains(point));
        if (marker.Bounds.Width > 0)
        {
            EditOffsetPoint?.Invoke(marker.Time);
            e.Handled = true;
            return;
        }
        bool ruler = OnRuler(point);
        var hit = ruler ? null : HitClip(point);
        double time = TimeAt(point.X);
        int lane = LaneAt(point);
        var previewLane = lane >= 0 && lanes[lane].Key.Preview;
        bool previewSceneLane = previewLane && Kinds[lanes[lane].Key.Kind] == "scenes";
        LaneKey? dialogueLane = hit == null && previewLane && Kinds[lanes[lane].Key.Kind] == "voice" ? lanes[lane].Key : null;
        bool inSelection = hit == null && previewLane &&
            BoundsOf(selected.Where(row => row.IsPreview)) is { } range && time >= range.Start && time <= range.End;
        ContextClip?.Invoke(hit?.Row, inSelection || previewSceneLane && hit == null, SourceTime(time), ruler, dialogueLane);
        e.Handled = true;
    }

    protected override void OnLostMouseCapture(MouseEventArgs e)
    {
        dragStart = null;
        pressed = null;
        trim = null;
        dialogueDrag = null;
        resizeDrag = null;
        InvalidateVisual();
    }

    protected override void OnMouseLeftButtonUp(MouseButtonEventArgs e)
    {
        if (resizeDrag is { } resizing)
        {
            resizeDrag = null;
            ResizeAt(resizing, e.GetPosition(this));
            ReleaseMouseCapture();
            e.Handled = true;
            return;
        }
        if (trim is { } edit)
        {
            double time = ClipDragTime(edit, e.GetPosition(this).X);
            trim = null;
            ReleaseMouseCapture();
            if (Math.Abs(time - edit.Time) >= .0005)
                MoveEdge?.Invoke(edit.Hit.Row, edit.Left, time);
            else if (edit.Hit.Row.IsDialogue)
                ActivateClip?.Invoke(edit.Hit.Row);
            InvalidateVisual();
            e.Handled = true;
            return;
        }
        if (dragStart is not Point from)
            return;
        var to = e.GetPosition(this);
        var row = pressed;
        var mode = dragMode;
        bool moved = dragMoved || (mode is DragMode.Ruler or DragMode.MoveDialogue && Math.Abs(to.X - from.X) >= 4);
        bool additive = additiveDrag;
        int lane = selectionLane;
        var move = dialogueDrag;
        dialogueDrag = null;
        dragStart = null;
        ReleaseMouseCapture();
        if (!moved)
        {
            var modifiers = Keyboard.Modifiers;
            if (row != null && (modifiers.HasFlag(ModifierKeys.Control) || modifiers.HasFlag(ModifierKeys.Shift)))
            {
                rulerRange = null;
                ToggleRow?.Invoke(row, to);
            }
            else
            {
                if (row is { IsDialogue: true })
                {
                    var overlap = OverlappingDialoguesAt(to);
                    if (HitPriority(row) > 0 && overlap.Length > 1 && Array.IndexOf(overlap, row) is int index && index >= 0)
                        row = overlap[(index + 1) % overlap.Length];
                    ActivateClip?.Invoke(row);
                }
                double time = TimeAt(to.X);
                if (!(mode == DragMode.Ruler && rulerRange is { } old && time >= old.Start && time <= old.End)
                    && (row == null || !selected.Contains(row)))
                {
                    rulerRange = null;
                    SelectRegion?.Invoke([], false, to);
                }
                Seek?.Invoke(ClickSourceTime(to.X, row), row);
            }
        }
        else if (mode == DragMode.Ruler)
        {
            double start = TimeAt(Math.Min(from.X, to.X));
            double end = TimeAt(Math.Max(from.X, to.X));
            if (end > start)
            {
                rulerRange = (start, end);
                FitAnchorChanged?.Invoke(to);
            }
        }
        else if (mode == DragMode.Waveform)
            OffsetDrag?.Invoke(TimeAt(to.X) - TimeAt(from.X));
        else if (move != null && row != null)
            MoveDialogue?.Invoke(row, DialogueShift(move, to.X));
        else if (mode == DragMode.Lane)
        {
            double first = TimeAt(Math.Min(from.X, to.X)), last = TimeAt(Math.Max(from.X, to.X));
            rulerRange = null;
            SelectRegion?.Invoke(hits.Where(hit => hit.Lane == lane && hit.Start < last && hit.End > first)
                .Select(hit => hit.Row).Distinct().ToArray(), additive, to);
        }
        InvalidateVisual();
    }

    protected override void OnDragOver(DragEventArgs e)
    {
        if (!e.Data.GetDataPresent(typeof(TimelineRow)))
            return;
        Point point = e.GetPosition(this);
        e.Effects = point.X >= Gutter && PreviewLaneAt(point) ? DragDropEffects.Copy : DragDropEffects.None;
        e.Handled = true;
    }

    protected override void OnDrop(DragEventArgs e)
    {
        if (e.Data.GetData(typeof(TimelineRow)) is not TimelineRow row)
            return;
        Point point = e.GetPosition(this);
        if (point.X >= Gutter && PreviewLaneAt(point))
            DropClip?.Invoke(row);
        e.Handled = true;
    }

    private static double ClipDragTime(ClipDrag edit, double pointer) =>
        Math.Clamp(edit.Time + (pointer - edit.X) * edit.Scale, edit.Min, edit.Max);

    private double DialoguePointerTime(double x)
    {
        double time = SourceTime(TimeAt(x));
        var window = audioWindows.FirstOrDefault(window => window.Start <= time && time < window.End);
        return time - window.Offset;
    }

    private double DialogueShift(DialogueDrag move, double x) =>
        Math.Clamp(Math.Round(DialoguePointerTime(x) - move.Origin, 3), move.Min, move.Max);

    private ResizeDrag? FindSizer(Point point)
    {
        int lane = LaneAt(point);
        var viewportPoint = new Point(point.X, point.Y - rulerOffset);
        if (point.X >= Gutter - 8 && point.X < Gutter && (OnRuler(point) || lane >= 0))
            return new ResizeDrag(ResizeAxis.Label, -1, viewportPoint, Gutter);
        double right = X(length);
        if (OnRuler(point) && point.X >= Math.Max(Gutter, right - 10) && point.X <= right)
            return new ResizeDrag(ResizeAxis.Time, -1, viewportPoint, length * scale);
        if (lane >= 0 && point.Y >= lanes[lane].Bottom - 6)
            return new ResizeDrag(ResizeAxis.Row, lane, viewportPoint, lanes[lane].Height);
        return null;
    }

    private static Cursor ResizeCursor(ResizeAxis axis) => axis == ResizeAxis.Row ? Cursors.SizeNS : Cursors.SizeWE;

    private void ResizeAt(ResizeDrag resizing, Point point)
    {
        double dx = point.X - resizing.Start.X;
        switch (resizing.Axis)
        {
            case ResizeAxis.Label:
                manualLabelWidth = resizing.Initial + dx;
                staticDrawing = null;
                RefreshViewportSize();
                break;
            case ResizeAxis.Row:
                if (resizing.Lane < lanes.Length)
                {
                    rowHeights[lanes[resizing.Lane].Key] = Math.Clamp(resizing.Initial + point.Y - rulerOffset - resizing.Start.Y, 32, 480);
                    LayoutLanes();
                    staticDrawing = null;
                    InvalidateMeasure();
                    InvalidateVisual();
                }
                break;
            default:
                double playhead = DisplayTime(cursor);
                double anchor = playhead >= left && playhead <= left + span ? playhead : TimeAt(Gutter + BodyWidth / 2);
                SetScale((resizing.Initial + dx) / length, anchor, BodyWidth / 2);
                break;
        }
    }
}

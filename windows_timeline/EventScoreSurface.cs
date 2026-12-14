using System.Globalization;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace WindowsTimeline;

internal sealed record EventScorePoint(double Start, double End, double Score, string Type, string Title,
    bool Visible = true, bool Included = false)
{
    internal static EventScorePoint[] Read(JsonObject catalog) => catalog.Objects("events")
        .Select(item =>
        {
            var score = item["scoring"] as JsonObject;
            return new EventScorePoint(Time(item, "start"), Time(item, "end"),
                score.Num(score?["total"] == null ? "final" : "total", double.NaN), TypeOf(item),
                FirstText(item, "title", "label", "id"));
        })
        .Where(point => double.IsFinite(point.Start) && double.IsFinite(point.End) &&
            point.End >= point.Start && double.IsFinite(point.Score) && point.Score >= 0)
        .OrderBy(point => point.Start).ThenBy(point => point.End).ToArray();

    internal static string[] ColorOrder(JsonObject catalog, EventScorePoint[] points) => catalog.Objects("events")
        .Where(item => Time(item, "end") > Time(item, "start"))
        .Select(TypeOf).Concat(points.Select(point => point.Type)).Distinct().ToArray();

    private static double Time(JsonObject item, string key)
    {
        double value = item.Num(key, double.NaN);
        if (double.IsFinite(value))
            return value;
        return item[key] is JsonValue entry && entry.TryGetValue<string>(out var text) &&
            double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out value) && double.IsFinite(value)
            ? value : double.NaN;
    }

    private static string FirstText(JsonObject item, params string[] keys) =>
        keys.Select(key => item.Str(key)).FirstOrDefault(value => value.Length > 0) ?? "";

    private static string TypeOf(JsonObject item) =>
        FirstText(item, "type", "category") is { Length: > 0 } type ? type : "unknown";

    internal static string TypeName(string type) => type switch
    {
        "action" => "动作或互动", "outcome" => "状态或结果", "exploration" => "移动或发现",
        "narrative" => "叙事", "interface" => "界面操作", "transition" => "状态切换",
        "conversation" => "对话", "unknown" => "未分类", _ => type
    };
}

public sealed class EventScoreSurface : FrameworkElement
{
    private EventScorePoint[] points = [];
    private Dictionary<string, Pen> rings = [];
    private double scoreMax = 10;
    private readonly ToolTip details = new();
    private const double Left = 25;
    private const double Top = 21;
    private const double Right = 10;
    private const double Bottom = 29;
    private static readonly int[] TypeColors = [0x185FA5, 0x993C1D, 0x534AB7, 0x0F6E56, 0x854F0B, 0x993556, 0x3B6D11, 0x526171];
    private static readonly Pen GridLine = new(new SolidColorBrush(Color.FromArgb(77, 230, 235, 243)), 1);
    private static readonly Brush Used = new SolidColorBrush(Color.FromRgb(255, 90, 96));
    private static readonly Pen UsedLine = new(Used, 1.3);
    internal event Action<double>? Seek;

    public EventScoreSurface()
    {
        ToolTip = details;
        ToolTipService.SetIsEnabled(this, false);
    }

    internal void Display(EventScorePoint[] values, string[] types)
    {
        points = values;
        scoreMax = Math.Max(10, Math.Ceiling(points.Select(point => point.Score).DefaultIfEmpty(0).Max() / 2) * 2);
        rings = types.Select((type, index) => (type, ring: new Pen(new SolidColorBrush(RingColor(index)), 1.4)))
            .ToDictionary(entry => entry.type, entry => entry.ring);
        int shown = points.Count(point => point.Visible);
        int covered = points.Count(point => point.Visible && point.Included);
        AutomationProperties.SetName(this, $"事件综合分分布，显示 {shown}/{points.Length} 个，预览覆盖 {covered} 个");
        ToolTipService.SetIsEnabled(this, false);
        Cursor = Cursors.Arrow;
        InvalidateVisual();
    }

    private Point Position(int index, double score) => new(
        Left + (points.Length == 1 ? .5 : index / (double)Math.Max(1, points.Length - 1)) * Math.Max(1, ActualWidth - Left - Right),
        Top + (1 - score / scoreMax) * Math.Max(1, ActualHeight - Top - Bottom));

    private static Color RingColor(int index)
    {
        if (index < TypeColors.Length)
        {
            int rgb = TypeColors[index];
            return Color.FromRgb(Lighten((rgb >> 16) & 255), Lighten((rgb >> 8) & 255), Lighten(rgb & 255));
        }
        double hue = index * 137.508 / 30;
        byte Channel(double offset)
        {
            double k = (offset + hue) % 12;
            return Lighten(255 * (.39 - .39 * .62 * Math.Max(-1, Math.Min(Math.Min(k - 3, 9 - k), 1))));
        }
        return Color.FromRgb(Channel(0), Channel(8), Channel(4));

        static byte Lighten(double channel) => (byte)Math.Round(channel * .57 + 255 * .43);
    }

    protected override void OnRender(DrawingContext dc)
    {
        dc.DrawRectangle(Brushes.Transparent, null, new Rect(RenderSize));
        if (ActualWidth < Left + Right + 10 || ActualHeight < Top + Bottom + 10 || points.Length == 0)
            return;

        void Text(string label, double x, double y, TextAlignment alignment = TextAlignment.Left)
        {
            var text = new FormattedText(label, CultureInfo.CurrentCulture, FlowDirection.LeftToRight,
                new Typeface("Segoe UI"), 10, Brushes.Gainsboro, VisualTreeHelper.GetDpi(this).PixelsPerDip);
            double offset = alignment switch { TextAlignment.Center => text.Width / 2, TextAlignment.Right => text.Width, _ => 0 };
            dc.DrawText(text, new Point(x - offset, y));
        }

        Text("综合分", 0, 0);
        if (ActualWidth >= 125)
        {
            dc.DrawEllipse(Used, null, new Point(ActualWidth - 87, 7), 3, 3);
            Text("预览覆盖事件", ActualWidth - 80, 0);
        }

        double axisY = Position(0, 0).Y;
        for (int tick = 0; tick <= 5; tick++)
        {
            double score = scoreMax * tick / 5;
            double y = Position(0, score).Y;
            dc.DrawLine(GridLine, new Point(Left, y), new Point(ActualWidth - Right, y));
            Text(score.ToString("0.#", CultureInfo.CurrentCulture), Left - 4, y - 7, TextAlignment.Right);
        }
        dc.DrawLine(GridLine, new Point(Left, Top), new Point(Left, axisY));

        int tickCount = Math.Min(points.Length, Math.Clamp((int)((ActualWidth - Left - Right) / 23), 2, 6));
        for (int tick = 0; tick < tickCount; tick++)
        {
            int index = tickCount == 1 ? 0 : (int)Math.Round(tick * (points.Length - 1d) / (tickCount - 1), MidpointRounding.AwayFromZero);
            double x = Position(index, 0).X;
            dc.DrawLine(GridLine, new Point(x, axisY), new Point(x, axisY + 4));
            Text((index + 1).ToString(CultureInfo.CurrentCulture), x, axisY + 4, TextAlignment.Center);
        }
        Text(ActualWidth >= 164 ? "时间序号（按原片事件起点）" : "时间序号", ActualWidth / 2, ActualHeight - 13, TextAlignment.Center);

        Point? last = null;
        var dots = new List<(Point At, EventScorePoint Event)>();
        for (int index = 0; index < points.Length; index++)
        {
            var point = points[index];
            if (!point.Visible)
                continue;
            var at = Position(index, point.Score);
            if (point.Included)
            {
                if (last is Point previous)
                    dc.DrawLine(UsedLine, previous, at);
                last = at;
            }
            dots.Add((at, point));
        }
        foreach (var (at, point) in dots.OrderBy(dot => dot.Event.Included))
        {
            double radius = point.Included ? 3.5 : 2.5;
            dc.DrawEllipse(point.Included ? Used : null, rings[point.Type], at, radius, radius);
        }
        if (dots.Count == 0)
            Text("没有符合筛选的事件", ActualWidth / 2, (Top + axisY) / 2, TextAlignment.Center);
    }

    private int Hit(Point cursor)
    {
        if (ActualWidth < Left + Right + 10 || ActualHeight < Top + Bottom + 10)
            return -1;
        int nearest = -1;
        double radiusSquared = 81;
        for (int index = 0; index < points.Length; index++)
        {
            var point = points[index];
            if (!point.Visible)
                continue;
            double distance = (Position(index, point.Score) - cursor).LengthSquared;
            if (distance < radiusSquared || (distance == radiusSquared && nearest >= 0 && point.Included && !points[nearest].Included))
            {
                nearest = index;
                radiusSquared = distance;
            }
        }
        return nearest;
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        int index = Hit(e.GetPosition(this));
        Cursor = index >= 0 ? Cursors.Hand : Cursors.Arrow;
        ToolTipService.SetIsEnabled(this, index >= 0);
        if (index >= 0)
        {
            var point = points[index];
            details.Content = $"{index + 1}. {point.Title} · {EventScorePoint.TypeName(point.Type)} · {point.Score:0.00} 分" +
                $"\n{Time(point.Start)}–{Time(point.End)}" + (point.Included ? " · 预览覆盖" : "");
        }

        static string Time(double seconds)
        {
            var time = TimeSpan.FromSeconds(Math.Max(0, seconds));
            return time.TotalHours >= 1 ? $"{(int)time.TotalHours}:{time.Minutes:00}:{time.Seconds:00}" : $"{time.Minutes}:{time.Seconds:00}";
        }
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        int index = Hit(e.GetPosition(this));
        if (index >= 0)
        {
            Seek?.Invoke(points[index].Start);
            e.Handled = true;
        }
    }
}

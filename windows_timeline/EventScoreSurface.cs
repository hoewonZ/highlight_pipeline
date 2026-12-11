using System.Globalization;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

namespace WindowsTimeline;

public sealed class EventScoreSurface : FrameworkElement
{
    private (double Time, double Score, string Type, bool Included)[] points = [];
    private double duration = 1;
    private const double Gutter = 17;
    private const double Bottom = 17;
    private static readonly Brush[] PointColors = [Brushes.LightSkyBlue, Brushes.PaleGreen, Brushes.Khaki, Brushes.Plum];
    private static readonly Pen GridLine = new(Brushes.DimGray, 1);
    private static readonly Pen UsedLine = new(Brushes.LightCoral, 1.3);
    internal event Action<double>? Seek;

    internal void Display((double Time, double Score, string Type, bool Included)[] values, double length)
    {
        points = values;
        duration = Math.Max(1, length);
        InvalidateVisual();
    }

    private Point Position(double time, double score) => new(
        Gutter + Math.Clamp(time / duration, 0, 1) * Math.Max(1, ActualWidth - Gutter - 5),
        6 + (1 - Math.Clamp(score / 10, 0, 1)) * Math.Max(1, ActualHeight - Bottom - 6));

    protected override void OnRender(DrawingContext dc)
    {
        dc.DrawRectangle(Brushes.Transparent, null, new Rect(RenderSize));
        if (ActualWidth < 25 || ActualHeight < 35)
            return;
        void Text(string label, double x, double y) => dc.DrawText(new FormattedText(label, CultureInfo.CurrentCulture,
            FlowDirection.LeftToRight, new Typeface("Segoe UI"), 9, Brushes.Gainsboro,
            VisualTreeHelper.GetDpi(this).PixelsPerDip), new Point(x, y));
        foreach (int score in new[] { 0, 5, 10 })
        {
            var left = Position(0, score);
            dc.DrawLine(GridLine, left, Position(duration, score));
            Text(score.ToString(CultureInfo.CurrentCulture), 0, left.Y - 6);
        }
        Text("0:00", Gutter, ActualHeight - 14);
        if (ActualWidth >= 76)
            Text($"{(int)(duration / 60):00}:{(int)(duration % 60):00}", ActualWidth - 30, ActualHeight - 14);
        var colors = points.Select(point => point.Type).Distinct().Order(StringComparer.Ordinal)
            .Select((type, index) => (type, color: PointColors[index % PointColors.Length])).ToDictionary(x => x.type, x => x.color);
        Point? last = null;
        foreach (var value in points.OrderBy(point => point.Time))
        {
            var at = Position(value.Time, value.Score);
            if (value.Included)
            {
                if (last is Point previous)
                    dc.DrawLine(UsedLine, previous, at);
                last = at;
            }
            dc.DrawEllipse(value.Included ? Brushes.LightCoral : null, new Pen(colors[value.Type], 1), at, 2, 2);
        }
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        var cursor = e.GetPosition(this);
        if (points.Length == 0)
            return;
        var nearest = points.MinBy(point => (Position(point.Time, point.Score) - cursor).LengthSquared);
        if ((Position(nearest.Time, nearest.Score) - cursor).Length <= 11)
            Seek?.Invoke(nearest.Time);
    }
}

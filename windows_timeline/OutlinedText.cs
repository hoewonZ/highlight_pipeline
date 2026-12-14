using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace WindowsTimeline;

internal sealed class OutlinedText : Decorator
{
    public Color StrokeColor { get; init; }
    public double StrokeWidth { get; init; }

    protected override void OnRender(DrawingContext drawing)
    {
        if (Child is not TextBlock text || text.ActualWidth <= text.Padding.Left + text.Padding.Right)
            return;

        var formatted = new FormattedText(text.Text, CultureInfo.CurrentUICulture, text.FlowDirection,
            new Typeface(text.FontFamily, text.FontStyle, text.FontWeight, text.FontStretch),
            text.FontSize, text.Foreground, VisualTreeHelper.GetDpi(this).PixelsPerDip)
        {
            MaxTextWidth = text.ActualWidth - text.Padding.Left - text.Padding.Right,
            TextAlignment = text.TextAlignment
        };
        var origin = text.TranslatePoint(new Point(text.Padding.Left, text.Padding.Top), this);
        var outline = new Pen(new SolidColorBrush(StrokeColor), Math.Max(.6, text.FontSize * StrokeWidth / 500))
        {
            LineJoin = PenLineJoin.Round
        };
        var geometry = formatted.BuildGeometry(origin);
        drawing.DrawGeometry(null, outline, geometry);
        drawing.DrawGeometry(text.Foreground, null, geometry);
    }

    internal static FrameworkElement Wrap(TextBlock text, System.Text.Json.Nodes.JsonObject style)
    {
        bool hasColor = ColorField.TryParse(style.Str("stroke_color"), out var color);
        double width = style.Num("stroke_width", hasColor ? 40 : 0);
        if (width <= 0)
            return text;
        text.Opacity = 0;
        return new OutlinedText { Child = text, StrokeColor = hasColor ? color : Color.FromRgb(25, 18, 14), StrokeWidth = width };
    }
}

using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace WindowsTimeline;

public partial class TimelineWindow
{
    private Popup? offsetEditor;

    private void CloseOffsetEditor()
    {
        if (offsetEditor is { } editor)
            editor.IsOpen = false;
    }

    private void OpenOffsetEditor(long time)
    {
        if (busy || session == null || videoPath == null || time < 0 || time / 1000d >= Duration)
            return;
        CloseOffsetEditor();
        if (playing)
            Pause();
        long Delta() => (long)previews.Objects("audio_sync_points").FirstOrDefault(point => point.Num("time_ms") == time).Num("delta_ms");
        double start = Math.Max(0, time / 1000d - 3), end = Math.Min(Duration, time / 1000d + 5);
        var popup = new Popup { PlacementTarget = Chart, Placement = PlacementMode.MousePoint, StaysOpen = false, AllowsTransparency = true };
        var panel = new StackPanel();
        var header = new DockPanel { Margin = new Thickness(0, 0, 0, 5) };
        var close = new Button { Content = "关闭", Margin = new Thickness(0) };
        close.Click += (_, _) => popup.IsOpen = false;
        DockPanel.SetDock(close, Dock.Right);
        header.Children.Add(close);
        header.Children.Add(new TextBlock { Text = "原片 " + TimelineRow.Format(time / 1000d), FontWeight = FontWeights.SemiBold,
            VerticalAlignment = VerticalAlignment.Center });
        panel.Children.Add(header);
        var actionRow = new WrapPanel { Margin = new Thickness(0, 3, 0, 0) };
        actionRow.Children.Add(new TextBlock { Text = "增量（秒）", Margin = new Thickness(0, 0, 6, 0), VerticalAlignment = VerticalAlignment.Center });
        var field = new TextBox { Text = FormatDelta(Delta()), Width = 75, Margin = new Thickness(0, 0, 8, 0), VerticalContentAlignment = VerticalAlignment.Center };
        actionRow.Children.Add(field);
        var save = new Button { Content = "保存偏移" };
        var remove = new Button { Content = "删除偏移" };
        remove.Visibility = Delta() == 0 ? Visibility.Collapsed : Visibility.Visible;
        actionRow.Children.Add(save);
        actionRow.Children.Add(remove);
        panel.Children.Add(actionRow);
        var total = new TextBlock { Foreground = Brushes.DimGray, Margin = new Thickness(0, 4, 0, 6) };
        panel.Children.Add(total);
        var auditionRow = new WrapPanel();
        var original = new Button { Content = "试听原始" };
        var corrected = new Button { Content = "试听偏移后" };
        auditionRow.Children.Add(original);
        auditionRow.Children.Add(corrected);
        panel.Children.Add(auditionRow);
        var wave = new OffsetWaveform { Height = 142, Margin = new Thickness(0, 6, 0, 4) };
        panel.Children.Add(wave);
        var hint = new TextBlock { Text = "拖动下方的校准后波形，或输入增量。正值延后，负值提前。",
            TextWrapping = TextWrapping.Wrap, Foreground = Brushes.DimGray };
        panel.Children.Add(hint);
        var notice = new TextBlock { TextWrapping = TextWrapping.Wrap, Foreground = Brushes.DimGray, Margin = new Thickness(0, 4, 0, 0) };
        panel.Children.Add(notice);
        var scan = new Button { Content = "找低音量异常", HorizontalAlignment = HorizontalAlignment.Left };
        scan.Click += (_, e) =>
        {
            popup.IsOpen = false;
            ScanDrops(scan, e);
        };
        panel.Children.Add(scan);
        var list = new StackPanel();
        panel.Children.Add(new ScrollViewer { MaxHeight = 100, Content = list, VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            Margin = new Thickness(0, 5, 0, 0) });
        popup.Child = new Border
        {
            Width = Math.Min(480, Math.Max(285, ActualWidth - 30)), Background = Brushes.WhiteSmoke,
            BorderBrush = Brushes.SlateGray, BorderThickness = new Thickness(1), Padding = new Thickness(10), Child = panel
        };

        var refresh = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(170) };
        long generation = 0;
        void StopAudition()
        {
            if (auditionOffset != null || originalAudition)
            {
                Pause();
                auditionOffset = null;
                originalAudition = false;
                queue = [];
                SyncAudio(true);
            }
        }
        bool ParseDelta(out long value)
        {
            value = 0;
            if (!double.TryParse(field.Text, NumberStyles.Float, CultureInfo.InvariantCulture, out double seconds) ||
                !double.IsFinite(seconds) || Math.Abs(seconds * 1000) > 9_007_199_254_740d)
                return false;
            value = (long)Math.Round(seconds * 1000, MidpointRounding.AwayFromZero);
            return true;
        }
        void ListPoints()
        {
            list.Children.Clear();
            long cumulative = 0;
            foreach (var point in previews.Objects("audio_sync_points"))
            {
                long pointTime = (long)point.Num("time_ms"), delta = (long)point.Num("delta_ms");
                cumulative += delta;
                var jump = new Button { HorizontalContentAlignment = HorizontalAlignment.Left, Margin = new Thickness(0, 2, 0, 0),
                    Content = $"{TimelineRow.Format(pointTime / 1000d)}   增量 {FormatDelta(delta, signed: true)} 秒   累加 {FormatDelta(cumulative, signed: true)} 秒" };
                jump.Click += (_, _) => OpenOffsetEditor(pointTime);
                list.Children.Add(jump);
            }
        }
        void ScheduleWaveform()
        {
            generation++;
            refresh.Stop();
            StopAudition();
            bool valid = ParseDelta(out long delta);
            save.IsEnabled = valid && delta != 0;
            corrected.IsEnabled = valid;
            if (!valid)
            {
                total.Text = "请输入有效增量，最多三位小数";
                return;
            }
            long cumulative = delta + (long)previews.Objects("audio_sync_points").Where(point => point.Num("time_ms") < time)
                .Sum(point => point.Num("delta_ms"));
            total.Text = $"累加后 {FormatDelta(cumulative, signed: true)} 秒";
            refresh.Start();
        }
        refresh.Tick += async (_, _) =>
        {
            refresh.Stop();
            if (!ParseDelta(out long delta))
                return;
            long token = generation;
            notice.Text = "正在读取当前音轨波形…";
            try
            {
                var (raw, shifted) = await ReadWaveforms(start, end, (time, delta));
                if (popup.IsOpen && generation == token)
                {
                    double audioEnd = audioReady && altAudio.NaturalDuration.HasTimeSpan
                        ? altAudio.NaturalDuration.TimeSpan.TotalSeconds : Duration;
                    wave.Display(start, end, time / 1000d, raw, shifted,
                        AudioWindows(start, end, (time, delta)).ToArray(), audioEnd);
                    notice.Text = "偏移后波形使用当前输入值。";
                }
            }
            catch (Exception error)
            {
                if (popup.IsOpen && generation == token)
                    notice.Text = error.Message;
            }
        };
        async Task Persist(long delta)
        {
            if (busy)
                return;
            StopAudition();
            await Run(async () =>
            {
                await SetOffsetPoint(time, delta);
                if (!popup.IsOpen)
                    return;
                remove.Visibility = delta == 0 ? Visibility.Collapsed : Visibility.Visible;
                field.Text = FormatDelta(delta);
                ListPoints();
            });
        }
        void Listen(bool unshifted)
        {
            if (busy || !ParseDelta(out long delta))
                return;
            if (!mediaReady || !audioReady && (!unshifted || AudioKey != "default"))
            {
                notice.Text = "视频或所选音轨正在准备，稍后可试听。";
                return;
            }
            StopAudition();
            PlayIntervals([(Math.Max(start, time / 1000d - 1), end)], unshifted, unshifted ? null : (time, delta));
        }
        field.TextChanged += (_, _) => ScheduleWaveform();
        wave.Dragged += delta =>
        {
            if (ParseDelta(out long current))
                field.Text = FormatDelta(current + (long)Math.Round(delta * 1000));
        };
        save.Click += async (_, _) => { if (ParseDelta(out long delta) && delta != 0) await Persist(delta); };
        remove.Click += async (_, _) => await Persist(0);
        original.Click += (_, _) => Listen(true);
        corrected.Click += (_, _) => Listen(false);
        panel.PreviewKeyDown += async (_, e) =>
        {
            if (e.Key == Key.Escape)
            {
                popup.IsOpen = false;
                e.Handled = true;
            }
            else if (e.Key == Key.Enter && Keyboard.FocusedElement == field && ParseDelta(out long delta) && delta != 0)
            {
                e.Handled = true;
                await Persist(delta);
            }
        };
        popup.Closed += (_, _) =>
        {
            refresh.Stop();
            StopAudition();
            if (ReferenceEquals(offsetEditor, popup))
                offsetEditor = null;
            if (!HasSync && AudioKey == "default" && !busy)
                _ = ApplyAudio();
        };
        offsetEditor = popup;
        popup.IsOpen = true;
        ListPoints();
        field.Focus();
        field.SelectAll();
        ScheduleWaveform();
        if (!audioReady)
            _ = ApplyAudio();
    }

    private static string FormatDelta(long milliseconds, bool signed = false) =>
        (milliseconds / 1000d).ToString(signed ? "+0.000;-0.000;0.000" : "0.000", CultureInfo.InvariantCulture);
}

internal sealed class OffsetWaveform : FrameworkElement
{
    private const double LabelWidth = 64;
    private (double Time, double Min, double Max)[] original = [], shifted = [];
    private (double Start, double End, double Offset)[] windows = [];
    private double audioEnd;
    private double start, end, marker;
    private double? dragX;
    private double dragDelta;
    internal event Action<double>? Dragged;

    internal void Display(double first, double last, double point, (double Time, double Min, double Max)[] raw,
        (double Time, double Min, double Max)[] adjusted, (double Start, double End, double Offset)[] projection, double duration)
    {
        (start, end, marker, original, shifted) = (first, last, point, raw, adjusted);
        windows = projection;
        audioEnd = duration;
        Cursor = Cursors.SizeWE;
        InvalidateVisual();
    }

    protected override void OnRender(DrawingContext dc)
    {
        dc.DrawRectangle(Brushes.White, new Pen(Brushes.LightGray, 1), new Rect(RenderSize));
        if (end <= start || ActualWidth <= LabelWidth)
            return;
        double TrackX(double time) => LabelWidth + (time - start) * (ActualWidth - LabelWidth - 8) / (end - start);
        void Label(string text, double x, double y) => dc.DrawText(new FormattedText(text, CultureInfo.CurrentCulture,
            FlowDirection.LeftToRight, new Typeface("Segoe UI"), 11, Brushes.DimGray,
            VisualTreeHelper.GetDpi(this).PixelsPerDip), new Point(x, y));
        Label("原始音频", 6, 20);
        Label("校准后", 6, 77);
        for (int i = 0; i <= 4; i++)
        {
            double time = start + (end - start) * i / 4;
            double x = TrackX(time);
            dc.DrawLine(new Pen(Brushes.Gainsboro, 1), new Point(x, 5), new Point(x, 117));
            Label($"{time:0.00}", Math.Min(x, ActualWidth - 30), 121);
        }
        dc.PushClip(new RectangleGeometry(new Rect(LabelWidth, 0, ActualWidth - LabelWidth - 3, 117)));
        void Missing(double first, double last)
        {
            if (last > first)
                dc.DrawRectangle(new SolidColorBrush(Color.FromArgb(45, 218, 124, 37)), null,
                    new Rect(TrackX(first), 60, TrackX(last) - TrackX(first), 55));
        }
        foreach (var window in windows)
        {
            Missing(window.Start, Math.Min(window.End, window.Offset));
            Missing(Math.Max(window.Start, audioEnd + window.Offset), window.End);
        }
        void Draw((double Time, double Min, double Max)[] data, Brush ink, double middle, double translate)
        {
            var pen = new Pen(ink, 1);
            dc.DrawLine(new Pen(Brushes.Gainsboro, 1), new Point(LabelWidth, middle), new Point(ActualWidth - 5, middle));
            foreach (var item in data)
            {
                double x = TrackX(item.Time) + translate;
                dc.DrawLine(pen, new Point(x, middle - item.Max * 24), new Point(x, middle - item.Min * 24));
            }
        }
        Draw(original, Brushes.SlateGray, 30, 0);
        Draw(shifted, Brushes.Teal, 87, dragDelta);
        foreach (var window in windows.Skip(1))
        {
            double boundary = TrackX(window.Start);
            dc.DrawLine(new Pen(Brushes.DarkOrange, 1), new Point(boundary, 60), new Point(boundary, 115));
        }
        double at = TrackX(marker);
        dc.DrawLine(new Pen(Brushes.DarkOrange, 1.4), new Point(at, 4), new Point(at, 117));
        dc.Pop();
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        var point = e.GetPosition(this);
        if (point.Y < 60 || point.Y >= 117 || point.X < LabelWidth || end <= start)
            return;
        dragX = point.X;
        CaptureMouse();
        e.Handled = true;
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        if (dragX is not double from)
            return;
        dragDelta = e.GetPosition(this).X - from;
        InvalidateVisual();
    }

    protected override void OnMouseLeftButtonUp(MouseButtonEventArgs e)
    {
        if (dragX is not double from)
            return;
        double seconds = (e.GetPosition(this).X - from) * (end - start) / Math.Max(1, ActualWidth - LabelWidth - 8);
        dragX = null;
        dragDelta = 0;
        ReleaseMouseCapture();
        InvalidateVisual();
        if (Math.Abs(seconds) >= .0005)
            Dragged?.Invoke(seconds);
        e.Handled = true;
    }

    protected override void OnLostMouseCapture(MouseEventArgs e)
    {
        dragX = null;
        dragDelta = 0;
        InvalidateVisual();
    }
}

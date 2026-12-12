using System.Globalization;
using System.IO;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using Microsoft.Win32;

namespace WindowsTimeline;

public partial class TimelineWindow
{
    internal const string LineSubtitleKey = "subtitle_override";

    private void EditCardSubtitle(object sender, RoutedEventArgs e)
    {
        if (sender is FrameworkElement { DataContext: TimelineRow row })
            EditLineSubtitle(row);
    }

    private async void EditLineSubtitle(TimelineRow row)
    {
        if (busy || !row.IsPreview || !row.IsDialogue || CurrentPreview is not { } track ||
            !track.Objects("clips").Any(clip => ReferenceEquals(clip, row.Data)))
            return;

        Pause();
        var original = row.Data[LineSubtitleKey] as JsonObject;
        var panel = new StackPanel { Margin = new Thickness(18) };
        var dialog = new Window
        {
            Owner = this, Title = "单句字幕 · 文字与样式", Width = 510,
            WindowStartupLocation = WindowStartupLocation.CenterOwner, ShowInTaskbar = false,
            SizeToContent = SizeToContent.Height, MaxHeight = SystemParameters.WorkArea.Height,
            Content = new ScrollViewer { Content = panel, VerticalScrollBarVisibility = ScrollBarVisibility.Auto }
        };
        panel.Children.Add(new TextBlock
        {
            Text = $"{row.StartText} – {row.EndText}　{row.DialogueRole}\n只影响当前预览中的这句。样式留空则沿用默认。",
            TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 0, 0, 10)
        });

        TextBox FieldBox(string label, string value)
        {
            var box = new TextBox { Text = value, MinHeight = 25, VerticalContentAlignment = VerticalAlignment.Center };
            panel.Children.Add(new Label { Content = label, Target = box, Padding = new Thickness(0, 4, 0, 2) });
            return box;
        }
        string NumericText(string key) => original?[key] is null ? "" :
            original.Num(key).ToString("0.###", CultureInfo.InvariantCulture);

        var text = FieldBox("对白文字", row.Label);
        text.MaxLength = 10000;
        text.AcceptsReturn = true;
        text.TextWrapping = TextWrapping.Wrap;
        text.MinHeight = 45;
        text.MaxHeight = 100;
        text.VerticalScrollBarVisibility = ScrollBarVisibility.Auto;
        panel.Children.Add(text);

        var font = FieldBox("字体文件", original.Str("font_path"));
        font.IsReadOnly = true;
        var fontRow = new DockPanel();
        var browse = new Button { Content = "选择…", Margin = new Thickness(5, 0, 0, 0) };
        DockPanel.SetDock(browse, Dock.Right);
        fontRow.Children.Add(browse);
        var inheritFont = new Button { Content = "沿用默认", Margin = new Thickness(5, 0, 0, 0) };
        DockPanel.SetDock(inheritFont, Dock.Right);
        inheritFont.Click += (_, _) => font.Clear();
        fontRow.Children.Add(inheritFont);
        fontRow.Children.Add(font);
        panel.Children.Add(fontRow);
        browse.Click += (_, _) =>
        {
            var picker = new OpenFileDialog
            {
                Title = "选择本机字幕字体", Filter = "字体|*.ttf;*.otf;*.ttc",
                InitialDirectory = Environment.GetFolderPath(Environment.SpecialFolder.Fonts)
            };
            if (picker.ShowDialog(dialog) == true)
                font.Text = picker.FileName;
        };
        var size = FieldBox("字号（1–100）", NumericText("size"));
        panel.Children.Add(size);
        var color = FieldBox("颜色（例如 #FFD54F）", original.Str("color"));
        color.MaxLength = 7;
        panel.Children.Add(color);
        var colors = new WrapPanel { Margin = new Thickness(0, 3, 0, 0) };
        foreach (var (name, value) in new[] { ("白", "#FFFFFF"), ("黄", "#FFD54F"), ("红", "#FF595E"), ("蓝", "#77CFFF") })
        {
            var choice = new Button { Content = name, ToolTip = value, Margin = new Thickness(0, 0, 5, 0), MinWidth = 36 };
            choice.Click += (_, _) => color.Text = value;
            colors.Children.Add(choice);
        }
        panel.Children.Add(colors);
        var x = FieldBox("水平位置（%：左 0 → 右 100）", NumericText("x"));
        panel.Children.Add(x);
        var y = FieldBox("垂直位置（%：上 0 → 下 100）", NumericText("y"));
        panel.Children.Add(y);

        var error = new TextBlock { Foreground = Brushes.Firebrick, TextWrapping = TextWrapping.Wrap };
        panel.Children.Add(error);
        var buttons = new WrapPanel
        {
            HorizontalAlignment = HorizontalAlignment.Right, Margin = new Thickness(0, 10, 0, 0)
        };
        panel.Children.Add(buttons);
        var reset = new Button { Content = "恢复默认样式", Margin = new Thickness(0, 0, 8, 0) };
        buttons.Children.Add(reset);
        reset.Click += (_, _) =>
        {
            foreach (var input in new[] { font, size, color, x, y })
                input.Clear();
            error.Text = "";
        };
        JsonObject? style = null;
        string label = row.Label;
        bool save = false;
        void Apply(bool write)
        {
            try
            {
                var candidate = new JsonObject();
                label = text.Text.Trim();
                if (label.Length is 0 or > 10000)
                    throw new InvalidOperationException("对白文字不能为空且不能超过 10000 字");
                if (font.Text.Length != 0)
                {
                    string path = font.Text;
                    if (!LocalSubtitleFont(path) || !File.Exists(path) ||
                        (path != original.Str("font_path") && ReadSubtitleFont(path) is null))
                        throw new InvalidOperationException("请选择可读取的本机字体文件");
                    candidate["font_path"] = path;
                }
                void Number(TextBox input, string key, string caption, double min, double max)
                {
                    if (input.Text.Trim() == "")
                        return;
                    double value = ParseNumber(input.Text.Trim());
                    if (value < min || value > max)
                        throw new InvalidOperationException($"{caption}必须在 {min}–{max} 之间");
                    candidate[key] = value;
                }
                Number(size, "size", "字号", 1, 100);
                Number(x, "x", "水平位置", 0, 100);
                Number(y, "y", "垂直位置", 0, 100);
                if (color.Text.Trim() is { Length: > 0 } hex)
                {
                    if (!Regex.IsMatch(hex, @"\A#[0-9a-fA-F]{6}\z"))
                        throw new InvalidOperationException("颜色格式为 #RRGGBB，例如 #FFD54F");
                    candidate["color"] = hex.ToUpperInvariant();
                }
                style = candidate.Count == 0 ? null : candidate;
                save = write;
                dialog.DialogResult = true;
            }
            catch (InvalidOperationException ex) { error.Text = ex.Message; }
        }
        var apply = new Button { Content = "应用到预览", IsDefault = true };
        var applyAndSave = new Button { Content = "应用并保存当前预览", Margin = new Thickness(6, 0, 0, 0) };
        buttons.Children.Add(apply);
        buttons.Children.Add(applyAndSave);
        buttons.Children.Add(new Button { Content = "取消", IsCancel = true, Margin = new Thickness(6, 0, 0, 0) });
        apply.Click += (_, _) => Apply(false);
        applyAndSave.Click += (_, _) => Apply(true);
        if (dialog.ShowDialog() != true || !ReferenceEquals(CurrentPreview, track) ||
            !track.Objects("clips").Any(clip => ReferenceEquals(clip, row.Data)))
            return;

        if (label != row.Label || !JsonNode.DeepEquals(original, style))
        {
            CapturePreview(track);
            if (label != row.Label)
                row.Data["label"] = label;
            if (style == null)
                row.Data.Remove(LineSubtitleKey);
            else
                row.Data[LineSubtitleKey] = style;
            RefreshRows();
        }
        Subtitles.IsChecked = true;
        var fresh = allRows.FirstOrDefault(item => ReferenceEquals(item.Data, row.Data));
        if (fresh != null)
        {
            LocateCard(fresh);
            var range = PlaybackRanges(fresh).FirstOrDefault((fresh.Start, fresh.End));
            if (range.End > range.Start)
                SeekTo(range.Start + Math.Min(.04, (range.End - range.Start) / 2));
        }
        Status.Text = "已应用到当前预览；点「保存当前预览」写入文件。";
        if (save)
            await Run(async () =>
            {
                await SaveOnePreview(track);
                Status.Text = "单句字幕已保存到当前预览；导出时才写入剪映草稿。";
            });
    }

    private static bool LocalSubtitleFont(string path) =>
        Regex.IsMatch(path, @"\A[A-Za-z]:[\\/][^\x00-\x1F]+\.(?:ttf|otf|ttc)\z", RegexOptions.IgnoreCase);

    private static FontFamily? ReadSubtitleFont(string path)
    {
        if (!LocalSubtitleFont(path) || !File.Exists(path))
            return null;
        try
        {
            var face = new GlyphTypeface(new Uri(Path.GetFullPath(path), UriKind.Absolute));
            var name = face.FamilyNames.Values.FirstOrDefault();
            if (string.IsNullOrWhiteSpace(name))
                return null;
            string directory = Path.GetDirectoryName(path)! + Path.DirectorySeparatorChar;
            return new FontFamily(new Uri(directory), "./#" + name);
        }
        catch (Exception error) when (error is IOException or ArgumentException or NotSupportedException or UnauthorizedAccessException or FormatException)
        {
            return null;
        }
    }
}

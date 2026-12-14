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

    private TimelineRow? lineStyleRow;
    private JsonObject? lineStyleTrack;
    private JsonObject lineStyleDraft = new();
    private bool loadingLineStyle;

    private JsonObject? PreviewDialogueTrack(TimelineRow row) =>
        row.IsPreview && row.IsDialogue && CurrentPreview is { } track &&
        ReferenceEquals(row.Data.Parent, track["clips"]) ? track : null;

    private void EditCardSubtitle(object sender, RoutedEventArgs e)
    {
        if (sender is FrameworkElement { DataContext: TimelineRow row })
            EditLineSubtitle(row);
    }

    private void EditLineSubtitle(TimelineRow row)
    {
        if (busy || PreviewDialogueTrack(row) is not { } track)
            return;

        Pause();
        LocateCard(row);
        var range = PlaybackRanges(row).FirstOrDefault((row.Start, row.End));
        if (range.End > range.Start)
            SeekTo(range.Start + Math.Min(.04, (range.End - range.Start) / 2));
        Subtitles.IsChecked = true;

        lineStyleRow = row;
        lineStyleTrack = track;
        lineStyleDraft = row.Data[LineSubtitleKey]?.DeepClone() as JsonObject ?? new();
        LineStyleCaption.Text = $"{row.DialogueTime}  {row.Label.Replace('\n', ' ')}";
        LineStylePanel.Visibility = Visibility.Visible;
        LoadLineStyleControls();
        ApplyLineStyleButton.Focus();
    }

    private void LoadLineStyleControls()
    {
        loadingLineStyle = true;
        LineSize.Value = lineStyleDraft.Num("size", 15);
        LineX.Value = lineStyleDraft.Num("x", 50);
        LineY.Value = lineStyleDraft.Num("y", 86);
        LineColor.Value = lineStyleDraft.Str("color");
        LineOutline.Value = lineStyleDraft.Str("stroke_color");
        LineOutlineWidth.Value = lineStyleDraft.Num("stroke_width", 40);
        loadingLineStyle = false;
        UpdateLineStyleControls();
    }

    private void UpdateLineStyleControls()
    {
        string Value(string key, string suffix) => lineStyleDraft[key] is null ? "默认" :
            lineStyleDraft.Num(key).ToString("0.#", CultureInfo.InvariantCulture) + suffix;

        LineSizeValue.Content = Value("size", "");
        LineXValue.Content = Value("x", "%");
        LineYValue.Content = Value("y", "%");
        LineOutlineWidthValue.Content = Value("stroke_width", "");
        string path = lineStyleDraft.Str("font_path");
        LineFontButton.Content = path.Length == 0 ? "字体：默认" : Path.GetFileNameWithoutExtension(path);
        LineFontButton.ToolTip = path.Length == 0 ? "选择本机字幕字体" : path;
        bool valid = LineColor.IsValid && LineOutline.IsValid;
        SetLineStyleError(valid ? "" : "颜色格式为 #RRGGBB，例如 #FFD54F");
        ApplyLineStyleButton.IsEnabled = valid;
        RenderSubtitles();
    }

    private void SetLineStyleError(string text)
    {
        LineStyleError.Text = text;
        LineStyleError.Visibility = text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
    }

    private void LineStyleSliderChanged(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (loadingLineStyle || lineStyleRow == null || sender is not Slider { Tag: string key })
            return;
        ChangeLineStyle(key, Math.Round(e.NewValue, 1));
    }

    private void LineColorChanged(object sender, RoutedEventArgs e)
    {
        if (loadingLineStyle || lineStyleRow == null || sender is not ColorField field)
            return;
        string hex = field.Value;
        if (field.IsValid)
        {
            string key = field == LineColor ? "color" : "stroke_color";
            if (key == "stroke_color" && hex.Length > 0 && lineStyleDraft.Num("stroke_width", 40) == 0)
                LineOutlineWidth.Value = 40;
            ChangeLineStyle(key, hex.Length == 0 ? null : JsonValue.Create(hex));
        }
        else
            UpdateLineStyleControls();
    }

    private void PickLineFont(object sender, RoutedEventArgs e)
    {
        var picker = new OpenFileDialog
        {
            Title = "选择本机字幕字体", Filter = "字体|*.ttf;*.otf;*.ttc",
            InitialDirectory = Environment.GetFolderPath(Environment.SpecialFolder.Fonts)
        };
        if (picker.ShowDialog(this) != true || lineStyleRow == null)
            return;
        var family = ReadSubtitleFont(picker.FileName);
        if (family == null)
        {
            SetLineStyleError("请选择可读取的本机字体文件");
            return;
        }
        lineSubtitleFonts[picker.FileName] = family;
        ChangeLineStyle("font_path", picker.FileName);
    }

    private void ChangeLineStyle(string key, JsonNode? value)
    {
        // A new snapshot lets the subtitle renderer detect the changed cue.
        lineStyleDraft = (JsonObject)lineStyleDraft.DeepClone();
        if (value == null)
            lineStyleDraft.Remove(key);
        else
            lineStyleDraft[key] = value;
        UpdateLineStyleControls();
    }

    private void ResetLineStyleField(object sender, RoutedEventArgs e)
    {
        if (sender is Button { Tag: string key } && lineStyleDraft.ContainsKey(key))
        {
            // Keep the slider and its readout in sync with the inherited value.
            lineStyleDraft = (JsonObject)lineStyleDraft.DeepClone();
            lineStyleDraft.Remove(key);
            LoadLineStyleControls();
        }
    }

    private void ResetLineStyle(object sender, RoutedEventArgs e)
    {
        lineStyleDraft = new();
        LoadLineStyleControls();
    }

    private void ApplyLineStyle(object sender, RoutedEventArgs e) => CommitLineStyle();

    private async void SaveLineStyle(object sender, RoutedEventArgs e)
    {
        if (CommitLineStyle() is { } track)
            await Run(async () =>
            {
                await SaveOnePreview(track);
                Status.Text = "已保存当前预览。";
            });
    }

    private JsonObject? CommitLineStyle()
    {
        if (busy || lineStyleRow is not { } row || lineStyleTrack is not { } track ||
            !ReferenceEquals(PreviewDialogueTrack(row), track) || !ApplyLineStyleButton.IsEnabled)
            return null;
        JsonObject? style = lineStyleDraft.Count == 0 ? null : lineStyleDraft;
        CloseLineStyle();
        if (JsonNode.DeepEquals(row.Data[LineSubtitleKey], style))
            return track;
        CapturePreview(track);
        if (style == null)
            row.Data.Remove(LineSubtitleKey);
        else
            row.Data[LineSubtitleKey] = style;
        RefreshRows();
        Status.Text = "已应用字幕样式。点击「保存当前预览」写入文件。";
        return track;
    }

    private void CancelLineStyle(object sender, RoutedEventArgs e) => CloseLineStyle();

    private void CloseLineStyle()
    {
        if (lineStyleRow == null)
            return;
        lineStyleRow = null;
        lineStyleTrack = null;
        LineStylePanel.Visibility = Visibility.Collapsed;
        RenderSubtitles();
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

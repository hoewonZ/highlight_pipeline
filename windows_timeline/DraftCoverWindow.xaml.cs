using System.Globalization;
using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Microsoft.Win32;
using Rectangle = System.Windows.Shapes.Rectangle;

namespace WindowsTimeline;

internal partial class DraftCoverWindow : Window
{
    private sealed record Choice(string Id, string Name);
    private sealed record Drag(string Id, Point Start, Point Center, Rect Canvas);
    private readonly string workspace;
    private readonly string video;
    private readonly JsonObject context;
    private readonly Func<Task<JsonObject>> videoInfo;
    private readonly Func<string, JsonObject, Task<JsonObject>> request;
    private readonly DispatcherTimer debounce = new() { Interval = TimeSpan.FromMilliseconds(105) };
    private readonly List<Choice> fontChoices;
    private readonly Dictionary<string, (Image Bitmap, double Scale)> wheelLayers = new();
    private JsonObject bounds = new();
    private JsonObject? design;
    private string font;
    private string imagePath;
    private bool frameBackground;
    private bool mediaReady;
    private bool mediaFailed;
    private bool mediaStarted;
    private bool rendering;
    private bool queued;
    private bool syncing = true;
    private bool working;
    private bool closed;
    private bool scrubbingLayer;
    private int revision;
    private Drag? drag;

    public JsonObject Selection { get; private set; } = new();
    public string? DefaultFont { get; private set; }

    private string SourceId => (Sources.SelectedItem as Choice)?.Id ?? "first";
    private bool EditingLayers => SourceId == "edited" && design != null;
    private string LayerId => (Layers.SelectedItem as Choice)?.Id ?? "background";

    public DraftCoverWindow(string video, string workspace, JsonObject context, JsonObject settings, JsonObject cover,
        JsonObject? initialPreview, Func<Task<JsonObject>> videoInfo,
        Func<string, JsonObject, Task<JsonObject>> request)
    {
        this.video = video;
        this.workspace = workspace;
        this.context = context;
        this.videoInfo = videoInfo;
        this.request = request;
        design = (JsonObject?)cover["design"]?.DeepClone();
        imagePath = cover.Str("path");
        font = cover.Str("font", settings.Str("cover_default_font"));
        frameBackground = cover.Flag("background_frame");
        fontChoices = context.Objects("fonts").Select(item => new Choice(item.Str("path"), item.Str("name"))).ToList();
        InitializeComponent();
        Position.AddHandler(Thumb.DragStartedEvent, new DragStartedEventHandler(BeginLayerScrub));
        Position.AddHandler(Thumb.DragCompletedEvent, new DragCompletedEventHandler(EndLayerScrub));
        debounce.Tick += (_, _) =>
        {
            debounce.Stop();
            _ = RefreshPreview();
        };
        AddFontOption(font);
        RefreshSources(cover.Str("id", "first"));
        Position.Maximum = Math.Max(1, Math.Max(cover.Num("seconds"), context.Num("first_seconds")));
        Position.Value = Math.Clamp(cover.Num("seconds"), 0, Position.Maximum);
        syncing = false;
        UpdateTime();
        UpdatePanels();
        if (EditingLayers)
            LoadLayerControls("background");
        if (initialPreview != null)
            ShowPreview(initialPreview);
        Loaded += (_, _) =>
        {
            if (TimePanel.Visibility == Visibility.Visible)
                StartVideoPreview();
            if (initialPreview == null || (EditingLayers && wheelLayers.Count == 0))
                _ = RefreshPreview();
        };
        Closing += (_, e) => e.Cancel = working;
        Closed += (_, _) =>
        {
            closed = true;
            debounce.Stop();
            Video.Close();
        };
    }

    private void AddFontOption(string path)
    {
        bool saved = syncing;
        syncing = true;
        if (!fontChoices.Any(item => item.Id.Equals(path, StringComparison.OrdinalIgnoreCase)))
            fontChoices.Add(new Choice(path, Path.GetFileName(path)));
        Fonts.ItemsSource = fontChoices.ToArray();
        Fonts.SelectedItem = fontChoices.FirstOrDefault(item => item.Id.Equals(path, StringComparison.OrdinalIgnoreCase));
        syncing = saved;
    }

    private void RefreshSources(string selected)
    {
        bool saved = syncing;
        syncing = true;
        var choices = context.Objects("candidates").Select((candidate, i) =>
            new Choice("candidate:" + candidate.Str("id"), candidate.Str("name", $"预览封面 {i + 1}"))).ToList();
        if (context["custom"] is JsonObject)
            choices.Add(new Choice("custom", "项目原有分层封面"));
        choices.Add(new Choice("first", "剪辑首帧"));
        choices.Add(new Choice("frame", "从视频进度条截帧"));
        choices.Add(new Choice("file", "本地图片"));
        if (design != null)
            choices.Add(new Choice("edited", "本次编辑的分层封面"));
        Sources.ItemsSource = choices;
        Sources.SelectedItem = choices.FirstOrDefault(item => item.Id == selected) ?? choices.First(item => item.Id == "first");
        syncing = saved;
    }

    private void SourceChanged(object sender, SelectionChangedEventArgs e)
    {
        if (syncing)
            return;
        bounds = new JsonObject();
        UpdatePanels();
        if (EditingLayers)
            LoadLayerControls("background");
        if (SourceId == "file" && !File.Exists(imagePath))
            ChooseImageClick(sender, e);
        SchedulePreview();
    }

    private void UpdatePanels()
    {
        TimePanel.Visibility = SourceId == "frame" || (EditingLayers && frameBackground) ? Visibility.Visible : Visibility.Collapsed;
        LayersPanel.Visibility = EditingLayers ? Visibility.Visible : Visibility.Collapsed;
        EditLayers.Visibility = EditingLayers ? Visibility.Collapsed : Visibility.Visible;
        VideoFrame.Content = EditingLayers ? "用视频作底图" : "视频截帧";
        ChooseImage.Visibility = SourceId == "file" ? Visibility.Visible : Visibility.Collapsed;
        Guides.IsHitTestVisible = EditingLayers;
        bool live = SourceId == "frame" || scrubbingLayer;
        bool showLive = live && mediaReady;
        Video.Visibility = live && !mediaFailed ? Visibility.Visible : Visibility.Collapsed;
        Picture.Visibility = showLive ? Visibility.Collapsed : Visibility.Visible;
        Guides.Visibility = scrubbingLayer ? Visibility.Collapsed : Visibility.Visible;
        if (showLive)
            Video.Position = TimeSpan.FromSeconds(Position.Value);
        if (IsLoaded && TimePanel.Visibility == Visibility.Visible)
            StartVideoPreview();
        DrawGuides();
    }

    private async void StartVideoPreview()
    {
        if (mediaStarted)
            return;
        mediaStarted = true;
        Video.Source = new Uri(video);
        Video.Play();
        try
        {
            var info = await videoInfo();
            if (closed)
                return;
            Position.SmallChange = info.Num("frame_step", 0.04);
            if (!mediaReady || !Video.NaturalDuration.HasTimeSpan)
                SetDuration(info.Num("duration"));
        }
        catch (IOException)
        {
            // The native player still supplies duration when it can open the video.
        }
    }

    private void SetDuration(double seconds)
    {
        if (!double.IsFinite(seconds) || seconds <= 0)
            return;
        Position.Maximum = Math.Max(0, seconds - Math.Min(0.04, seconds / 2));
        DurationLabel.Text = Clock(seconds);
    }

    private void MediaOpened(object sender, RoutedEventArgs e)
    {
        mediaReady = true;
        Video.Pause();
        if (Video.NaturalDuration.HasTimeSpan)
            SetDuration(Video.NaturalDuration.TimeSpan.TotalSeconds);
        UpdatePanels();
    }

    private void MediaFailed(object sender, ExceptionRoutedEventArgs e)
    {
        mediaReady = false;
        mediaFailed = true;
        UpdatePanels();
        SchedulePreview();
    }

    private void PositionChanged(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (syncing)
            return;
        UpdateTime();
        if (mediaReady && (SourceId == "frame" || scrubbingLayer))
            Video.Position = TimeSpan.FromSeconds(Position.Value);
        else
            SchedulePreview();
    }

    private static string Clock(double value) => TimeSpan.FromSeconds(Math.Max(0, value)).ToString(@"hh\:mm\:ss\.fff");

    private void BeginLayerScrub(object sender, DragStartedEventArgs e)
    {
        if (EditingLayers && frameBackground && mediaReady)
        {
            scrubbingLayer = true;
            ClearWheelPreview();
            revision++;
            UpdatePanels();
        }
    }

    private void EndLayerScrub(object sender, DragCompletedEventArgs e)
    {
        if (!scrubbingLayer)
            return;
        scrubbingLayer = false;
        UpdatePanels();
        SchedulePreview();
    }

    private void UpdateTime() => PositionLabel.Text = Clock(Position.Value);

    private void PreviousFrame(object sender, RoutedEventArgs e) => NudgeFrame(-1);

    private void NextFrame(object sender, RoutedEventArgs e) => NudgeFrame(1);

    private void NudgeFrame(int direction)
    {
        double step = Position.SmallChange;
        Position.Value = Math.Clamp((Math.Round(Position.Value / step) + direction) * step, 0, Position.Maximum);
    }

    private JsonObject SelectedCover()
    {
        var selected = new JsonObject
        {
            ["id"] = SourceId, ["path"] = imagePath, ["seconds"] = Position.Value, ["font"] = font
        };
        if (EditingLayers)
        {
            selected["design"] = design!.DeepClone();
            selected["background_frame"] = frameBackground;
        }
        return selected;
    }

    private void SchedulePreview(bool keepWheelPreview = false)
    {
        if (syncing || closed)
            return;
        if (!keepWheelPreview)
            ClearWheelPreview();
        revision++;
        debounce.Stop();
        debounce.Start();
    }

    private async Task RefreshPreview()
    {
        if (closed || working || scrubbingLayer || (SourceId == "frame" && mediaReady))
            return;
        if (rendering)
        {
            queued = true;
            return;
        }
        if (SourceId == "file" && !File.Exists(imagePath))
        {
            Status.Text = "请选择封面图片。";
            Picture.Source = null;
            return;
        }
        rendering = true;
        int token = revision;
        try
        {
            var cover = SelectedCover();
            if (EditingLayers)
                cover["interactive_preview"] = true;
            var response = await request("cover", cover);
            if (!closed && revision == token)
                ShowPreview(response);
        }
        catch (Exception error)
        {
            if (!closed && revision == token)
                Status.Text = error.Message.Split('\n')[0];
        }
        finally
        {
            rendering = false;
            if (queued)
            {
                queued = false;
                if (!debounce.IsEnabled)
                    _ = RefreshPreview();
            }
        }
    }

    private void ShowPreview(JsonObject response)
    {
        Picture.Source = DecodePreviewImage(response.Str("image"));
        bounds = (JsonObject?)response["bounds"]?.DeepClone() ?? new JsonObject();
        ClearWheelPreview();
        if (EditingLayers && response["layers"] is JsonObject layers && layers.Count == bounds.Count)
        {
            foreach (var (id, value) in layers)
            {
                var bitmap = new Image { Source = DecodePreviewImage(value!.GetValue<string>()), Stretch = Stretch.Fill };
                wheelLayers.Add(id, (bitmap, ReadLayerScale(id, LayerFor(id))));
                WheelPreview.Children.Add(bitmap);
            }
        }
        Status.Text = mediaFailed && SourceId == "frame" ? "正在使用逐帧预览。" : "";
        DrawGuides();
    }

    private static BitmapImage DecodePreviewImage(string data)
    {
        using var stream = new MemoryStream(Convert.FromBase64String(data));
        var image = new BitmapImage();
        image.BeginInit();
        image.CacheOption = BitmapCacheOption.OnLoad;
        image.StreamSource = stream;
        image.EndInit();
        return image;
    }

    private void ClearWheelPreview()
    {
        WheelPreview.Visibility = Visibility.Collapsed;
        WheelPreview.Children.Clear();
        wheelLayers.Clear();
    }

    private void ChooseImageClick(object sender, RoutedEventArgs e)
    {
        if (PickFile("选择封面图片", "图像|*.jpg;*.jpeg;*.png;*.webp;*.bmp") is { } path)
        {
            imagePath = path;
            SchedulePreview();
        }
    }

    private void VideoFrameClick(object sender, RoutedEventArgs e)
    {
        if (EditingLayers)
        {
            frameBackground = true;
            UpdatePanels();
            SchedulePreview();
        }
        else
            Sources.SelectedItem = Sources.Items.OfType<Choice>().First(item => item.Id == "frame");
        Position.Focus();
    }

    private string? PickFile(string title, string filter)
    {
        var dialog = new OpenFileDialog { Title = title, Filter = filter, InitialDirectory = workspace };
        return dialog.ShowDialog(this) == true ? dialog.FileName : null;
    }

    private void ChooseFontClick(object sender, RoutedEventArgs e)
    {
        if (PickFile("选择封面字体", "字体|*.ttf;*.otf;*.ttc") is { } path)
        {
            AddFontOption(path);
            SetFont(path);
        }
    }

    private void FontChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!syncing && Fonts.SelectedItem is Choice choice)
            SetFont(choice.Id);
    }

    private void SetFont(string path)
    {
        font = path;
        if (EditingLayers && design!["title_style"] is JsonObject style)
            style["font_path"] = path;
        SchedulePreview();
    }

    private void EditLayersClick(object sender, RoutedEventArgs e)
    {
        string source = SourceId;
        var original = source == "custom" ? context["custom"] as JsonObject : source.StartsWith("candidate:")
            ? context.Objects("candidates").FirstOrDefault(item => item.Str("id") == source["candidate:".Length..]) : null;
        if (source == "file" && !File.Exists(imagePath))
        {
            Status.Text = "请先选择封面图片。";
            return;
        }
        design = (JsonObject)(original ?? context["template"]!).DeepClone();
        if (design["background"] is not JsonObject)
            design["background"] = new JsonObject();
        if (design["title_style"] is not JsonObject)
            design["title_style"] = new JsonObject();
        frameBackground = source is "first" or "frame";
        if (source == "first")
            Position.Value = Math.Clamp(context.Num("first_seconds"), 0, Position.Maximum);
        if (source == "file")
            design["background"]!["path"] = imagePath;
        if (original?["title_style"].Str("font_path") is { Length: > 0 } existingFont)
        {
            font = MakeAbsolute(existingFont);
            AddFontOption(font);
        }
        RefreshSources("edited");
        UpdatePanels();
        LoadLayerControls("background");
        SchedulePreview();
    }

    private string MakeAbsolute(string path) => Path.IsPathRooted(path) ? path : Path.Combine(workspace, path);

    private void LoadLayerControls(string selected)
    {
        if (design == null)
            return;
        syncing = true;
        TitleField.Text = design.Str("title");
        var style = design["title_style"];
        TitleColor.Text = style.Str("color", "#FFF3CB");
        StrokeColor.Text = style.Str("stroke_color", "#19120E");
        StrokeWidth.Text = style.Num("stroke_width", 8).ToString("0.##", CultureInfo.InvariantCulture);
        var choices = new List<Choice> { new("background", "底图"), new("title", "标题") };
        choices.AddRange(design.Objects("png_layers").Select((item, index) =>
            new Choice($"png:{index}", $"PNG {index + 1} · {Path.GetFileName(item.Str("path"))}")));
        Layers.ItemsSource = choices;
        Layers.SelectedItem = choices.FirstOrDefault(item => item.Id == selected) ?? choices[0];
        syncing = false;
        UpdateLayerFields();
    }

    private JsonObject? LayerFor(string id)
    {
        if (design == null)
            return null;
        if (id == "background")
            return design["background"] as JsonObject;
        if (id == "title")
            return design["title_style"] as JsonObject;
        if (id.StartsWith("png:") && int.TryParse(id.AsSpan(4), out int index))
            return design.Objects("png_layers").ElementAtOrDefault(index);
        return null;
    }

    private void LayerChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!syncing)
            UpdateLayerFields();
    }

    private void UpdateLayerFields()
    {
        var layer = LayerFor(LayerId);
        LayerScale.Text = (ReadLayerScale(LayerId, layer) * 100).ToString("0.##", CultureInfo.InvariantCulture);
        RemovePng.IsEnabled = LayerId.StartsWith("png:");
        DrawGuides();
    }

    private void TitleChanged(object sender, TextChangedEventArgs e)
    {
        if (syncing || !EditingLayers)
            return;
        design!["title"] = TitleField.Text;
        SchedulePreview();
    }

    private void LayerStyleChanged(object sender, RoutedEventArgs e)
    {
        if (syncing || !EditingLayers)
            return;
        var style = (JsonObject)design!["title_style"]!;
        foreach (var (key, box) in new[] { ("color", TitleColor), ("stroke_color", StrokeColor) })
        {
            string text = box.Text.Trim();
            if (text.Length == 7 && text[0] == '#' && int.TryParse(text.AsSpan(1), NumberStyles.HexNumber,
                    CultureInfo.InvariantCulture, out _))
                style[key] = text;
        }
        if (double.TryParse(StrokeWidth.Text, NumberStyles.Float, CultureInfo.InvariantCulture, out double stroke)
            && double.IsFinite(stroke))
            style["stroke_width"] = Math.Clamp(stroke, 0, 100);
        if (sender == LayerScale && LayerFor(LayerId) is JsonObject layer &&
            double.TryParse(LayerScale.Text, NumberStyles.Float, CultureInfo.InvariantCulture, out double scale) && double.IsFinite(scale))
            WriteLayerScale(LayerId, layer, scale / 100);
        SchedulePreview();
    }

    private static double ReadLayerScale(string id, JsonObject? layer) =>
        id == "title" ? layer.Num("font_size", 112) / 112 : layer.Num("scale", 1);

    private static void WriteLayerScale(string id, JsonObject layer, double scale) =>
        layer[id == "title" ? "font_size" : "scale"] = Math.Clamp(scale, 0.02, 12) * (id == "title" ? 112 : 1);

    private void ZoomPreviewLayer(object sender, MouseWheelEventArgs e)
    {
        if (ImageRect().Contains(e.GetPosition(PreviewArea)))
            ZoomLayer((e.OriginalSource as Rectangle)?.Tag as string ?? LayerId, e);
    }

    private void ZoomSelectedLayer(object sender, MouseWheelEventArgs e) => ZoomLayer(LayerId, e);

    private void ZoomLayer(string id, MouseWheelEventArgs e)
    {
        if (!EditingLayers || working || scrubbingLayer || drag != null || e.Delta == 0 ||
            LayerFor(id) is not { } layer)
            return;
        e.Handled = true;
        double multiplier = Math.Pow(1.1, e.Delta / (double)Mouse.MouseWheelDeltaForOneLine);
        WriteLayerScale(id, layer, ReadLayerScale(id, layer) * multiplier);
        if (wheelLayers.ContainsKey(id))
            WheelPreview.Visibility = Visibility.Visible;
        if (LayerId != id)
            Layers.SelectedItem = Layers.Items.OfType<Choice>().FirstOrDefault(item => item.Id == id);
        else
            UpdateLayerFields();
        SchedulePreview(keepWheelPreview: true);
    }

    private void ChooseBackgroundClick(object sender, RoutedEventArgs e)
    {
        if (PickFile("选择封面底图", "图像|*.jpg;*.jpeg;*.png;*.webp;*.bmp") is { } path && design != null)
        {
            design["background"]!["path"] = path;
            frameBackground = false;
            UpdatePanels();
            SchedulePreview();
        }
    }

    private Point DesignSize()
    {
        if (design?["canvas_size"] is JsonArray { Count: 2 } size)
            return new Point(size[0]!.GetValue<double>(), size[1]!.GetValue<double>());
        return new Point(1920, 1080);
    }

    private void AddPngClick(object sender, RoutedEventArgs e)
    {
        if (PickFile("添加 PNG 图层", "PNG|*.png") is not { } path || design == null)
            return;
        var size = DesignSize();
        var layers = design.Array("png_layers");
        layers.Add(new JsonObject { ["id"] = Guid.NewGuid().ToString("N"), ["path"] = path, ["x"] = size.X / 2,
            ["y"] = size.Y / 2, ["width"] = size.X * 0.5, ["scale"] = 1.0 });
        LoadLayerControls($"png:{layers.Count - 1}");
        SchedulePreview();
    }

    private void RemovePngClick(object sender, RoutedEventArgs e)
    {
        if (LayerFor(LayerId) is { } layer && design?["png_layers"] is JsonArray layers)
        {
            layers.Remove(layer);
            bounds = new JsonObject();
            LoadLayerControls("background");
            SchedulePreview();
        }
    }

    private void PreviewResized(object sender, SizeChangedEventArgs e) => DrawGuides();

    private Rect ImageRect()
    {
        if (Picture.Source is not BitmapSource image || PreviewArea.ActualWidth <= 0 || PreviewArea.ActualHeight <= 0)
            return Rect.Empty;
        double ratio = Math.Min(PreviewArea.ActualWidth / image.PixelWidth, PreviewArea.ActualHeight / image.PixelHeight);
        double w = image.PixelWidth * ratio, h = image.PixelHeight * ratio;
        return new Rect((PreviewArea.ActualWidth - w) / 2, (PreviewArea.ActualHeight - h) / 2, w, h);
    }

    private void DrawGuides()
    {
        if (Guides == null)
            return;
        Guides.Children.Clear();
        var area = ImageRect();
        if (!EditingLayers || area.IsEmpty)
            return;
        bool showingWheelPreview = WheelPreview.Visibility == Visibility.Visible;
        if (showingWheelPreview)
        {
            WheelPreview.Margin = new Thickness(area.Left, area.Top, 0, 0);
            WheelPreview.Width = area.Width;
            WheelPreview.Height = area.Height;
        }
        foreach (var (id, value) in bounds.Where(item => item.Value is JsonArray { Count: 4 }))
        {
            var rect = (JsonArray)value!;
            double left = rect[0]!.GetValue<double>() * area.Width, top = rect[1]!.GetValue<double>() * area.Height;
            double width = Math.Max(1, rect[2]!.GetValue<double>() * area.Width - left);
            double height = Math.Max(1, rect[3]!.GetValue<double>() * area.Height - top);
            if (showingWheelPreview && wheelLayers.TryGetValue(id, out var previewLayer) && previewLayer.Scale > 0)
            {
                double ratio = ReadLayerScale(id, LayerFor(id)) / previewLayer.Scale;
                left += width * (1 - ratio) / 2;
                top += height * (1 - ratio) / 2;
                width *= ratio;
                height *= ratio;
                previewLayer.Bitmap.Width = width;
                previewLayer.Bitmap.Height = height;
                Canvas.SetLeft(previewLayer.Bitmap, left);
                Canvas.SetTop(previewLayer.Bitmap, top);
            }
            var outline = new Rectangle { Width = width, Height = height,
                Stroke = id == LayerId ? Brushes.CornflowerBlue : Brushes.Transparent,
                StrokeThickness = 2, Fill = Brushes.Transparent, Cursor = Cursors.SizeAll, Tag = id,
                ToolTip = "拖动移动，滚轮缩放" };
            Canvas.SetLeft(outline, area.Left + left);
            Canvas.SetTop(outline, area.Top + top);
            Guides.Children.Add(outline);
        }
    }

    private void StartDrag(object sender, MouseButtonEventArgs e)
    {
        if (e.Source is not Rectangle { Tag: string id } || LayerFor(id) is not { } layer)
            return;
        Layers.SelectedItem = Layers.Items.OfType<Choice>().FirstOrDefault(item => item.Id == id);
        var size = DesignSize();
        drag = new Drag(id, e.GetPosition(Guides), new Point(layer.Num("x", size.X / 2), layer.Num("y", size.Y / 2)), ImageRect());
        Guides.CaptureMouse();
    }

    private void MoveDrag(object sender, MouseEventArgs e)
    {
        if (drag is not { } state || e.LeftButton != MouseButtonState.Pressed || state.Canvas.IsEmpty ||
            LayerFor(state.Id) is not { } layer)
            return;
        var delta = e.GetPosition(Guides) - state.Start;
        var size = DesignSize();
        layer["x"] = state.Center.X + delta.X * size.X / state.Canvas.Width;
        layer["y"] = state.Center.Y + delta.Y * size.Y / state.Canvas.Height;
        foreach (var element in Guides.Children.OfType<Rectangle>().Where(item => item.Tag as string == state.Id))
            element.RenderTransform = new TranslateTransform(delta.X, delta.Y);
    }

    private void EndDrag(object sender, MouseButtonEventArgs e)
    {
        if (drag != null)
            Guides.ReleaseMouseCapture();
    }

    private void LostDrag(object sender, MouseEventArgs e)
    {
        if (drag == null)
            return;
        drag = null;
        SchedulePreview();
    }

    private async void SaveImageClick(object sender, RoutedEventArgs e)
    {
        var dialog = new SaveFileDialog { Filter = "JPEG 封面|*.jpg", FileName = "封面.jpg", AddExtension = true };
        if (dialog.ShowDialog(this) != true)
            return;
        await RunSave(async cover =>
        {
            var data = await request("cover-export", cover);
            await File.WriteAllBytesAsync(dialog.FileName, Convert.FromBase64String(data.Str("image")));
            Status.Text = "已导出封面图片。";
        });
    }

    private async void Apply(object sender, RoutedEventArgs e)
    {
        bool saved = false;
        await RunSave(async cover =>
        {
            await request("cover", cover);
            if (RememberFont.IsChecked == true && font.Length > 0)
            {
                await request("cover-font", new JsonObject { ["font"] = font });
                DefaultFont = font;
            }
            Selection = cover;
            saved = true;
        });
        if (saved)
            DialogResult = true;
    }

    private async Task RunSave(Func<JsonObject, Task> action)
    {
        if (working)
            return;
        working = true;
        Editor.IsEnabled = false;
        Status.Text = "正在处理封面…";
        try { await action(SelectedCover()); }
        catch (Exception error) { Status.Text = error.Message; }
        finally
        {
            working = false;
            Editor.IsEnabled = true;
        }
    }
}

using System.Globalization;
using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Shapes;
using Microsoft.Win32;

namespace WindowsTimeline;

public partial class DraftLayoutWindow : Window
{
    private sealed record Person(JsonObject Data)
    {
        public string Id => Data.Str("id");
        public string Name => Data.Str("name");
    }
    private sealed record Choice(string Id, string Name, string Path = "");
    private sealed record Layer(Person Person, string Kind)
    {
        public bool Text => Kind == "subtitle";
    }
    private sealed record Hit(Layer Layer, string Handle = "");
    private sealed record Drag(Hit Hit, Point Start, Rect Bounds, double ScaleX);

    private static readonly Brush Outline = new SolidColorBrush(Color.FromRgb(97, 165, 250));
    private readonly string root;
    private double videoWidth = 1920;
    private double videoHeight = 1080;
    private BitmapImage? background;
    private readonly string[] expressions;
    private readonly string[] companionExpressions;
    private readonly Choice[] fonts;
    private readonly Choice[] effects;
    private readonly Person[] people;
    private readonly JsonObject classicPositions;
    private readonly bool swapAvatars;
    private readonly Dictionary<string, BitmapImage> images = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, FontFamily> fontFamilies = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<(string Id, int Width, int Size, string Font), string> textSamples = new();
    private bool syncing = true;
    private bool dragMoved;
    private Drag? drag;
    private Rect frame;
    public JsonObject Edits { get; }
    public bool SaveToProject { get; private set; }

    private Person? Current => People.SelectedItem as Person;
    private Layer? Selected => Current is { } person && Elements.SelectedItem is Choice option ? new(person, option.Id) : null;
    private bool IsClassic => Classic.IsChecked == true;

    public DraftLayoutWindow(JsonObject info, JsonObject? edits, string root,
        Func<Task<JsonObject>> videoInfo, Func<Task<JsonObject>> previewFrame)
    {
        this.root = root;
        Edits = (JsonObject?)edits?.DeepClone() ?? new JsonObject();
        expressions = Names(info, "png");
        companionExpressions = Names(info, "companion_png");
        fonts = Choices(info, "fonts");
        effects = Choices(info, "effects");
        classicPositions = (JsonObject)info["classic_positions"]!;
        swapAvatars = info.Flag("classic_swap_avatars");
        people = info.Objects("people").Select(item => new Person(item)).ToArray();
        InitializeComponent();
        Classic.IsChecked = info.Flag("classic");
        Side.ItemsSource = new[] { new Choice("left", "左"), new Choice("right", "右") };
        Alignment.ItemsSource = new[] { new Choice("left", "左对齐"), new Choice("center", "居中"), new Choice("right", "右对齐") };
        People.ItemsSource = people;
        syncing = false;
        People.SelectedItem = people.FirstOrDefault(p => EnabledInDraft(p)) ?? people.FirstOrDefault();
        Loaded += (_, _) =>
        {
            _ = LoadVideoInfo(videoInfo);
            _ = LoadPreviewFrame(previewFrame);
        };
    }

    private async Task LoadVideoInfo(Func<Task<JsonObject>> load)
    {
        Stage.IsHitTestVisible = false;
        try
        {
            var info = await load();
            videoWidth = Math.Max(1, info.Num("width", 1920));
            videoHeight = Math.Max(1, info.Num("height", 1080));
        }
        catch (IOException)
        {
            if (background != null)
                (videoWidth, videoHeight) = (background.PixelWidth, background.PixelHeight);
        }
        finally
        {
            Stage.IsHitTestVisible = true;
            if (IsVisible)
                Render();
        }
    }

    private async Task LoadPreviewFrame(Func<Task<JsonObject>> load)
    {
        try
        {
            var result = await load();
            if (!IsVisible || result.Str("frame") is not { Length: > 0 } encoded)
                return;
            background = ReadBitmap(new MemoryStream(Convert.FromBase64String(encoded)));
            Render();
        }
        catch (IOException)
        {
            // The controls can still edit the layout without a preview frame.
        }
    }

    private static string[] Names(JsonObject info, string key) =>
        (info[key] as JsonArray)?.Select(value => value?.ToString() ?? "").Where(value => value.Length > 0).ToArray() ?? [];

    private static Choice[] Choices(JsonObject info, string key) =>
        info.Objects(key).Select(item => new Choice(item.Str("id"), item.Str("name"), item.Str("path"))).ToArray();

    private static BitmapImage ReadBitmap(Stream source)
    {
        using (source)
        {
            var bitmap = new BitmapImage();
            bitmap.BeginInit();
            bitmap.CacheOption = BitmapCacheOption.OnLoad;
            bitmap.StreamSource = source;
            bitmap.EndInit();
            bitmap.Freeze();
            return bitmap;
        }
    }

    private JsonObject Mode(Person person) => (JsonObject)person.Data[IsClassic ? "classic" : "custom"]!;

    private bool EnabledInDraft(Person person) => person.Data.Flag("enabled");

    private bool Editable(Layer layer) => layer.Person.Id.Length > 0 &&
        (!IsClassic || (!layer.Text && layer.Person.Data.Flag("custom_avatar_position")));

    private JsonObject Placement(Layer layer) => (JsonObject)Mode(layer.Person)[layer.Kind]!;

    private JsonObject StyleFor(Person person) => (JsonObject)Mode(person)["style"]!;

    private static double Axis(JsonObject position, string group, string axis, double fallback) =>
        position[group].Num(axis, fallback);

    private static JsonObject Pair(double x, double y) => new() { ["x"] = x, ["y"] = y };

    private void SelectPerson(object sender, SelectionChangedEventArgs e)
    {
        if (syncing || Current is not { } person)
            return;
        string key = (Elements.SelectedItem as Choice)?.Id ?? "subtitle";
        Choice[] elements = person.Id.Length == 0 ? [new("subtitle", "字幕")] :
            [new("subtitle", "字幕"), new("avatar", "头像 / 表情")];
        syncing = true;
        Elements.ItemsSource = elements;
        Elements.SelectedItem = elements.FirstOrDefault(item => item.Id == key) ?? elements[0];
        syncing = false;
        SyncControls();
    }

    private void SelectElement(object sender, SelectionChangedEventArgs e)
    {
        if (!syncing)
            SyncControls();
    }

    private void SyncControls()
    {
        if (Selected is not { } layer)
            return;
        syncing = true;
        var person = layer.Person;
        var data = person.Data;
        var style = StyleFor(person);
        bool editable = Editable(layer);
        Enabled.IsEnabled = person.Id.Length > 0;
        Enabled.IsChecked = EnabledInDraft(person);
        CustomAvatar.IsChecked = data.Flag("custom_avatar_position");
        CustomAvatar.IsEnabled = IsClassic;
        Flip.IsChecked = data.Flag("flip_horizontal");
        Companion.IsChecked = data.Flag("companion");
        ExpressionDirectory.Text = data.Str(FolderKey(person));
        SelectOption(Side, data.Str("side", "left"));
        Side.IsEnabled = !IsClassic;
        Scale.Value = Math.Clamp(Axis(Placement(layer), "scale", "x", 1) * 100, 2, 500);
        ScaleLabel.Text = $"{Scale.Value:0.##}%";
        Scale.IsEnabled = Recenter.IsEnabled = editable;
        AvatarOptions.Visibility = layer.Text ? Visibility.Collapsed : Visibility.Visible;
        SubtitleOptions.Visibility = layer.Text ? Visibility.Visible : Visibility.Collapsed;
        SubtitleOptions.IsEnabled = editable;
        SelectOption(Alignment, Placement(layer).Str("text_align", "center"));
        string font = style.Str("font_path");
        var fontList = fonts.ToList();
        if (!fontList.Any(item => item.Id.Equals(font, StringComparison.OrdinalIgnoreCase)))
            fontList.Insert(0, new Choice(font, font.Length > 0 ? System.IO.Path.GetFileNameWithoutExtension(font) : "默认字体"));
        FontChoice.ItemsSource = fontList;
        SelectOption(FontChoice, font);
        FontSizeField.Text = style.Num("size", 15).ToString("0.##", CultureInfo.InvariantCulture);
        ColorField.Value = WindowsTimeline.ColorField.Hex(SubtitleColor(style));
        OutlineColorField.Value = style.Str("stroke_color");
        OutlineWidthField.Text = style["stroke_width"] is null ? "" :
            style.Num("stroke_width").ToString("0.##", CultureInfo.InvariantCulture);
        EffectChoice.ItemsSource = effects;
        SelectOption(EffectChoice, style.Str("effect_style_id"));
        Hint.Text = person.Id.Length == 0 ? "当前预览轨暂无对白。"
            : IsClassic && layer.Text ? "经典布局使用预设字幕。切换到自定义布局后可调整。"
            : IsClassic && !editable ? "经典布局使用预设头像。可为此人物启用自定义位置。"
            : layer.Text ? "拖动字幕移动，拖边角调整文字框，使用缩放滑块调整文字大小。"
            : "拖动表情移动，拖边角等比缩放；对角会留在原处。";
        syncing = false;
        Render();
    }

    private static void SelectOption(ComboBox box, string id)
    {
        box.SelectedItem = box.Items.OfType<Choice>().FirstOrDefault(item => item.Id.Equals(id, StringComparison.OrdinalIgnoreCase));
    }

    private static string FolderKey(Person person) => person.Data.Flag("companion")
        ? "companion_expression_directory" : "expression_directory";

    private JsonObject PersonEdits(string group, Person person)
    {
        if (Edits[group] is not JsonObject container)
            Edits[group] = container = new JsonObject();
        if (container[person.Id] is not JsonObject item)
            container[person.Id] = item = new JsonObject();
        return item;
    }

    private void SavePerson(Person person, string key, JsonNode value)
    {
        person.Data[key] = value.DeepClone();
        PersonEdits("people", person)[key] = value;
    }

    private void PersistPlacement(Layer layer)
    {
        PersonEdits("layers", layer.Person)[layer.Kind] = Placement(layer).DeepClone();
    }

    private void ClassicChanged(object sender, RoutedEventArgs e)
    {
        if (syncing)
            return;
        Edits["classic_layout"] = IsClassic;
        SyncControls();
    }

    private void PersonOption(object sender, RoutedEventArgs e)
    {
        if (!syncing && Current is { Id.Length: > 0 } person && sender is CheckBox check && check.Tag is string name)
        {
            SavePerson(person, name, JsonValue.Create(check.IsChecked == true)!);
            if (name is "enabled" or "custom_avatar_position")
                RefreshClassicAvatarPositions();
            SyncControls();
        }
    }

    private void RefreshClassicAvatarPositions()
    {
        var active = people.Where(person => EnabledInDraft(person) &&
            (person.Id.StartsWith("player:") || person.Id.StartsWith("unassigned:player"))).ToArray();
        for (int index = 0; index < active.Length; index++)
        {
            var person = active[index];
            bool right = (index % 2 == 1) ^ (swapAvatars && active.Length > 1);
            var side = right ? "right" : "left";
            var placement = person.Data.Flag("custom_avatar_position")
                ? Edits["layers"]?[person.Id]?["avatar"] ?? person.Data["custom_avatar"] : null;
            person.Data["classic"]!["avatar"] = (placement ?? classicPositions["gif_" + side])?.DeepClone();
        }
    }

    private void ChangeSide(object sender, SelectionChangedEventArgs e)
    {
        if (syncing || Current is not { } person || Side.SelectedItem is not Choice side)
            return;
        SavePerson(person, "gif_slot", JsonValue.Create(side.Id)!);
        Render();
    }

    private void BrowseDirectory(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFolderDialog { Title = "选择表情 PNG 文件夹" };
        if (dialog.ShowDialog(this) == true)
        {
            ExpressionDirectory.Text = dialog.FolderName;
            CommitDirectory(sender, e);
        }
    }

    private void CommitDirectory(object sender, RoutedEventArgs e)
    {
        if (syncing || Current is not { Id.Length: > 0 } person)
            return;
        string path = ExpressionDirectory.Text.Trim();
        if (path != person.Data.Str(FolderKey(person)))
        {
            SavePerson(person, FolderKey(person), JsonValue.Create(path)!);
            Render();
        }
    }

    private void ChangeAlignment(object sender, SelectionChangedEventArgs e)
    {
        if (!syncing && Selected is { Text: true } layer && Editable(layer) && Alignment.SelectedItem is Choice option)
        {
            Placement(layer)["text_align"] = option.Id;
            PersistPlacement(layer);
            Render();
        }
    }

    private void SaveStyle(string key, JsonNode value)
    {
        if (syncing || Selected is not { Text: true } layer || !Editable(layer))
            return;
        var style = StyleFor(layer.Person);
        style["mode"] = "custom";
        style[key] = value;
        PersonEdits("layers", layer.Person)["style"] = style.DeepClone();
        Render();
    }

    private void BrowseFont(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog { Title = "选择字幕字体", Filter = "字体|*.ttf;*.otf;*.ttc" };
        if (dialog.ShowDialog(this) == true)
        {
            SaveStyle("font_path", JsonValue.Create(dialog.FileName)!);
            SyncControls();
        }
    }

    private void ChangeFont(object sender, SelectionChangedEventArgs e)
    {
        if (FontChoice.SelectedItem is Choice option)
            SaveStyle("font_path", JsonValue.Create(option.Id)!);
    }

    private void ChangeEffect(object sender, SelectionChangedEventArgs e)
    {
        if (EffectChoice.SelectedItem is Choice option)
        {
            SaveStyle("effect_style_id", JsonValue.Create(option.Id)!);
            SaveStyle("effect_style_path", JsonValue.Create(option.Path)!);
        }
    }

    private void ApplyStyleToAll(object sender, RoutedEventArgs e)
    {
        if (IsClassic || Current is not { Id.Length: > 0 } current)
            return;
        var style = (JsonObject)StyleFor(current).DeepClone();
        foreach (var person in people.Where(person => person.Id.Length > 0))
        {
            Mode(person)["style"] = style.DeepClone();
            PersonEdits("layers", person)["style"] = style.DeepClone();
        }
        SyncControls();
    }

    private void ChangeColor(object sender, RoutedEventArgs e)
    {
        if (!syncing && ColorField.IsValid && Selected is { Text: true } layer &&
            WindowsTimeline.ColorField.TryParse(ColorField.Value, out var color) && color != SubtitleColor(StyleFor(layer.Person)))
            SaveStyle("color", new JsonArray(color.R / 255d, color.G / 255d, color.B / 255d));
    }

    private void ChangeOutline(object sender, RoutedEventArgs e)
    {
        if (syncing || Selected is not { Text: true } layer || !Editable(layer) || !OutlineColorField.IsValid)
            return;
        string widthText = OutlineWidthField.Text.Trim();
        string color = OutlineColorField.Value;
        var style = StyleFor(layer.Person);
        if (sender == OutlineColorField && color.Length > 0 && style.Num("stroke_width", 40) == 0)
        {
            OutlineWidthField.Text = "40";
            return;
        }
        double width = 0;
        if (widthText.Length > 0 &&
            (!double.TryParse(widthText, NumberStyles.Float, CultureInfo.InvariantCulture, out width) || width is not (>= 0 and <= 100)))
            return;
        style["mode"] = "custom";
        if (color.Length == 0)
            style.Remove("stroke_color");
        else
            style["stroke_color"] = color;
        if (widthText.Length == 0)
            style.Remove("stroke_width");
        else
            style["stroke_width"] = width;
        PersonEdits("layers", layer.Person)["style"] = style.DeepClone();
        Render();
    }

    private void ResetOutline(object sender, RoutedEventArgs e)
    {
        OutlineColorField.Value = "";
        OutlineWidthField.Clear();
    }

    private void StyleKey(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter)
        {
            CommitStyle(sender, e);
            e.Handled = true;
        }
    }

    private void CommitStyle(object sender, RoutedEventArgs e)
    {
        if (syncing || Selected is not { Text: true } layer || !Editable(layer))
            return;
        if (sender == FontSizeField && double.TryParse(FontSizeField.Text, NumberStyles.Float,
                CultureInfo.InvariantCulture, out var size) && size is >= 1 and <= 200 && size != StyleFor(layer.Person).Num("size"))
            SaveStyle("size", JsonValue.Create(size)!);
        SyncControls();
    }

    private static Color SubtitleColor(JsonObject style)
    {
        if (style["color"] is not JsonArray { Count: >= 3 } color)
            return Colors.White;
        byte Channel(int index) => color[index] is JsonValue item && item.TryGetValue<double>(out double value)
            ? (byte)Math.Clamp(Math.Round(value * 255), 0, 255) : (byte)255;
        return Color.FromRgb(Channel(0), Channel(1), Channel(2));
    }

    private BitmapImage? Expression(Person person)
    {
        string folder = person.Data.Str(FolderKey(person)).Trim();
        if (folder.Length == 0)
            return null;
        if (folder.StartsWith("~/") || folder.StartsWith("~\\"))
            folder = System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), folder[2..]);
        try
        {
            folder = System.IO.Path.GetFullPath(folder, root);
            var names = person.Data.Flag("companion") ? companionExpressions : expressions;
            var paths = Directory.Exists(folder) ? Directory.EnumerateFiles(folder)
                .Where(path => System.IO.Path.GetExtension(path).Equals(".png", StringComparison.OrdinalIgnoreCase))
                .DistinctBy(path => System.IO.Path.GetFileName(path), StringComparer.OrdinalIgnoreCase)
                .ToDictionary(path => System.IO.Path.GetFileName(path), StringComparer.OrdinalIgnoreCase) : [];
            foreach (string name in names)
                if (paths.TryGetValue(name, out var path))
                {
                    if (!images.TryGetValue(path, out var image))
                        images[path] = image = ReadBitmap(File.OpenRead(path));
                    return image;
                }
        }
        catch (Exception error) when (error is IOException or ArgumentException or UnauthorizedAccessException or NotSupportedException) { }
        return null;
    }

    private FontFamily SubtitleFont(JsonObject style)
    {
        string path = style.Str("font_path");
        if (fontFamilies.TryGetValue(path, out var cached))
            return cached;
        var family = new FontFamily("Microsoft YaHei UI");
        if (File.Exists(path))
        {
            try
            {
                var face = new GlyphTypeface(new Uri(System.IO.Path.GetFullPath(path)));
                if (face.FamilyNames.Values.FirstOrDefault() is { Length: > 0 } name)
                    family = new FontFamily(new Uri(System.IO.Path.GetDirectoryName(System.IO.Path.GetFullPath(path))! +
                        System.IO.Path.DirectorySeparatorChar), "./#" + name);
            }
            catch (Exception error) when (error is IOException or ArgumentException or NotSupportedException) { }
        }
        return fontFamilies[path] = family;
    }

    private (Rect Bounds, FrameworkElement Content) Visual(Layer layer)
    {
        var position = Placement(layer);
        double sx = Axis(position, "scale", "x", 1), sy = Axis(position, "scale", "y", sx);
        double x = Axis(position, "transform", "x", 0), y = Axis(position, "transform", "y", 0);
        double width, height;
        FrameworkElement content;
        if (layer.Text)
        {
            var style = StyleFor(layer.Person);
            width = Math.Max(1, frame.Width * position["text_box"].Num("width", .8 * sx));
            int fontPixels = Math.Max(1, (int)Math.Round(style.Num("size", 15) * 6 * frame.Height / videoHeight * sx));
            var text = new TextBlock
            {
                Text = layer.Person.Data.Str("text"), TextWrapping = TextWrapping.Wrap,
                FontFamily = SubtitleFont(style), FontSize = fontPixels, Padding = new Thickness(2, 0, 2, 0),
                Foreground = new SolidColorBrush(SubtitleColor(style)), FontWeight = FontWeights.Medium,
                TextAlignment = position.Str("text_align") switch
                { "left" => TextAlignment.Left, "right" => TextAlignment.Right, _ => TextAlignment.Center },
                VerticalAlignment = VerticalAlignment.Center
            };
            var sampleKey = (layer.Person.Id, (int)width, fontPixels, style.Str("font_path"));
            if (!textSamples.TryGetValue(sampleKey, out string? sample))
            {
                sample = text.Text;
                double maxHeight = 0;
                foreach (string candidate in Names(layer.Person.Data, "samples").Prepend(sample))
                {
                    text.Text = candidate;
                    text.Measure(new Size(width, double.PositiveInfinity));
                    if (text.DesiredSize.Height > maxHeight)
                    {
                        sample = candidate;
                        maxHeight = text.DesiredSize.Height;
                    }
                }
                textSamples[sampleKey] = sample;
            }
            text.Text = sample;
            text.Measure(new Size(width, double.PositiveInfinity));
            height = Math.Max(1, position["text_box"].Num("height", (text.DesiredSize.Height + 4) / frame.Height) * frame.Height);
            content = new Border { Background = new SolidColorBrush(Color.FromArgb(66, 9, 15, 25)),
                Child = OutlinedText.Wrap(text, style) };
        }
        else
        {
            var picture = Expression(layer.Person);
            if (picture != null)
            {
                double fit = Math.Min(frame.Width / picture.PixelWidth, frame.Height / picture.PixelHeight);
                width = picture.PixelWidth * fit * sx;
                height = picture.PixelHeight * fit * sy;
                var image = new Image { Source = picture, Stretch = Stretch.Fill };
                if (layer.Person.Data.Flag("flip_horizontal"))
                {
                    image.RenderTransformOrigin = new Point(.5, .5);
                    image.RenderTransform = new ScaleTransform(-1, 1);
                }
                content = image;
            }
            else
            {
                width = frame.Width * .18;
                height = frame.Height * .24;
                content = new TextBlock { Text = $"{layer.Person.Name}\n未找到表情 PNG", Foreground = Brushes.WhiteSmoke,
                    TextWrapping = TextWrapping.Wrap, TextAlignment = TextAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
            }
            if (picture != null && position["edge_anchor"] is JsonObject anchor)
            {
                x = -1 + 2 * anchor.Num("margin_x") + width / frame.Width;
                if (anchor.Str("side") == "right")
                    x = -x;
                y = -1 + 2 * anchor.Num("margin_bottom") + height / frame.Height;
            }
        }
        width = Math.Max(1, width);
        height = Math.Max(1, height);
        return (new Rect(frame.Left + frame.Width * (1 + x) / 2 - width / 2,
            frame.Top + frame.Height * (1 - y) / 2 - height / 2, width, height), content);
    }

    private void Draw(object sender, RoutedEventArgs e) => Render();

    private void Render()
    {
        if (Stage == null || Stage.ActualWidth <= 0 || Stage.ActualHeight <= 0)
            return;
        Stage.Children.Clear();
        double fit = Math.Min(Stage.ActualWidth / videoWidth, Stage.ActualHeight / videoHeight);
        double width = videoWidth * fit, height = videoHeight * fit;
        frame = new Rect((Stage.ActualWidth - width) / 2, (Stage.ActualHeight - height) / 2, width, height);
        Place(new Border { Background = Brushes.Black, Child = background == null ? null :
            new Image { Source = background, Stretch = Stretch.Uniform } }, frame);
        var visible = ShowAll?.IsChecked == true ? people.Where(person => EnabledInDraft(person) || person == Current)
            : Current is { } person ? new[] { person } : [];
        var layers = visible.SelectMany(person => person.Id.Length == 0 ? [new Layer(person, "subtitle")]
            : new[] { new Layer(person, "avatar"), new Layer(person, "subtitle") });
        var selected = Selected;
        foreach (var layer in layers.OrderBy(layer => layer == selected))
        {
            var (bounds, content) = Visual(layer);
            var hit = new Hit(layer);
            var box = new Grid { ClipToBounds = true, Background = Brushes.Transparent,
                Cursor = Editable(layer) ? Cursors.SizeAll : Cursors.Arrow, Tag = hit };
            box.Children.Add(content);
            box.Children.Add(new Border { IsHitTestVisible = false, BorderThickness = new Thickness(layer == selected ? 2 : 1),
                BorderBrush = layer == selected ? Outline : Brushes.SlateGray });
            Place(box, bounds);
            if (layer == selected && Editable(layer))
                DrawHandles(hit, bounds);
        }
    }

    private void Place(FrameworkElement element, Rect bounds)
    {
        element.Width = bounds.Width;
        element.Height = bounds.Height;
        Canvas.SetLeft(element, bounds.Left);
        Canvas.SetTop(element, bounds.Top);
        Stage.Children.Add(element);
    }

    private void DrawHandles(Hit hit, Rect bounds)
    {
        foreach (var name in hit.Layer.Text ? new[] { "nw", "n", "ne", "e", "se", "s", "sw", "w" }
                                          : new[] { "nw", "ne", "se", "sw" })
        {
            double x = name.Contains('w') ? bounds.Left : name.Contains('e') ? bounds.Right : bounds.Left + bounds.Width / 2;
            double y = name.Contains('n') ? bounds.Top : name.Contains('s') ? bounds.Bottom : bounds.Top + bounds.Height / 2;
            var handle = new Rectangle { Fill = Brushes.White, Stroke = Outline, Tag = hit with { Handle = name },
                Cursor = name switch { "n" or "s" => Cursors.SizeNS, "w" or "e" => Cursors.SizeWE,
                    "nw" or "se" => Cursors.SizeNWSE, _ => Cursors.SizeNESW } };
            Place(handle, new Rect(x - 5, y - 5, 10, 10));
        }
    }

    private void StartDrag(object sender, MouseButtonEventArgs e)
    {
        var source = e.OriginalSource as DependencyObject;
        while (source is not null && source != Stage && source is not FrameworkElement { Tag: Hit })
            source = source is FrameworkContentElement element ? element.Parent : VisualTreeHelper.GetParent(source);
        if (source is not FrameworkElement { Tag: Hit hit })
            return;
        People.SelectedItem = hit.Layer.Person;
        SelectOption(Elements, hit.Layer.Kind);
        var position = Placement(hit.Layer);
        if (Editable(hit.Layer))
        {
            drag = new Drag(hit, e.GetPosition(Stage), Visual(hit.Layer).Bounds, Axis(position, "scale", "x", 1));
            dragMoved = false;
            Stage.CaptureMouse();
        }
        e.Handled = true;
    }

    private void MoveDrag(object sender, MouseEventArgs e)
    {
        if (drag is not { } gesture || e.LeftButton != MouseButtonState.Pressed)
            return;
        var pointer = e.GetPosition(Stage);
        if (!dragMoved && (pointer - gesture.Start).LengthSquared < .25)
            return;
        dragMoved = true;
        var layer = gesture.Hit.Layer;
        string handle = gesture.Hit.Handle;
        var before = gesture.Bounds;
        Point center = new(before.Left + before.Width / 2, before.Top + before.Height / 2);
        var placement = Placement(layer);
        if (handle.Length == 0)
            center += pointer - gesture.Start;
        else if (layer.Text)
        {
            double l = handle.Contains('w') ? Math.Max(frame.Left, Math.Min(pointer.X, before.Right - 12)) : before.Left;
            double r = handle.Contains('e') ? Math.Min(frame.Right, Math.Max(pointer.X, before.Left + 12)) : before.Right;
            double t = handle.Contains('n') ? Math.Max(frame.Top, Math.Min(pointer.Y, before.Bottom - 12)) : before.Top;
            double b = handle.Contains('s') ? Math.Min(frame.Bottom, Math.Max(pointer.Y, before.Top + 12)) : before.Bottom;
            center = new Point((l + r) / 2, (t + b) / 2);
            placement["text_box"] = new JsonObject { ["width"] = (r - l) / frame.Width, ["height"] = (b - t) / frame.Height };
        }
        else
        {
            Point anchor = new(handle.Contains('w') ? before.Right : before.Left,
                handle.Contains('n') ? before.Bottom : before.Top);
            Vector diagonal = gesture.Start - anchor;
            double ratio = Math.Clamp(Vector.Multiply(pointer - anchor, diagonal) / Math.Max(1, diagonal.LengthSquared),
                .02 / gesture.ScaleX, 5 / gesture.ScaleX);
            placement["scale"] = Pair(gesture.ScaleX * ratio, gesture.ScaleX * ratio);
            center = anchor + (center - anchor) * ratio;
        }
        SetCenter(layer, center);
        PersistPlacement(layer);
        SyncControls();
    }

    private void SetCenter(Layer layer, Point center)
    {
        var position = Placement(layer);
        if (layer.Text)
        {
            var bounds = Visual(layer).Bounds;
            double w = Math.Min(frame.Width, bounds.Width), h = Math.Min(frame.Height, bounds.Height);
            if (w < bounds.Width || h < bounds.Height)
                position["text_box"] = new JsonObject { ["width"] = w / frame.Width, ["height"] = h / frame.Height };
            center.X = frame.Left + Math.Clamp(center.X - frame.Left - w / 2, 0, frame.Width - w) + w / 2;
            center.Y = frame.Top + Math.Clamp(center.Y - frame.Top - h / 2, 0, frame.Height - h) + h / 2;
        }
        position.Remove("edge_anchor");
        position["transform"] = Pair(Math.Clamp(2 * (center.X - frame.Left) / frame.Width - 1, -1.8, 1.8),
            Math.Clamp(1 - 2 * (center.Y - frame.Top) / frame.Height, -1.8, 1.8));
    }

    private void EndDrag(object sender, MouseButtonEventArgs e)
    {
        if (drag != null)
            Stage.ReleaseMouseCapture();
    }

    private void LostDrag(object sender, MouseEventArgs e) => drag = null;

    private void ScaleChanged(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (syncing || Selected is not { } layer || !Editable(layer) || frame.Width <= 0)
            return;
        var bounds = Visual(layer).Bounds;
        double scale = e.NewValue / 100;
        Placement(layer)["scale"] = Pair(scale, scale);
        if (layer.Text)
            SetCenter(layer, new Point(bounds.Left + bounds.Width / 2, bounds.Top + bounds.Height / 2));
        PersistPlacement(layer);
        ScaleLabel.Text = $"{e.NewValue:0.##}%";
        Render();
    }

    private void RecenterClick(object sender, RoutedEventArgs e)
    {
        if (Selected is not { Text: false } layer || !Editable(layer) || frame.Width <= 0)
            return;
        SetCenter(layer, new Point(frame.Left + frame.Width / 2, frame.Top + frame.Height / 2));
        PersistPlacement(layer);
        Render();
    }

    private void Apply(object sender, RoutedEventArgs e)
    {
        if (Current is { Id.Length: > 0 } && AvatarOptions.Visibility == Visibility.Visible)
            CommitDirectory(sender, e);
        DialogResult = true;
    }

    private void SaveProject(object sender, RoutedEventArgs e)
    {
        SaveToProject = true;
        Apply(sender, e);
    }
}

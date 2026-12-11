using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace WindowsTimeline;

internal sealed class DraftParametersWindow : Window
{
    private sealed record Choice(string Id, string Name);

    private readonly Dictionary<string, Control> controls = new();
    private readonly Dictionary<string, ComboBox> streams = new();
    private readonly StackPanel fields = new();
    private readonly StackPanel streamFields = new();
    public JsonObject Parameters { get; } = new();
    public JsonObject SelectedStreams { get; } = new();

    public DraftParametersWindow(JsonObject info, JsonObject values, JsonObject selection)
    {
        Title = "编辑草稿参数";
        Width = 540;
        Height = 615;
        MinWidth = 420;
        MinHeight = 390;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        ShowInTaskbar = false;
        Background = new SolidColorBrush(Color.FromRgb(244, 246, 250));
        FontFamily = new FontFamily("Segoe UI, Microsoft YaHei UI");
        FontSize = 13;
        var body = new DockPanel();
        var buttons = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right,
            Margin = new Thickness(14, 8, 14, 12) };
        var apply = new Button { Content = "应用", IsDefault = true, MinWidth = 72, Padding = new Thickness(10, 5, 10, 5) };
        apply.Click += Apply;
        buttons.Children.Add(apply);
        buttons.Children.Add(new Button { Content = "取消", IsCancel = true, MinWidth = 72,
            Margin = new Thickness(8, 0, 0, 0), Padding = new Thickness(10, 5, 10, 5) });
        DockPanel.SetDock(buttons, Dock.Bottom);
        body.Children.Add(buttons);
        var content = new StackPanel { Margin = new Thickness(16, 10, 18, 8) };
        content.Children.Add(fields);
        content.Children.Add(streamFields);
        body.Children.Add(new ScrollViewer { Content = content, VerticalScrollBarVisibility = ScrollBarVisibility.Auto });
        Content = body;
        foreach (var field in info.Objects("fields"))
            AddField(field, values);
        var audioChoices = info.Objects("streams").Select(item => new Choice(item.Str("id"), item.Str("name"))).ToArray();
        foreach (var (key, label) in new[] { ("game", "游戏源轨"), ("mic", "麦克风源轨"), ("mixed", "混合源轨") })
        {
            var box = NewChoice(audioChoices, selection.Str(key));
            streams[key] = box;
            AddRow(streamFields, label, box);
        }
        UpdateStreams();
    }

    private void AddField(JsonObject field, JsonObject values)
    {
        string key = field.Str("key"), label = field.Str("label"), kind = field.Str("kind");
        Control control;
        if (kind == "bool")
        {
            control = new CheckBox { Content = label, IsChecked = values.Flag(key), Margin = new Thickness(0, 7, 0, 6) };
            fields.Children.Add(control);
        }
        else if (kind == "choice")
        {
            var choices = ((JsonObject)field["choices"]!).Select(item => new Choice(item.Key, item.Value!.ToString())).ToArray();
            var box = NewChoice(choices, values.Str(key));
            if (key == "audio_mode")
                box.SelectionChanged += (_, _) => UpdateStreams();
            control = box;
            AddRow(fields, label, control);
        }
        else if (kind == "number")
        {
            control = new TextBox { Text = values.Str(key), Padding = new Thickness(5, 4, 5, 4) };
            AddRow(fields, label, control);
        }
        else
            return;
        controls[key] = control;
    }

    private static ComboBox NewChoice(Choice[] choices, string selection) => new()
    {
        ItemsSource = choices, DisplayMemberPath = "Name", MinHeight = 29,
        SelectedItem = choices.FirstOrDefault(item => item.Id == selection) ?? choices.FirstOrDefault()
    };

    private static void AddRow(Panel parent, string label, Control control)
    {
        var row = new DockPanel { Margin = new Thickness(0, 4, 0, 4) };
        var text = new TextBlock { Text = label, Width = 155, VerticalAlignment = VerticalAlignment.Center };
        DockPanel.SetDock(text, Dock.Left);
        row.Children.Add(text);
        row.Children.Add(control);
        parent.Children.Add(row);
    }

    private void UpdateStreams()
    {
        string? mode = ((controls.GetValueOrDefault("audio_mode") as ComboBox)?.SelectedItem as Choice)?.Id;
        foreach (var (key, box) in streams)
            ((FrameworkElement)box.Parent).Visibility = (key == "mixed" ? mode == "mixed" : mode == "split")
                ? Visibility.Visible : Visibility.Collapsed;
    }

    private void Apply(object sender, RoutedEventArgs e)
    {
        foreach (var (key, control) in controls)
        {
            Parameters[key] = control switch
            {
                CheckBox box => JsonValue.Create(box.IsChecked == true),
                ComboBox box => JsonValue.Create((box.SelectedItem as Choice)?.Id),
                TextBox box => JsonValue.Create(box.Text.Trim()),
                _ => null
            };
        }
        foreach (var (key, box) in streams)
            SelectedStreams[key] = (box.SelectedItem as Choice)?.Id;
        DialogResult = true;
    }
}

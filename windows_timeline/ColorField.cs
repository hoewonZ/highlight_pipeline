using System.Globalization;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;

namespace WindowsTimeline;

public sealed class ColorField : StackPanel
{
    public static readonly DependencyProperty ValueProperty = DependencyProperty.Register(nameof(Value), typeof(string),
        typeof(ColorField), new FrameworkPropertyMetadata("", FrameworkPropertyMetadataOptions.BindsTwoWayByDefault,
            (sender, _) =>
            {
                var field = (ColorField)sender;
                field.Sync();
                field.ValueChanged?.Invoke(field, new RoutedEventArgs());
            }));
    public static readonly DependencyProperty PaletteProperty = DependencyProperty.Register(nameof(Palette), typeof(string),
        typeof(ColorField), new PropertyMetadata("Text", (sender, args) =>
        {
            var field = (ColorField)sender;
            field.palette = args.NewValue switch { "Outline" => 1, "Player" => 2, _ => 0 };
            field.BuildSwatches();
        }));

    private static readonly string[][] Palettes =
    [
        ["#FFFFFF", "#FFD54F", "#FF595E", "#77CFFF"],
        ["#19120E", "#FFFFFF", "#26345D", "#7C2331"],
        ["#185FA5", "#D85A30", "#0F8068", "#8052B8"]
    ];

    private readonly WrapPanel swatches = new();
    private readonly List<Button> choices = [];
    private readonly TextBox field = new() { Width = 68, MaxLength = 7, VerticalContentAlignment = VerticalAlignment.Center };
    private readonly Border sample = new() { Width = 14, Height = 14, Margin = new Thickness(5, 0, 0, 0),
        BorderBrush = Brushes.SlateGray, BorderThickness = new Thickness(1), CornerRadius = new CornerRadius(2) };
    private bool syncing;
    private int palette;
    public bool AllowEmpty { get; set; }
    public bool IsValid => TryParse(field.Text, out _) || AllowEmpty && field.Text.Length == 0;
    public event RoutedEventHandler? ValueChanged;

    public string Value
    {
        get => (string)GetValue(ValueProperty);
        set => SetCurrentValue(ValueProperty, value);
    }

    public string Palette
    {
        get => (string)GetValue(PaletteProperty);
        set => SetValue(PaletteProperty, value);
    }

    public ColorField()
    {
        swatches.Children.Add(field);
        swatches.Children.Add(sample);
        Children.Add(swatches);
        field.ToolTip = "自定义颜色（#RRGGBB）";
        AutomationProperties.SetName(field, "自定义颜色");
        field.TextChanged += (_, _) =>
        {
            if (syncing)
                return;
            field.BorderBrush = IsValid ? Brushes.SlateGray : Brushes.Firebrick;
            string value = field.Text.ToUpperInvariant();
            if (IsValid && value != Value)
                SetCurrentValue(ValueProperty, value);
            else
                ValueChanged?.Invoke(this, new RoutedEventArgs());
        };
        field.LostKeyboardFocus += (_, _) =>
        {
            if (!IsValid)
            {
                Sync();
                ValueChanged?.Invoke(this, new RoutedEventArgs());
            }
        };
        BuildSwatches();
    }

    private void BuildSwatches()
    {
        foreach (var button in choices)
            swatches.Children.Remove(button);
        choices.Clear();
        var colors = Palettes[palette];
        for (int i = 0; i < colors.Length; ++i)
        {
            string hex = colors[i];
            TryParse(hex, out var color);
            var button = new Button
            {
                Tag = hex, Width = 23, Height = 23, MinHeight = 0, Padding = new Thickness(0),
                Margin = new Thickness(0, 0, 3, 0), BorderThickness = new Thickness(2), ToolTip = hex,
                Content = new Border { Width = 14, Height = 14, CornerRadius = new CornerRadius(2),
                    Background = new SolidColorBrush(color), BorderBrush = Brushes.SlateGray, BorderThickness = new Thickness(1) }
            };
            AutomationProperties.SetName(button, "选择颜色 " + hex);
            button.Click += (_, _) => field.Text = hex;
            choices.Add(button);
            swatches.Children.Insert(i, button);
        }
        Sync();
    }

    private void Sync()
    {
        syncing = true;
        field.Text = Value ?? "";
        field.BorderBrush = Brushes.SlateGray;
        sample.Background = TryParse(Value, out var color) ? new SolidColorBrush(color) : Brushes.Transparent;
        foreach (var button in choices)
            button.BorderBrush = string.Equals(Value, (string)button.Tag, StringComparison.OrdinalIgnoreCase)
                ? Brushes.DodgerBlue : Brushes.Transparent;
        syncing = false;
    }

    internal static bool TryParse(string? hex, out Color color)
    {
        color = default;
        if (hex is not { Length: 7 } || hex[0] != '#' ||
            !int.TryParse(hex.AsSpan(1), NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out int rgb))
            return false;
        color = Color.FromRgb((byte)(rgb >> 16), (byte)(rgb >> 8), (byte)rgb);
        return true;
    }

    internal static string Hex(Color color) => $"#{color.R:X2}{color.G:X2}{color.B:X2}";
}

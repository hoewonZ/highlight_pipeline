using System.Text.Json.Nodes;
using System.ComponentModel;
using System.Windows.Media;

namespace WindowsTimeline;

internal static class Fields
{
    public static string Str(this JsonNode? value, string key, string fallback = "") =>
        (value as JsonObject)?[key]?.ToString() ?? fallback;

    public static double Num(this JsonNode? value, string key, double fallback = 0)
    {
        if (value is not JsonObject obj || obj[key] is not JsonValue number)
            return fallback;
        if (number.TryGetValue<double>(out double parsed) && double.IsFinite(parsed))
            return parsed;
        if (number.TryGetValue<long>(out long integer))
            return integer;
        return number.TryGetValue<int>(out int small) ? small : fallback;
    }

    public static bool Flag(this JsonNode? value, string key) =>
        value is JsonObject obj && obj[key] is JsonValue flag && flag.TryGetValue<bool>(out bool enabled) && enabled;

    public static IEnumerable<JsonObject> Objects(this JsonNode? value, string key) =>
        value?[key] is JsonArray array ? array.OfType<JsonObject>() : [];

    public static JsonArray Array(this JsonObject value, string key)
    {
        if (value[key] is JsonArray array)
            return array;
        array = new JsonArray();
        value[key] = array;
        return array;
    }
}

internal sealed record TimelineView(string Key, string Name);
internal sealed record AudioChoice(string Key, string Label);
internal sealed record TrackCategory(string Kind, string Key)
{
    public string Label => Kind.Length == 0 ? "全部分类" : $"{TrackLabel(Kind)} · {CategoryLabel(Kind, Key)}";

    internal static string TrackLabel(string kind) => kind switch
    {
        "scenes" => "场景", "voice" => "对白", "zones" => "场景音", "events" => "事件", _ => "其他"
    };

    internal static string CategoryLabel(string kind, string key) => kind == "voice" ? TimelineRow.SpeakerLabel(key) : (kind, key) switch
    {
        ("scenes", "gameplay") => "玩法", ("scenes", "game_ui") => "界面", ("scenes", "non_game_ui") => "非游戏界面",
        ("scenes", "loading") => "加载", ("scenes", "cutscene") => "过场", ("scenes", "black") => "黑屏",
        ("scenes", "death") => "身死", ("scenes", "talking") => "讲话", ("scenes", "food") => "美食",
        ("scenes", "travel") => "旅行", ("scenes", "shopping") => "购物", ("scenes", "scenery") => "风景",
        ("scenes", "daily") => "日常", ("scenes", "social") => "社交",
        ("zones", "music") => "音乐", ("zones", "speech") => "语音", ("zones", "combat") => "战斗",
        ("zones", "ambience") => "环境", ("zones", "silence") => "静音", ("zones", "travel") => "赶路",
        ("events", "action") => "动作或互动", ("events", "change") => "状态或结果", ("events", "outcome") => "结果",
        ("events", "transition") => "状态切换", ("events", "conversation") => "对话",
        ("events", "exploration") => "探索", ("events", "narrative") => "叙事", ("events", "interface") => "界面",
        ("events", "combat") => "战斗", ("events", "other") => "其他",
        (_, "dialogue") => "对白", (_, "unknown" or "") => "未知", _ => $"其他分类（{key}）"
    };
}

internal sealed class TimelineRow(string id, string kind, string category, string label, JsonObject data,
    bool isPreview = false, string playerName = "", string playerColor = "", bool sourceCanAssign = true) : INotifyPropertyChanged
{
    public string Id { get; } = id;
    public string Kind { get; } = kind;
    public string Category { get; } = category;
    internal TrackCategory FilterCategory { get; } = new(kind, category);
    public string CategoryLabel => TrackCategory.CategoryLabel(Kind, Category);
    public string Label { get; } = label;
    public JsonObject Data { get; } = data;
    public bool IsPreview { get; } = isPreview;
    public string PlayerName { get; } = playerName;
    public string PlayerColor { get; } = playerColor;
    private static readonly string[] PlayerPalette = ["#185FA5", "#C0552B", "#6B3FA0", "#0F6E56", "#B8860B", "#9A3B8F", "#2E8B8B", "#A3484E"];
    private static readonly Dictionary<string, string> CategoryPalette = new()
    {
        ["gameplay"] = "#3B6D11", ["game_ui"] = "#185FA5", ["non_game_ui"] = "#854F0B",
        ["dialogue"] = "#0F6E56", ["loading"] = "#767670", ["cutscene"] = "#534AB7",
        ["black"] = "#5F5E5A", ["death"] = "#A32D2D", ["talking"] = "#185FA5",
        ["food"] = "#C0552B", ["travel"] = "#0F6E56", ["shopping"] = "#9A3B8F",
        ["scenery"] = "#3B6D11", ["daily"] = "#886300", ["social"] = "#534AB7",
        ["music"] = "#534AB7", ["speech"] = "#0F6E56", ["combat"] = "#993C1D",
        ["ambience"] = "#854F0B", ["silence"] = "#5F5E5A"
    };
    private SolidColorBrush? brush;
    private bool isCurrentDialogue;
    public event PropertyChangedEventHandler? PropertyChanged;
    public bool IsCurrentDialogue
    {
        get => isCurrentDialogue;
        set
        {
            if (isCurrentDialogue == value)
                return;
            isCurrentDialogue = value;
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(IsCurrentDialogue)));
        }
    }
    public double Start => Data.Num("start");
    public double End => Data.Num("end");
    public string StartText => Format(Start);
    public string EndText => Format(End);
    public bool IsDialogue => Kind == "voice";
    public bool CanPickPlayer => IsDialogue && (IsPreview ? Category.StartsWith("player", StringComparison.Ordinal) : sourceCanAssign);
    public bool IsGroupedSourceDialogue => IsDialogue && !IsPreview && IsVoiceGroup(Category);
    internal static bool IsVoiceGroup(string category) =>
        category.StartsWith("player", StringComparison.Ordinal) && int.TryParse(category.AsSpan(6), out int group) && group > 0;
    internal string AssignedPlayerName => Data.Str("player_name").Trim() is { Length: > 0 } name ? name : PlayerName.Trim();
    internal string AssignedPlayerId => Data.Str("player_id").Trim();
    public string PlayerCaption => AssignedPlayerName is { Length: > 0 } name ? name : "玩家";
    public static string SpeakerLabel(string category) => category switch
    {
        "player_unknown" => "未确定玩家",
        "player" => "玩家",
        "npc" => "NPC",
        "other" => "其他",
        _ when category.StartsWith("player", StringComparison.Ordinal) && int.TryParse(category.AsSpan(6), out int group) => $"声纹组 {group}",
        _ => category.Length == 0 ? "其他" : $"其他（{category}）"
    };
    public string DialogueRole => AssignedPlayerName is { Length: > 0 } name ? name : SpeakerLabel(Category);
    public bool HasSubtitleOverride => IsPreview && IsDialogue && Data[TimelineWindow.LineSubtitleKey] is JsonObject { Count: > 0 };
    public string TimelineLabel => IsDialogue ? $"{(HasSubtitleOverride ? "样式 · " : "")}{DialogueRole} · {Label}" : Label;
    public string DialogueTime => $"{StartText} – {EndText}";
    public string DialogueNotice => string.Join(" · ", new[]
    {
        HasSubtitleOverride ? "已设样式" : "",
        Data.Flag("text_pending") ? "文本待定" : "",
        Data["timing"].Str("status") == "review" && Data["timing_confirmation"] == null ? "时间待复核" : "",
        !IsPreview && Category.StartsWith("player", StringComparison.Ordinal) && Data["rms_dbfs"] != null
            ? $"{Data.Num("rms_dbfs"):0.0} dBFS" : ""
    }.Where(value => value.Length > 0));
    public bool Happy => Data.Str("emotion") == "happy";
    public bool Angry => Data.Str("emotion") == "angry";
    public bool Focused => Data.Str("emotion") == "focused";
    public bool Speechless => Data.Str("emotion") == "speechless";
    public double? Score => Data["scoring"] is JsonObject scoring
        ? scoring.Num("total", scoring.Num("final", -1)) : null;
    public string Details => Kind == "voice" ? string.Join(" · ",
        new[] { Data.Str("player_name", PlayerName), Data.Str("emotion"),
            Data.Flag("text_pending") ? "文字待确认" : "",
            Data["timing"].Str("status") == "review" && Data["timing_confirmation"] == null ? "时间待复核" : "",
            !IsPreview && Data["rms_dbfs"] != null ? $"{Data.Num("rms_dbfs"):0.0} dBFS" : "" }
            .Where(value => value.Length > 0)) :
        Score is >= 0 and double score ? $"{score:0.##} / 10" : "";

    public SolidColorBrush Brush => brush ??= CreateBrush();
    public Brush Ink => RelativeLuminance(Brush.Color) > .179 ? Brushes.Black : Brushes.White;

    private static double RelativeLuminance(Color color)
    {
        static double Linear(byte channel)
        {
            double value = channel / 255d;
            return value <= .04045 ? value / 12.92 : Math.Pow((value + .055) / 1.055, 2.4);
        }
        return .2126 * Linear(color.R) + .7152 * Linear(color.G) + .0722 * Linear(color.B);
    }

    private SolidColorBrush CreateBrush()
    {
        string color = "";
        if (IsDialogue)
        {
            color = Data.Str("player_color", PlayerColor);
            if (color.Length == 0)
                color = Category switch
                {
                    "npc" => "#0F6E56",
                    "player" => PlayerPalette[0],
                    _ when Category.StartsWith("player") && int.TryParse(Category.AsSpan(6), out int n) && n > 0 =>
                        PlayerPalette[(n - 1) % PlayerPalette.Length],
                    _ => "#75756F"
                };
        }
        if (color.Length == 0)
            color = Data.Str("color", CategoryPalette.GetValueOrDefault(Category, Kind == "events" ? "#936222" : "#767670"));
        if (!color.StartsWith('#') || color.Length != 7 ||
            !int.TryParse(color.AsSpan(1), System.Globalization.NumberStyles.HexNumber, null, out int rgb))
            rgb = 0x586479;
        var result = new SolidColorBrush(Color.FromRgb((byte)(rgb >> 16), (byte)(rgb >> 8), (byte)rgb));
        result.Freeze();
        return result;
    }

    public static string Format(double seconds) =>
        TimeSpan.FromMilliseconds(Math.Round(Math.Clamp(seconds, 0, 359999) * 1000)).ToString(@"hh\:mm\:ss\.fff");
}

internal sealed record PicturePart(double Start, double SourceEnd, double Offset)
{
    public double End => Offset + SourceEnd - Start;
}

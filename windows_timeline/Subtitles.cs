using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media.Imaging;

namespace WindowsTimeline;

public partial class TimelineWindow
{
    private sealed record SubtitleCue(double Start, double End, string Text, string Player, string Emotion, int Side);

    private SubtitleCue[] subtitleCues = [];
    private readonly Dictionary<(string Player, string Emotion), Task<BitmapSource?>> expressions = new();
    private readonly (string Player, string Emotion)[] requestedExpression = [("", ""), ("", "")];

    private void SetSubtitleCues(JsonObject? preview)
    {
        var clips = preview.Objects("clips").Where(c => c.Str("track") == "voice" &&
            c.Str("label").Length > 0 && !UnresolvedTiming(c)).ToArray();
        static string Speaker(JsonObject c) => c.Str("player_id") != "" ? "player:" + c.Str("player_id")
            : c.Str("sub") == "player" ? "unassigned:player" : "";
        var players = clips.Select(Speaker).Where(name => name != "").Distinct().Order(StringComparer.Ordinal)
            .Select((name, index) => (name, Side: index % 2)).ToDictionary(item => item.name, item => item.Side);
        subtitleCues = clips.Select(clip => new SubtitleCue(clip.Num("start"), clip.Num("end"), clip.Str("label"),
            clip.Str("player_name"), clip.Str("emotion", "playing"), players.GetValueOrDefault(Speaker(clip), -1)))
            .OrderBy(cue => cue.Start).ToArray();
        RenderSubtitles();
    }

    private void ChangeSubtitles(object sender, RoutedEventArgs e) => RenderSubtitles();

    private void ResizeOverlay(object sender, RoutedEventArgs e)
    {
        if (VideoOverlay == null || LeftExpression == null || RightExpression == null || Video == null)
            return;
        double width = VideoOverlay.ActualWidth, height = VideoOverlay.ActualHeight;
        if (Video.NaturalVideoWidth == 0 || Video.NaturalVideoHeight == 0 || width <= 0 || height <= 0)
            return;
        double scale = Math.Min(width / Video.NaturalVideoWidth, height / Video.NaturalVideoHeight);
        double pictureWidth = Video.NaturalVideoWidth * scale, pictureHeight = Video.NaturalVideoHeight * scale;
        double horizontal = (width - pictureWidth) / 2, vertical = (height - pictureHeight) / 2;
        var layout = globalPlayers["preview_expression_layout"];
        Place(LeftExpression, layout?["left"], true);
        Place(RightExpression, layout?["right"], false);
        SubtitleBackground.Margin = new Thickness(horizontal + 12, 0, horizontal + 12, Math.Max(vertical + 15, 57));

        void Place(Image image, JsonNode? position, bool left)
        {
            const double defaultScale = .4520792400441653;
            var scale = position?["scale"];
            double maxWidth = pictureWidth * scale.Num("x", defaultScale);
            double maxHeight = pictureHeight * scale.Num("y", defaultScale);
            if (image.Source is { Width: > 0, Height: > 0 } source)
            {
                double fit = Math.Min(maxWidth / source.Width, maxHeight / source.Height);
                maxWidth = source.Width * fit;
                maxHeight = source.Height * fit;
            }
            image.Width = maxWidth;
            image.Height = maxHeight;
            double side = horizontal + pictureWidth * (position?["edge_anchor"]).Num("margin_x", .125);
            double bottom = vertical + pictureHeight * (position?["edge_anchor"]).Num("margin_bottom", .025);
            image.Margin = left ? new Thickness(side, 0, 0, bottom) : new Thickness(0, 0, side, bottom);
        }
    }

    private void RenderSubtitles()
    {
        if (SubtitleBackground == null || Subtitles == null)
            return;
        double audioTime = cursor - (audioReady ? PlaybackOffset(cursor) : 0);
        var active = Subtitles.IsChecked == true && mediaReady
            ? subtitleCues.TakeWhile(cue => cue.Start <= audioTime).Where(cue => cue.End > audioTime).ToArray() : [];
        string text = string.Join("\n", active.Select(cue => cue.Text));
        if (SubtitleText.Text != text)
            SubtitleText.Text = text;
        SubtitleBackground.Visibility = text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
        SetExpression(0, LeftExpression, active.LastOrDefault(cue => cue.Side == 0));
        SetExpression(1, RightExpression, active.LastOrDefault(cue => cue.Side == 1));
    }

    private void ResetExpressions()
    {
        subtitleCues = [];
        expressions.Clear();
        requestedExpression[0] = requestedExpression[1] = ("", "");
        LeftExpression.Source = RightExpression.Source = null;
    }

    private async void SetExpression(int side, Image image, SubtitleCue? cue)
    {
        var key = (Player: cue?.Player ?? "", Emotion: cue?.Emotion ?? "");
        if (requestedExpression[side] == key)
            return;
        requestedExpression[side] = key;
        image.Source = null;
        if (key.Player == "" || session is not { } active)
            return;
        if (!expressions.TryGetValue(key, out var pending))
        {
            if (expressions.Count >= 32)
                expressions.Clear();
            expressions[key] = pending = ReadExpression(active, key);
        }
        var source = await pending;
        if (session == active && requestedExpression[side] == key)
        {
            image.Source = source;
            ResizeOverlay(this, new RoutedEventArgs());
        }
    }

    private async Task<BitmapSource?> ReadExpression(ProjectSession active, (string Player, string Emotion) key)
    {
        try
        {
            string route = "player-expression?player=" + Uri.EscapeDataString(key.Player) +
                "&emotion=" + Uri.EscapeDataString(key.Emotion) +
                "&profile=" + Uri.EscapeDataString(globalPlayers.Str("profile_slot"));
            using var stream = new MemoryStream(await active.ReadMedia(route).ConfigureAwait(false));
            var bitmap = new BitmapImage();
            bitmap.BeginInit();
            bitmap.CacheOption = BitmapCacheOption.OnLoad;
            bitmap.DecodePixelWidth = 430;
            bitmap.StreamSource = stream;
            bitmap.EndInit();
            bitmap.Freeze();
            return bitmap;
        }
        catch (Exception ex) when (ex is IOException or System.Net.Http.HttpRequestException or FormatException or
                                   NotSupportedException or ObjectDisposedException or OperationCanceledException)
        {
            return null;
        }
    }
}

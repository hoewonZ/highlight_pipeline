using System.IO;
using System.Text.Json.Nodes;
using System.Windows;

namespace WindowsTimeline;

public partial class TimelineWindow
{
    private async void OpenDraftExport(object sender, RoutedEventArgs e)
    {
        if (busy)
            return;
        if (result == null || videoPath == null || !File.Exists(videoPath) || !previews.Objects("tracks").Any())
        {
            MessageBox.Show(this, "请打开包含视频和至少一条预览轨的项目。", "导出剪映草稿",
                MessageBoxButton.OK, MessageBoxImage.Information);
            return;
        }
        busy = true;
        try
        {
            if (playing)
                Pause();
            Status.Text = "正在读取剪映导出设置…";
            var snapshot = (JsonObject)previews.DeepClone();
            var video = Path.GetFullPath(videoPath);
            snapshot["video"] = video;
            var workspace = Path.GetDirectoryName(result)!;
            var speechSnapshot = (JsonObject)Speech.DeepClone();
            string activeTrack = ViewKey;
            double playhead = cursor;
            await System.Windows.Threading.Dispatcher.Yield(System.Windows.Threading.DispatcherPriority.Background);
            var request = new JsonObject { ["action"] = "info", ["workspace"] = workspace, ["video"] = video };
            var settings = await DraftExportBackend.Request(root, python, request);
            var dialog = new DraftExportWindow(root, python, workspace, video, snapshot,
                speechSnapshot, settings, activeTrack, playhead) { Owner = this };
            Status.Text = "剪映导出设置已就绪";
            dialog.ShowDialog();
        }
        catch (Exception error)
        {
            Status.Text = "无法打开剪映导出设置";
            MessageBox.Show(this, error.Message, "导出剪映草稿", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
        finally { busy = false; }
    }
}

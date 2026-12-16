using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Threading;

namespace WindowsTimeline;

public partial class TimelineWindow
{
    private void StorePreviewSelection(IEnumerable<TimelineRow> changed)
    {
        var edits = changed.Distinct().Where(row => row.IsPreview)
            .Select(row => (row, selected: Rows.SelectedItems.Contains(row)))
            .ToArray();
        if (edits.Length == 0 || CurrentPreview is not { } track)
            return;
        foreach (var (row, selected) in edits)
        {
            string key = PreviewSelectionKey(track.Str("id"), row.Id);
            if (selected)
                selectedPreviewClips.Add(key);
            else
                selectedPreviewClips.Remove(key);
        }
    }

    private static bool CanAssignPlayer(TimelineRow row) => row.CanPickPlayer;

    private void CaptureDialogueEdit(TimelineRow row)
    {
        if (row.IsPreview)
            CapturePreview();
        else
            Capture("voice");
    }

    private void ShowInlinePlayerMenu(object sender, RoutedEventArgs e)
    {
        if (busy || sender is not Button { DataContext: TimelineRow row } button)
            return;
        if (!CanAssignPlayer(row))
            return;
        var menu = new ContextMenu { PlacementTarget = button, Placement = PlacementMode.Bottom };
        if (row.IsGroupedSourceDialogue)
            AddFollowVoiceGroupOption(menu, row);
        foreach (var player in AvailablePlayers().Cast<JsonObject?>().Prepend(null))
        {
            var option = new MenuItem { Header = player.Str("name", "未分配"), IsCheckable = true,
                IsChecked = row.Data.Str("player_id") == player.Str("id") };
            option.Click += (_, _) =>
            {
                if (busy)
                    return;
                CaptureDialogueEdit(row);
                AssignDialoguePlayer(row, player);
                RefreshRows();
            };
            menu.Items.Add(option);
        }
        menu.IsOpen = true;
    }

    private void AssignDialoguePlayer(TimelineRow row, JsonObject? player)
    {
        if (!row.IsPreview)
            RegisterPlayer(player);
        if (row.IsGroupedSourceDialogue)
            row.Data["player_override_id"] = player?["id"]?.DeepClone();
        SetPlayer(row.Data, player, row.IsPreview);
    }

    private void AddFollowVoiceGroupOption(ItemsControl menu, TimelineRow row)
    {
        AddContext(menu, "跟随声纹组", () =>
        {
            if (busy || !row.Data.ContainsKey("player_override_id"))
                return;
            CaptureDialogueEdit(row);
            row.Data.Remove("player_override_id");
            row.Data["player_id"] = EffectiveGroupPlayer(row.Data)?.DeepClone();
            RefreshRows();
        }, check: !row.Data.ContainsKey("player_override_id"));
    }

    private void MarkInlineEmotion(object sender, RoutedEventArgs e)
    {
        if (sender is ToggleButton { DataContext: TimelineRow row, Tag: string emotion })
            SetDialogueEmotion(row, emotion);
    }

    private void SetDialogueEmotion(TimelineRow row, string emotion)
    {
        if (busy)
            return;
        CaptureDialogueEdit(row);
        string? selected = row.Data.Str("emotion") == emotion
            ? !row.IsPreview && Speech["player_voice"].Num("count") > 0 ? "playing" : null
            : emotion;
        row.Data["emotion"] = selected;
        RefreshRows();
    }

    private void BeginDialogueCellEdit(object sender, DataGridBeginningEditEventArgs e) =>
        e.Cancel = busy || e.Column != DialogueTextColumn || e.Row.Item is not TimelineRow { IsPreview: true, IsDialogue: true };

    private void FocusDialogueEditor(object sender, RoutedEventArgs e)
    {
        if (sender is TextBox editor)
            editor.Focus();
    }

    private void EndDialogueCellEdit(object sender, DataGridCellEditEndingEventArgs e)
    {
        if (e.EditAction != DataGridEditAction.Commit || e.Column != DialogueTextColumn ||
            e.Row.Item is not TimelineRow row || e.EditingElement is not ContentPresenter presenter ||
            presenter.ContentTemplate?.FindName("InlineTextEditor", presenter) is not TextBox box)
            return;
        string text = box.Text.Trim();
        if (text.Length is 0 or > 10000)
        {
            Status.Text = "对白文字不能为空且不能超过 10000 字";
            e.Cancel = true;
            return;
        }
        if (StorePreviewDialogueText(row, text))
            Dispatcher.BeginInvoke(DispatcherPriority.Background, new Action(RefreshRows));
    }

    private bool StorePreviewDialogueText(TimelineRow row, string text)
    {
        if (text.Length is 0 or > 10000)
            throw new InvalidOperationException("对白文字不能为空且不能超过 10000 字");
        if (text == row.Data.Str("label"))
            return false;
        CapturePreview();
        row.Data["label"] = text;
        return true;
    }
}

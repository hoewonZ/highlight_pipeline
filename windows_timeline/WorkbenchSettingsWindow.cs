using Microsoft.Win32;
using System.Collections.ObjectModel;
using System.Diagnostics;
using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Data;

namespace WindowsTimeline;

internal sealed class WorkbenchSettingsWindow : Window
{
    private readonly string root;
    private readonly string settingsPath;
    private readonly TabControl tabs = new();
    private readonly TextBlock status = new() { TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 6, 0, 6) };
    private readonly Dictionary<string, Control> inputs = new();
    private readonly Dictionary<string, Control> draftInputs = new();
    private JsonObject original = new();
    private JsonObject originalDraft = new();
    private JsonObject profiles = new();
    private string defaultProfile = "";
    private bool running;

    public WorkbenchSettingsWindow(string root)
    {
        this.root = root;
        settingsPath = WorkbenchStorage.SettingsPath(root);
        Title = "高光流水线 · 设置";
        Width = 860;
        Height = 650;
        MinWidth = 640;
        MinHeight = 440;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        Closing += (_, args) => args.Cancel = running;
        var frame = new DockPanel { Margin = new Thickness(12) };
        var footer = new DockPanel { Margin = new Thickness(0, 8, 0, 0) };
        var actions = new StackPanel { Orientation = Orientation.Horizontal };
        actions.Children.Add(Button("应用", () => Run(() => Save(false))));
        actions.Children.Add(Button("确定", () => Run(() => Save(true))));
        actions.Children.Add(Button("取消", Close));
        DockPanel.SetDock(actions, Dock.Right);
        footer.Children.Add(actions);
        footer.Children.Add(status);
        DockPanel.SetDock(footer, Dock.Bottom);
        frame.Children.Add(footer);
        frame.Children.Add(tabs);
        Content = frame;
        original = WorkbenchStorage.ReadObject(settingsPath);
        Populate(original, null);
        Loaded += (_, _) => Run(Reload);
    }

    private void Run(Func<Task> action)
    {
        if (!running)
            RunCore(action);
    }

    private async void RunCore(Func<Task> action)
    {
        running = true;
        IsEnabled = false;
        try { await action(); }
        catch (Exception error) { status.Text = error.Message; }
        finally { IsEnabled = true; running = false; }
    }

    private async Task<JsonObject> Request(string action, JsonObject? arguments = null)
    {
        var request = arguments ?? new JsonObject();
        request["action"] = "workbench-" + action;
        string selected = inputs.TryGetValue("py", out var input) ? Value(input).ToString().Trim() : "";
        string python = selected.Length == 0 ? BackendRuntime.Python(root) :
            selected.Contains('/') || selected.Contains('\\') ? WorkbenchWindow.ConfiguredPath(root, selected) : selected;
        JsonObject? result = null;
        await new PipelineBridge(root, python).Read(request, message =>
        {
            if (message.Str("kind") == "error")
                throw new InvalidOperationException(message.Str("value"));
            if (message.Str("kind") == "settings")
                result = message;
        }, configureMedia: false);
        return result ?? throw new IOException("未收到配置数据。");
    }

    private async Task Reload()
    {
        status.Text = "正在读取配置…";
        JsonObject data;
        try { data = await Request("read"); }
        catch (Exception error)
        {
            status.Text = "已载入本地设置。请检查 Python 路径后应用设置并重新读取。\n" + error.Message;
            return;
        }
        int selected = tabs.SelectedIndex;
        profiles = data["profiles"] as JsonObject ?? new();
        defaultProfile = data.Str("default_profile");
        original = (JsonObject)(data["values"] ?? throw new IOException("全局配置为空。")).DeepClone();
        originalDraft = (JsonObject)(data["draft"] ?? new JsonObject()).DeepClone();
        Populate(original, data["draft_fields"] as JsonArray);
        tabs.SelectedIndex = Math.Max(0, selected);
        status.Text = "";
    }

    private void Populate(JsonObject values, JsonArray? draftFields)
    {
        tabs.Items.Clear();
        inputs.Clear();
        draftInputs.Clear();
        var general = Page("通用");
        Field(general, values, "py", "Python 解释器", kind: "file");
        Field(general, values, "ffmpeg_dir", "FFmpeg 工具目录", kind: "directory");
        Field(general, values, "device", "模型运行设备", choices: ["cuda", "cpu"]);
        Flags(general, values, [("parallel", "并行运行阶段 1 与阶段 3")], defaultOn: ["parallel"]);
        general.Children.Add(Buttons(
            Button("检查环境", () => Run(() => Inspect("check"))),
            Button("一键安装运行环境…", () => Setup("Install")),
            Button("测试安装脚本", () => Setup("Test")),
            Button("重新读取设置", () => Run(Reload))));

        var paths = Page("目录与模型");
        foreach (var (key, label) in new (string, string)[]
        {
            ("workspace_root", "任务工作目录"), ("model_root", "模型根目录"), ("model_cache", "模型缓存目录"),
            ("vlm_model", "视觉分类"), ("asr_model", "Faster Whisper"), ("paraformer_model", "Paraformer"),
            ("fa_model", "fa-zh 对齐"), ("ast_model", "AST 场景音"), ("player_voice_model", "WavLM 声纹")
        })
            Field(paths, values, key, label, kind: "directory");
        Field(paths, values, "aec_library", "SpeexDSP 回声消除", kind: "file");
        Field(paths, values, "demucs_model", "Demucs 模型名");
        paths.Children.Add(new TextBlock { Text = "./ 开头的模型路径相对于模型根目录。", Margin = new Thickness(0, 7, 0, 7) });
        paths.Children.Add(Button("按本机生成默认配置", () => Run(() => Inspect("detect"))));

        var task = Page("任务配置");
        Field(task, values, "video_type", "视频类型", options: new() { ["game"] = "游戏", ["vlog"] = "Vlog" });
        Field(task, values, "reuse", "产物策略", options: new() { ["reuse"] = "校验设置并续跑", ["redo"] = "强制重跑" });
        Flags(task, values, [("p1", "阶段 1 场景检测"), ("p2", "阶段 2 画面分类"), ("p3", "阶段 3 音频分析"),
            ("mixed", "多轨视频也默认使用混合音轨")], defaultOn: ["p1", "p2", "p3"]);
        Fields(task, values, [("game_track", "游戏轨"), ("voice_track", "人声轨"), ("source_track", "混音源轨")]);

        var scene = Page("阶段 1");
        Fields(scene, values, [("scene_sample_fps", "采样频率（帧/秒）"), ("scene_min_sec", "最短场景（秒）"),
            ("scene_max_sec", "最长区间（秒，0 关闭）"), ("scene_thumbnail_workers", "截图提取线程数"),
            ("death_sat", "死亡检测红色饱和度下限"), ("death_glyph_threshold", "字形阈值")]);
        Field(scene, values, "scene_image_count", "每场景图片数", choices: ["1", "2", "4"]);
        Flags(scene, values, [("scene_adapt_sampling", "随采样频率适配阈值和窗口"), ("scene_black_enabled", "补充分割持续黑屏"),
            ("death", "启用死亡检测"), ("death_glyph", "CPU 字形检测"), ("death_gpu", "将疑似场景交给阶段 2 确认")],
            defaultOn: ["scene_adapt_sampling", "scene_black_enabled", "death_glyph"]);

        var vision = Page("阶段 2");
        Fields(vision, values, [("vlm_batch", "推理批大小"), ("vlm_tokens", "最大输出长度"),
            ("scene_dedup_threshold", "图片相似度阈值"), ("scene_dedup_workers", "去重线程数")]);
        Flags(vision, values, [("vlm_4bit", "4-bit 量化"), ("scene_dedup_enabled", "启用相似图片去重")],
            defaultOn: ["vlm_4bit", "scene_dedup_enabled"]);

        var audio = Page("阶段 3");
        Field(audio, values, "asr_backend", "识别方案", choices: ["whisper", "paraformer"]);
        Field(audio, values, "fa_device", "fa-zh 对齐设备", choices: ["cpu", "cuda"]);
        Fields(audio, values, [("asr_lang", "识别语言"), ("asr_beam", "搜索束宽"), ("asr_batch", "转写批大小"),
            ("fa_batch", "fa-zh 对齐批大小"), ("player_voice_count", "玩家人数")]);
        Flags(audio, values, [("aec_enabled", "消除麦克风里的游戏声（仅分轨）"), ("voice_sep", "使用 Demucs 提取干声"),
            ("player_voice_game", "游戏视频启用玩家声纹分类"), ("player_voice_vlog", "Vlog 启用玩家声纹分类")],
            defaultOn: ["aec_enabled", "voice_sep", "player_voice_game"]);

        Field(Page("额外参数"), values, "extra", "每行一条 --set 覆盖", kind: "multiline");
        if (draftFields != null)
        {
            var draft = Page("剪映草稿导出");
            Field(draft, originalDraft, "use_defaults", "导出时默认勾选「使用默认配置」", kind: "bool", target: draftInputs);
            foreach (var field in draftFields.OfType<JsonObject>().Where(item => item.Str("kind") != "object"))
            {
                var options = (field["choices"] as JsonObject)?.ToDictionary(item => item.Key, item => item.Value!.ToString());
                Field(draft, originalDraft, field.Str("key"), field.Str("label"), kind: field.Str("kind"),
                    options: options is { Count: > 0 } ? options : null, target: draftInputs);
            }
            BuildProfiles(Page("玩家配置"));
        }
    }

    private void BuildProfiles(StackPanel panel)
    {
        panel.Children.Clear();
        foreach (var (slot, profile) in profiles)
        {
            int count = (profile?["players"] as JsonArray)?.Count ?? 0;
            var row = Buttons(
                Button("编辑…", () => EditProfile(slot)),
                Button("设为默认", () => Run(async () =>
                {
                    await Request("default-profile", new JsonObject { ["slot"] = slot });
                    defaultProfile = slot;
                    BuildProfiles(panel);
                })));
            DockPanel.SetDock(row, Dock.Right);
            var line = new DockPanel { Margin = new Thickness(0, 2, 0, 2) };
            line.Children.Add(row);
            line.Children.Add(new TextBlock { Text = $"{slot}  {profile.Str("name")} · {count} 位玩家"
                + (slot == defaultProfile ? " · 默认" : ""), VerticalAlignment = VerticalAlignment.Center });
            panel.Children.Add(line);
        }
    }

    private void EditProfile(string slot)
    {
        if (profiles[slot] is not JsonObject profile)
            return;
        var editor = new PlayerProfileWindow(profile) { Owner = this };
        if (editor.ShowDialog() != true)
            return;
        Run(async () =>
        {
            var updated = editor.Profile();
            await Request("save-profile", new JsonObject { ["slot"] = slot, ["profile"] = updated.DeepClone(),
                ["expected"] = profile.DeepClone() });
            var data = await Request("read");
            profiles = data["profiles"] as JsonObject ?? new();
            defaultProfile = data.Str("default_profile");
            if (tabs.Items[^1] is TabItem { Content: ScrollViewer { Content: StackPanel panel } })
                BuildProfiles(panel);
        });
    }

    private async Task Inspect(string action)
    {
        status.Text = "正在检查运行环境…";
        var result = await Request(action, new JsonObject { ["values"] = Current() });
        if (result["values"] is JsonObject detected)
            foreach (var (key, value) in detected)
                if (inputs.TryGetValue(key, out var control))
                    SetValue(control, value);
        MessageBox.Show(this, result.Str("summary"), Title, MessageBoxButton.OK, MessageBoxImage.Information);
        status.Text = action == "detect" ? "点击「应用」或「确定」保存检测到的设置。" : "";
    }

    private void Setup(string mode) => Run(async () =>
    {
        if (mode == "Install" && MessageBox.Show(this, "将安装缺少的 Python、依赖和所选阶段的模型。是否继续？",
            Title, MessageBoxButton.YesNo, MessageBoxImage.Question) != MessageBoxResult.Yes)
            return;
        status.Text = "正在运行环境安装脚本…";
        var start = BackendRuntime.StartInfo(root, "powershell.exe", configureMedia: false);
        foreach (string arg in new[] { "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File",
            Path.Combine(root, "scripts", "Setup-Video-Environment.ps1"), "-Mode", mode, "-ReadOptions" })
            start.ArgumentList.Add(arg);
        using var process = Process.Start(start) ?? throw new IOException("无法启动环境安装脚本。");
        var output = process.StandardOutput.ReadToEndAsync();
        var errors = process.StandardError.ReadToEndAsync();
        var options = WorkbenchStorage.ReadObject(settingsPath);
        foreach (var (key, value) in Changes(inputs))
            options[key] = value?.DeepClone();
        await process.StandardInput.WriteLineAsync(options.ToJsonString());
        process.StandardInput.Close();
        await process.WaitForExitAsync();
        ShowOutput((await output) + (await errors));
        status.Text = process.ExitCode == 0 ? "脚本执行完成。" : $"脚本执行失败（{process.ExitCode}）。";
        if (process.ExitCode == 0 && mode == "Install")
        {
            var saved = WorkbenchStorage.ReadObject(settingsPath);
            foreach (var (key, value) in saved)
                if (inputs.TryGetValue(key, out var control) && !JsonNode.DeepEquals(original[key], value))
                {
                    SetValue(control, value);
                    control.Tag = Value(control);
                    original[key] = value?.DeepClone();
                }
        }
    });

    private void ShowOutput(string output)
    {
        new Window { Owner = this, Title = "运行环境", Width = 720, Height = 460,
            WindowStartupLocation = WindowStartupLocation.CenterOwner,
            Content = new TextBox { Text = output, IsReadOnly = true, TextWrapping = TextWrapping.Wrap,
                VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Margin = new Thickness(12) } }.ShowDialog();
    }

    private JsonObject Current()
    {
        var values = new JsonObject();
        foreach (var (key, control) in inputs)
            values[key] = Value(control);
        return values;
    }

    private async Task Save(bool close)
    {
        var draft = Changes(draftInputs);
        var changes = Changes(inputs);
        if (draft.Count > 0)
        {
            await Request("save-draft", new JsonObject { ["values"] = draft.DeepClone() });
            foreach (var (key, value) in draft)
            {
                originalDraft[key] = value?.DeepClone();
                draftInputs[key].Tag = Value(draftInputs[key]);
            }
        }
        if (changes.Count > 0)
        {
            var saved = WorkbenchStorage.ReadObject(settingsPath);
            if (changes.ContainsKey("model_root") && !saved.ContainsKey("model_root"))
                foreach (string key in new[] { "vlm_model", "asr_model", "paraformer_model", "fa_model", "ast_model",
                    "player_voice_model", "aec_library" })
                    if (!changes.ContainsKey(key) && original[key] is { } value)
                        saved[key] = value.DeepClone();
            foreach (var (key, value) in changes)
                saved[key] = value?.DeepClone();
            WorkbenchStorage.Write(settingsPath, saved);
            foreach (var (key, value) in changes)
            {
                original[key] = value?.DeepClone();
                inputs[key].Tag = Value(inputs[key]);
            }
        }
        status.Text = "设置已保存。";
        if (close)
            _ = Dispatcher.InvokeAsync(Close);
    }

    private static JsonObject Changes(Dictionary<string, Control> controls)
    {
        var changes = new JsonObject();
        foreach (var (key, control) in controls)
        {
            var value = Value(control);
            var before = control.Tag as JsonNode;
            if (!JsonNode.DeepEquals(value, before))
                changes[key] = value;
        }
        return changes;
    }

    private static JsonNode Value(Control control) => control switch
    {
        CheckBox check => JsonValue.Create(check.IsChecked == true)!,
        ComboBox choice => JsonValue.Create(choice.SelectedValue as string ?? "")!,
        TextBox box => JsonValue.Create(box.Text.Trim())!,
        _ => throw new ArgumentException("未知的设置控件。")
    };

    private static void SetValue(Control control, JsonNode? value)
    {
        string text = value?.ToString() ?? "";
        switch (control)
        {
            case CheckBox check: check.IsChecked = text is "true" or "True" or "1" or "yes" or "on"; break;
            case ComboBox choice:
                if (choice.ItemsSource is Dictionary<string, string> choices && !choices.ContainsKey(text))
                {
                    choices.Add(text, text);
                    choice.Items.Refresh();
                }
                choice.SelectedValue = text;
                break;
            case TextBox box: box.Text = text; break;
        }
    }

    private StackPanel Page(string title)
    {
        var panel = new StackPanel { Margin = new Thickness(16, 12, 16, 16) };
        tabs.Items.Add(new TabItem { Header = title, Content = new ScrollViewer { Content = panel,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto } });
        return panel;
    }

    private void Fields(StackPanel panel, JsonObject values, (string Key, string Label)[] fields)
    {
        foreach (var (key, label) in fields)
            Field(panel, values, key, label);
    }

    private void Flags(StackPanel panel, JsonObject values, (string Key, string Label)[] fields, string[] defaultOn)
    {
        foreach (var (key, label) in fields)
            Field(panel, values, key, label, kind: "bool", defaultOn: defaultOn.Contains(key));
    }

    private void Field(StackPanel panel, JsonObject values, string key, string label, string kind = "text",
        string[]? choices = null, Dictionary<string, string>? options = null, bool defaultOn = false,
        Dictionary<string, Control>? target = null)
    {
        Control control;
        if (kind == "bool")
            control = new CheckBox { Content = label, VerticalAlignment = VerticalAlignment.Center };
        else if (options != null || choices != null)
        {
            var items = options ?? choices!.ToDictionary(item => item, item => item);
            string current = values[key]?.ToString() ?? items.Keys.First();
            items.TryAdd(current, current);
            control = new ComboBox { ItemsSource = items, DisplayMemberPath = "Value", SelectedValuePath = "Key" };
        }
        else
            control = new TextBox { AcceptsReturn = kind == "multiline", MinHeight = kind == "multiline" ? 170 : 25,
                VerticalScrollBarVisibility = kind == "multiline" ? ScrollBarVisibility.Auto : ScrollBarVisibility.Hidden };
        SetValue(control, values[key] ?? (kind == "bool" ? JsonValue.Create(defaultOn)
            : control is ComboBox combo ? JsonValue.Create(((KeyValuePair<string, string>)combo.Items[0]).Key) : null));
        control.Tag = Value(control);
        (target ?? inputs)[key] = control;

        var row = new DockPanel { Margin = new Thickness(0, 4, 0, 4) };
        if (kind != "bool")
        {
            var caption = new Label { Content = label, Width = 200, Target = control };
            DockPanel.SetDock(caption, Dock.Left);
            row.Children.Add(caption);
        }
        if ((kind is "directory" or "file") && control is TextBox path)
        {
            var browse = Button("浏览…", () => Browse(path, kind == "directory"));
            DockPanel.SetDock(browse, Dock.Right);
            row.Children.Add(browse);
        }
        row.Children.Add(control);
        panel.Children.Add(row);
    }

    private void Browse(TextBox path, bool folder)
    {
        if (folder)
        {
            var picker = new OpenFolderDialog { Title = "选择目录" };
            if (picker.ShowDialog(this) == true)
                path.Text = picker.FolderName;
        }
        else
        {
            var picker = new OpenFileDialog { CheckFileExists = true };
            if (picker.ShowDialog(this) == true)
                path.Text = picker.FileName;
        }
    }

    internal static Button Button(string name, Action action)
    {
        var button = new Button { Content = name, MinWidth = 68, Padding = new Thickness(9, 4, 9, 4),
            Margin = new Thickness(4, 2, 0, 2) };
        button.Click += (_, _) => action();
        return button;
    }

    internal static StackPanel Buttons(params Button[] buttons)
    {
        var panel = new StackPanel { Orientation = Orientation.Horizontal };
        foreach (var button in buttons)
            panel.Children.Add(button);
        return panel;
    }
}

internal sealed class PlayerProfileWindow : Window
{
    private readonly TextBox name;
    private readonly TextBox expressions;
    private readonly ObservableCollection<Player> players = [];
    private readonly DataGrid roster;

    public PlayerProfileWindow(JsonObject profile)
    {
        Title = "编辑玩家配置";
        Width = 770;
        Height = 410;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        name = new TextBox { Text = profile.Str("name"), MaxLength = 60 };
        expressions = new TextBox { Text = profile.Str("expression_directory") };
        foreach (var item in profile.Objects("players"))
            players.Add(new Player { Name = item.Str("name"), Color = item.Str("color"),
                Expressions = item.Str("expression_directory"), Companion = item.Str("companion_expression_directory") });

        roster = new DataGrid { ItemsSource = players, AutoGenerateColumns = false, CanUserAddRows = false };
        foreach (var (label, property) in new[] { ("名称", nameof(Player.Name)),
            ("表情目录", nameof(Player.Expressions)), ("陪伴表情目录", nameof(Player.Companion)) })
            roster.Columns.Add(new DataGridTextColumn { Header = label, Binding = new Binding(property),
                Width = new DataGridLength(property is nameof(Player.Expressions) or nameof(Player.Companion) ? 2 : 1, DataGridLengthUnitType.Star) });
        var picker = new FrameworkElementFactory(typeof(ColorField));
        picker.SetValue(ColorField.PaletteProperty, "Player");
        picker.SetBinding(ColorField.ValueProperty, new Binding(nameof(Player.Color)) { Mode = BindingMode.TwoWay });
        roster.Columns.Insert(1, new DataGridTemplateColumn
        {
            Header = "颜色", Width = 205, CellTemplate = new DataTemplate { VisualTree = picker }
        });

        var layout = new DockPanel { Margin = new Thickness(14) };
        var fields = new StackPanel();
        fields.Children.Add(new Label { Content = "配置名称", Target = name });
        fields.Children.Add(name);
        fields.Children.Add(new Label { Content = "共用表情目录", Target = expressions });
        var directory = new DockPanel();
        var browse = WorkbenchSettingsWindow.Button("浏览…", () =>
        {
            var picker = new OpenFolderDialog { Title = "选择共用表情目录" };
            if (picker.ShowDialog(this) == true)
                expressions.Text = picker.FolderName;
        });
        DockPanel.SetDock(browse, Dock.Right);
        directory.Children.Add(browse);
        directory.Children.Add(expressions);
        fields.Children.Add(directory);
        DockPanel.SetDock(fields, Dock.Top);
        layout.Children.Add(fields);

        var actions = WorkbenchSettingsWindow.Buttons(
            WorkbenchSettingsWindow.Button("添加玩家", () => players.Add(new Player())),
            WorkbenchSettingsWindow.Button("移除玩家", () => { if (roster.SelectedItem is Player player) players.Remove(player); }),
            WorkbenchSettingsWindow.Button("保存", () =>
            {
                if (roster.CommitEdit(DataGridEditingUnit.Cell, true) && roster.CommitEdit(DataGridEditingUnit.Row, true))
                    DialogResult = true;
            }),
            WorkbenchSettingsWindow.Button("取消", Close));
        DockPanel.SetDock(actions, Dock.Bottom);
        layout.Children.Add(actions);
        layout.Children.Add(roster);
        Content = layout;
    }

    public JsonObject Profile()
    {
        var rows = new JsonArray();
        foreach (var player in players)
            rows.Add(new JsonObject { ["name"] = player.Name, ["color"] = player.Color,
                ["expression_directory"] = player.Expressions, ["companion_expression_directory"] = player.Companion });
        return new JsonObject { ["name"] = name.Text, ["expression_directory"] = expressions.Text, ["players"] = rows };
    }

    public sealed class Player
    {
        public string Name { get; set; } = "";
        public string Color { get; set; } = "#185fa5";
        public string Expressions { get; set; } = "";
        public string Companion { get; set; } = "";
    }
}

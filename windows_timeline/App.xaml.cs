using System.IO;
using System.Windows;

namespace WindowsTimeline;

public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        var options = new Dictionary<string, string>();
        for (int i = 0; i + 1 < e.Args.Length; i += 2)
            options[e.Args[i]] = e.Args[i + 1];

        string root = Path.GetFullPath(options.GetValueOrDefault("--root")
            ?? Ancestors(AppContext.BaseDirectory).Concat(Ancestors(Environment.CurrentDirectory))
                .FirstOrDefault(path => File.Exists(Path.Combine(path, "pipeline", "preview.py")))
            ?? Environment.CurrentDirectory);
        bool openHome = options.TryGetValue("--home", out var home)
            ? home == "1"
            : !options.ContainsKey("--dir") && !options.ContainsKey("--video");
        if (openHome)
        {
            new WorkbenchWindow(root).Show();
            return;
        }
        int? TrackIndex(string option) => int.TryParse(options.GetValueOrDefault(option), out int index) && index >= 0 ? index : null;
        new TimelineWindow(root, BackendRuntime.Python(root, options.GetValueOrDefault("--python")),
            options.GetValueOrDefault("--dir"), options.GetValueOrDefault("--video"),
            TrackIndex("--game-track"), TrackIndex("--voice-track"),
            fromWorkbench: options.GetValueOrDefault("--workbench") == "1").Show();
    }

    private static IEnumerable<string> Ancestors(string path)
    {
        for (var directory = new DirectoryInfo(path); directory != null; directory = directory.Parent)
            yield return directory.FullName;
    }
}

using AnimeStudio;
using System.Globalization;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.Loader;
using System.Text;

namespace GameArkive.Bridge;

internal static class GameResolver
{
    public static Game Resolve(string? gameTypeName)
    {
        if (!string.IsNullOrWhiteSpace(gameTypeName) &&
            Enum.TryParse<GameType>(gameTypeName.Trim(), ignoreCase: true, out var parsed))
        {
            return GameManager.GetGame(parsed);
        }
        return GameManager.GetGame(GameType.Normal);
    }
}

internal sealed class QuietErrorLogger : ILogger
{
    private readonly List<string> _recentErrors = new();
    private readonly object _lock = new();

    public void ResetRecent()
    {
        lock (_lock) _recentErrors.Clear();
    }

    public string GetRecentSummary()
    {
        lock (_lock)
        {
            return _recentErrors.Count == 0 ? "" : string.Join(" | ", _recentErrors.TakeLast(3));
        }
    }

    public void Log(LoggerEvent loggerEvent, string message)
    {
        if (loggerEvent == LoggerEvent.Error)
        {
            Console.Error.WriteLine($"[Error] {message}");
            lock (_lock)
            {
                if (_recentErrors.Count >= 16) _recentErrors.RemoveAt(0);
                var firstLine = (message ?? "").Split(['\r', '\n'], StringSplitOptions.RemoveEmptyEntries).FirstOrDefault() ?? "";
                if (!string.IsNullOrWhiteSpace(firstLine))
                    _recentErrors.Add(firstLine.Length > 220 ? firstLine[..220] : firstLine);
            }
        }
    }
}

internal static class Program
{
    public static int Main(string[] args)
    {
        Console.OutputEncoding = Encoding.UTF8;
        Console.InputEncoding = Encoding.UTF8;
        CultureInfo.CurrentCulture = CultureInfo.InvariantCulture;
        AssemblyLoadContext.Default.Resolving += (context, name) =>
        {
            var path = Path.Combine(AppContext.BaseDirectory, new AssemblyName(name.FullName).Name + ".dll");
            return File.Exists(path) ? context.LoadFromAssemblyPath(path) : null;
        };
        NativeLibrary.SetDllImportResolver(typeof(AssetsManager).Assembly, (libraryName, _, _) =>
        {
            var fileName = libraryName.EndsWith(".dll", StringComparison.OrdinalIgnoreCase)
                ? libraryName
                : libraryName + ".dll";
            var candidate = Path.Combine(AppContext.BaseDirectory, fileName);
            return File.Exists(candidate) && NativeLibrary.TryLoad(candidate, out var handle) ? handle : IntPtr.Zero;
        });

        try
        {
            if (args.Length >= 1 && args[0] == "games")
            {
                Console.WriteLine(System.Text.Json.JsonSerializer.Serialize(Enum.GetNames<GameType>()));
                return 0;
            }
            if (args.Length >= 5 && args[0] == "index")
            {
                Scanner.BuildIndex(args);
                return 0;
            }
            if (args.Length >= 3 && args[0] == "serve")
            {
                var gameType = args.Length >= 4 ? args[3] : "Normal";
                ServeEngine.RunServeLoop(args[1], args[2], gameType);
                return 0;
            }
            throw new ArgumentException(
                "用法：Bridge index <gameRoot> <fileList> <outDir> <specJson> [oldMap] [removeList] | Bridge serve <gameRoot> <mapBin> [gameType]");
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine(ex);
            Console.Error.WriteLine(ex.Message);
            return 1;
        }
    }
}

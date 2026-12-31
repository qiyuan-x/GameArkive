using AnimeStudio;
using System.Globalization;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.Loader;
using System.Text;
using System.Text.Json;

namespace GameArkive.Bridge;

internal static class GameResolver
{
    internal static readonly GameType[] Profiles = [
        GameType.Normal, GameType.ZZZ, GameType.SR, GameType.GI, GameType.BH3, GameType.TOT,
        GameType.ArknightsEndfield, GameType.LoveAndDeepspace, GameType.PGR_GLB_KR,
        GameType.PGR_CN_JP_TW, GameType.RewindingCadence, GameType.AzurPromiliaCBT2
    ];

    public static Game Resolve(string? gameTypeName)
    {
        var name = gameTypeName?.Trim();
        if (!Enum.TryParse<GameType>(name, true, out var parsed) || !Profiles.Contains(parsed) ||
            !string.Equals(parsed.ToString(), name, StringComparison.OrdinalIgnoreCase))
            throw new ArgumentException($"PROFILE_MISMATCH: 未声明的游戏类型 '{name}'。");

        var matches = GameManager.GetGames().Where(game => game.Type == parsed).ToArray();
        if (matches.Length != 1)
            throw new InvalidDataException($"PROFILE_MISMATCH: {parsed} 的登记数为 {matches.Length}，应为 1。");
        return matches[0];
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
            Console.Error.WriteLine(Program.Stdio ? "[Error] READER_ERROR" : $"[Error] {message}");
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
    internal static bool Stdio { get; private set; }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetDefaultDllDirectories(DllImportSearchPath flags);

    public static int Main(string[] args)
    {
        // 进程可能切换工作目录；不从当前目录或 PATH 查找 DLL。
        if (!SetDefaultDllDirectories(DllImportSearchPath.ApplicationDirectory | DllImportSearchPath.System32))
            return 1;
        Console.OutputEncoding = new UTF8Encoding(false);
        Console.InputEncoding = new UTF8Encoding(false);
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
            // 原版 DLL 没有指向 ReaderIo 的引用。必须在首次触发 GameManager 之前拒绝。
            if (!typeof(AssetsManager).Assembly.GetReferencedAssemblies().Any(
                    name => name.Name == typeof(ReaderIo).Assembly.GetName().Name))
                throw new InvalidDataException("读取器未应用写入隔离策略，请重新构建。");
            if (args is ["--stdio"])
            {
                Stdio = true;
                var protocol = new ProtocolV2(Console.Out);
                Console.SetOut(Console.Error); // 上游的 Console.WriteLine 不得进入协议流。
                protocol.Run();
                return 0;
            }
            if (args.Length == 1 && args[0] is "games" or "selftest")
            {
                var profiles = GameResolver.Profiles.ToDictionary(p => p.ToString(),
                    p => (int)GameResolver.Resolve(p.ToString()).Type);
                if (args[0] == "games")
                {
                    Console.WriteLine(JsonSerializer.Serialize(profiles.Keys));
                    return 0;
                }
                Console.WriteLine(JsonSerializer.Serialize(new
                {
                    ok = true, profiles, bindings = CheckBindings()
                }));
                return 0;
            }
            if (args.Length >= 5 && args[0] == "index")
            {
                Scanner.BuildIndex(args);
                return 0;
            }
            if (args.Length >= 3 && args[0] == "serve")
            {
                var gameType = args.Length >= 4 ? args[3] : "";
                ServeEngine.RunServeLoop(args[1], args[2], gameType);
                return 0;
            }
            throw new ArgumentException(
                "用法：Bridge --stdio | games | selftest | index <gameRoot> <fileList> <outDir> <specJson> [oldMap] [removeList] | serve <gameRoot> <mapBin> <gameType>");
        }
        catch (Exception ex)
        {
            if (args.FirstOrDefault() == "selftest")
                Console.WriteLine(JsonSerializer.Serialize(new { ok = false, error = ex.GetBaseException().Message }));
            Console.Error.WriteLine(ex);
            Console.Error.WriteLine(ex.Message);
            return 1;
        }
    }

    internal static object CheckBindings()
    {
        CabMapLookup.ValidateBindings();
        SrAnimationReader.ValidateBindings();
        return new { CabMapLookup = true, SrAnimationReader = true };
    }
}

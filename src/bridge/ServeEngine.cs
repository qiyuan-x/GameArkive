using AnimeStudio;
using System.Globalization;
using System.Runtime.CompilerServices;
using System.Text.Json;

namespace GameArkive.Bridge;

/// <summary>
/// 常驻导出服务。ModelDependencies 负责依赖探测，导出使用新的 AssetsManager。
/// </summary>
internal static partial class ServeEngine
{
    private static QuietErrorLogger? _logger;

    [MethodImpl(MethodImplOptions.NoInlining)]
    public static void RunServeLoop(string gameRootArg, string mapBinArg, string gameTypeArg)
    {
        var gameRoot = Path.GetFullPath(gameRootArg);
        var mapBin = mapBinArg == "-" ? null : Path.GetFullPath(mapBinArg);
        _logger = new QuietErrorLogger();
        Logger.Default = _logger;
        Logger.Flags = LoggerEvent.Error;

        var defaultGame = GameResolver.Resolve(gameTypeArg);
        var cabIndex = new CabMapLookup(gameRoot, mapBin);

        Console.WriteLine("{\"ready\":true}");
        Console.Out.Flush();

        string? line;
        while ((line = Console.ReadLine()) != null)
        {
            if (string.IsNullOrWhiteSpace(line)) continue;
            _logger.ResetRecent();
            cabIndex.ResetDiagnostics();
            try
            {
                using var doc = JsonDocument.Parse(line);
                var root = doc.RootElement;
                var cmd = root.GetProperty("cmd").GetString();

                if (cmd == "quit")
                {
                    cabIndex.Clear();
                    Console.WriteLine("{\"ok\":true}");
                    Console.Out.Flush();
                    break;
                }
                if (cmd == "reload_map")
                {
                    var nextMap = root.GetProperty("map").GetString();
                    cabIndex.Load(string.IsNullOrEmpty(nextMap) || nextMap == "-" ? null : Path.GetFullPath(nextMap));
                    Console.WriteLine("{\"ok\":true}");
                    Console.Out.Flush();
                    continue;
                }

                var reqGame = root.TryGetProperty("game_type", out var gtEl)
                    ? GameResolver.Resolve(gtEl.ValueKind == JsonValueKind.String ? gtEl.GetString() : null)
                    : defaultGame;
                if (reqGame.Type != defaultGame.Type)
                    throw new InvalidDataException($"PROFILE_MISMATCH: 会话为 {defaultGame.Type}，请求为 {reqGame.Type}。");

                if (cmd == "export_fbx")
                {
                    var res = HandleExportFbx(root, gameRoot, reqGame, cabIndex);
                    Console.WriteLine(JsonSerializer.Serialize(res));
                    Console.Out.Flush();
                    continue;
                }
                if (cmd == "export_textures_only")
                {
                    var res = HandleExportTexturesOnly(root, gameRoot, reqGame, cabIndex);
                    Console.WriteLine(JsonSerializer.Serialize(res));
                    Console.Out.Flush();
                    continue;
                }
                if (cmd == "export_image")
                {
                    var res = HandleExportImage(root, gameRoot, reqGame, cabIndex);
                    Console.WriteLine(JsonSerializer.Serialize(res));
                    Console.Out.Flush();
                    continue;
                }

                Console.WriteLine(JsonSerializer.Serialize(new { ok = false, error = $"未知命令: {cmd}" }));
                Console.Out.Flush();
            }
            catch (Exception ex)
            {
                var report = new ExportReport(cabIndex, null);
                Console.WriteLine(JsonSerializer.Serialize(report.Failure(ex.Message)));
                Console.Out.Flush();
            }
        }
    }

    private static void EmitProgress(string stage, int pct)
    {
        Console.WriteLine(JsonSerializer.Serialize(new { progress = true, stage, pct }));
        Console.Out.Flush();
    }

    private static string WithLoggerHint(string baseMessage)
    {
        var hint = _logger?.GetRecentSummary();
        return string.IsNullOrWhiteSpace(hint) ? baseMessage : $"{baseMessage}（底层日志：{hint}）";
    }

    private static long ReadInt64(JsonElement value) => value.ValueKind == JsonValueKind.String
        ? long.Parse(value.GetString()!, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture)
        : value.GetInt64();

    private static long ReadOffset(JsonElement req, string prop = "offset") =>
        req.TryGetProperty(prop, out var value) ? ReadInt64(value) : -1L;

    private static string ReadOptionalString(JsonElement req, string prop)
    {
        return req.TryGetProperty(prop, out var el) && el.ValueKind == JsonValueKind.String
            ? (el.GetString() ?? "")
            : "";
    }
}

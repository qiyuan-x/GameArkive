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

    internal sealed class Session
    {
        public string Root { get; }
        private readonly Game _game;
        private readonly CabMapLookup _index;

        public Session(string source, string? catalog, string profile)
        {
            Root = Path.GetFullPath(source);
            _logger = new QuietErrorLogger();
            Logger.Default = _logger;
            Logger.Flags = LoggerEvent.Error;
            _game = GameResolver.Resolve(profile);
            _index = new CabMapLookup(Root, MapPath(catalog), _game.Type == GameType.SR);
        }

        private static string? MapPath(string? path) =>
            string.IsNullOrEmpty(path) || path == "-" ? null : Path.GetFullPath(path);

        public void Reload(string? path) => _index.Load(MapPath(path));
        public void Clear() => _index.Clear();

        public object Export(string op, JsonElement request, Action<string, int>? progress = null,
            HashSet<string>? files = null)
        {
            _logger!.ResetRecent();
            _index.ResetDiagnostics();
            foreach (string field in new[] { "profile", "game_type" })
                if (request.TryGetProperty(field, out _) &&
                    GameResolver.Resolve(ReadOptionalString(request, field)).Type != _game.Type)
                    throw new InvalidDataException($"PROFILE_MISMATCH: 请求与会话类型 {_game.Type} 不一致。");

            return op switch
            {
                "export_model" or "export_motion" => HandleExportFbx(request, Root, _game, _index,
                    progress ?? EmitProgress, files),
                "export_textures" => HandleExportTexturesOnly(request, Root, _game, _index),
                "export_image" => HandleExportImage(request, Root, _game, _index),
                _ => throw new ArgumentException($"未知命令: {op}")
            };
        }

        public object Failure(Exception ex) => new ExportReport(_index, null).Failure(ex.Message);
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    public static void RunServeLoop(string gameRootArg, string mapBinArg, string gameTypeArg)
    {
        var session = new Session(gameRootArg, mapBinArg, gameTypeArg);
        Console.WriteLine("{\"ready\":true}");
        Console.Out.Flush();

        string? line;
        while ((line = Console.ReadLine()) != null)
        {
            if (string.IsNullOrWhiteSpace(line)) continue;
            try
            {
                using var doc = JsonDocument.Parse(line);
                var root = doc.RootElement;
                var cmd = root.GetProperty("cmd").GetString();
                if (cmd == "quit")
                {
                    session.Clear();
                    Console.WriteLine("{\"ok\":true}");
                    Console.Out.Flush();
                    break;
                }
                object response;
                if (cmd == "reload_map")
                {
                    session.Reload(root.GetProperty("map").GetString());
                    response = new { ok = true };
                }
                else
                {
                    response = session.Export(cmd switch
                    {
                        "export_fbx" => "export_model",
                        "export_textures_only" => "export_textures",
                        _ => cmd ?? ""
                    }, root);
                }
                Console.WriteLine(JsonSerializer.Serialize(response));
            }
            catch (Exception ex)
            {
                Console.WriteLine(JsonSerializer.Serialize(session.Failure(ex)));
            }
            Console.Out.Flush();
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

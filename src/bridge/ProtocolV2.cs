using System.Buffers.Binary;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using static GameArkive.Bridge.ReaderIo;

namespace GameArkive.Bridge;

/// <summary>单进程串行 JSONL。扫描和常驻会话不共用上游的静态索引。</summary>
internal sealed class ProtocolV2(TextWriter output)
{
    private const int MaxFrame = 1 << 20;
    private readonly HashSet<string> _seen = [];
    private string _id = "";
    private bool _ready, _quit;
    private ServeEngine.Session? _reader;
    private string? _session;
    private long? _generation;

    private sealed class RequestError(string code, string message) : Exception(message)
    {
        public string Code => code;
    }

    public void Run()
    {
        using var input = new BufferedStream(Console.OpenStandardInput());
        var buffer = new byte[MaxFrame];
        while (!_quit)
        {
            int count = 0, next;
            while ((next = input.ReadByte()) >= 0 && next != '\n')
                if (count < buffer.Length) buffer[count++] = (byte)next;
            if (next < 0 && count == 0) break;

            _id = "";
            if (_reader == null) _generation = null;
            try
            {
                if (next < 0 || count == buffer.Length ||
                    JsonNode.Parse(buffer.AsSpan(0, count)) is not JsonObject request)
                    throw new ArgumentException();
                var id = Required(request, "id");
                if (id.Length > 1024) throw new ArgumentException();
                _id = id;
                if (!_seen.Add(_id)) throw new ArgumentException();
                Send(Dispatch(Required(request, "op"), request));
            }
            catch (Exception ex)
            {
                var (code, message) = ex switch
                {
                    RequestError e => (e.Code, e.Message),
                    _ when ex.Message.StartsWith("PROFILE_MISMATCH:") => ("PROFILE_MISMATCH", "读取配置与来源不匹配。"),
                    JsonException or ArgumentException or KeyNotFoundException or FormatException or OverflowException
                        => ("INVALID_REQUEST", "请求内容无效。"),
                    FileNotFoundException or DirectoryNotFoundException => ("STALE_SOURCE", "来源文件或索引已不存在。"),
                    IOException or InvalidDataException => ("SOURCE_INCOMPLETE", "无法读取完整的资源或索引。"),
                    _ => ("READER_ERROR", "读取器处理失败。")
                };
                Console.Error.WriteLine($"{code}: {ex.GetType().Name}");
                Send(new { ok = false, code, message, retryable = code is "BUSY" or "SOURCE_INCOMPLETE" });
            }
        }
        _reader?.Clear();
    }

    private void Send(object payload, bool progress = false)
    {
        var frame = payload as JsonObject ?? JsonSerializer.SerializeToNode(payload)!.AsObject();
        frame["id"] = _id;
        frame["type"] = progress ? "progress" : "result";
        if (!progress) frame["ok"] ??= true;
        if (_session != null) frame["session"] = _session;
        if (_generation != null) frame["generation"] = _generation.Value;
        var json = frame.ToJsonString();
        if (Encoding.UTF8.GetByteCount(json) + output.NewLine.Length > MaxFrame)
            throw new RequestError("READER_ERROR", "结果超过单帧上限。");
        output.WriteLine(json);
        output.Flush();
    }

    private static string Required(JsonObject request, string key) =>
        request[key] is JsonValue v && v.TryGetValue<string>(out var s) && !string.IsNullOrWhiteSpace(s)
            ? s : throw new ArgumentException(key);

    private static long Number(JsonObject request, string key) =>
        request[key] is JsonValue v && v.TryGetValue<long>(out var n) && n >= 0
            ? n : throw new ArgumentException(key);

    private object Dispatch(string op, JsonObject req)
    {
        if (op == "capabilities")
        {
            if (Number(req, "protocol_version") != 2)
                throw new RequestError("PROTOCOL_MISMATCH", "仅支持协议版本 2。");
            var capabilities = Capabilities();
            _ready = true;
            return capabilities;
        }
        if (!_ready) throw new RequestError("PROTOCOL_MISMATCH", "需先完成协议握手。");
        if (_reader == null)
        {
            switch (op)
            {
                case "selftest":
                    var fixtures = Path.GetFullPath("../fixtures", AppContext.BaseDirectory);
                    return ServeEngine.CheckFixtures(fixtures, OutputDirectory(req, fixtures));
                case "probe": return Probe(req);
                case "index":
                    _generation = Number(req, "generation");
                    return Index(req);
                case "serve":
                    _generation = Number(req, "generation");
                    _reader = new ServeEngine.Session(Source(req), (string?)req["catalog"], Required(req, "profile"));
                    _session = Guid.NewGuid().ToString("N");
                    return new { };
                default: throw new ArgumentException();
            }
        }
        if ((string?)req["session"] != _session || Number(req, "generation") != _generation)
            throw new RequestError("STALE_GENERATION", "会话或代次已失效。");
        switch (op)
        {
            case "quit":
                _quit = true;
                return new { };
            case "reload":
                long next = Number(req, "next_generation");
                if (next <= _generation) throw new RequestError("STALE_GENERATION", "新代次必须递增。");
                _reader.Reload((string?)req["catalog"]);
                _generation = next;
                return new { };
            case "export_image" or "export_model" or "export_motion" or "export_textures":
                return Export(_reader, op, req);
            default: throw new ArgumentException();
        }
    }

    // 各操作的首项为默认格式；export 仅汇总可交付格式。
    private static readonly Dictionary<string, string[]> SupportedFormats = new()
    {
        ["model"] = ["fbx"],
        ["motion"] = ["grm1", "fbx-animation"],
        ["image"] = ["png"],
        ["textures"] = ["png"],
        ["export"] = ["fbx", "fbx-animation", "png"]
    };

    private static object Capabilities() => new
    {
        protocol_version = 2, protocol_minor = 0, engine = "unity", kernel_id = "gamearkive.unity",
        kernel_version = typeof(Program).Assembly.GetName().Version!.ToString(3),
        upstream_version = "AnimeStudioUltimate-1.8.1",
        runtime = Environment.Version.ToString(),
        supported_formats = SupportedFormats,
        features = new[] { "index.delta", "textures.lazy", "motion.layers", "motion.morph" },
        reader_abi = new { locator = 1, index = 2, sidecar = "unity-cab-3", model = 4, motion = 1, texture = 1, material = 1 },
        profiles = GameResolver.Profiles.Select(p => GameResolver.Resolve(p.ToString()).Type.ToString()).ToArray(),
        bindings = Program.CheckBindings()
    };

    private static string Source(JsonObject req)
    {
        string path = Path.TrimEndingDirectorySeparator(Path.GetFullPath(Required(req, "source")));
        if (!Directory.Exists(path)) throw new DirectoryNotFoundException();
        RejectLinks(path);
        return path;
    }

    private static object Probe(JsonObject req)
    {
        var source = Source(req);
        var hint = req["profile_hint"] == null ? null : GameResolver.Resolve(Required(req, "profile_hint")).Type.ToString();
        var markers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
        {
            ["ZenlessZoneZero_Data"] = "ZZZ", ["StarRail_Data"] = "SR",
            ["GenshinImpact_Data"] = "GI", ["YuanShen_Data"] = "GI", ["BH3_Data"] = "BH3",
            ["TOT_Data"] = "TOT", ["ArknightsEndfield_Data"] = "ArknightsEndfield",
            ["LoveAndDeepspace_Data"] = "LoveAndDeepspace"
        };
        var found = markers.Where(p => p.Key.Equals(Path.GetFileName(source), StringComparison.OrdinalIgnoreCase)
            || Directory.Exists(Path.Combine(source, p.Key))).Select(p => p.Value).Distinct().ToArray();
        if (found.Length > 1) throw new RequestError("AMBIGUOUS_SOURCE", "目录中存在多个游戏标记。");
        if (found.Length == 1 && hint != null && hint != found[0])
            throw new RequestError("PROFILE_MISMATCH", "目录标记与指定配置不匹配。");

        var evidence = new List<string>();
        if (found.Length == 1 || File.Exists(Path.Combine(source, "UnityPlayer.dll"))) evidence.Add("install_marker");
        var options = new EnumerationOptions { RecurseSubdirectories = true, MaxRecursionDepth = 3,
            AttributesToSkip = FileAttributes.ReparsePoint };
        if (evidence.Count == 0 && Directory.EnumerateFiles(source, "*", options).Take(128).Any(HasUnityHeader))
            evidence.Add("container_header");
        string? profile = evidence.Count == 0 ? null : found.FirstOrDefault() ?? hint ?? "Normal";
        if (hint != null) evidence.Add("profile_hint");
        return new { engine = "unity", profile, confidence = profile == null ? "unknown" : "confirmed", evidence };
    }

    private static bool HasUnityHeader(string path)
    {
        try
        {
            using var stream = File.OpenRead(path);
            Span<byte> header = stackalloc byte[20];
            if (stream.ReadAtLeast(header, header.Length, throwOnEndOfStream: false) < header.Length) return false;
            if (header.StartsWith("UnityFS\0"u8) || header.StartsWith("UnityRaw\0"u8) ||
                header.StartsWith("UnityWeb\0"u8)) return true;
            return BinaryPrimitives.ReadUInt32BigEndian(header[8..]) is >= 5 and <= 21 &&
                   BinaryPrimitives.ReadUInt32BigEndian(header[4..]) == stream.Length;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { return false; }
    }

    private object Index(JsonObject req)
    {
        var source = Source(req);
        var outputDir = OutputDirectory(req, source);
        RejectLinks(Path.Combine(outputDir, "catalog.json"));
        RejectLinks(Path.Combine(outputDir, "Maps", "catalog.bin"));
        string previousDirectory = Directory.GetCurrentDirectory();
        try
        {
            var (candidate, total, failed) = Scanner.BuildIndex(
                ["index", source, Required(req, "selection"), outputDir, Required(req, "spec"),
                    (string?)req["previous"] ?? "-", (string?)req["removed"] ?? "-"],
                Required(req, "profile"), (stage, done, total, matched) => Send(new { stage, done, total, matched }, true));
            return new
            {
                status = failed.Length == 0 ? "ok" : failed.Length == total ? "failed" : "partial",
                candidate, failed_sources = failed,
                diagnostics = failed.Length == 0 ? [] : new[] { new { code = "SOURCE_INCOMPLETE", retryable = true } }
            };
        }
        finally { Directory.SetCurrentDirectory(previousDirectory); }
    }

    private static string OutputDirectory(JsonObject req, string source)
    {
        var dir = Path.TrimEndingDirectorySeparator(Path.GetFullPath(Required(req, "out")));
        RejectLinks(dir);
        var bin = new DirectoryInfo(AppContext.BaseDirectory);
        var kernelRoot = bin.Name.Equals("bin", StringComparison.OrdinalIgnoreCase) ? bin.Parent!.FullName : bin.FullName;
        static bool Contains(string root, string path)
        {
            var rel = Path.GetRelativePath(root, path);
            return !Path.IsPathRooted(rel) && rel != ".." && !rel.StartsWith(".." + Path.DirectorySeparatorChar);
        }
        // 附属文件也写在输出目录下，不能把来源或程序目录的父级当作工作区。
        foreach (string root in new[] { source, kernelRoot })
            if (Contains(root, dir) || Contains(dir, root))
                throw new ArgumentException("输出目录不能与来源或程序目录重叠。");
        return dir;
    }

    private static string ExportFormat(string op, JsonObject req)
    {
        var allowed = SupportedFormats[op["export_".Length..]];
        var format = req.ContainsKey("format") ? Required(req, "format") : allowed[0];
        if (!allowed.Contains(format)) throw new ArgumentException("format");

        // 旧导出器仍按这两个标志选择写入器，不能让它们覆盖 v2 的操作和格式。
        void SetFlag(string key, bool expected)
        {
            if (req.TryGetPropertyValue(key, out var value) &&
                (value is not JsonValue flag || !flag.TryGetValue<bool>(out var actual) || actual != expected))
                throw new ArgumentException(key);
            req[key] = expected;
        }
        SetFlag("anim_only", op == "export_motion");
        SetFlag("motion_only", format == "grm1");
        if (op == "export_motion") _ = Required(req, "clip_source");
        return format;
    }

    private static void CheckMainFormat(Stream stream, string format)
    {
        // 预览用 .part 等临时文件，校验写入器的文件头而不是扩展名。
        Span<byte> header = stackalloc byte[20];
        stream.ReadExactly(header);
        bool matches = format switch
        {
            "fbx" or "fbx-animation" => header.StartsWith("Kaydara FBX Binary  "u8),
            "grm1" => header.StartsWith("GRM1"u8),
            "png" => header.StartsWith(new byte[] { 137, 80, 78, 71, 13, 10, 26, 10 }),
            _ => false
        };
        if (!matches) throw new InvalidDataException("导出文件与声明格式不符。");
        stream.Position = 0;
    }

    private object Export(ServeEngine.Session reader, string op, JsonObject req)
    {
        var format = ExportFormat(op, req);
        var dir = OutputDirectory(req, reader.Root);
        var source = Required(req, op == "export_image" ? "source" : "model_source");
        if (!File.Exists(CabMapLookup.ResolvePath(reader.Root, source))) throw new FileNotFoundException();
        foreach (string key in new[] { "clip_source", "base_clip_source" })
            if ((string?)req[key] is { Length: > 0 } clip)
                CabMapLookup.ResolvePath(reader.Root, clip);
        foreach (string key in new[] { "aux_cabs", "extra_clips" })
            if (req[key] is JsonArray entries)
                foreach (var entry in entries)
                    CabMapLookup.ResolvePath(reader.Root, Required(entry!.AsObject(), "source"));
        var files = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        string? main = null;
        if (op == "export_textures") req["output_dir"] = dir;
        else
        {
            var destination = Path.GetFullPath(Required(req, "output"));
            if (!dir.Equals(Path.GetDirectoryName(destination), StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException("目标不在输出目录。");
            RejectLinks(destination);
            main = Path.GetFileName(destination);
            files.Add(main);
        }
        var data = reader.Export(op, JsonSerializer.SerializeToElement(req),
            (stage, pct) => Send(new { stage, pct }, true), files);
        var result = JsonSerializer.SerializeToNode(data)!.AsObject();
        if (!(bool)result["ok"]!)
        {
            bool missingRig = (string?)result["status"]?["binding"] is "no_tracks" or "missing_base_clip";
            result.Remove("error"); // 旧 error 可能含底层异常与绝对路径。
            result["code"] = missingRig ? "RIG_MISMATCH" : "READER_ERROR";
            result["message"] = missingRig ? "选定动作没有可用的骨骼轨道。" : "未生成可用的导出文件。";
            result["retryable"] = false;
            return result;
        }
        if (op == "export_textures")
        {
            // 写入失败时共享目录中可能还留有同名坏文件。
            foreach (var file in result["files"]!.AsArray())
                if (ServeEngine.IsValidPngFile(Path.Combine(dir, (string)file!))) files.Add((string)file!);
            result["files"] = JsonSerializer.SerializeToNode(files);
        }
        result["diagnostics"] ??= new JsonObject();
        result["status"] ??= "ok";
        result["artifact"] = JsonSerializer.SerializeToNode(new
        {
            format, main, files = files.Order(StringComparer.OrdinalIgnoreCase).Select(path =>
            {
                var full = Path.Combine(dir, path);
                RejectLinks(full);
                using var stream = File.OpenRead(full);
                if (path == main) CheckMainFormat(stream, format);
                return new { path, size = stream.Length, sha256 = Convert.ToHexStringLower(SHA256.HashData(stream)) };
            })
        });
        return result;
    }
}

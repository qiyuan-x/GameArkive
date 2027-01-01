using AnimeStudio;
using SkiaSharp;
using System.Collections.Concurrent;
using System.Text.Json;

namespace GameArkive.Bridge;

internal static partial class ServeEngine
{
    private static void DecodeTextures(ModelConverter sc, Dictionary<string, Texture2D> texturesToDecode,
        HashSet<string> usedTexNames, string targetDir, int degreeOfParallelism)
    {
        // 3) 多核并行解码 Texture2D -> PNG 字节，并回填真实字节到 scene.TextureList
        //    注意：Fbx.Exporter.Export 会把 scene.TextureList 中的 Data 写出到磁盘，绝不能塞空流覆盖文件！
        var encodedTextures = new ConcurrentDictionary<string, byte[]>(StringComparer.OrdinalIgnoreCase);

        if (texturesToDecode.Count > 0)
        {
            Parallel.ForEach(
                texturesToDecode,
                new ParallelOptions { MaxDegreeOfParallelism = degreeOfParallelism },
                kv =>
                {
                    var dst = Path.Combine(targetDir, kv.Key);
                    try
                    {
                        if (File.Exists(dst))
                        {
                            var existing = File.ReadAllBytes(dst);
                            if (IsValidPng(existing))
                            {
                                encodedTextures[kv.Key] = existing;
                                return;
                            }
                        }
                        using var image = kv.Value.ConvertToImage(true);
                        if (image == null) return;
                        using var data = image.Encode(SKEncodedImageFormat.Png, 100);
                        var bytes = data.ToArray();
                        if (IsValidPng(bytes))
                            encodedTextures[kv.Key] = bytes;
                    }
                    catch
                    {
                        // 单张异常贴图不阻塞整体导出
                    }
                });
        }

        foreach (var name in usedTexNames)
        {
            if (!encodedTextures.TryGetValue(name, out var bytes) || !IsValidPng(bytes)) continue;
            using var ms = new MemoryStream(bytes, writable: false);
            sc.TextureList.Add(new ImportedTexture(ms, name));
        }
    }

    /// <summary>
    /// 仅补全该模型缓存目录中缺失的通道贴图（法线/遮罩/光照/MatCap 等）：
    /// - 跳过磁盘上已存在且 PNG 头完整的文件（支持跨重启断点续传）；
    /// - 采用 .part -> 原子重命名落盘，中途退出不留半截坏文件；
    /// - 支持 low_priority 低核数并行，不抢占前台体验。
    /// </summary>
    private static object HandleExportTexturesOnly(JsonElement req, string gameRoot, Game game, CabMapLookup cabIndex)
    {
        var modelRel = req.GetProperty("model_source").GetString()!;
        var modelCab = ReadOptionalString(req, "model_cab");
        var modelPath = Path.GetFullPath(Path.Combine(gameRoot, modelRel));
        var modelId = ReadInt64(req.GetProperty("model_id"));
        var modelOffset = ReadOffset(req, "model_offset");
        var outDir = Path.GetFullPath(req.GetProperty("output_dir").GetString()!);
        var lowPriority = !req.TryGetProperty("low_priority", out var lp) || lp.GetBoolean();
        var maxDop = lowPriority
            ? Math.Clamp(Environment.ProcessorCount / 4, 1, 4)
            : Math.Max(2, Environment.ProcessorCount);

        var auxOffsets = ReadAuxOffsets(req, gameRoot, false, cabIndex);
        Directory.CreateDirectory(outDir);

        var plan = DiscoverModel(game, cabIndex, modelPath, modelId, modelOffset, auxOffsets, modelCab,
            skipExternalShaders: SkipShaderPrograms(game, req));
        var finalMgr = plan.Load(game, cabIndex);
        try
        {
            var model = Find<GameObject>(finalMgr, modelPath, modelId, modelCab)
                ?? throw new InvalidOperationException(WithLoggerHint("资源包中未找到选定模型。"));

            var report = new ExportReport(cabIndex, plan.Truncation(req));
            using var art = BindSrArt(model, game, cabIndex);
            using var dynamicMaterials = BindSrDynamic(model, game, cabIndex);
            report.ReadMaterials(model, req, game);
            var allTextures = report.Textures;

            int skipped = 0;
            int decoded = 0;
            int failed = 0;
            var missing = new List<KeyValuePair<string, Texture2D>>();
            foreach (var kv in allTextures)
            {
                var dst = Path.Combine(outDir, kv.Key);
                ReaderIo.RejectLinks(dst);
                if (IsValidPngFile(dst))
                    skipped++;
                else
                    missing.Add(kv);
            }

            if (missing.Count > 0)
            {
                Parallel.ForEach(
                    missing,
                    new ParallelOptions { MaxDegreeOfParallelism = maxDop },
                    kv =>
                    {
                        var dst = Path.Combine(outDir, kv.Key);
                        var tmp = dst + $".{Guid.NewGuid():N}.part";
                        try
                        {
                            using var image = kv.Value.ConvertToImage(true);
                            if (image == null)
                            {
                                Interlocked.Increment(ref failed);
                                return;
                            }
                            using var data = image.Encode(SKEncodedImageFormat.Png, 100);
                            var bytes = data.ToArray();
                            if (!IsValidPng(bytes))
                            {
                                Interlocked.Increment(ref failed);
                                return;
                            }
                            using (var stream = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write))
                                stream.Write(bytes);
                            File.Move(tmp, dst, overwrite: true);
                            Interlocked.Increment(ref decoded);
                        }
                        catch
                        {
                            try { if (File.Exists(tmp)) File.Delete(tmp); } catch { }
                            Interlocked.Increment(ref failed);
                        }
                    });
            }

            return new
            {
                ok = true,
                status = report.Status(skipped + decoded, true),
                diagnostics = report.Diagnostics(),
                materials = report.Materials,
                total = allTextures.Count,
                files = allTextures.Keys.Order(StringComparer.OrdinalIgnoreCase).ToArray(),
                decoded,
                skipped,
                failed,
            };
        }
        finally
        {
            finalMgr.Clear();
            AssetsHelper.ClearOffsets();
        }
    }

    private static bool IsValidPng(byte[]? bytes)
    {
        return bytes != null
            && bytes.Length > 64
            && bytes[0] == 0x89
            && bytes[1] == 0x50
            && bytes[2] == 0x4E
            && bytes[3] == 0x47;
    }

    internal static bool IsValidPngFile(string path)
    {
        try
        {
            var info = new FileInfo(path);
            if (!info.Exists || info.Length <= 64) return false;
            Span<byte> hdr = stackalloc byte[8];
            using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            int n = fs.Read(hdr);
            return n == 8
                && hdr[0] == 0x89
                && hdr[1] == 0x50
                && hdr[2] == 0x4E
                && hdr[3] == 0x47
                && hdr[4] == 0x0D
                && hdr[5] == 0x0A
                && hdr[6] == 0x1A
                && hdr[7] == 0x0A;
        }
        catch
        {
            return false;
        }
    }
}

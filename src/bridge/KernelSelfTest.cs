using AnimeStudio;
using System.Runtime.InteropServices;

namespace GameArkive.Bridge;

internal static partial class ServeEngine
{
    // 只在新进程的空工作目录运行；输入固定，宿主独立核对落盘结果。
    internal static object CheckFixtures(string source, string output)
    {
        if (!output.Equals(Directory.GetCurrentDirectory(), StringComparison.OrdinalIgnoreCase) ||
            Directory.EnumerateFileSystemEntries(output).Any())
            throw new ArgumentException("自检需要独立的空工作目录。");

        string[] native = [
            "AnimeStudio.ACL.DB.dll", "AnimeStudio.ACL.SR.dll", "AnimeStudio.ACL.ZZZ.dll",
            "AnimeStudio.FBXNative.dll", "AnimeStudio.Ooz.dll", "libSkiaSharp.dll",
            "Texture2DDecoderNative.dll", "x64/acl.dll", "vcruntime140.dll", "vcruntime140_1.dll"
        ];
        foreach (var name in native)
        {
            var lib = NativeLibrary.Load(Path.Combine(AppContext.BaseDirectory, name));
            NativeLibrary.Free(lib);
        }

        var file = Path.Combine(source, "ink.assets");
        var selection = Path.Combine(output, "selection.txt");
        File.WriteAllText(selection, file);
        Scanner.BuildIndex(["index", source, selection, output, Path.Combine(source, "spec.json")],
            "Normal", (_, _, _, _) => { });

        var lookup = new CabMapLookup(source, Path.Combine(output, "Maps", "catalog.bin"));
        try
        {
            lookup.Load(Path.Combine(source, "invalid.bin"));
            throw new InvalidOperationException("未拒绝错误 CABMap。");
        }
        catch (InvalidDataException) { }
        if (!lookup.TryResolveCab("ink.assets", out var locations) || locations.Single() != (file, 0L))
            throw new InvalidDataException("CABMap 往返失败。");

        var track = new ImportedAnimationKeyframedTrack { Path = "Test/Joint" };
        track.Translations.Add(new(0, Vector3.Zero));
        track.Translations.Add(new(0.5f, new Vector3(1, -2, 3)));
        var clip = new ImportedKeyframedAnimation { TrackList = [track] };
        WritePreviewMotion(Path.Combine(output, "sample.grm1"), clip);
        var profiles = GameResolver.Profiles.ToDictionary(p => p.ToString(),
            p => (int)GameResolver.Resolve(p.ToString()).Type);
        return new { profiles, native };
    }
}

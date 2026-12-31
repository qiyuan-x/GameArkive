using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;

namespace GameArkive.Bridge;

internal sealed class ScanSpecDto
{
    [JsonPropertyName("game_type")]
    public JsonElement GameType { get; set; }

    [JsonPropertyName("core_body_paths")]
    public string[] CoreBodyPaths { get; set; } = [];

    [JsonPropertyName("rules")]
    public List<ScanRuleDto> Rules { get; set; } = new();

    [JsonPropertyName("aux_mesh")]
    public AuxMeshSpecDto? AuxMesh { get; set; }
}

internal sealed class ScanRuleDto
{
    [JsonPropertyName("scope")]
    public string Scope { get; set; } = "default";

    [JsonPropertyName("types")]
    public List<string> Types { get; set; } = new();

    [JsonPropertyName("include")]
    public string? Include { get; set; }

    [JsonPropertyName("exclude")]
    public string? Exclude { get; set; }
}

internal sealed class AuxMeshSpecDto
{
    [JsonPropertyName("enabled")]
    public bool Enabled { get; set; }

    [JsonPropertyName("strip_prefixes")]
    public List<string> StripPrefixes { get; set; } = new();

    [JsonPropertyName("skip_lod_prefixes")]
    public List<string> SkipLodPrefixes { get; set; } = new();

    [JsonPropertyName("lod_pattern")]
    public string? LodPattern { get; set; }

    [JsonPropertyName("key_patterns")]
    public List<string> KeyPatterns { get; set; } = new();

    [JsonPropertyName("ignored_keys")]
    public List<string> IgnoredKeys { get; set; } = new();
}

internal sealed class CompiledRule
{
    public string Scope { get; }
    public HashSet<string> Types { get; }
    public Regex? Include { get; }
    public Regex? Exclude { get; }

    public CompiledRule(ScanRuleDto dto)
    {
        Scope = string.IsNullOrWhiteSpace(dto.Scope) ? "default" : dto.Scope.Trim();
        Types = new HashSet<string>(dto.Types ?? new List<string>(), StringComparer.OrdinalIgnoreCase);
        if (!string.IsNullOrWhiteSpace(dto.Include) && dto.Include.Trim() != "*")
            Include = new Regex(dto.Include, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.Compiled);
        if (!string.IsNullOrWhiteSpace(dto.Exclude))
            Exclude = new Regex(dto.Exclude, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.Compiled);
    }

    public bool Matches(string typeName, string assetName)
    {
        if (!Types.Contains(typeName)) return false;
        if (Include != null && !Include.IsMatch(assetName)) return false;
        if (Exclude != null && Exclude.IsMatch(assetName)) return false;
        return true;
    }
}

internal sealed class CompiledAuxMeshSpec
{
    public bool Enabled { get; }
    public string[] StripPrefixes { get; }
    public string[] SkipLodPrefixes { get; }
    public Regex? LodRegex { get; }
    public Regex[] KeyRegexes { get; }
    public HashSet<string> IgnoredKeys { get; }

    public CompiledAuxMeshSpec(AuxMeshSpecDto? dto)
    {
        if (dto == null || !dto.Enabled)
        {
            Enabled = false;
            StripPrefixes = Array.Empty<string>();
            SkipLodPrefixes = Array.Empty<string>();
            KeyRegexes = Array.Empty<Regex>();
            IgnoredKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            return;
        }
        Enabled = true;
        StripPrefixes = (dto.StripPrefixes ?? new()).Where(s => !string.IsNullOrEmpty(s)).ToArray();
        SkipLodPrefixes = (dto.SkipLodPrefixes ?? new()).Where(s => !string.IsNullOrEmpty(s)).ToArray();
        if (!string.IsNullOrWhiteSpace(dto.LodPattern))
            LodRegex = new Regex(dto.LodPattern, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.Compiled);
        KeyRegexes = (dto.KeyPatterns ?? new())
            .Where(s => !string.IsNullOrWhiteSpace(s))
            .Select(p => new Regex(p, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.Compiled))
            .ToArray();
        IgnoredKeys = new HashSet<string>(dto.IgnoredKeys ?? new(), StringComparer.OrdinalIgnoreCase);
    }

    public bool ShouldSkipLodMesh(string name)
    {
        if (LodRegex == null || SkipLodPrefixes.Length == 0) return false;
        foreach (var prefix in SkipLodPrefixes)
        {
            if (name.StartsWith(prefix, StringComparison.OrdinalIgnoreCase) && LodRegex.IsMatch(name))
                return true;
        }
        return false;
    }

    public bool IsLodName(string name) => LodRegex != null && LodRegex.IsMatch(name);

    public string? ExtractKey(string name)
    {
        var clean = name;
        foreach (var prefix in StripPrefixes)
        {
            if (clean.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
            {
                clean = clean[prefix.Length..];
                break;
            }
        }
        foreach (var rx in KeyRegexes)
        {
            var m = rx.Match(clean);
            if (!m.Success) continue;
            var value = m.Groups.Count > 1 && m.Groups[1].Success ? m.Groups[1].Value : m.Value;
            if (string.IsNullOrWhiteSpace(value)) continue;
            if (IgnoredKeys.Contains(value)) continue;
            return value.ToLowerInvariant();
        }
        return null;
    }
}

internal sealed class CompiledScanSpec
{
    public string GameType { get; }
    public string[] CoreBodyPaths { get; }
    public CompiledRule[] GameObjectRules { get; }
    public CompiledRule[] AnimationClipRules { get; }
    public CompiledRule[] ImageRules { get; }
    public CompiledAuxMeshSpec AuxMesh { get; }

    public bool WantGameObjects => GameObjectRules.Length > 0;
    public bool WantAnimationClips => AnimationClipRules.Length > 0;
    public bool WantImages => ImageRules.Length > 0;
    public bool WantAuxMesh => AuxMesh.Enabled && WantGameObjects;

    public CompiledScanSpec(ScanSpecDto dto)
    {
        GameType = dto.GameType.ValueKind == JsonValueKind.String ? dto.GameType.GetString()!.Trim() : "";
        CoreBodyPaths = dto.CoreBodyPaths;
        var compiled = (dto.Rules ?? new()).Select(r => new CompiledRule(r)).ToArray();
        GameObjectRules = compiled.Where(r => r.Types.Contains("GameObject")).ToArray();
        AnimationClipRules = compiled.Where(r => r.Types.Contains("AnimationClip")).ToArray();
        ImageRules = compiled.Where(r => r.Types.Contains("Texture2D") || r.Types.Contains("Sprite")).ToArray();
        AuxMesh = new CompiledAuxMeshSpec(dto.AuxMesh);
    }

    public static CompiledScanSpec LoadFromFile(string path)
    {
        var json = File.ReadAllText(path);
        var dto = JsonSerializer.Deserialize<ScanSpecDto>(json)
            ?? throw new InvalidDataException($"无法解析扫描规则文件：{path}");
        return new CompiledScanSpec(dto);
    }
}

internal readonly record struct ScannedEntry(
    string Name,
    string Source,
    long PathID,
    string Type,
    string Scope,
    string Cab,
    long Offset,
    int Comps,
    int Width = 0,
    int Height = 0,
    float Duration = -1f,
    int Tracks = -1,
    int CoreBones = -1,
    int Frames = -1,
    string? MeshStatus = null,
    string[]? MeshKeys = null);

internal readonly record struct AuxCabEntry(
    string Key,
    string Source,
    long Offset,
    string Cab,
    int Rank);

internal readonly record struct ScannedCab(
    string CabName,
    string RelPath,
    long Offset,
    List<string> Dependencies);

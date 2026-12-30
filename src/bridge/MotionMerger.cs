using AnimeStudio;

namespace GameArkive.Bridge;

internal static partial class ServeEngine
{
    private static AnimationClip[] PrepareMotionClips(AssetsManager curMgr, AnimationClip? curClip,
        AnimationClip? curBaseClip, List<AnimationClip> curExtraClips, long? baseClipId,
        HashSet<string> requiredBasePaths, ExportReport report)
    {
        if ((baseClipId.HasValue || requiredBasePaths.Count > 0) && curBaseClip == null)
        {
            report.Binding = "missing_base_clip";
            throw new InvalidDataException("未找到或无法读取必需的基础动作。");
        }
        var mergedInputs = new List<AnimationClip>();
        if (curClip != null)
        {
            mergedInputs.Add(curClip);
            if (curBaseClip != null) mergedInputs.Add(curBaseClip);
            mergedInputs.AddRange(curExtraClips);
        }
        var clipList = mergedInputs.ToArray();
        if (curMgr.Game.Type.IsSRGroup() && clipList.Any(c => !SrAnimationReader.EnsureAlignedSrAcl(c)))
        {
            report.AlignmentWarning = true;
            throw new InvalidDataException("动画数据未能按 16 字节对齐，已停止解码。");
        }
        report.ExpectedBones = clipList
            .SelectMany(c => c.m_ClipBindingConstant?.genericBindings ?? [])
            .Where(b => b.typeID == ClassIDType.Transform).Select(b => b.path).Distinct().Count();
        return clipList;
    }

    private static void MergeExtraAnimationTracks(ModelConverter sc, long? baseClipId, HashSet<string> requiredBasePaths)
    {
        // 合并前检查第二片自己的主骨轨，不能拿第一片或其他部件的装饰轨充数。
        if (baseClipId.HasValue && (sc.AnimationList.Count < 2 ||
            !sc.AnimationList[1].TrackList.Any(t => !string.IsNullOrEmpty(t.Path) &&
                (requiredBasePaths.Count == 0 || requiredBasePaths.Any(p =>
                    t.Path == p || t.Path.EndsWith("/" + p, StringComparison.Ordinal))) &&
                t.Translations.Count + t.Rotations.Count + t.EulerRotations.Count + t.Scalings.Count > 0)))
            throw new InvalidDataException("基础动作没有可用骨骼轨道。");
        if (sc.AnimationList.Count < 2) return;
        var primary = sc.AnimationList[0];
        // 同一脸部网格上有多个表情通道，不能按节点路径去重。
        var tracks = new Dictionary<(string Path, string? Channel), ImportedAnimationKeyframedTrack>();
        foreach (var tr in primary.TrackList)
        {
            if (!string.IsNullOrEmpty(tr.Path))
                tracks.TryAdd((tr.Path, tr.BlendShape?.ChannelName), tr);
        }
        for (int i = 1; i < sc.AnimationList.Count; i++)
        {
            foreach (var btr in sc.AnimationList[i].TrackList)
            {
                if (string.IsNullOrEmpty(btr.Path)) continue;
                var key = (btr.Path, btr.BlendShape?.ChannelName);
                if (!tracks.TryGetValue(key, out var existing))
                {
                    primary.TrackList.Add(btr);
                    tracks[key] = btr;
                }
                else
                {
                    if (existing.Translations.Count == 0 && btr.Translations.Count > 0)
                        existing.Translations.AddRange(btr.Translations);
                    if (existing.Rotations.Count == 0 && existing.EulerRotations.Count == 0)
                    {
                        existing.Rotations.AddRange(btr.Rotations);
                        existing.EulerRotations.AddRange(btr.EulerRotations);
                    }
                    if (existing.Scalings.Count == 0 && btr.Scalings.Count > 0)
                        existing.Scalings.AddRange(btr.Scalings);
                }
            }
        }
        sc.AnimationList.RemoveRange(1, sc.AnimationList.Count - 1);
    }

    private static int RecordMotionTracks(ModelConverter scene, AnimationClip? clip, ExportReport report)
    {
        var tracks = scene.AnimationList.Sum(a => a.TrackList.Count);
        report.Tracks = tracks;
        report.ConvertedBones = scene.AnimationList.SelectMany(a => a.TrackList)
            .Count(t => t.Rotations.Count + t.EulerRotations.Count + t.Translations.Count + t.Scalings.Count > 0);
        report.Binding = clip == null ? "static" :
            tracks == 0 || (report.ExpectedBones > 0 && report.ConvertedBones == 0) ? "no_tracks" : "ok";
        return tracks;
    }

    private static bool RebaseRootBone(ModelConverter scene, string boneName)
    {
        var suffix = "/" + boneName.TrimStart('/');
        var tracks = scene.AnimationList.SelectMany(a => a.TrackList)
            .Where(t => t.Path?.EndsWith(suffix, StringComparison.Ordinal) == true && t.Translations.Count > 0)
            .ToList();
        if (tracks.Count != 1) return false;
        var keys = tracks[0].Translations;
        var first = keys[0].value;
        if (Math.Abs(first.Y) < 20) return false;
        foreach (var key in keys)
        {
            var p = key.value;
            key.value = new Vector3(p.X, p.Y - first.Y + 1.05f, p.Z);
        }
        return true;
    }
}

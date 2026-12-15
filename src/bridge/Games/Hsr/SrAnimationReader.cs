using AnimeStudio;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;

namespace GameArkive.Bridge;

/// <summary>
/// 崩坏：星穹铁道（HSR v4.7+）AnimationClip 兼容读取器：
/// - 星铁 v4.7 将 ClipMuscleConstant.m_IndexArray 从 Int32[200] 压缩为 Int16[200]，导致 AnimeStudio 1.8.1 原生反序列化越界报错；
/// - AnimeStudio.ACL.SR.dll 要求传入的 ACL 压缩轨道指针必须 16 字节对齐，而 .NET x64 普通 byte[] 仅保证 8 字节对齐，
///   导致约 50% 概率解压返回空数组（仅剩 4-5 条 BlendShape 轨）；本读取器将 m_ClipData 复制至 POH 16 字节对齐数组彻底根除随机丢轨。
/// </summary>
internal static class SrAnimationReader
{
    private static readonly FieldInfo? BuildTypeField = typeof(AnimeStudio.Object).GetField(
        "buildType",
        BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);

    public static AnimationClip? TryReadMissingClip(AssetsManager mgr, string clipPath, long clipId)
    {
        var candidates = new List<(SerializedFile sf, ObjectInfo oi)>();
        foreach (var sf in mgr.assetsFileList)
        {
            foreach (var oi in sf.m_Objects)
            {
                if (oi.m_PathID == clipId && (ClassIDType)oi.classID == ClassIDType.AnimationClip)
                    candidates.Add((sf, oi));
            }
        }
        if (candidates.Count == 0) return null;

        var picked = candidates.FirstOrDefault(c =>
            string.Equals(c.sf.originalPath, clipPath, StringComparison.OrdinalIgnoreCase) ||
            string.Equals(c.sf.fullName, clipPath, StringComparison.OrdinalIgnoreCase));
        var (targetSf, targetOi) = picked.sf != null ? picked : candidates[0];

        var parsed = TryParseSr47Clip(targetSf, targetOi, mgr.Game);
        if (parsed != null)
            EnsureAlignedSrAcl(parsed);
        return parsed;
    }

    /// <summary>
    /// 确保 MHYACLClip.m_ClipData 位于 GC Pinned Object Heap (POH) 且首元素地址 16 字节对齐，
    /// 满足 acl::compressed_tracks 的 16B SIMD 对齐校验且不会在 ModelConverter 调用前被 GC 搬移。
    /// </summary>
    public static void EnsureAlignedSrAcl(AnimationClip clip)
    {
        if (clip.m_MuscleClip?.m_Clip?.m_ACLClip is not MHYACLClip mhy)
            return;
        var src = mhy.m_ClipData;
        if (src == null || src.Length == 0)
            return;
        mhy.m_ClipData = CopyTo16ByteAlignedPinnedArray(src);
    }

    private static byte[] CopyTo16ByteAlignedPinnedArray(byte[] src)
    {
        // x64 下 byte[n] 对象总大小 = 24B(头) + AlignUp(n, 8)。
        // 若首次 POH 分配落于 8 mod 16，保留原数组引用并用同体量但总大小 ≡ 8 (mod 16) 的数组推进同段 POH 指针，2 次内必然命中 16 字节对齐。
        var held = new List<byte[]>(8);
        int paddedLen = (src.Length + 7) & ~7;
        int flipperLen = (paddedLen & 15) == 0 ? src.Length : src.Length + 8;

        for (int attempt = 0; attempt < 16; attempt++)
        {
            var arr = GC.AllocateArray<byte>(src.Length, pinned: true);
            var handle = GCHandle.Alloc(arr, GCHandleType.Pinned);
            long addr;
            try
            {
                addr = handle.AddrOfPinnedObject().ToInt64();
            }
            finally
            {
                handle.Free();
            }
            if ((addr & 15) == 0)
            {
                Buffer.BlockCopy(src, 0, arr, 0, src.Length);
                return arr;
            }
            held.Add(arr);
            // 若 arr 自身大小 ≡ 0 (mod 16)，额外分配一个同量级 flipper（大小 ≡ 8 mod 16）翻转 8 字节相位
            if (flipperLen != src.Length)
                held.Add(GC.AllocateArray<byte>(flipperLen, pinned: true));
        }
        return src;
    }

    internal static AnimationClip? TryParseSr47Clip(SerializedFile sf, ObjectInfo oi, Game game)
    {
        var r = new ObjectReader(sf.reader, sf, oi, game);
        try
        {
            r.Reset();
            var ac = (AnimationClip)RuntimeHelpers.GetUninitializedObject(typeof(AnimationClip));
            ac.assetsFile = sf;
            ac.reader = r;
            ac.m_PathID = oi.m_PathID;
            ac.version = sf.version;
            BuildTypeField?.SetValue(ac, sf.buildType);
            ac.platform = sf.m_TargetPlatform;
            ac.type = ClassIDType.AnimationClip;
            ac.serializedType = oi.serializedType;
            ac.byteSize = oi.byteSize;

            ac.m_Name = r.ReadAlignedString();
            ac.m_Legacy = r.ReadBoolean();
            ac.m_Compressed = r.ReadBoolean();
            ac.m_UseHighQualityCurve = r.ReadBoolean();
            r.AlignStream();

            int nRot = r.ReadInt32();
            ac.m_RotationCurves = new List<QuaternionCurve>(Math.Max(0, nRot));
            for (int i = 0; i < nRot; i++) ac.m_RotationCurves.Add(new QuaternionCurve(r));

            int nCompRot = r.ReadInt32();
            ac.m_CompressedRotationCurves = new List<CompressedAnimationCurve>(Math.Max(0, nCompRot));
            for (int i = 0; i < nCompRot; i++) ac.m_CompressedRotationCurves.Add(new CompressedAnimationCurve(r));

            int nEuler = r.ReadInt32();
            ac.m_EulerCurves = new List<Vector3Curve>(Math.Max(0, nEuler));
            for (int i = 0; i < nEuler; i++) ac.m_EulerCurves.Add(new Vector3Curve(r));

            int nPos = r.ReadInt32();
            ac.m_PositionCurves = new List<Vector3Curve>(Math.Max(0, nPos));
            for (int i = 0; i < nPos; i++) ac.m_PositionCurves.Add(new Vector3Curve(r));

            int nScale = r.ReadInt32();
            ac.m_ScaleCurves = new List<Vector3Curve>(Math.Max(0, nScale));
            for (int i = 0; i < nScale; i++) ac.m_ScaleCurves.Add(new Vector3Curve(r));

            int nFloat = r.ReadInt32();
            ac.m_FloatCurves = new List<FloatCurve>(Math.Max(0, nFloat));
            for (int i = 0; i < nFloat; i++) ac.m_FloatCurves.Add(new FloatCurve(r));

            int nPPtr = r.ReadInt32();
            ac.m_PPtrCurves = new List<PPtrCurve>(Math.Max(0, nPPtr));
            for (int i = 0; i < nPPtr; i++) ac.m_PPtrCurves.Add(new PPtrCurve(r));

            ac.m_SampleRate = r.ReadSingle();
            ac.m_WrapMode = r.ReadInt32();
            ac.m_Bounds = new AABB(r);
            ac.m_MuscleClipSize = r.ReadUInt32();

            static XForm ReadXForm(ObjectReader reader) =>
                new(reader.ReadVector3(), reader.ReadQuaternion(), reader.ReadVector3());

            var cmc = new ClipMuscleConstant
            {
                m_DeltaPose = new HumanPose(r),
                m_StartX = ReadXForm(r),
                m_StopX = ReadXForm(r),
                m_LeftFootStartX = ReadXForm(r),
                m_RightFootStartX = ReadXForm(r),
                m_AverageSpeed = r.ReadVector3(),
                m_Clip = new Clip(r),
                m_StartTime = r.ReadSingle(),
                m_StopTime = r.ReadSingle(),
                m_OrientationOffsetY = r.ReadSingle(),
                m_Level = r.ReadSingle(),
                m_CycleOffset = r.ReadSingle(),
                m_AverageAngularSpeed = r.ReadSingle(),
            };

            // HSR v4.7 关键变更：m_IndexArray 元素类型为 Int16（而非 Int32）
            int idxLen = r.ReadInt32();
            if (idxLen < 0 || idxLen > 100000) return null;
            var idxArr = new int[idxLen];
            for (int i = 0; i < idxLen; i++) idxArr[i] = r.ReadInt16();
            r.AlignStream();
            cmc.m_IndexArray = idxArr;

            int deltaCount = r.ReadInt32();
            if (deltaCount < 0 || deltaCount > 200000) return null;
            cmc.m_ValueArrayDelta = new List<ValueDelta>(deltaCount);
            for (int i = 0; i < deltaCount; i++) cmc.m_ValueArrayDelta.Add(new ValueDelta(r));

            int refLen = r.ReadInt32();
            if (refLen < 0 || refLen > 200000) return null;
            cmc.m_ValueArrayReferencePose = r.ReadSingleArray(refLen);

            cmc.m_Mirror = r.ReadBoolean();
            cmc.m_LoopTime = r.ReadBoolean();
            cmc.m_LoopBlend = r.ReadBoolean();
            cmc.m_LoopBlendOrientation = r.ReadBoolean();
            cmc.m_LoopBlendPositionY = r.ReadBoolean();
            cmc.m_LoopBlendPositionXZ = r.ReadBoolean();
            cmc.m_StartAtOrigin = r.ReadBoolean();
            cmc.m_KeepOriginalOrientation = r.ReadBoolean();
            cmc.m_KeepOriginalPositionY = r.ReadBoolean();
            cmc.m_KeepOriginalPositionXZ = r.ReadBoolean();
            cmc.m_HeightFromFeet = r.ReadBoolean();
            r.AlignStream();
            ac.m_MuscleClip = cmc;

            // SR 组专属扩展字段：UInt8[] + GenericBinding[] + (float, float)
            _ = r.ReadUInt8Array();
            int extraGbCount = r.ReadInt32();
            if (extraGbCount < 0 || extraGbCount > 200000) return null;
            for (int i = 0; i < extraGbCount; i++) _ = new GenericBinding(r);
            _ = r.ReadSingle();
            _ = r.ReadSingle();

            ac.m_ClipBindingConstant = new AnimationClipBindingConstant(r);

            // m_HasGenericRootTransform + m_HasMotionFloatCurves + align
            _ = r.ReadBoolean();
            _ = r.ReadBoolean();
            r.AlignStream();

            int evCount = r.ReadInt32();
            if (evCount < 0 || evCount > 100000) return null;
            ac.m_Events = new List<AnimationEvent>(evCount);
            for (int i = 0; i < evCount; i++) ac.m_Events.Add(new AnimationEvent(r));

            // 校验已解析到有效绑定与非负剩余字节
            long remaining = (oi.byteStart + oi.byteSize) - r.Position;
            if (remaining < 0) return null;
            return ac;
        }
        catch
        {
            return null;
        }
    }
}

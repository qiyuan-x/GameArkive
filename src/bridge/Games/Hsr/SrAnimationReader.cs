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
    private static readonly FieldInfo BuildTypeField = AnimeStudioBindings.Field<BuildType>(
        typeof(AnimeStudio.Object), "buildType", BindingFlags.Instance);

    internal static void ValidateBindings()
    {
        var clip = (AnimationClip)RuntimeHelpers.GetUninitializedObject(typeof(AnimationClip));
        var buildType = new BuildType("f");
        BuildTypeField.SetValue(clip, buildType);
        if (!ReferenceEquals(BuildTypeField.GetValue(clip), buildType))
            throw new InvalidOperationException("AnimationClip.buildType 绑定无效。");
    }

    public static AnimationClip? TryReadMissingClip(AssetsManager mgr, string clipPath, long clipId, string? cab)
    {
        foreach (var sf in mgr.assetsFileList.Where(f => CabMapLookup.Matches(f, clipPath, cab)))
        {
            var info = sf.m_Objects.FirstOrDefault(o => o.m_PathID == clipId &&
                (ClassIDType)o.classID == ClassIDType.AnimationClip);
            if (info != null) return TryParseSr47Clip(sf, info, mgr.Game);
        }
        return null;
    }

    /// <summary>
    /// 确保 MHYACLClip.m_ClipData 位于 GC Pinned Object Heap (POH) 且首元素地址 16 字节对齐，
    /// 满足 acl::compressed_tracks 的 16B SIMD 对齐校验且不会在 ModelConverter 调用前被 GC 搬移。
    /// </summary>
    public static bool EnsureAlignedSrAcl(AnimationClip clip)
    {
        if (clip.m_MuscleClip?.m_Clip?.m_ACLClip is not MHYACLClip mhy ||
            mhy.m_ClipData is not { Length: > 0 } src) return true;

        // 小数组可能落入另一块 POH 空闲区。用同量级、对齐步长相差 8 字节的数组调整位置。
        for (int attempt = 0; attempt < 8; attempt++)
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
                mhy.m_ClipData = arr;
                return true;
            }
            if (((src.Length + 7) & 8) != 0)
                GC.KeepAlive(GC.AllocateArray<byte>(src.Length + 8, pinned: true));
        }
        return false;
    }

    // 保持绝对位置和原始对齐，限制第三方曲线/绑定构造器不能读到下一个对象。
    private sealed class ObjectSlice(Stream source, long start, long end) : Stream
    {
        public override bool CanRead => true;
        public override bool CanSeek => true;
        public override bool CanWrite => false;
        public override long Length => end;
        public override long Position
        {
            get => source.Position;
            set => source.Position = value >= start && value <= end ? value : throw new EndOfStreamException();
        }
        public override long Seek(long offset, SeekOrigin origin)
        {
            Position = checked((origin == SeekOrigin.Begin ? 0 : origin == SeekOrigin.Current ? Position : end) + offset);
            return Position;
        }
        public override int Read(Span<byte> buffer)
        {
            if (Position < start || buffer.Length > end - Position) throw new EndOfStreamException();
            return source.Read(buffer);
        }
        public override int Read(byte[] buffer, int offset, int count) => Read(buffer.AsSpan(offset, count));
        public override void Flush() { }
        public override void SetLength(long value) => throw new NotSupportedException();
        public override void Write(byte[] buffer, int offset, int count) => throw new NotSupportedException();
    }

    internal static AnimationClip? TryParseSr47Clip(SerializedFile sf, ObjectInfo oi, Game game)
    {
        try
        {
            if (oi.byteStart < 0 || oi.byteSize < 16 || oi.byteSize > int.MaxValue ||
                oi.byteStart > sf.reader.Length - oi.byteSize) return null;
            var slice = new ObjectSlice(sf.reader.BaseStream, oi.byteStart, oi.byteStart + oi.byteSize);
            var bounded = new EndianBinaryReader(slice, sf.reader.Endian, true);
            var r = new ObjectReader(bounded, sf, oi, game);
            r.Reset();
            int Count(int stride = 4, int limit = 200000)
            {
                int n = r.ReadInt32();
                if (n < 0 || n > limit || n > r.BytesLeft() / stride)
                    throw new InvalidDataException("动画数组越过对象边界。");
                return n;
            }
            var ac = (AnimationClip)RuntimeHelpers.GetUninitializedObject(typeof(AnimationClip));
            ac.assetsFile = sf;
            ac.reader = r;
            ac.m_PathID = oi.m_PathID;
            ac.version = sf.version;
            BuildTypeField.SetValue(ac, sf.buildType);
            ac.platform = sf.m_TargetPlatform;
            ac.type = ClassIDType.AnimationClip;
            ac.serializedType = oi.serializedType;
            ac.byteSize = oi.byteSize;

            ac.m_Name = System.Text.Encoding.UTF8.GetString(r.ReadBytes(Count(1, 4096)));
            r.AlignStream();
            ac.m_Legacy = r.ReadBoolean();
            ac.m_Compressed = r.ReadBoolean();
            ac.m_UseHighQualityCurve = r.ReadBoolean();
            r.AlignStream();

            int nRot = Count();
            ac.m_RotationCurves = new List<QuaternionCurve>(nRot);
            for (int i = 0; i < nRot; i++) ac.m_RotationCurves.Add(new QuaternionCurve(r));

            int nCompRot = Count();
            ac.m_CompressedRotationCurves = new List<CompressedAnimationCurve>(nCompRot);
            for (int i = 0; i < nCompRot; i++) ac.m_CompressedRotationCurves.Add(new CompressedAnimationCurve(r));

            int nEuler = Count();
            ac.m_EulerCurves = new List<Vector3Curve>(nEuler);
            for (int i = 0; i < nEuler; i++) ac.m_EulerCurves.Add(new Vector3Curve(r));

            int nPos = Count();
            ac.m_PositionCurves = new List<Vector3Curve>(nPos);
            for (int i = 0; i < nPos; i++) ac.m_PositionCurves.Add(new Vector3Curve(r));

            int nScale = Count();
            ac.m_ScaleCurves = new List<Vector3Curve>(nScale);
            for (int i = 0; i < nScale; i++) ac.m_ScaleCurves.Add(new Vector3Curve(r));

            int nFloat = Count();
            ac.m_FloatCurves = new List<FloatCurve>(nFloat);
            for (int i = 0; i < nFloat; i++) ac.m_FloatCurves.Add(new FloatCurve(r));

            int nPPtr = Count();
            ac.m_PPtrCurves = new List<PPtrCurve>(nPPtr);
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
            int idxLen = Count(2);
            var idxArr = new int[idxLen];
            for (int i = 0; i < idxLen; i++) idxArr[i] = r.ReadInt16();
            r.AlignStream();
            cmc.m_IndexArray = idxArr;

            int deltaCount = Count(8);
            cmc.m_ValueArrayDelta = new List<ValueDelta>(deltaCount);
            for (int i = 0; i < deltaCount; i++) cmc.m_ValueArrayDelta.Add(new ValueDelta(r));

            int refLen = Count(4);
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
            int extraBytes = Count(1, int.MaxValue);
            r.Position += extraBytes;
            int extraGbCount = Count(12);
            for (int i = 0; i < extraGbCount; i++) _ = new GenericBinding(r);
            _ = r.ReadSingle();
            _ = r.ReadSingle();

            _ = Count(12);
            r.Position -= 4;
            ac.m_ClipBindingConstant = new AnimationClipBindingConstant(r);

            // m_HasGenericRootTransform + m_HasMotionFloatCurves + align
            _ = r.ReadBoolean();
            _ = r.ReadBoolean();
            r.AlignStream();

            int evCount = Count(4);
            ac.m_Events = new List<AnimationEvent>(evCount);
            for (int i = 0; i < evCount; i++) ac.m_Events.Add(new AnimationEvent(r));

            // 校验已解析到有效绑定与非负剩余字节
            long remaining = (oi.byteStart + oi.byteSize) - r.Position;
            if (remaining < 0) return null;
            return ac;
        }
        catch (Exception ex) when (ex is not TypeInitializationException and not MemberAccessException)
        {
            return null;
        }
    }
}

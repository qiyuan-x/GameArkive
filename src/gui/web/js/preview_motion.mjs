import {
  AnimationClip, Euler, MathUtils, NumberKeyframeTrack, PropertyBinding,
  Quaternion, QuaternionKeyframeTrack, VectorKeyframeTrack,
} from 'three';

// 与 PreviewMotion.cs 对应。时间和值保留为原缓冲区视图，不再解析材质、网格或重建骨架。
export function decodeMotion(bytes, model) {
  const data = new DataView(bytes);
  if (data.getUint32(0) !== 0x47524d31) throw new Error('无法识别预览轨道版本。');
  const length = data.getUint32(4, true);
  const descriptors = JSON.parse(new TextDecoder().decode(new Uint8Array(bytes, 8, length)));
  let offset = 8 + Math.ceil(length / 4) * 4;
  function take(count) {
    const array = new Float32Array(bytes, offset, count);
    offset += count * 4;
    return array;
  }

  const tracks = [];
  const faces = new Map();
  for (const { node, kind, count, channel } of descriptors) {
    const name = PropertyBinding.sanitizeNodeName(node);
    const times = take(count);
    if (kind === 'morph') {
      const values = take(count);
      if (!faces.has(name)) faces.set(name, model.getObjectByName(name)?.morphTargetDictionary);
      const index = faces.get(name)?.[channel];
      if (!Number.isInteger(index)) continue;
      for (let i = 0; i < count; i++) values[i] = MathUtils.clamp(values[i] / 100, 0, 1);
      tracks.push(new NumberKeyframeTrack(`${name}.morphTargetInfluences[${index}]`, times, values));
    } else if (kind === 'position' || kind === 'scale') {
      tracks.push(new VectorKeyframeTrack(`${name}.${kind}`, times, take(count * 3)));
    } else if (kind === 'quaternion' || kind === 'euler') {
      let values;
      if (kind === 'quaternion') {
        values = take(count * 4);
      } else {
        const angles = take(count * 3);
        values = new Float32Array(count * 4);
        const q = new Quaternion(), e = new Euler();
        for (let i = 0; i < count; i++) {
          e.set(MathUtils.degToRad(angles[3 * i]), MathUtils.degToRad(angles[3 * i + 1]),
            MathUtils.degToRad(angles[3 * i + 2]), 'ZYX');
          q.setFromEuler(e).toArray(values, 4 * i);
        }
      }
      tracks.push(new QuaternionKeyframeTrack(`${name}.quaternion`, times, values));
    } else {
      throw new Error('无法识别的动作轨道。');
    }
  }
  if (offset !== bytes.byteLength || !tracks.length) throw new Error('动作轨道不完整。');
  return new AnimationClip('', -1, tracks);
}

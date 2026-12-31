import * as THREE from 'three';
import { FBXLoader } from 'three/addons/loaders/FBXLoader.js';
import { assetName, supports } from './formats.mjs';
import { rendererFor } from './games/renderers.mjs';
import { parseGlb, MAX_GLB_BYTES } from './glb_loader.mjs';
import { decodeMotion } from './preview_motion.mjs';
import { bindPreviewMeshes } from './skin_binding.mjs';
import {
  EMPTY_IMAGE, alignModelInStage, buildMeshCollections, collectMeshes, createSafeLoadingManager,
  isLodProxyMesh, releaseObject, waitModelTexturesReady,
} from './viewer_scene.js';

function requireFormat(formats, operation, format, url) {
  const extension = format === 'grm1' ? '.motion' : '.' + format;
  if (!supports(formats, operation, format) || !assetName(url).toLowerCase().endsWith(extension)) {
    throw new Error('预览格式与内核能力或产物不匹配。');
  }
}

async function readAsset(url, limit = Infinity) {
  const response = await fetch(url, { mode: 'same-origin', redirect: 'error', cache: 'no-store' });
  if (!response.ok || Number(response.headers.get('Content-Length')) > limit) {
    throw new Error('预览文件不可用或超出大小限制。');
  }
  return response.arrayBuffer();
}

async function loadLegacyFbx({ url, textures }, progress) {
  const manager = createSafeLoadingManager(url, textures);
  let pending = false;
  const ready = new Promise(resolve => { manager.onLoad = resolve; });
  manager.onStart = () => { pending = true; };
  const root = await new FBXLoader(manager).loadAsync(url, event => {
    if (event.lengthComputable && event.total) {
      progress?.('加载模型…', Math.round(72 + Math.min(1, event.loaded / event.total) * 14));
    }
  });
  const originals = new Set();
  const dispose = (materials = new Set(), textures, retained) => {
    for (const mat of originals) materials.add(mat);
    releaseObject(root, materials, textures, retained);
  };
  try {
    progress?.('加载贴图…', 90);
    await waitModelTexturesReady(root, pending ? ready : null);
    root.traverse(node => {
      if (node.material) for (const mat of [node.material].flat()) if (mat) originals.add(mat);
    });
    return { root, clips: root.animations || [], dispose };
  } catch (error) {
    dispose();
    throw error;
  }
}

export class ModelLoader {
  static async load(descriptor, { adapterId, onProgress } = {}) {
    const { format, url, supported_formats, materials } = descriptor;
    if (format !== 'fbx' && format !== 'glb') throw new Error('不支持的模型格式。');
    requireFormat(supported_formats, 'model', format, url);
    onProgress?.('加载模型…', 72);
    const asset = format === 'fbx'
      ? await loadLegacyFbx(descriptor, onProgress)
      : await parseGlb(await readAsset(url, MAX_GLB_BYTES));
    try {
      const profile = rendererFor(adapterId, format);
      const { collected, hasHighDetailBody } = collectMeshes(asset.root, profile, materials);
      if (!collected.length) throw new Error('当前模型没有可显示的网格。');
      const meshes = collected.map((node, index) => {
        const isHelper = profile.isHelper(node, materials);
        const isLodProxy = !profile.native && isLodProxyMesh(node);
        const defaultVisible = !isHelper && !(isLodProxy && hasHighDetailBody);
        node.visible = defaultVisible;
        return { node, index, name: node.name || '', isHelper, isLodProxy, defaultVisible, visible: defaultVisible };
      });
      return { ...asset, format, supported_formats, profile, meshes };
    } catch (error) {
      asset.dispose();
      throw error;
    }
  }

  static mount({ root, profile, meshes }, stage, layerNames) {
    stage.add(root);
    if (!profile.native) {
      bindPreviewMeshes(root, profile.rig);
      alignModelInStage(root, stage);
    }
    return buildMeshCollections(meshes, root, profile, layerNames);
  }
}

// Unity 的成对反向 BlendShape 需要钳位，不能改写 glTF 的原始权重。
function unityClip(clip) {
  for (const track of clip?.tracks || []) {
    if (!track.name.includes('.morphTargetInfluences[')) continue;
    const values = track.values;
    for (let i = 0; i < values.length; i++) values[i] = THREE.MathUtils.clamp(values[i], 0, 1);
  }
  return clip;
}

export class MotionLoader {
  static embedded(asset, index) {
    const playable = clip => clip?.duration > 0 && clip.tracks?.length;
    const clip = index == null ? asset.clips.find(playable) : asset.clips[index];
    if (index != null && (!Number.isInteger(index) || !playable(clip))) throw new Error('无效的内嵌动作。');
    return asset.format === 'fbx' ? unityClip(clip) : clip;
  }

  static async load({ format, url, clip_index }, asset) {
    if (format === 'glb' && asset.format === 'glb' && url === undefined) {
      return this.embedded(asset, clip_index);
    }
    if (asset.format !== 'fbx' || !['grm1', 'fbx'].includes(format)) throw new Error('不支持的动作格式。');
    requireFormat(asset.supported_formats, 'motion', format, url);
    const bytes = await readAsset(url);
    if (format === 'grm1') return decodeMotion(bytes, asset.root);
    // 仅离线 FBX 样例提供独立 FBX 动作，不请求其贴图。
    const manager = new THREE.LoadingManager().setURLModifier(() => EMPTY_IMAGE);
    const root = new FBXLoader(manager).parse(bytes, '');
    try {
      return this.embedded({ format, clips: root.animations || [] });
    } finally {
      releaseObject(root);
    }
  }
}

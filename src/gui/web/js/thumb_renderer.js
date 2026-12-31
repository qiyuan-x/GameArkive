import { collectAtlases } from './preview_materials.mjs';
import * as THREE from 'three';
import { ModelLoader, MotionLoader } from './model_loaders.js';
import { defaultRig, applyRigVisibility, syncStowedMeshes } from './rig_binding.mjs';
import {
  encodeCanvasImage, textureUploader, previewMaterial, bindRig, checkStage,
  loadSurfaceMaps, attachCloneOverlay, attachOutline,
} from './viewer_scene.js';
import { computeBodyBounds, computePortraitShot } from './viewer_camera.js';

/**
 * 轻量级单实例离屏 3D 封面渲染器（用于卡片手动刷新）：
 * 支持播放 Idle 动作帧，按 3/4 侧面全身构图拍照，拍完即释放显存。
 */
export class ThumbRenderer {
  constructor(width = 320, height = 440) {
    this.serial = 0;
    this.width = width;
    this.height = height;
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color('#16181e');
    this.camera = new THREE.PerspectiveCamera(28, width / height, 0.01, 2000);

    this.renderer = new THREE.WebGLRenderer({
      antialias: true,
      alpha: false,
      powerPreference: 'low-power',
      preserveDrawingBuffer: true,
    });
    this.renderer.setPixelRatio(1);
    this.renderer.setSize(width, height, false);
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.NoToneMapping;

    const hemi = new THREE.HemisphereLight('#ffffff', '#e6ebf5', 1.55);
    const key = new THREE.DirectionalLight('#fffdf8', 0.85);
    key.position.set(2.2, 4.5, 4.8);
    const fill = new THREE.DirectionalLight('#eef3ff', 0.45);
    fill.position.set(-3.2, 2.5, -2.5);
    this.scene.add(hemi, key, fill);
  }

  async renderSidePortrait(descriptor, shaderMode = 'textured', { adapterId = '', outline = false } = {}) {
    const version = ++this.serial;
    const current = () => version === this.serial;
    const { materials = {}, textures = [] } = descriptor;
    const atlases = new Map();
    const alignGroup = new THREE.Group();
    let asset, mixer, surfacePass;
    try {
      asset = await ModelLoader.load(descriptor, { adapterId });
      if (!current()) return null;
      const { root: model, meshes, profile } = asset;
      const toon = !profile.native && shaderMode === 'toon';
      let hasMappedTexture = false;
      const overlays = [];
      for (const { node, isHelper } of meshes) {
        if (!node.visible) continue;
        if (!profile.native) {
          const overlay = (toon || shaderMode === 'textured') && profile.overlayMaterials?.(node.material, node.name, materials);
          if (overlay) overlays.push({ src: node, mat: overlay });
          node.material = previewMaterial(profile, node, isHelper, materials, toon, overlay);
        }
        if ([node.material].flat().some(m => profile.native
          ? Object.values(m).some(v => v?.isTexture) : m.map?.image?.width)) hasMappedTexture = true;
      }

      const collections = ModelLoader.mount(asset, alignGroup);
      const clip = MotionLoader.embedded(asset, descriptor.clip_index);
      let heads, height, driven;
      if (!profile.native) {
        driven = (profile.rig || defaultRig).drivenRigs(clip);
        applyRigVisibility(meshes, collections, driven);
        heads = bindRig(model, meshes, profile, node => node.material);
        height = Math.max(computeBodyBounds(model).box.getSize(new THREE.Vector3()).y, 0.5);
      }
      if (clip) {
        mixer = new THREE.AnimationMixer(model);
        mixer.clipAction(clip).play();
        mixer.setTime(Math.min(0.25, clip.duration * 0.15));
        alignGroup.updateMatrixWorld(true);
      }
      if (!profile.native) {
        const pos = new THREE.Vector3();
        const headHeight = heads.get(profile.roots[0])?.getWorldPosition(pos).y;
        syncStowedMeshes(model, meshes, heads, headHeight > 0.3 ? Math.min(height, headHeight * 1.23) : height,
          checkStage(profile, driven, heads), pos, profile.rig);
        for (const { src, mat } of overlays) {
          attachCloneOverlay(src, mat, '__eye_shadow', 2).visible = src.visible;
        }
      }
      if (toon) {
        await loadSurfaceMaps(profile, meshes, node => node.material, textures, atlases, current,
          textureUploader(this.renderer, current));
        if (!current()) return null;
        if (outline) {
          for (const item of meshes) if (item.visible) attachOutline(item, item.node.material, profile, height);
        }
      }
      this.scene.add(alignGroup);
      const shot = computePortraitShot(alignGroup, this.width / this.height, 'side34', profile.native);
      this.camera.aspect = this.width / this.height;
      this.camera.near = shot.near;
      this.camera.far = shot.far;
      this.camera.position.copy(shot.position);
      this.camera.lookAt(shot.target);
      this.camera.updateProjectionMatrix();

      if (toon) {
        surfacePass = profile.createSurfacePass?.(meshes, heads, node => node.material);
        surfacePass?.render(this.renderer, this.scene, this.camera);
      }
      this.renderer.render(this.scene, this.camera);
      const dataUrl = encodeCanvasImage(this.renderer.domElement);
      return { dataUrl, hasMappedTexture };
    } finally {
      surfacePass?.dispose();
      mixer?.stopAllAction();
      if (alignGroup.parent) this.scene.remove(alignGroup);
      const owned = new Set();
      collectAtlases(atlases, owned);
      asset?.dispose(new Set(), owned);
      this.renderer.renderLists?.dispose();
    }
  }

  dispose() {
    this.serial++;
    this.renderer.renderLists?.dispose();
    this.renderer.dispose();
    this.renderer.forceContextLoss?.();
  }
}

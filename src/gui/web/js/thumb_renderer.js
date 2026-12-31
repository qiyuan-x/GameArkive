import { collectAtlases } from './preview_materials.mjs';
import * as THREE from 'three';
import { FBXLoader } from 'three/addons/loaders/FBXLoader.js';
import { defaultRig, applyRigVisibility, syncStowedMeshes } from './rig_binding.mjs';
import { bindPreviewMeshes } from './skin_binding.mjs';
import { rendererFor } from './games/renderers.mjs';
import {
  isLodProxyMesh, releaseObject, buildMeshCollections, alignModelInStage, encodeCanvasImage,
  createSafeLoadingManager, textureUploader, waitModelTexturesReady, collectMeshes, previewMaterial,
  bindRig, checkStage, loadSurfaceMaps, attachCloneOverlay, attachOutline,
} from './viewer_scene.js';
import { sanitizeMorphTracks } from './viewer_motion.js';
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

  async renderSidePortrait(fbxUrl, shaderMode = 'textured', { adapterId = '', materials = {}, textures = [], outline = false } = {}) {
    const version = ++this.serial;
    const current = () => version === this.serial;
    const manager = createSafeLoadingManager();
    let resolveManager;
    let managerPending = false;
    const managerDone = new Promise(resolve => { resolveManager = resolve; });
    manager.onStart = () => { managerPending = true; };
    manager.onLoad = () => { resolveManager(); };
    manager.onError = () => {};

    const profile = rendererFor(adapterId);
    const loader = new FBXLoader(manager);
    let hasMappedTexture = false;
    let mixer = null;
    let surfacePass;
    const atlases = new Map();

    const model = await loader.loadAsync(fbxUrl);
    try {
      if (!current()) return null;
      if (!managerPending) resolveManager();
      await waitModelTexturesReady(model, managerDone);
      if (!current()) return null;
      const { collected, hasHighDetailBody } = collectMeshes(model, profile, materials);
      const meshItems = [];
      const overlaySources = [];
      const useOverlay = shaderMode === 'textured' || shaderMode === 'toon';
      for (const node of collected) {
        const helper = profile.isHelper(node, materials);
        const lodProxy = isLodProxyMesh(node);
        node.visible = helper ? false : (lodProxy ? !hasHighDetailBody : true);
        meshItems.push({
          index: meshItems.length,
          visible: node.visible,
          defaultVisible: node.visible,
          name: node.name || '',
          node,
          isHelper: helper,
          isLodProxy: lodProxy,
        });
        if (!node.visible) continue;
        const overlay = useOverlay && profile.overlayMaterials?.(node.material, node.name, materials);
        if (overlay) overlaySources.push({ src: node, mat: overlay });
        node.material = previewMaterial(profile, node, helper, materials, shaderMode === 'toon', overlay);
        const list = Array.isArray(node.material) ? node.material : [node.material];
        if (list.some(m => m.map?.image?.width)) hasMappedTexture = true;
      }

      const alignGroup = new THREE.Group();
      alignGroup.add(model);

      bindPreviewMeshes(model, profile.rig);
      alignModelInStage(model, alignGroup);
      const collections = buildMeshCollections(meshItems, model, profile);
      const clip = sanitizeMorphTracks(model.animations?.find(x => x.duration > 0 && x.tracks?.length));
      const driven = (profile.rig || defaultRig).drivenRigs(clip);
      applyRigVisibility(meshItems, collections, driven);
      const heads = bindRig(model, meshItems, profile, node => node.material);
      const height = Math.max(computeBodyBounds(model).box.getSize(new THREE.Vector3()).y, 0.5);
      if (clip) {
        mixer = new THREE.AnimationMixer(model);
        mixer.clipAction(clip).play();
        mixer.setTime(Math.min(0.25, clip.duration * 0.15));
        alignGroup.updateMatrixWorld(true);
      }
      const pos = new THREE.Vector3();
      const headHeight = heads.get(profile.roots[0])?.getWorldPosition(pos).y;
      syncStowedMeshes(model, meshItems, heads, headHeight > 0.3 ? Math.min(height, headHeight * 1.23) : height,
        checkStage(profile, driven, heads), pos, profile.rig);
      for (const { src, mat } of overlaySources) {
        attachCloneOverlay(src, mat, '__eye_shadow', 2).visible = src.visible;
      }
      if (shaderMode === 'toon') {
        await loadSurfaceMaps(profile, meshItems, node => node.material, textures, atlases, current,
          textureUploader(this.renderer, current));
        if (!current()) return null;
        if (outline) {
          for (const item of meshItems) if (item.visible) attachOutline(item, item.node.material, profile, height);
        }
      }
      this.scene.add(alignGroup);
      const shot = computePortraitShot(alignGroup, this.width / this.height, 'side34');
      this.camera.aspect = this.width / this.height;
      this.camera.near = shot.near;
      this.camera.far = shot.far;
      this.camera.position.copy(shot.position);
      this.camera.lookAt(shot.target);
      this.camera.updateProjectionMatrix();

      if (shaderMode === 'toon') {
        surfacePass = profile.createSurfacePass?.(meshItems, heads, node => node.material);
        surfacePass?.render(this.renderer, this.scene, this.camera);
      }
      this.renderer.render(this.scene, this.camera);
      const dataUrl = encodeCanvasImage(this.renderer.domElement);
      return { dataUrl, hasMappedTexture };
    } finally {
      surfacePass?.dispose();
      mixer?.stopAllAction();
      if (model.parent) this.scene.remove(model.parent);
      const owned = new Set();
      collectAtlases(atlases, owned);
      releaseObject(model, new Set(), owned);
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

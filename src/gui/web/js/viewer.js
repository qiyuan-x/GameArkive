import { collectAtlases } from './preview_materials.mjs';
import { modalOpen } from './api.js';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { FBXLoader } from 'three/addons/loaders/FBXLoader.js';
import {
  defaultRig, applyRigVisibility, setRigVisibility, syncStowedMeshes, indexRigBindings,
} from './rig_binding.mjs';
import { bindPreviewMeshes } from './skin_binding.mjs';
import { rendererFor } from './games/renderers.mjs';
import {
  classifyMeshLayer, isLodProxyMesh, countTriangles, releaseObject, findPrimaryRootBone,
  buildMeshCollections, alignModelInStage, encodeCanvasImage, createSafeLoadingManager,
  textureUploader, waitModelTexturesReady, collectMeshes, previewMaterial, bindRig, checkStage,
  loadSurfaceMaps, attachCloneOverlay, attachOutline,
} from './viewer_scene.js';
import { sanitizeMorphTracks, ViewerMotion } from './viewer_motion.js';
import { computeBodyBounds, computePortraitShot, ViewerCamera } from './viewer_camera.js';
import { SimpleSkeletonHelper } from './skeleton_helper.js';
import { GIZMO_SCALE_FACTOR, createTransformGizmo, TransformGizmo } from './transform_gizmo.js';

export { ThumbRenderer } from './thumb_renderer.js';

const BACKDROPS = {
  light: { bg: '#edf1f7', gridMain: 0xc5cedd, gridSub: 0xdbe2ec },
  neutral: { bg: '#cfd6e2', gridMain: 0xa4b0c4, gridSub: 0xbcc5d4 },
  dark: { bg: '#141822', gridMain: 0x354057, gridSub: 0x222a3a },
  stage: { bg: '#111524', gridMain: 0x354057, gridSub: 0x222a3a },
};

function createStageBgCanvasTexture(drawStage) {
  if (!drawStage) return null;
  const canvas = document.createElement?.('canvas');
  const ctx = canvas?.getContext?.('2d');
  if (!canvas || !ctx) return null;
  const w = 1024;
  const h = 640;
  canvas.width = w;
  canvas.height = h;

  drawStage(ctx, w, h);

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

export class ModelViewer {
  constructor(frame, notify, backdrop = 'dark', defaultShader = 'toon') {
    this.frame = frame;
    this.notify = notify;
    this.serial = 0;
    this.speed = 1;
    this.previous = null;
    this.playing = false;
    this.time = 0;
    this.duration = 0;
    this.mode = 'empty';
    this.renderMode = ['textured', 'toon', 'clay', 'wireframe', 'clay_wireframe'].includes(defaultShader) ? defaultShader : 'textured';
    this.showOutline = false;
    this.lockInPlace = true;
    this.showSkeleton = false;
    this.showGrid = true;
    this.adapterId = '';
    this.backdropKey = BACKDROPS[backdrop] ? backdrop : 'dark';
    this.lodOnlyWarning = false;

    this.meshItems = [];
    this.collections = [];
    this.toonMaterials = new Map();
    this.materialTextures = new Map();
    this.previewTextures = [];
    this.rawMaterials = new Map();
    this.outlineMeshes = new Map();
    this.wireframeOverlays = new Map();
    this.materialOverlays = new Map();
    this.selectionOutlines = new Map();
    this.selectionOutlineMaterial = null;
    this.modelHeight = 1.6;
    this.companionActions = new Map();
    this.activeClipTrackRoots = new Set();
    this.rigBindings = new Map();
    this.rigHeads = new Map();
    this.eyePairs = new Map();
    this.motionCache = new Map();
    this._singleShotNext = null;
    this.selectedMove = null;
    this.transformMode = 'translate'; // 'translate' | 'rotate' | 'scale'
    this.undoStack = [];
    this.suspended = false;
    this.onMoveChanged = null;
    this._raycaster = new THREE.Raycaster();
    this._dragState = null;
    this._pickDown = null;
    this._lastPointerNdc = new THREE.Vector2(0, 0);
    this._lastClient = { x: 0, y: 0 };
    this._axisCanvas = frame.querySelector('#axis-gizmo');
    this._axisTargets = [];

    this.clayMaterial = new THREE.MeshStandardMaterial({
      color: '#f5f6f8',
      roughness: 0.90,
      metalness: 0.0,
      side: THREE.DoubleSide,
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 1,
    });
    this.clayWireMaterial = new THREE.MeshBasicMaterial({
      color: '#2b3548',
      wireframe: true,
      transparent: true,
      opacity: 0.48,
      depthWrite: false,
    });
    this.wireMaterial = new THREE.MeshBasicMaterial({
      color: '#4361ee',
      wireframe: true,
    });

    this.rootBone = null;
    this.inPlaceRootNode = null;
    this.inPlaceActive = false;
    this.rootOffsetGroup = null;
    this.rootRestXZ = new THREE.Vector2();
    this.restPoseNodes = [];
    this.restPoseMorphs = [];
    this.tmpRootPos = new THREE.Vector3();
    this._uiCam = {
      active: false,
      inUpgradeView: false,
      userOverride: false,
      mode: 'reset', // 'preset' | 'reset'
      startPose: null,
      to: null,
      baseFov: 30,
      defaultDist: 2.8,
      defaultCenter: new THREE.Vector3(0, 0.85, 0),
    };

    this.scene = new THREE.Scene();
    this.inPlaceGroup = new THREE.Group();
    this.inPlaceGroup.name = '__inplace_root__';
    this.stageAlignGroup = new THREE.Group();
    this.stageAlignGroup.name = '__stage_align__';
    this.inPlaceGroup.add(this.stageAlignGroup);
    this.scene.add(this.inPlaceGroup);
    this.camera = new THREE.PerspectiveCamera(30, 1, 0.01, 5000);

    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.NoToneMapping;
    this.renderer.toneMappingExposure = 1.0;
    this.renderer.domElement.setAttribute('aria-label', '可旋转缩放的三维模型视口');
    frame.prepend(this.renderer.domElement);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.enablePan = true;
    this.controls.dampingFactor = 0.09;
    this._onFrame = now => {
      this._frameId = null;
      this.tick(now);
    };
    this.controls.addEventListener('change', () => this.requestRender());
    this.controls.addEventListener('start', () => {
      this.requestRender();
      if (this._uiCam) {
        this._uiCam.active = false;
        this._uiCam.userOverride = true;
        this._uiCam.roll = 0;
      }
    });

    // 白模及描边用灯光；直接贴图不参与光照。
    this.hemiLight = new THREE.HemisphereLight('#ffffff', '#e6ebf5', 1.55);
    this.keyLight = new THREE.DirectionalLight('#fffdf8', 0.85);
    this.keyLight.position.set(2.2, 4.5, 4.8);
    this.fillLight = new THREE.DirectionalLight('#eef3ff', 0.45);
    this.fillLight.position.set(-3.2, 2.5, -2.5);
    this.scene.add(this.hemiLight, this.keyLight, this.fillLight);

    this.moveGizmo = createTransformGizmo();
    this.scene.add(this.moveGizmo);

    this._onPointerDown = ev => this._handleGizmoPointerDown(ev);
    this._onPointerMove = ev => this._handleGizmoPointerMove(ev);
    this._onPointerUp = ev => this._handleGizmoPointerUp(ev);
    this._onKeyDown = ev => this._handleBlenderKeyDown(ev);
    this._onAxisClick = ev => this._handleAxisGizmoClick(ev);
    const dom = this.renderer.domElement;
    dom.addEventListener('pointerdown', this._onPointerDown, true);
    if (this._axisCanvas) this._axisCanvas.addEventListener('click', this._onAxisClick);
    window.addEventListener('pointermove', this._onPointerMove);
    window.addEventListener('pointerup', this._onPointerUp);
    window.addEventListener('pointercancel', this._onPointerUp);
    window.addEventListener('keydown', this._onKeyDown);

    this.floor = null;
    this.stageFloor = null;
    this._stageBgTex = null;
    this.skeletonHelper = null;
    this.setBackdrop(this.backdropKey);

    this.sizeWatch = new ResizeObserver(() => this.resize());
    this.sizeWatch.observe(frame);
    this._syncVisibility = () => this.setSuspended(document.hidden || modalOpen());
    document.addEventListener('visibilitychange', this._syncVisibility);
    this.modalWatch = new MutationObserver(this._syncVisibility);
    for (const modal of document.querySelectorAll('.modal-backdrop')) {
      this.modalWatch.observe(modal, { attributes: true, attributeFilter: ['hidden'] });
    }
    this._syncVisibility();
    this.resize();
  }

  _disposeStageBackdrop() {
    if (this._stageBgTex) {
      this._stageBgTex.dispose?.();
      this._stageBgTex = null;
    }
    if (this.stageFloor) {
      this.scene.remove(this.stageFloor);
      this.stageFloor.geometry?.dispose?.();
      this.stageFloor.material?.map?.dispose?.();
      this.stageFloor.material?.dispose?.();
      this.stageFloor = null;
    }
  }

  setBackdrop(key, adapterId = this.adapterId) {
    this.adapterId = adapterId;
    const preset = BACKDROPS[key] || BACKDROPS.dark;
    this.backdropKey = BACKDROPS[key] ? key : 'dark';
    this._disposeStageBackdrop();
    const oldPos = this.floor ? this.floor.position.clone() : new THREE.Vector3(0, -0.01, 0);
    if (this.floor) {
      this.scene.remove(this.floor);
      this.floor.geometry?.dispose();
      this.floor.material?.dispose();
    }
    this.floor = new THREE.GridHelper(12, 48, preset.gridMain, preset.gridSub);
    this.floor.position.copy(oldPos);
    this.scene.add(this.floor);

    if (this.backdropKey === 'stage') {
      const profile = rendererFor(this.adapterId);
      this._stageBgTex = createStageBgCanvasTexture(profile.drawStage);
      if (this._stageBgTex) profile.fitStage?.(this._stageBgTex, this.camera.aspect);
      this.scene.background = this._stageBgTex || new THREE.Color(profile.stageColor || preset.bg);
      this.floor.visible = false;
      this.stageFloor = profile.createFloor?.() || null;
      if (this.stageFloor) {
        this.stageFloor.position.copy(oldPos);
        if (this.model) profile.placeFloor?.(this.stageFloor, computeBodyBounds(this.model).box, this.model);
        this.scene.add(this.stageFloor);
      }
    } else {
      this.scene.background = new THREE.Color(preset.bg);
      this.floor.visible = this.showGrid;
    }
    this.draw();
  }

  setSkeletonVisible(visible) {
    this.showSkeleton = Boolean(visible);
    if (this.skeletonHelper) this.skeletonHelper.visible = this.showSkeleton;
    this.draw();
  }

  setOutlineVisible(visible) {
    this.showOutline = Boolean(visible);
    this._syncOutlineVisibility();
    this.draw();
  }

  _syncOutlineVisibility() {
    const enable = this.renderMode === 'toon' && this.showOutline;
    const clayWire = this.renderMode === 'clay_wireframe';
    const showOverlay = this.renderMode === 'textured' || this.renderMode === 'toon';
    const selectedSet = new Set(this.selectedMove?.indices || []);
    for (const item of this.meshItems) {
      const isSelected = selectedSet.has(item.index);
      const outline = this.outlineMeshes.get(item.node);
      if (outline) outline.visible = enable && item.node.visible && !isSelected;
      const wireOverlay = this.wireframeOverlays.get(item.node);
      if (wireOverlay) wireOverlay.visible = clayWire && item.node.visible;
      const eyeShadow = this.materialOverlays.get(item.node);
      if (eyeShadow) eyeShadow.visible = showOverlay && item.node.visible;
      const selOut = this.selectionOutlines.get(item.node);
      if (selOut) selOut.visible = isSelected && item.node.visible;
    }
    this.loadVisibleMaps();
  }

  setRenderMode(mode) {
    this._applyRenderMode(mode);
    this.draw();
  }

  _applyRenderMode(mode) {
    this.renderMode = mode;
    const isClayLike = mode === 'clay' || mode === 'clay_wireframe';
    this.renderer.toneMapping = isClayLike ? THREE.ACESFilmicToneMapping : THREE.NoToneMapping;
    this.renderer.toneMappingExposure = isClayLike ? 1.06 : 1.0;

    for (const item of this.meshItems) {
      if (isClayLike) item.node.material = this.clayMaterial;
      else if (mode === 'wireframe') item.node.material = this.wireMaterial;
      else if (mode === 'textured') item.node.material = this.rawMaterials.get(item.node);
      else item.node.material = this.toonMaterials.get(item.node);
    }
    this._syncOutlineVisibility();
  }

  setMeshVisible(index, visible) {
    const item = this.meshItems[index];
    if (!item) return;
    setRigVisibility(item, Boolean(visible));
    this._syncOutlineVisibility();
    this.draw();
  }

  setLayerVisible(layerName, visible, collectionId = null) {
    for (const item of this.meshItems) {
      if (item.layer === layerName && (!collectionId || item.collectionId === collectionId)) {
        setRigVisibility(item, Boolean(visible));
      }
    }
    this._syncOutlineVisibility();
    this.draw();
  }

  setCollectionVisible(collectionId, visible, exclusive = false) {
    for (const item of this.meshItems) {
      const shared = collectionId === 'col:alt' && item.sharedWithAlt;
      const belongs = item.collectionId === collectionId || shared;
      if (!exclusive && !belongs) continue;
      if (exclusive) {
        item.formVisible = belongs && visible;
        item.manualVisibility = undefined;
      } else {
        setRigVisibility(item, visible && item.defaultVisible);
      }
    }
    if (exclusive) applyRigVisibility(this.meshItems, this.collections, this.activeClipTrackRoots);
    this._syncOutlineVisibility();
    this.draw();
  }

  setSuspended(flag) {
    const next = Boolean(flag);
    if (this.suspended === next) return;
    this.suspended = next;
    this.previous = null;
    if (next) {
      if (this._frameId != null) cancelAnimationFrame(this._frameId);
      this._frameId = null;
    } else {
      this.resize();
      this.requestRender();
    }
  }

  resetMeshesVisibility(showAll = false) {
    for (const item of this.meshItems) {
      item.manualVisibility = showAll ? true : undefined;
      item.formVisible = undefined;
    }
    applyRigVisibility(this.meshItems, this.collections, this.activeClipTrackRoots);
    this._syncOutlineVisibility();
    this.draw();
    return this.getMeshSummary();
  }

  getCollectionsSummary() {
    return this.collections.map(c => ({
      id: c.id,
      label: c.label,
      code: c.code,
      count: c.indices.length,
      kind: c.kind,
      available: c.indices.some(i => this.meshItems[i]?.defaultVisible),
      visible: c.indices.some(i => this.meshItems[i]?.visible && !this.meshItems[i].sharedWithAlt),
      moving: this.selectedMove?.type === 'collection' && this.selectedMove.id === c.id,
    }));
  }

  getMeshSummary() {
    return this.meshItems.map(item => ({
      index: item.index,
      name: item.name,
      layer: item.layer,
      collectionId: item.collectionId,
      collectionLabel: item.collectionLabel,
      visible: item.visible,
      isHelper: item.isHelper || item.isLodProxy,
      isLodProxy: item.isLodProxy,
      moving: this.selectedMove?.type === 'mesh' && this.selectedMove.id === item.index,
      moved: Boolean(item.userOffset && item.userOffset.lengthSq() > 1e-8),
      triangles: item.triangles,
    }));
  }

  hasMappedTextures() {
    for (const raw of this.rawMaterials.values()) {
      const list = Array.isArray(raw) ? raw : [raw];
      if (list.some(m => Boolean(m?.map))) return true;
    }
    return false;
  }

  resize() {
    const w = this.frame.clientWidth;
    const h = this.frame.clientHeight;
    if (!w || !h) return;
    this.requestRender();
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    if (this._stageBgTex) rendererFor(this.adapterId).fitStage?.(this._stageBgTex, this.camera.aspect);
    this.camera.updateProjectionMatrix();
  }

  report() {
    this.notify({
      mode: this.mode,
      playing: this.playing,
      duration: this.duration,
      time: this.time,
      meshes: this.meshItems.length,
      triangles: this.renderer.info?.render?.triangles || 0,
      lodOnlyWarning: this.lodOnlyWarning,
    });
  }

  clear() {
    this.serial++;
    this.preparing = false;
    this.surfacePass?.dispose();
    this.surfacePass = null;
    this.playing = false;
    this.time = 0;
    this.duration = 0;
    this.mode = 'empty';
    this.rootBone = null;
    this.inPlaceRootNode = null;
    this.inPlaceActive = false;
    this.rootOffsetGroup = null;
    this.restPoseNodes = [];
    this.restPoseMorphs = [];
    if (this._uiCam) {
      this._uiCam.active = false;
      this._uiCam.inUpgradeView = false;
      this._uiCam.userOverride = false;
    }
    this.lodOnlyWarning = false;
    this.meshItems = [];
    this.collections = [];
    this.companionActions.clear();
    this.activeClipTrackRoots.clear();
    this.rigBindings.clear();
    this.rigHeads.clear();
    this.eyePairs.clear();
    this.motionCache.clear();
    this._singleShotNext = null;
    this.undoStack = [];
    this.selectedMove = null;
    this._dragState = null;
    this._pickDown = null;
    this.controls.enabled = true;
    if (this.moveGizmo) this.moveGizmo.visible = false;
    this._clearSelectionOutlines();
    const extraMats = new Set();
    const extraTex = new Set();
    for (const matMap of [this.toonMaterials, this.rawMaterials, this.materialOverlays]) {
      for (const itemVal of matMap.values()) {
        const mOrList = itemVal?.material ?? itemVal;
        for (const m of Array.isArray(mOrList) ? mOrList : [mOrList]) {
          if (!m?.isMaterial) continue;
          extraMats.add(m);
        }
      }
    }
    this.toonMaterials.clear();
    collectAtlases(this.materialTextures, extraTex);
    this.previewTextures = [];
    this.rawMaterials.clear();
    this.outlineMeshes.clear();
    this.wireframeOverlays.clear();
    this.materialOverlays.clear();
    if (this.skeletonHelper) {
      this.scene.remove(this.skeletonHelper);
      this.skeletonHelper.dispose?.();
      this.skeletonHelper = null;
    }
    this.mixer?.stopAllAction();
    if (this.model) this.stageAlignGroup.remove(this.model);
    this.inPlaceGroup.position.set(0, 0, 0);
    this.stageAlignGroup.position.set(0, 0, 0);
    this.stageAlignGroup.quaternion.identity();
    this.stageAlignGroup.scale.set(1, 1, 1);
    releaseObject(this.model, extraMats, extraTex,
      new Set([this.clayMaterial, this.clayWireMaterial, this.wireMaterial]));
    this.renderer?.renderLists?.dispose?.();
    this.model = null;
    this.requestRender();
    this.action = null;
    this.mixer = null;
    this.report();
  }

  async load(url, animate, { onProgress = null, layerNames = {}, materials = {}, textures = [], adapterId = '', showcasePose = '', showcaseCamera = null } = {}) {
    this.clear();
    const version = this.serial;

    const manager = createSafeLoadingManager();
    let resolveManager;
    let managerPending = false;
    const managerDone = new Promise(resolve => { resolveManager = resolve; });
    manager.onStart = () => { managerPending = true; };
    manager.onLoad = () => { resolveManager(); };
    manager.onError = () => {};

    onProgress?.('加载模型…', 72);
    const model = await new FBXLoader(manager).loadAsync(url, ev => {
      if (version !== this.serial) return;
      if (ev && ev.lengthComputable && ev.total > 0) {
        const ratio = Math.min(1, ev.loaded / ev.total);
        onProgress?.('加载模型…', Math.round(72 + ratio * 14));
      }
    });
    try {
      if (!managerPending) resolveManager();
      if (version === this.serial) {
        onProgress?.('加载贴图…', 90);
        await waitModelTexturesReady(model, managerDone);
      }
    } catch (error) {
      releaseObject(model);
      throw error;
    }
    if (version !== this.serial) {
      releaseObject(model);
      return false;
    }

    this.preparing = true;
    try {
      this._setupModel(model, url, animate, { layerNames, materials, adapterId, showcasePose, showcaseCamera });
      this.previewTextures = textures;
      if (this.renderMode === 'toon' && rendererFor(adapterId).loadMaps) {
        onProgress?.('准备材质…', 94);
        const current = () => version === this.serial;
        const upload = textureUploader(this.renderer, current);
        const maps = this.loadVisibleMaps(this.renderMode, upload);
        // 只预编译当前可见网格，着色程序链接与图集解码并行。不要改变骨架父子关系。
        const visible = new THREE.Group();
        const base = new Set();
        model.traverseVisible(node => {
          if (!node.isMesh) return;
          visible.children.push(node);
          for (const mat of Array.isArray(node.material) ? node.material : [node.material]) {
            if (mat?.map?.image) base.add(mat.map);
          }
        });
        this.renderer.compile(visible, this.camera, this.scene);
        await Promise.all([maps, ...Array.from(base, upload)]);
        if (!current()) return false;
        onProgress?.('绘制首帧…', 99);
      }
    } catch (error) {
      if (version === this.serial) this.clear();
      throw error;
    } finally {
      if (version === this.serial) this.preparing = false;
    }
    this.draw();
    this.report();
    return true;
  }

  _setupModel(model, url, animate, { layerNames, materials, adapterId, showcasePose, showcaseCamera }) {
    this.model = model;
    const profile = rendererFor(adapterId);
    if (adapterId !== this.adapterId) {
      this.adapterId = adapterId;
      if (this.backdropKey === 'stage') this.setBackdrop('stage', adapterId);
    }

    const { collected, hasHighDetailBody } = collectMeshes(model, profile, materials);
    // 部分 UI 预制体只有话筒等道具，不能代替当前外观的角色模型。
    if (showcasePose && !collected.some(n => n.isSkinnedMesh && !profile.isHelper(n)
        && !isLodProxyMesh(n) && /body|face|hair|head|torso/i.test(n.name))) {
      this.clear();
      throw new Error('展示模型没有可用的人物网格。');
    }
    this.lodOnlyWarning = !hasHighDetailBody && collected.some(node => isLodProxyMesh(node));

    // 默认仅关闭辅助投影/遮罩网格与低模代理，其余本体部件全部原生展示
    let meshIndex = 0;
    const overlays = new Map();
    for (const node of collected) {
      const helper = profile.isHelper(node, materials);
      const lodProxy = isLodProxyMesh(node);
      const defaultVisible = helper ? false : (lodProxy ? !hasHighDetailBody : true);
      node.visible = defaultVisible;
      const overlay = profile.overlayMaterials?.(node.material, node.name, materials);
      if (overlay) overlays.set(node, overlay);
      const rawMat = previewMaterial(profile, node, helper, materials, false, overlay);
      const toonMat = previewMaterial(profile, node, helper, materials, true, overlay);

      this.rawMaterials.set(node, rawMat);
      this.toonMaterials.set(node, toonMat);
      node.material = this.renderMode === 'toon'
        ? toonMat
        : ((this.renderMode === 'clay' || this.renderMode === 'clay_wireframe')
          ? this.clayMaterial
          : (this.renderMode === 'wireframe' ? this.wireMaterial : rawMat));

      const name = node.name || `Mesh_${meshIndex + 1}`;
      this.meshItems.push({
        index: meshIndex++,
        node,
        name,
        layer: classifyMeshLayer(name, helper, lodProxy),
        collectionId: 'col:main',
        collectionLabel: '主体模型',
        basePosition: node.position.clone(),
        baseQuaternion: node.quaternion.clone(),
        baseScale: node.scale.clone(),
        userOffset: new THREE.Vector3(),
        transformed: false,
        visible: node.visible,
        defaultVisible,
        isHelper: helper,
        isLodProxy: lodProxy,
        triangles: countTriangles(node.geometry),
      });
    }

    this.inPlaceGroup.position.set(0, 0, 0);
    this.stageAlignGroup.position.set(0, 0, 0);
    this.stageAlignGroup.quaternion.identity();
    this.stageAlignGroup.scale.set(1, 1, 1);
    this.stageAlignGroup.add(model);
    bindPreviewMeshes(model, profile.rig);
    alignModelInStage(model, this.stageAlignGroup);
    this.collections = buildMeshCollections(this.meshItems, model, profile, layerNames);
    this.rigBindings = indexRigBindings(model, this.meshItems, profile.rig);
    const toon = node => this.toonMaterials.get(node);
    this.rigHeads = bindRig(model, this.meshItems, profile, toon);
    this.surfacePass = profile.createSurfacePass?.(this.meshItems, this.rigHeads, toon);
    for (const [key, head] of this.rigHeads) {
      const eyes = (profile.rig || defaultRig).findEyes(model, key, head);
      if (eyes) this.eyePairs.set(key, eyes);
    }

    const { box } = computeBodyBounds(model);
    const height = Math.max(box.getSize(new THREE.Vector3()).y, 0.5);
    const primaryHead = this.rigHeads.get(profile.roots[0]);
    const headHeight = primaryHead?.getWorldPosition(this.tmpRootPos).y;
    this.modelHeight = headHeight > 0.3 ? Math.min(height, headHeight * 1.23) : height;

    for (const item of this.meshItems) {
      const src = item.node;
      // 可选材质叠层与对应网格共用骨架和可见性。
      const overlayMat = overlays.get(src);
      if (overlayMat) {
        this.materialOverlays.set(src, attachCloneOverlay(src, overlayMat, '__eye_shadow', 2));
      }
      if (item.isHelper || item.isLodProxy) continue;

      // 2) 白模+线框叠加层
      this.wireframeOverlays.set(src, attachCloneOverlay(src, this.clayWireMaterial, '__wire_overlay', 1));

      const outline = attachOutline(item, this.toonMaterials.get(src), profile, height);
      if (outline) this.outlineMeshes.set(src, outline);
    }

    this.setRenderMode(this.renderMode);

    this.skeletonHelper = new SimpleSkeletonHelper(model);
    this.skeletonHelper.visible = this.showSkeleton;
    this.scene.add(this.skeletonHelper);

    const clip = animate ? sanitizeMorphTracks(model.animations?.find(x => x.duration > 0 && x.tracks?.length)) : null;
    if (animate && !clip) {
      this.clear();
      throw new Error('当前 FBX 中没有可播放的动画轨道。');
    }

    this.rootBone = findPrimaryRootBone(model, profile);
    this.rootOffsetGroup = this.rootBone?.parent?.userData?.isRigOffsetGroup ? this.rootBone.parent : null;
    this._captureRestPose();
    if (clip) {
      this._uiCam.inUpgradeView = Boolean(showcasePose);
      this.motionCache.set(url, clip);
      this._activateClipDirect(clip);
    } else {
      this.mode = 'static';
      this._syncClipRigs(null);
      this._syncStowedMeshes();
    }

    if (this.meshItems.length === 0) {
      this.clear();
      throw new Error('当前模型没有可显示的网格。');
    }
    this.setCameraPreset('front');
    this._uiCam.profile = showcaseCamera;
    if (showcasePose) this._startShowcaseCamera(showcasePose);
  }

  updateMaterialMaps(textures) {
    this.previewTextures = textures || [];
    return this.loadVisibleMaps();
  }

  // 遮罩和法线只用于风格化渲染。打开隐藏图层时再补它独有的图集。
  loadVisibleMaps(mode = this.renderMode, upload = null) {
    if (!this.model || mode !== 'toon' || !this.previewTextures.length) return;
    const profile = rendererFor(this.adapterId);
    if (!profile.loadMaps) return;
    const version = this.serial;
    const current = () => version === this.serial;
    return loadSurfaceMaps(profile, this.meshItems, node => this.toonMaterials.get(node),
      this.previewTextures, this.materialTextures, current,
      upload || textureUploader(this.renderer, current, true)).then(() => {
      if (current()) this.requestRender();
    });
  }

  _syncStowedMeshes() {
    const profile = rendererFor(this.adapterId);
    const check = checkStage(profile, this.activeClipTrackRoots, this.rigHeads);
    if (syncStowedMeshes(this.model, this.meshItems, this.rigHeads, this.modelHeight, check, this.tmpRootPos, profile.rig)) {
      this._syncOutlineVisibility();
      this.onVisibilityChanged?.();
    }
  }

  /**
   * 静默按 3/4 侧面全身视图（或当前视角）截取 3D 卡片封面并立即还原视口状态。
   */
  _renderScene() {
    if (this.renderMode === 'toon') this.surfacePass?.render(this.renderer, this.scene, this.camera);
    this.renderer.render(this.scene, this.camera);
  }

  captureThumbnail(width = 320, height = 440, useCurrentCamera = false, shaderMode = this.renderMode) {
    if (!this.model) return null;
    const savedMode = this.renderMode;
    const savedPos = this.camera.position.clone();
    const savedTarget = this.controls.target.clone();
    const savedAspect = this.camera.aspect;
    const savedFov = this.camera.fov;
    const savedGrid = this.floor ? this.floor.visible : false;
    const savedSkel = this.skeletonHelper ? this.skeletonHelper.visible : false;
    const savedGizmo = this.moveGizmo ? this.moveGizmo.visible : false;
    const savedBg = this.scene.background;
    const savedW = this.frame.clientWidth;
    const savedH = this.frame.clientHeight;

    try {
      if (shaderMode !== savedMode) this._applyRenderMode(shaderMode);
      if (this.floor) this.floor.visible = false;
      if (this.skeletonHelper) this.skeletonHelper.visible = false;
      if (this.moveGizmo) this.moveGizmo.visible = false;
      for (const s of this.selectionOutlines.values()) s.visible = false;
      this.scene.background = new THREE.Color('#16181e');

      this.renderer.setSize(width, height, false);
      this.camera.aspect = width / height;

      if (!useCurrentCamera) {
        const shot = computePortraitShot(this.model, width / height, 'side34');
        this.camera.fov = 28;
        this.camera.position.copy(shot.position);
        this.camera.lookAt(shot.target);
      }
      this.camera.updateProjectionMatrix();
      this._renderScene();
      return encodeCanvasImage(this.renderer.domElement);
    } finally {
      if (this.floor) this.floor.visible = savedGrid;
      if (this.skeletonHelper) this.skeletonHelper.visible = savedSkel;
      if (this.moveGizmo) this.moveGizmo.visible = savedGizmo;
      if (this.renderMode !== savedMode) this._applyRenderMode(savedMode);
      else this._syncOutlineVisibility();
      this.scene.background = savedBg;
      if (savedW && savedH) this.renderer.setSize(savedW, savedH, false);
      this.camera.fov = savedFov;
      this.camera.aspect = savedAspect;
      this.camera.position.copy(savedPos);
      this.controls.target.copy(savedTarget);
      this.camera.updateProjectionMatrix();
      this.controls.update();
      this.draw();
    }
  }

  draw() {
    this.requestRender();
  }

  requestRender() {
    this._dirty = true;
    if (this.suspended || this.preparing || this._frameId != null || !this._onFrame) return;
    this._frameId = requestAnimationFrame(this._onFrame);
  }

  _drawFrame() {
    if (this.frame.clientWidth && this.frame.clientHeight) {
      if (this.controls.update()) this.requestRender();
      if (this._uiCam.active && this._uiCam.roll) this.camera.rotateZ(this._uiCam.roll);
      if (this.skeletonHelper && this.showSkeleton) {
        this.skeletonHelper.update();
      }
      if (this.moveGizmo?.visible) {
        const dist = Math.max(0.3, this.camera.position.distanceTo(this.moveGizmo.position));
        this.moveGizmo.scale.setScalar(dist * GIZMO_SCALE_FACTOR);
      }
      this._renderScene();
      this._drawAxisGizmo();
    }
  }

  tick(now) {
    if (this.suspended || this.preparing) {
      this.previous = null;
      return;
    }
    const animated = this.playing && this.duration > 0;
    if (!this._dirty && !animated && !this._dragState && !this._cameraMoving()) return;
    this._dirty = false;
    const delta = this.previous === null ? 0 : Math.min(0.08, (now - this.previous) / 1000);
    this.previous = now;
    if (!this.frame.clientWidth || !this.frame.clientHeight) return;

    if (this.playing && this.duration > 0) {
      const nextTime = this.time + delta * this.speed;
      if (this._singleShotNext && nextTime >= this.duration) {
        const pending = this._singleShotNext;
        this._singleShotNext = null;
        this._activateClipDirect(pending.clip, pending.companionClips || []);
        if (this._uiCam) {
          this._uiCam.isTransition = false;
          this._uiCam.startPose = null;
          this._uiCam.to = pending.toTab;
        }
        pending.onLoopStart?.(pending.clip);
      } else {
        this.time = nextTime % this.duration;
        this.mixer.setTime(this.time);
        this._applyInPlaceLock();
        this._syncStowedMeshes();
      }
    }
    this._updateUpgradeCamera(delta || 1 / 60);
    this._drawFrame();
    if (animated || this._dragState || this._cameraMoving()) this.requestRender();
    if (!this._dirty) this.previous = null;
    if (this.playing && (!this.lastReport || now - this.lastReport > 45)) {
      this.lastReport = now;
      this.report();
    }
  }

  dispose() {
    this.setSuspended(true);
    this.modalWatch.disconnect();
    document.removeEventListener('visibilitychange', this._syncVisibility);
    this.clear();
    this._disposeStageBackdrop();
    if (this.floor) {
      this.scene.remove(this.floor);
      this.floor.geometry?.dispose?.();
      this.floor.material?.dispose?.();
      this.floor = null;
    }
    if (this.moveGizmo) {
      this.scene.remove(this.moveGizmo);
      releaseObject(this.moveGizmo);
      this.moveGizmo = null;
    }
    const dom = this.renderer.domElement;
    dom.removeEventListener('pointerdown', this._onPointerDown, true);
    if (this._axisCanvas) this._axisCanvas.removeEventListener('click', this._onAxisClick);
    window.removeEventListener('pointermove', this._onPointerMove);
    window.removeEventListener('pointerup', this._onPointerUp);
    window.removeEventListener('pointercancel', this._onPointerUp);
    window.removeEventListener('keydown', this._onKeyDown);
    this.sizeWatch.disconnect();
    this.controls.dispose();
    this.clayMaterial.dispose();
    this.clayWireMaterial.dispose();
    this.wireMaterial.dispose();
    this.renderer.renderLists?.dispose?.();
    this.renderer.forceContextLoss?.();
    this.renderer.dispose();
    dom.remove();
  }
}

// 保留原型方法的不可枚举性，所有操作仍使用同一个视口实例。
for (const group of [TransformGizmo, ViewerCamera, ViewerMotion]) {
  const { constructor, ...methods } = Object.getOwnPropertyDescriptors(group.prototype);
  Object.defineProperties(ModelViewer.prototype, methods);
}

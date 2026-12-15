import * as THREE from 'three';
import { isHelperMesh, surfaceOptions } from '../../preview_materials.mjs';

export const roots = [];

const HELPERS = /(?:^|_)(?:collider|hitbox|outline|shadowmask)(?:_|$)/i;
export const isHelper = node => isHelperMesh(node, HELPERS);

// 未提供专用管线的游戏按原始材质显示，不猜测眼部图层或专用遮罩。
export function createMaterial(source, meshName, helper, materials, gameStyle) {
  const props = materials?.[source?.name] || {};
  const blend = helper || props._Surface === 1 || props._UseAlpha === 1 ||
    Boolean(source?.transparent || source?.alphaMap);
  const options = surfaceOptions(source, props, { aux: helper, blend });
  if (gameStyle && !helper) return new THREE.MeshToonMaterial(options);
  return new THREE.MeshBasicMaterial(options);
}

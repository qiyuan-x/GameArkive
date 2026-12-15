import * as THREE from 'three';

export function shotNumber(value, fallback, min, max) {
  return Number.isFinite(value) ? THREE.MathUtils.clamp(value, min, max) : fallback;
}

export function frameScale(aspect) {
  return 1 / THREE.MathUtils.clamp(aspect, 0.35, 1);
}

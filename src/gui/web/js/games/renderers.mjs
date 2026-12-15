// 注册游戏渲染管线。缩略图与 3D 视口必须使用同一份配置。
import * as unity from './generic_unity/renderer.mjs';
import * as hsr from './hsr/renderer.mjs';
import * as zzz from './zzz/renderer.mjs';

const renderers = new Map([['generic_unity', unity], ['hsr', hsr], ['zzz', zzz]]);

export function rendererFor(adapterId) {
  return renderers.get(adapterId) || unity;
}

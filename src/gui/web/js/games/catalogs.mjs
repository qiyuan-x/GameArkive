// 列表和交互规则不依赖 WebGL。跨库搜索使用结果自身的游戏类型。
import * as unity from './generic_unity/catalog.mjs';
import * as hsr from './hsr/catalog.mjs';
import * as zzz from './zzz/catalog.mjs';

const catalogs = new Map([['generic_unity', unity], ['hsr', hsr], ['zzz', zzz]]);

export function catalogFor(adapterId) {
  return catalogs.get(adapterId) || unity;
}

import { LoadingManager, Texture } from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';

// Three.js r180 (MIT), vendor/three/LICENSE。仅接受自包含 glTF 2.0 核心格式。
export const MAX_GLB_BYTES = 256 * 1024 * 1024;
const COMPONENT_BYTES = { 5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4 };
const ITEM_SIZE = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4, MAT2: 4, MAT3: 9, MAT4: 16 };

function check(ok) {
  if (!ok) throw new Error('GLB 格式无效、含外部依赖或超出预览限制。');
}

function binarySize(buffer) {
  check(buffer instanceof ArrayBuffer && buffer.byteLength >= 28 && buffer.byteLength <= MAX_GLB_BYTES);
  const header = new DataView(buffer);
  const word = offset => header.getUint32(offset, true);
  const json = word(12);
  const bin = 20 + json;
  check(word(0) === 0x46546c67 && word(4) === 2 && word(8) === buffer.byteLength &&
    word(16) === 0x4e4f534a && json % 4 === 0 && json <= 16 * 1024 * 1024 &&
    bin + 8 <= buffer.byteLength && word(bin + 4) === 0x004e4942 &&
    word(bin) % 4 === 0 && bin + 8 + word(bin) === buffer.byteLength);
  return word(bin);
}

function checkLocal(value) {
  if (!value || typeof value !== 'object') return;
  for (const key of Object.keys(value)) {
    check(key !== 'uri' && key !== 'extensions' && key !== '__proto__');
    checkLocal(value[key]);
  }
}

function checkDocument(doc, bytes) {
  checkLocal(doc);
  const scene = doc.scene ?? 0;
  check(doc.asset.version === '2.0' && !doc.extensionsUsed && !doc.extensionsRequired &&
    Number.isInteger(scene) && doc.scenes?.[scene] && doc.buffers?.length === 1);
  const size = doc.buffers[0].byteLength;
  check(Number.isInteger(size) && size > 0 && size <= bytes && size + 3 >= bytes);
  let total = 0;
  for (const view of doc.bufferViews) {
    const offset = view.byteOffset ?? 0;
    check(view.buffer === 0 && Number.isInteger(offset) && offset >= 0 &&
      Number.isInteger(view.byteLength) && view.byteLength > 0 && offset + view.byteLength <= size);
    total += view.byteLength; // r180 按视图复制，即使区间重叠。
  }
  check(total <= MAX_GLB_BYTES);
  // 稀疏或无视图的访问器也会展开为完整数组，不能仅限制 BIN 长度。
  let decoded = 0;
  for (const { count, type, componentType } of doc.accessors) {
    check(Number.isInteger(count) && count > 0);
    decoded += count * ITEM_SIZE[type] * COMPONENT_BYTES[componentType];
  }
  check(decoded <= MAX_GLB_BYTES && (doc.images?.length ?? 0) <= 128);
  for (const image of doc.images ?? []) {
    check(Number.isInteger(image.bufferView) && doc.bufferViews[image.bufferView] &&
      (image.mimeType === 'image/png' || image.mimeType === 'image/jpeg'));
  }
  for (const { source } of doc.textures ?? []) check(Number.isInteger(source) && doc.images?.[source]);
}

// 解码分配内存前检查 PNG 和 JPEG 帧尺寸。
function dimensions(bytes, mime) {
  const data = new DataView(bytes);
  if (mime === 'image/png') {
    check(data.getUint32(0) === 0x89504e47 && data.getUint32(4) === 0x0d0a1a0a &&
      data.getUint32(8) === 13 && data.getUint32(12) === 0x49484452);
    return [data.getUint32(16), data.getUint32(20)];
  }
  check(data.getUint16(0) === 0xffd8);
  let pos = 2;
  while (pos + 8 < data.byteLength) {
    check(data.getUint8(pos++) === 0xff);
    while (data.getUint8(pos) === 0xff) pos++;
    const marker = data.getUint8(pos++);
    const length = data.getUint16(pos);
    check(marker !== 0xda && length >= 2 && pos + length <= data.byteLength);
    if (marker >= 0xc0 && marker <= 0xc2) return [data.getUint16(pos + 5), data.getUint16(pos + 3)];
    pos += length;
  }
  throw new Error('GLB 内嵌 JPEG 无效。');
}

function localImages(parser, images) {
  // 仅替换 r180 的对象 URL 和 fetch 路径，保留采样、UV 与颜色空间处理。
  // 在 beforeRoot 解码，让错误直接中止加载，避免 loadTextureImage 将坏图转为 null。
  parser.loadImageSource = async index => {
    const texture = new Texture(images[index]);
    texture.userData.mimeType = parser.json.images[index].mimeType;
    texture.needsUpdate = true;
    return texture;
  };
  return {
    name: 'GameArkiveEmbeddedImages',
    async beforeRoot() {
      let pixels = 0;
      for (const { bufferView, mimeType } of parser.json.images ?? []) {
        const bytes = await parser.getDependency('bufferView', bufferView);
        const [width, height] = dimensions(bytes, mimeType);
        pixels += width * height;
        check(width > 0 && height > 0 && width <= 8192 && height <= 8192 && pixels <= 64 * 1024 * 1024);
        const image = await createImageBitmap(new Blob([bytes], { type: mimeType }), {
          premultiplyAlpha: 'none', colorSpaceConversion: 'none',
        });
        images.push(image);
        check(image.width === width && image.height === height);
      }
    },
  };
}

export async function parseGlb(buffer) {
  const bytes = binarySize(buffer);
  const manager = new LoadingManager();
  manager.setURLModifier(() => { throw new Error('GLB 不允许引用外部资源。'); });
  const images = [];
  const resources = new Set();
  const dispose = () => {
    for (const resource of resources) resource.dispose();
    resources.clear();
    for (const image of images) image.close();
    images.length = 0;
  };
  const loader = new GLTFLoader(manager);
  loader.register(parser => {
    checkDocument(parser.json, bytes);
    return localImages(parser, images);
  });
  try {
    const { scene, scenes, animations } = await loader.parseAsync(buffer, '');
    // 视口可能临时切白模。记录所有场景的初始资源，不处置宿主后来换入的材质。
    for (const root of scenes) root.traverse(node => {
      if (node.geometry) resources.add(node.geometry);
      if (node.skeleton) resources.add(node.skeleton);
      if (!node.material) return;
      for (const mat of [node.material].flat()) {
        resources.add(mat);
        for (const value of Object.values(mat)) if (value?.isTexture) resources.add(value);
      }
    });
    return { root: scene, clips: animations, dispose };
  } catch (error) {
    dispose();
    throw error;
  }
}

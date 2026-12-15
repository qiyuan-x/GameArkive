# 第三方组件与资料来源

[根许可证](LICENSE)只覆盖 GameArkive 的项目代码，不替代以下组件的许可证，也不适用于游戏资产。

## 读取器

[AnimeStudioUltimate](https://github.com/LegionInstaller/AnimeStudioUltimate)（[MIT](https://github.com/LegionInstaller/AnimeStudioUltimate/blob/ultimate/LICENSE)）提供资源读取、模型转换与 FBX 支持，上游为 [Escartem/AnimeStudio](https://github.com/Escartem/AnimeStudio)。感谢 [RazTools/Studio](https://github.com/RazTools/Studio)、[Perfare/AssetStudio](https://github.com/Perfare/AssetStudio) 及早期贡献者。图像编码使用 [SkiaSharp](https://github.com/mono/SkiaSharp)。读取器依赖的 [FBX SDK](https://aps.autodesk.com/developer/overview/fbx-sdk) 及原生库遵循各自的条款，不由本项目 MIT 许可证覆盖。

读取器与 .NET 运行时版本及校验值见 [构建依赖](scripts/dependencies.json)。源码仓库不提交二进制依赖；便携版保留读取器、运行时和 Python 组件的许可及声明。

## 本地查看器

| 组件 | 用途 | 许可 |
| --- | --- | --- |
| [Three.js r180](https://github.com/mrdoob/three.js/tree/r180) | WebGL、FBXLoader、OrbitControls、NURBS | [MIT](src/gui/web/vendor/three/LICENSE) |
| [fflate 0.8.2](https://github.com/101arrowz/fflate/tree/v0.8.2) | FBX 压缩数据读取 | [MIT](src/gui/web/vendor/three/addons/libs/fflate.LICENSE) |
| [@pixiv/three-vrm-materials-mtoon 3.6.1](https://github.com/pixiv/three-vrm) | 卡通材质与描边 | [MIT](src/gui/web/vendor/mtoon/LICENSE) |
| [pywebview](https://github.com/r0x0r/pywebview) | Windows 窗口与本地网页交互 | [BSD-3-Clause](https://github.com/r0x0r/pywebview/blob/6.2.1/LICENSE) |

[proxy_tools](https://github.com/jtushman/proxy_tools) 的声明见[上游许可](docs/licenses/proxy_tools.LICENSE)。前端依赖随源码离线提供，保留原始版权声明。桌面窗口使用系统的 Microsoft Edge WebView2。

绝区零的材质预览参考 Teyvat0 的 [zzz-toon-plugin](https://github.com/Teyvat0/zzz-toon-plugin) 和 [zzz-toon-shader](https://github.com/Teyvat0/zzz-toon-shader) 公开资料中的材质分区、贴图通道、脸部阴影、发丝高光与描边思路。预览用 Three.js 独立实现，未打包插件、Blender 节点组或角色素材。

## 名称与编号

图鉴、名称与编号的核对来源见[资料清单](docs/COLLECTIONS.md#核对来源)。此类对照资料、商标及游戏内容不因项目采用 MIT 而转为 MIT。引用资料链接不代表获得转载许可。例如 [StarRailRes](https://github.com/Mar-7th/StarRailRes) 标注 AGPL-3.0；不应将其数据文件作为本项目原创代码重新授权。不要随提交附带第三方导出表、游戏目录、模型、贴图、光锥原图或录屏。

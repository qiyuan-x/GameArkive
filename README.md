# GameArkive

PC端本地游戏资源管理与查看器，用于学习资源索引、骨骼动画和实时渲染。支持《绝区零》《崩坏：星穹铁道》及部分 Unity 资源的增量扫描、检索、模型与动作预览、贴图查看和本地导出。

![绝区零 3D 模型查看器：星见雅的外观、动作与镜头切换](docs/screenshots/viewer.png)

<details>
<summary>查看更多界面：资源库、骨骼与图层</summary>

![资源库：按游戏和分类浏览代理人封面](docs/screenshots/library.png)

![骨骼与图层：查看挽昼的骨架及各部件的可见性](docs/screenshots/layers.png)

</details>

## 使用

- **运行**：Windows 10/11 x64，需 WebView2。将发布版 `GameArkive-版本号-win-x64.zip` 解压到可写目录，双击 `GameArkive.exe`。
- **添加游戏**：点击左侧游戏列表旁的 `+`打开设置界面，选择本地游戏目录。
- **卸载**：退出程序，删除整个解压目录。设置、索引和预览缓存都在 EXE 同级的 `data` 文件夹中，删除前请备份需要保留的内容。

## 源码构建

Windows x64，安装 Python 3.12 x64、.NET 9 SDK 和 WebView2。在项目根目录打开 PowerShell：

```powershell
python -m pip install -r requirements.txt
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_bridge.ps1
python -B run.py
```

打包：

```powershell
python -m pip install pyinstaller==6.19.0
python -B scripts/build_portable.py
```

## 使用边界

- 本项目为非官方学习与研究工具，与游戏开发商、发行商无隶属、合作或授权背书关系。游戏名称、商标及资产归各自权利人所有。
- 只处理你有权访问和使用的本地文件。项目不提供游戏包、资产下载或分发服务。能预览或导出不等于获得使用、改编或传播许可。
- 请遵守适用法律、游戏用户协议和权利人规定。不得利用本工具未经许可批量提取、上传、出售或重新分发游戏资产，也不得用于侵权、盗用、作弊、规避访问限制等不当活动。
- 软件按现状提供，不保证兼容性、解析准确性或数据完整性。请自行备份文件，并对操作及后续使用负责。

## 许可与致谢

项目代码采用 [MIT 许可证](LICENSE)，不包括第三方组件和游戏资产。

参考 [AnimeStudio](https://github.com/Escartem/AnimeStudio) 和 [zzz-toon-plugin](https://github.com/Teyvat0/zzz-toon-plugin)。

# ComfyUI 启动器

在 Windows 上启动、停止和重启 ComfyUI，切换整合包环境，管理插件、Python 库和外置模型库。首页、插件管理和 Python 库管理使用 v1.1.2 的实拍截图，其余截图展示示例操作。点击图片可查看原图。

**下载 Windows 版** · 在发布页的「Assets」下载 `ComfyUI-Launcher-v….zip`，解压后双击 `ComfyUI启动器.exe`。使用已有整合包时，可将启动器放在包含 `ComfyUI/` 的整合包目录，方便自动识别。[GitHub Releases](https://github.com/MieMieeeee/ComfyUI-Mie-Package-Launcher/releases/latest)

[![ComfyUI 运行中的启动器首页，显示当前环境、启动选项、停止、重启与快捷目录](readme_assets/launch-home.png)](readme_assets/launch-home.png)

## 首次使用

1. 打开「启动与更新」，检查顶部「当前环境」显示的根目录和 Python 路径。
2. 如果路径为空或有多套整合包，点击「管理环境」，用「新增环境」或「编辑选中」设置路径。「ComfyUI 根目录」选择包含 `ComfyUI/` 子文件夹的那一层。「Python 路径」选择这套环境使用的 `python.exe`，便携版通常位于 `python_embeded/`。
3. 回到首页，在「当前环境」下拉框选中要用的环境，点击「一键启动」。默认端口为 `8188`，也可在「启动控制」里修改。切换环境前请先停止当前运行的 ComfyUI。

## 启动与更新

### 启动、停止和重启

![运行态右侧按钮，点击主块停止，点击左下角重启](readme_assets/launch-running.png)

| 按钮 | 用法 |
| --- | --- |
| 一键启动 | 使用当前环境和屏幕上的启动选项启动 ComfyUI。 |
| 启动中 · 点击停止 | 转圈表示服务正在启动。需要取消时可点击主块。 |
| 正常运行 · 点击停止 | 点击主块停止 ComfyUI。 |
| 重启 | 运行时出现在左下角。ComfyUI 队列空闲时可以直接重启。 |
| 同时启动 | 安装进阶服务后显示。勾选要随 ComfyUI 启动的服务。ComfyUI 已运行时，可以在弹窗里点击「启动所选服务」。 |
| 常见问题 / 打包日志 | 打开 FAQ，或把启动器与 ComfyUI 的日志打成 ZIP，方便反馈问题。 |
| 快捷目录 | 打开根目录、日志、输入、输出、插件、工作流或模型所在位置。 |

### 启动选项

| 选项 | 作用 |
| --- | --- |
| 运行模式 / 显卡 | 选择 GPU 或 CPU。多显卡环境可指定使用的显卡。 |
| 端口号 / 允许局域网访问 | 设置 Web 界面端口。勾选后，局域网其他设备也可访问 ComfyUI 和进阶服务。 |
| 显存策略 / 注意力优化 | 控制显存分配和注意力计算方式。可以先用默认值，遇到显存不足或需要特定后端时再调整。 |
| 自动打开浏览器 | 选择默认浏览器、自定义浏览器，或启动后不自动打开。 |
| 额外选项 / 环境变量 | 给 ComfyUI 追加命令行选项，或给它的进程设置环境变量。 |
| 快速 FP16 累加 / 快速磁盘加载 | 分别调整计算精度与速度取舍，以及动态加载时的磁盘使用方式。 |
| 禁用 pinned 内存 / 禁用动态显存 | 调整锁页内存或动态显存管理，适合排查内存与显存问题。 |
| 禁用 API 节点 / 禁用所有插件 | 关闭 API 节点，或临时停用自定义节点以排查插件冲突。 |
| 启用资源系统 / 显示 ComfyUI 命令行窗口 | 启用支持该功能的 ComfyUI 资源索引，或在独立窗口查看运行输出。 |

「环境配置」里的 **HF 镜像源**用于 Hugging Face 下载，**GitHub 代理**用于 GitHub 拉取与相关下载，**PyPI 代理**用于 Python 包安装。使用本地代理软件时，在「本地代理」填写它的 HTTP 地址，并用「测试连接」检查端口。

### 更新 ComfyUI

首页「版本与更新」会显示内核、前端、模板库、Python、Torch、Git 和显卡驱动信息。

- **刷新**重新读取当前环境的版本信息。
- **更新**更新 ComfyUI 内核、前端和模板库。勾选「同时更新依赖库」会按内核要求同步 Python 依赖。
- **仅更新到稳定版**使用稳定版发布标签。需要切到某个提交时，打开「内核版本管理」，在提交历史中选择目标提交，再点击「切换到所选提交」。
- **超时**设置更新任务的等待时间。拉取内核较慢时可适当调长。

## 进阶服务

![进阶服务页面，显示 WebUI 工作台的端口、仓库源、启动和更新按钮](readme_assets/advanced-services.png)

在「进阶服务」顶部切换 **WebUI 工作台**、**OpenJutsu** 或 **H3 短剧工作台**。首次使用时按页面提示下载服务、安装依赖。已安装的服务可在对应页单独启动，也可在首页通过「同时启动」加入 ComfyUI 的启动流程。

以 WebUI 工作台为例，「工作台端口」决定访问地址，「仓库源」决定从哪里下载和更新。「一键启动」启动工作台，运行后可点击「打开网页」。服务自己的输出显示在本页「实时日志」区。

## 插件和 Python 库

### 插件管理

[![插件管理页面，显示统计、筛选、选中插件和批量操作按钮](readme_assets/plugin-management.png)](readme_assets/plugin-management.png)

先为当前环境配置 ComfyUI 根目录，再进入「插件管理」。

- **刷新列表**重新扫描本地插件。**检查更新**查询可用的远端更新，**更新全部**或**更新选中**执行更新。
- 检查期间可把进度窗口切到「后台运行」，再到左侧「后台任务」查看进度或找回窗口。
- **搜索安装**按名称找插件，**URL安装插件**用仓库地址安装。也可以用「Git」「CNR」「本地」「可更新」「已禁用」筛选已安装列表。
- 勾选插件后可以批量启用、禁用或卸载。更新完成后按结果提示操作，必要时重启 ComfyUI 以加载改动。

### Python 库管理

[![Python 库管理页面，显示当前 Python 和 pip 版本，以及安装、搜索、升级和卸载入口](readme_assets/python-packages.png)](readme_assets/python-packages.png)

顶部的 Python 和 pip 版本对应当前环境。输入包名或粘贴完整的 `pip install` 命令后点击「安装」。搜索框用于筛选已装包，列表右侧的「升级」和「卸载」作用于对应的包。「刷新列表」重新读取已安装版本。

## 外置模型库

![外置模型库管理页面，显示主库、备用库和目录映射](readme_assets/external-model-libraries.png)

1. 打开「外置模型库管理」，点击「添加库」，选择包含 `checkpoints/`、`loras/` 等分类子目录的模型库根目录。
2. 用「启用此库」控制是否加载该目录，用「作为默认库」指定默认库。
3. 修改配置或增删分类目录后，点击「刷新/应用更改」，核对下方的映射列表，再重启 ComfyUI。映射保存到 `ComfyUI/extra_model_paths.yaml`。

「仅使用内置」会停用外置库。「恢复配置」可从备份恢复，「移除所选」只移除对应的库配置。

## 更新启动器

打开 **关于 → 启动器 → 检查更新**。发现新版本后，选好下载源，点「立即更新」。下载完成后点击「重启启动器」应用更新。

![发现新版本弹窗，显示当前和最新版本、下载源以及立即更新按钮](readme_assets/launcher-update.png)

Gitee 可用时默认选中 Gitee，也可切换到 GitHub 直连或已配置的 GitHub 镜像。无法在线更新时，可以从发布页下载新版。[GitHub Releases](https://github.com/MieMieeeee/ComfyUI-Mie-Package-Launcher/releases/latest)

## 实时日志与排查

![ComfyUI 实时日志页面，显示日志级别高亮、可点击的链接和日志工具栏](readme_assets/live-logs.png)

到「ComfyUI 实时日志」查看启动过程、工作流输出和错误。`[INFO]`、`[WARN]`、`[ERROR]` 用不同颜色标记，日志里的网页地址可以直接打开。

- **暂停**让屏幕暂时停止滚动，恢复后继续显示新日志。**自动换行**方便看长行，**新日志提醒**会在你切到其他页面时标记侧栏入口。
- **复制路径**、**打开日志文件**和**保存为…**可用来定位或导出日志。反馈时也可回到首页点「打包日志」。

如果启动器窗口本身闪退，可附上 `launcher/crash.log` 和 `launcher/launcher.log`。「系统设置」里可以管理运行环境、窗口和托盘行为，以及界面渲染模式。[常见问题](https://dcn8q5lcfe3s.feishu.cn/wiki/ELY2wwPgciIA56kS3eBciY4RnPd)

## CLI 与开发

打包版的 `ComfyUI启动器-CLI.cmd` 可在终端执行 `status --json`、`start`、`stop`、`restart` 等命令，默认使用 GUI 当前激活的环境。[CLI 参考](cli.md) · [Agent 操作指南](AGENTS.md)

源码入口为 `python __main__.py`。在开发环境中执行 `python -m pytest` 运行测试，执行 `python build.py` 构建 Windows EXE。[构建指南](BUILD.md) · [服务接口](docs/ServiceInterfaces.md) · [自动更新设计](docs/auto-update.md)

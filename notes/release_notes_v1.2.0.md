## ComfyUI 启动器 v1.2.0

### What's new
- Switch to English in the sidebar and select **Restart now**. ComfyUI keeps running. Existing installations keep their language preference.
- Choose GitHub or Gitee as the preferred update source in **About**. English defaults to GitHub and Chinese to Gitee.
- Choose Latest or Nightly when installing plugins. This release fixes plugin management with packaged ComfyUI-Manager 4.7 and prevents stable core updates from rolling back patch releases.
- To upgrade manually, close the launcher, extract the ZIP and replace the EXE and CLI wrapper. Keep your existing `launcher` folder.

### 下载与升级
- 已使用 v1.1.3 的用户，可在「关于 → 启动器 → 检查更新」中直接升级。
- 手动升级时，请退出启动器，解压 `ComfyUI-Launcher-v1.2.0.zip`，替换原目录中的 `ComfyUI启动器.exe` 和 `ComfyUI启动器-CLI.cmd`，保留原有的 `launcher` 配置目录。
- SHA-256 `fee8ceefb343feda81d37db862645a96e28dfd892df439d2cebdb32a3c2ddffe`

### 中英文界面
- 启动器现在支持简体中文和 English，语言资源随 EXE 提供，切换时无需联网。全新安装默认跟随系统，已有配置的用户升级后继续使用中文。
- 在侧栏底部或「系统设置 → 语言 / Language」选择语言，点击「立即重启」后启动器自动以新语言打开。切换语言不会重启 ComfyUI，也不会切换环境。
- 英文界面覆盖启动与更新、进阶服务、插件和 Python 库管理、后台任务、版本与模型管理、系统设置、关于页、托盘和常用弹窗。第三方日志、用户命名与命令行输出保留原文。
- 支持读取双语公告和签名更新说明。只有中文内容时，英文界面保留中文原文并提示。

### 启动器自动更新
- 在「关于 → 启动器」新增更新源选择。默认中文优先 Gitee，英文优先 GitHub，也可以手动指定优先站点。启动时自动检查、手动检查和默认下载都使用该设置。
- 首选站点无法连接、缺少更新索引或传输中断时，自动从另一站点检查。签名校验失败时停止更新。下载前仍可临时切换来源。
- 修复不同设置可能相互覆盖的问题。更新源保存失败时保留原选项，并提示检查配置文件的格式和写入权限。

### ComfyUI 内核更新
- 修复“仅更新到稳定版”遗漏补丁版本、可能把已安装的新版退回旧版的问题（#115）。现在按远端 Git 标签选择最新稳定版，更新后核对实际提交。仍可在内核版本管理中手动切换历史版本。

### 插件管理
- 修复新版 Windows 便携包已安装 ComfyUI-Manager 4.7 却无法安装和更新插件的问题（#116）。同时兼容传统目录版。在 Python 包版 Manager 下，「更新全部」仅更新已启用的 Git 和 CNR 插件，不触发内核更新。
- 在尚未建立索引缓存的便携包中，搜索安装可使用 Manager 随包提供的 Git 插件列表。
- 突出显示「更新选中」。根据勾选插件的当前状态自动置灰不适用的启用或禁用按钮，混合勾选时只处理需要切换状态的插件。
- 更新后显示新旧版本号。版本号相同的 Git 插件会核对提交记录，版本未变时明确提示。修复更新后列表仍显示旧版本的问题。
- 在「插件管理 → 搜索安装」中，可选择 Latest 正式版或 Nightly 开发版。默认选中 Latest，并显示插件索引中的正式版版本号。
- 仅提供开发版的插件会自动选中 Nightly。只有仓库地址的插件仍由 ComfyUI-Manager 决定安装版本。
- 安装后会核对实际安装的是正式版还是开发版。如果与所选版本类型不符，启动器会提示检查安装输出。

### 界面显示
- 在「关于 → 作者」顶部新增个人主页入口。点击网址或「访问我的主页」即可查看教程、作品和开源项目。视频平台、代码和知识库集中展示。模型库仅提供夸克网盘入口，整合包和工作流仍可从夸克网盘或百度网盘下载。
- 修复不同缩放比例的双屏重新连接后，启动器仍按另一台显示器的比例绘制、内容缩在左上角的问题。启动器会核对 Windows 窗口所在的显示器和绘制尺寸，漏收显示变化通知时也会自动检查。

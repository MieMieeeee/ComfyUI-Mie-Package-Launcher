# 启动器自动升级

启动器支持 Windows 便携版自升级。程序启动后会在后台检查当前通道，找到新版时由用户确认下载和重启。新版窗口进入 Qt 事件循环并报告预期的版本号后，更新才算完成。安装失败时，更新进程恢复旧 EXE、CLI 入口和更新前的配置，再重新打开旧版。更新结果写入 `launcher/update/upgrade.log`。

## 索引地址

| 用途 | Gitee 资源仓库路径 | 载荷 |
| --- | --- | --- |
| 已发布的旧稳定版 | `launcher/updates/index.json` | 过渡版 EXE |
| 已发布的旧测试版 | `launcher/updates/test/index.json` | 测试过渡版 EXE |
| 支持 ZIP 的稳定版 | `launcher/updates/v2/index.json` | 签名索引中的 ZIP |
| 支持 ZIP 的测试版 | `launcher/updates/v2/test/index.json` | 签名索引中的 ZIP |

旧启动器只会处理单独的 EXE。旧索引可以指向 GitHub Releases 或可信的 HTTPS 镜像，Gitee 仓库只提交 JSON。两个旧索引可以一直指向相应过渡版。

新版索引的 Ed25519 签名覆盖版本号、通道、下载地址、文件大小和 SHA-256。启动器内置公钥并依此校验版本索引。把同一份 ZIP 上传到 GitHub Release 和 Gitee Release 后，更新弹窗会显示两个下载源。存在 GitHub 下载地址时，还可以选择 GitHub 镜像。镜像优先使用首页配置的 HTTPS GitHub 代理，无可用配置时使用 gh-proxy。某个下载源失败后，用户可在弹窗内切换来源重试。

现有 Release ZIP 可作为更新包，安装时仅提取 `ComfyUI启动器.exe` 和 `ComfyUI启动器-CLI.cmd`。

## 构建与生成索引

1. 由发布方保管 Ed25519 私钥。索引工具接收含 32 字节私钥种子的十六进制文本文件。正式构建默认内置稳定通道的验签公钥。测试构建如需验证签名，用 `COMFYUI_LAUNCHER_UPDATE_PUBLIC_KEY` 把对应的 64 位十六进制公钥传给 `build.py`。在项目构建用的 `.venv` 内按 `requirements.txt` 安装依赖。
2. 使用 `build.py --test --version vX.Y.Z` 构建过渡版和更高版本。将过渡 EXE 上传到 GitHub Release。把同一份启动器 ZIP 上传到 GitHub Release 和 Gitee Release，核对两个下载地址和线上资产的 SHA-256 后再生成索引。过渡版和后续版本内置同一通道的公钥。
3. 生成旧索引及新索引。`$githubReleaseUrl` 和 `$giteeReleaseUrl` 是从两处 Release 复制的 ZIP 附件直链。弹窗有 Gitee 时默认选中 Gitee。缺少 Gitee 时使用 `--url` 提供的地址作为默认下载源。

```powershell
python launcher_update_index.py --channel legacy --version v1.0.21 --artifact ./transition.exe --url https://example.org/transition.exe --output ./legacy-index.json
python launcher_update_index.py --channel test --version v1.0.22 --artifact ./launcher.zip --url $giteeReleaseUrl --mirror $githubReleaseUrl --signing-key ./release-key.hex --output ./signed-index.json
```

先发布测试索引，用已发布旧版验证 EXE 过渡、新版 ZIP、配置保留和启动失败回滚。通过后再使用正式通道产物生成并发布稳定索引。旧的 `upgrade_exe.py` 对应早期把 EXE 提交到 Gitee 仓库的流程。

安装时遇到进程退出超时、文件被占用或未达到 GUI 就绪条件，可查看 `launcher/update/upgrade.log`。有未完成的更新时，重新打开启动器会恢复已中断的替换。

# 打包构建与目录结构

本文说明 **ChaoxingPilot** 的便携发行版目录结构、源码仓库结构、`build_exe.py` 构建参数以及瘦身优化细节。

---

## 一、便携发行版目录结构（`dist/ChaoxingPilot/`）

```text
ChaoxingPilot/
├── ChaoxingPilot.exe              # 可见：主程序（10.44 MB，冷启动 <1 秒）
├── .internal/                    # 隐藏属性 +h：精简后的 Python / Qt / CV / ONNX 运行库
│   ├── assets/fonts/             #   构建期子集化 MiSans 字体（Regular / Medium）
│   └── fonts/
│       └── SourceHanSansCN-Normal.otf  # 内置 cxsecret 解密基准字体
├── data/                         # [Lite 首次运行后按需生成 / Full 预置]
│   ├── tikuAdapter/              #   [Full 或导入/下载后] tikuAdapter.exe / LICENSE / README.md / tiku.db
│   ├── answer_cache.json         #   [运行时生成] 本地 JSON 答案缓存
│   ├── pending_sync.jsonl        #   [运行时生成] 失败回写补偿队列
│   └── browser_profile/          #   [运行时生成] Edge 无头兜底独立配置目录
├── config.json                   # [运行时生成] 账号偏好、任务选项、题库与 LLM 配置
├── cookies.json                  # [运行时生成] 登录会话 Cookie 持久化
└── logs/                         # [运行时生成] app_YYYYMMDD.log、tikuAdapter.log、edge_fallback.log、startup_error.log
```

- **Lite 精简版**：首次解压后根目录默认视图仅见 **`ChaoxingPilot.exe`** 一个可见文件（`.internal/` 为隐藏目录）。
- **Full 完整版**：根目录可见 **`ChaoxingPilot.exe`** 与 **`data/tikuAdapter/`**。
- **TikuAdapter 扩展包**：内含 `data/tikuAdapter/` 目录，直接解压到程序同目录（或在 GUI 设置页点击「导入本地程序」）即可生效。
- **100% 便携**：所有路径均锚定于可执行文件 / 脚本所在目录（`app_paths.get_app_dir()`），不依赖 `cwd`，不写 `%APPDATA%` 或 `%TEMP%`。

---

## 二、开发源码目录结构

```text
ChaoxingPilot/
├── .github/
│   ├── ISSUE_TEMPLATE/
│   │   └── bug_report.md         # GitHub Bug 反馈模板
│   └── workflows/
│       ├── ci.yml                # Push / PR 自动运行单元测试
│       └── release.yml           # 标签 v* / 手动触发云端构建、验收并发布 Release
├── scripts/
│   └── fetch_tiku_adapter.py     # 云端拉取官方 TikuAdapter 并校验 SHA256
├── .gitignore                    # 忽略个人配置、Cookie、日志、构建产物、venv 与第三方二进制
├── .gitattributes                # 文本换行符与二进制文件属性规则
├── LICENSE                       # MIT 开源协议
├── README.md                     # 精简主页与技术流示意
├── CHANGELOG.md                  # 更新日志
├── config.example.json           # 无凭据默认配置模板
├── requirements.txt              # Python 依赖清单
├── gui.py                        # PySide6 + Fluent Widgets 桌面 GUI 入口（Named Mutex 单实例锁、异常钩子、自检模式）
├── ui/                           # Fluent GUI 模块（theme / controller / main_window / views / dialogs）
├── assets/
│   ├── app.ico                   # 多尺寸应用图标
│   └── fonts/                    # 原始完整 MiSans 界面字体（打包期只读取，不修改源文件）
├── build_exe.py                  # 便携版构建、MiSans 字体子集化、Lite / Addon / Full 打包与校验脚本
├── ChaoxingPilot.spec             # PyInstaller onedir 配置（contents_directory=".internal" + 瘦身过滤）
├── chaoxing.py                   # 超星纯协议核心引擎
├── tiku_engine.py                # 多题库链 + LLM + 选项匹配 + TikuAdapter 回写与补偿队列
├── adapter_manager.py            # 内置 tikuAdapter 托管、SSO 免密后台、本地导入与在线下载
├── config_manager.py             # config.json 类型化配置、线程锁与原子落盘（BOM 兼容与损坏备份）
├── app_paths.py                  # 同目录路径管理与按日滚动日志
├── edge_fallback.py              # 本机 Edge 懒加载静默 CDP 兜底播放器（零额外依赖）
├── slider_gap.py                 # 滑块验证码缺口识别模块
├── tikuAdapter/                  # 源码开发模式默认目录（已忽略，由 CI/本地按需通过 scripts/fetch_tiku_adapter.py 拉取；打包脚本拷入 dist/.../data/tikuAdapter/）
├── fonts/
│   └── SourceHanSansCN-Normal.otf # cxsecret 解密基准字体源（已清理未用字体）
├── doc/                          # 架构说明、打包与目录说明、常见问题
└── tests/                        # 单元测试、offscreen Qt GUI 测试与端到端集成测试（71 项）
```

---

## 三、`build_exe.py` 构建与打包命令

```powershell
# Full 完整版（含 data/tikuAdapter/，依赖收拢至隐藏目录 .internal/）
venv\Scripts\python.exe build_exe.py

# Lite 精简版（不含 data/tikuAdapter/）
venv\Scripts\python.exe build_exe.py --without-adapter

# 单独打包 TikuAdapter 扩展包（输出 TikuAdapter-Addon.tar.gz）
venv\Scripts\python.exe build_exe.py --adapter-pack

# 一次性产出并校验全部 3 个 .tar.gz 分发包 + SHA256SUMS.txt
venv\Scripts\python.exe build_exe.py --all-variants
```

| 参数 | 说明 |
| :--- | :--- |
| `--without-adapter` | 构建 Lite 精简版（不拷贝 `data/tikuAdapter/`，清理顶层 `data/`） |
| `--adapter-pack` | 将干净的 `data/tikuAdapter/` 单独打包为 `TikuAdapter-Addon.tar.gz`（不含 `tiku.db` / 日志） |
| `--all-variants` | 单次运行依次生成并校验 Lite、Addon、Full 全部 `.tar.gz` 压缩包与 `SHA256SUMS.txt` |
| `--tar-gz` / `--targz` | 生成 `.tar.gz`（默认发行格式，纯 Python 标准库零外部依赖，兼容 Windows 10/11 原生 `tar`） |
| `--zip` | 可选：本地按需额外生成 `.zip` 压缩包 |
| `--package` | 按发行默认格式打包（等价于 `--tar-gz`，可叠加 `--zip`） |
| `--use-current-python` | 跳过自动切换本地 `venv/`，直接使用当前 Python 解释器（CI 环境自动生效） |
| `--archive-only` | 跳过 PyInstaller 编译，直接校验并归档当前干净的 `dist/ChaoxingPilot/` |
| `--no-subset` | 跳过构建期 MiSans 字体子集化，打入原始完整字体 |

### 云端自动构建与发布 Release

仓库已配置 GitHub Actions，**无需在本地保留编译产物或将 `tikuAdapter.exe` 提交入库**：

1. **推送标签自动发版**：执行 `git tag v1.0.0 && git push origin v1.0.0`，`release.yml` 会在 `windows-latest` Runner 上依次完成：
   - 安装依赖（Python 3.12 + `pip` 缓存）；
   - 通过 `scripts/fetch_tiku_adapter.py` 拉取上游官方 `windows_amd64.tar.gz` 并核验 `checksums.txt` 的 SHA256；
   - 执行全量单元测试（`offscreen` 模式，失败则中断发版）；
   - 运行 `python build_exe.py --all-variants --use-current-python` 生成 `ChaoxingPilot-Lite.tar.gz`、`TikuAdapter-Addon.tar.gz`、`ChaoxingPilot.tar.gz` 与 `SHA256SUMS.txt`；
   - 实机解压 Lite 与 Full 版并运行 `--self-check`（含 `TikuAdapter`、Edge 兜底与 `.internal/` 自动隐藏自愈校验）；
   - 自动创建 GitHub Release 并上传全部归档与校验文件。
2. **手动触发**：在 GitHub 仓库 **Actions → Build & Release → Run workflow** 中可指定 `tag_name`、`tiku_adapter_tag`、`draft`、`prerelease`；留空 `tag_name` 会自动生成草稿预览 Release。
3. **日常 CI**：`ci.yml` 在每次 Push 至 `main`/`master` 或发起 PR 时自动运行单元测试。

---

## 四、瘦身优化明细

相比未优化基线（解压 **570.44 MB** / ZIP **302.99 MB**），当前 Full 解压 **~310 MB**、Lite 解压 **~269 MB**，并统一使用标准库 `.tar.gz`（固实流压缩，免装 `7z`）：

1. **基准字体收拢**：仅保留 `SourceHanSansCN-Normal.otf` 并打入 `.internal/fonts/`，剔除未引用的 11 个额外字体（省 **82.26 MB**）。
2. **`ddddocr` 模型裁剪**：`DdddOcr(show_ad=False)` 仅加载 `common_old.onnx`，剔除未使用的 `common.onnx` 与 `common_det.onnx`（省 **70.78 MB**）。
3. **OpenCV FFmpeg 剔除**：滑块识别仅处理静态图像，剔除 `opencv_videoio_ffmpeg*.dll`（省 **39.26 MB**）。
4. **PySide6 DLL / 插件 / 语言包裁剪**：剔除 `Qt6Quick`、`Qt6Qml`、`Qt6Pdf`、`Qt6OpenGL`、`Qt6VirtualKeyboard`、`opengl32sw.dll`、`qtiff`/`qdirect2d`/`qpdf` 等未用插件；`PySide6/translations/` 仅留 `qtbase_zh_CN.qm`（保留完整 `qfluentwidgets` i18n）。
5. **PIL AVIF 解码器剔除**：移除 `_avif*.pyd`（省 **7.53 MB**）。
6. **MiSans 字体构建期子集化**：使用 `fontTools.subset` 将子集输出到 `build/subset_fonts/`（保留 `hinting`、GB2312 全部常用字、ASCII、标点及项目源码所有字符，**15.48 MB → 3.29 MB**），不修改原 `assets/fonts/MiSans-*.ttf`。
7. **禁用 UPX**：`upx=False`，避免叠加压缩无收益且易触发杀软误报。

> **无 GPU / 远程桌面兼容提示**：如在极少数无 GPU 纯软件渲染环境中遇到图形显示异常，只需在 [ChaoxingPilot.spec](../ChaoxingPilot.spec) 的 `_DROP_LIB_NAMES` 中移除 `"opengl32sw.dll"` 后重新运行 `build_exe.py` 即可。

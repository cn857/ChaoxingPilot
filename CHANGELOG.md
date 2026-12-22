# 更新日志（Changelog）

本项目的主要变更按功能阶段记录如下。

## [Unreleased]

## [v1.1.0] - 2026-12-22

### 新增与优化
- **任务完成系统通知**：复用系统托盘原生 Toast 通知（零新增依赖），前后台及托盘均会提醒（防窗口被遮挡漏看）；区分正常完成（显示完成课程数与用时）与异常中断（显示简短错误原因），手动停止或退出软件时不打扰；点击通知可一键唤醒主窗口并跳转至「运行监控」页（若当前停留在存在未保存 LLM 修改的设置页则不强行切走）。设置页「视频兜底与通用」提供「任务完成时弹出系统通知」开关（`ui.notify_on_finish`，默认开启）。

## [v1.0.0] - 2026-12-22

### 品牌与命名
- **项目更名**：正式更名为 **ChaoxingPilot**（窗口/托盘标题、单实例锁、构建脚本、`ChaoxingPilot.spec` 及发行包名统一更新）。
- **云端构建与 `.tar.gz` 发行**：取消 `.7z`，统一改用纯标准库 `.tar.gz`（含 `SHA256SUMS.txt`）；新增 `scripts/fetch_tiku_adapter.py`、`scripts/render_release_notes.py` 与 GitHub Actions（`ci.yml` / `release.yml`），支持推送 `v*` 标签或手动触发云端拉取、单测、打包、实机自检，并从 `CHANGELOG.md` 自动渲染 Release 说明（含动态体积、上游 `tikuAdapter` 版本与折叠 SHA256）。

### 新增与优化
- **题库默认优先级与 LLM 未保存防呆**：
  - 将无需 Key / 免安装的免费公共题库 `TikuGo` 设为默认启用的首位题库源（默认链：`["TikuGo", "TikuAdapter", "AI"]`），标签明确标注「免费公共题库」；老配置自定义排序保持不变。
  - 「题库源与 LLM 链」页新增基于快照比对的未保存修改检测：底部保存栏琥珀色常驻高亮、按钮加 `*` 标记、单模型测试成功附带保存提醒，切换 Pivot 子页或侧边栏导航离开时弹出三按钮确认（保存并离开 / 暂不保存继续离开 / 留在当前页）。
  - 课程页静默保存不再覆盖设置页的未保存提示状态。
- **桌面 GUI**：基于 **PySide6 + PySide6-Fluent-Widgets** 重构，内置 **MiSans** 字体（构建期子集化并保留 hinting）、锐化 Fluent 下拉/右键/系统托盘菜单、完整中文编辑右键菜单（含密码框）及防聚焦跳动平滑滚动。
- **LLM 与题库工具**：支持多模型 OpenAI 兼容链、免 Key 本地 Ollama / LM Studio、自动获取模型列表（可搜索下拉）及单模型实时测试（不污染未保存配置）。
- **`TikuAdapter` 联动与拆包**：
  - 默认收拢至 `data/tikuAdapter/`（兼容旧版根目录 `tikuAdapter/`）。
  - 支持 **Lite 精简版**、**TikuAdapter 扩展包**、**Full 完整版** 三种 `.tar.gz` 发行包（附带 `SHA256SUMS.txt`）。
  - GUI 新增「导入本地程序（`.exe` / `.zip` / `.tar.gz`）」与「在线下载安装」（支持官方 Release `.tar.gz` 自动解析、防 Zip-Slip / Tar-Slip 校验、镜像回退、代理复用、进度条与取消）。
  - 「打开 Web 后台」支持本机一次性 HTTP SSO 免密自动登录。
  - 无 Adapter 模式 20s TTL 快速跳过，仅写本地缓存不堆积 `pending_sync.jsonl`，状态文案中性化（`可选未装`）。
- **视频兜底与倍速**：新增 `1.0x / 1.25x / 1.5x / 1.75x / 2.0x` 固定档位倍速下拉框与两层兜底（运行时降回 `1.0x` + 本机 Edge `--headless=new` CDP 后台静默接管）。
- **打包与体积优化**：
  - PyInstaller 运行库收拢至带 Windows 隐藏属性（`+h`）的 `.internal/` 目录；统一使用 `.tar.gz` 分发，且程序启动时自动补齐 `+h` 隐藏属性以兼容 Windows 内置解压器。
  - 剔除冗余 ONNX 模型、OpenCV FFmpeg、未用 Qt DLL/插件/语言包与 AVIF 解码器；Full 解压 **570 MB → ~310 MB**，Lite 解压 **~269 MB**。
- **稳定性修复（完整自动化测试套件验证）**：
  - 修复选项前缀正则误删英文首字母、子序列错选、`sync_pending_queue` 并发丢数据、固定 `.tmp` 原子写竞争及考试填空题排序拼接。
  - 补齐核心请求超时、外部 HTTPS CA 校验、适配器与 Edge 并发启停锁、登录/课程会话代次保护、停止态防重新暂停、Named Mutex 单实例锁与全局异常日志钩子。
  - 修复主题切换丢色、`MainWindow` 循环引用泄漏、概览请求 `request_id` 冲突、畸形事件崩溃与日志队列无界问题。
- **文档与仓库整理**：精简主页 [README.md](README.md)，拆分详细文档至 `doc/`，补充 `LICENSE`、`config.example.json`、`.gitattributes` 与 Issue 模板。

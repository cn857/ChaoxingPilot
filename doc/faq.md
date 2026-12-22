# 常见问题（FAQ）

---

### 1. Lite 版与 Full 版有什么区别，后续想加本地题库怎么办？

- **Lite 版**（`ChaoxingPilot-Lite.tar.gz`）不含内置 `tikuAdapter.exe`，解压后根目录仅见 `ChaoxingPilot.exe`，适合纯 LLM / 本地缓存 / 远程 `TikuAdapter` 用户。
- **Full 版**（`ChaoxingPilot.tar.gz`）自带 `data/tikuAdapter/tikuAdapter.exe`，开箱即用。
- Lite 版后续随时可在 GUI「题库与 LLM 设置」页：
  - 点击 **「导入本地程序」**，选择 `tikuAdapter.exe`、`TikuAdapter-Addon.tar.gz`、`.zip` 或官方 Release 的 `.tar.gz` 压缩包；
  - 或点击 **「在线下载安装」**，留空自动从 GitHub Release 下载（支持填写加速镜像前缀或直链，自动复用 HTTP 代理，带进度条与取消按钮）；
  - 也可直接将 `TikuAdapter-Addon.tar.gz` 解压到程序同目录。
- 导入或在线更新**不会覆盖**已有的 `tiku.db` 与 `config.yaml`。

---

### 2. 为什么便携版目录里看不见 `.internal/`？

这是 PyInstaller 6 收拢运行库与内置字体的目录，在本地目录及 `.zip` 中已设置 Windows 隐藏属性（`+h`，不加 `+s`）。因为 `.tar.gz` 格式不存储 Windows NTFS 属性，解压后首次启动 `ChaoxingPilot.exe` 会自动为 `.internal/` 补齐 `+h` 隐藏属性；若资源管理器开启了 **「显示隐藏的项目」**，则会以半透明图标显示（属于 Windows 正常行为）。

---

### 3. 启动 GUI 提示缺少模块怎么办？

请确认在项目虚拟环境中安装完整依赖：

```powershell
venv\Scripts\python.exe -m pip install -r requirements.txt
```

特别是 `PySide6-Fluent-Widgets`、`beautifulsoup4`、`ddddocr`、`pyinstaller`。

---

### 4. 便携版 EXE 启动异常怎么排查？

1. 查看同目录 `logs/startup_error.log` 获取完整异常堆栈（已通过 `sys.excepthook` / `threading.excepthook` 自动落盘）。
2. 在命令行运行自检模式：
   ```powershell
   dist\ChaoxingPilot\ChaoxingPilot.exe --self-check check.json --check-adapter --check-edge
   ```
   检查 11 项运行库导入、内置 MiSans 与思源黑体字体、`tikuAdapter.exe` 启停以及 Edge 静默启动状态。

---

### 5. 无 GPU / 远程桌面环境图形显示异常怎么办？

瘦身打包默认剔除了纯软件 OpenGL 兜底库 `opengl32sw.dll`（省 19.68 MB）。如遇极少数无 GPU 机器渲染异常，只需从 [ChaoxingPilot.spec](../ChaoxingPilot.spec) 的 `_DROP_LIB_NAMES` 移除 `"opengl32sw.dll"`，重新运行 `venv\Scripts\python.exe build_exe.py` 即可。

---

### 6. 视频倍速为什么限制在 `1.0x ~ 2.0x` 并会自动回落 `1.0x`？

超星平台倍速上限为 `2.0x`；当课程或单个视频标记禁止倍速（`schooldoublespeed=0` 或 `doublespeed=0`）时，服务端按真实墙钟 1:1 记账，程序会自动回落为 `1.0x` 以防刷完不记账或被回滚。片尾若未即时判定通过，会自动以 5 秒间隔最多补报 6 次。

---

### 7. Edge 兜底播放会弹窗或影响我平时使用的浏览器吗？

不会。默认以 `--headless=new` 无头静默模式运行，带 `--mute-audio` 和 `CREATE_NO_WINDOW`，无弹窗、无任务栏图标、不抢焦点；使用独立的 `data/browser_profile/` 目录，且仅关闭由本程序拉起的进程。排错或过特殊验证时可在设置页开启「兜底播放时显示浏览器窗口」。

---

### 8. 如何查看和编辑已缓存的题目？为什么测试写入失败？

- **查看编辑**：点击 GUI 设置页 **「打开 Web 后台」**，程序会通过本机一次性 SSO 跳转免密登录 `http://localhost:8060`（默认账号 `admin` / 密码 `123456`）；远程地址或登录异常时回退为直接打开网页。
- **测试写入失败**：确认本地服务状态徽章是否为「运行中」，或点击「启动内置服务」；若修改过 Web 后台账号密码，请在设置页同步更新「管理后台账号 / 密码」。

---

### 9. 如何运行自动化测试？

完整自动化测试套件覆盖 `tiku_engine`、`adapter_manager`（含导入/下载/取消/SSO 免密跳转）、`edge_fallback`（含真实本机 Edge 无头 CDP 启动）、`test_gui_qt`（offscreen Qt GUI 测试及未保存防呆）、`test_release_notes` 及端到端集成测试：

```powershell
$env:QT_QPA_PLATFORM='offscreen'; $env:CHAOXING_NO_CRASH_DIALOG='1'
venv\Scripts\python.exe -m unittest discover -s tests -v
```

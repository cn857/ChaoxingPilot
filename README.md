# ChaoxingPilot

> 超星学习通纯协议刷课与智能答题桌面工具 — **PySide6 Fluent GUI + 多源题库/LLM + 可选内置 `TikuAdapter` + 本机 Edge 静默兜底 + 全同目录便携存储。**

---

## 核心特性

- **Fluent 桌面界面**：PySide6 + MiSans 字体、平滑滚动、深浅主题、系统托盘与单实例锁。
- **全流程任务**：视频（`1.0x~2.0x` 倍速 + Edge 静默兜底）、图文、测验、作业、考试与结课补考。
- **智能答题闭环**：本地缓存 → `TikuAdapter` → 第三方题库 → OpenAI 兼容 LLM（支持本地免 Key Ollama），自动回写沉淀。
- **风控与反爬**：9010 图形/滑块验证码全自动过码，`cxsecret` 字体反爬自动解码。
- **便携与可拆包**：全数据同目录保存（不写 `%APPDATA%` / `%TEMP%`），运行库收拢于隐藏目录 `.internal/`；`TikuAdapter` 支持拆包、导入、在线下载与免密后台。

---

## 技术流示意

```mermaid
flowchart LR
    A["PySide6 Fluent GUI"] --> B["AppController (后台线程)"]
    B --> C["Chaoxing 纯协议引擎"]
    C --> D["登录 / 9010 自动过码"]
    D --> E["视频 (1.0x~2.0x / Edge 兜底)"]
    D --> F["测验 / 作业 / 考试 (字体解密)"]
    F --> G["TikuEngine 答题链"]
    G --> H["缓存 / TikuAdapter / 第三方 / LLM"]
    H --> I["判分后自动回写缓存与题库"]
```

---

## 快速开始

### 1. 便携发行版（免装 Python，解压即用）

| 发行版 | 压缩包体积 | 解压体积 | 默认可见内容 |
| :--- | :--- | ---: | :--- |
| **Lite 精简版** | `ChaoxingPilot-Lite.tar.gz` | **~269 MB** | 仅 `ChaoxingPilot.exe`（`.internal/` 隐藏） |
| **TikuAdapter 扩展包** | `TikuAdapter-Addon.tar.gz` | **~41 MB** | `data/tikuAdapter/`（解压到程序同目录或 GUI 导入） |
| **Full 完整版** | `ChaoxingPilot.tar.gz` | **~310 MB** | `ChaoxingPilot.exe` + `data/tikuAdapter/` |

> 发行包由 GitHub Actions 云端自动构建并附带 `SHA256SUMS.txt`；Windows 10/11 可直接解压 `.tar.gz`。

**四步上手**：双击 `ChaoxingPilot.exe` → 登录选课 → 配置 LLM 或题库（可选导入/下载 `TikuAdapter`）→ 选模式与倍速并点击 **「开始执行」**。

### 2. 源码运行与云端发布

```powershell
venv\Scripts\python.exe -m pip install -r requirements.txt
venv\Scripts\python.exe gui.py
# 本地打包（默认输出 .tar.gz + SHA256SUMS.txt）
venv\Scripts\python.exe build_exe.py --all-variants
# 云端构建并发布 Release（推送 v* 标签或网页端手动触发 GitHub Actions）
git tag v1.0.0 && git push origin v1.0.0
```

---

## 详细文档

- [技术架构与运行机制](doc/architecture.md) — 完整技术流、视频双层兜底、`TikuAdapter` 免密后台与回写闭环、反爬与答题策略
- [打包构建与目录结构](doc/packaging.md) — 发行版/源码目录树、`build_exe.py` 参数说明与瘦身优化明细
- [常见问题（FAQ）](doc/faq.md) — Lite/Full 差异、`.internal/` 说明、排障自检、无 GPU 兼容与测试命令
- [更新日志](CHANGELOG.md) · [MIT License](LICENSE) · [默认配置模板](config.example.json)

---

## 致谢

- [ChaoxingAuto](https://github.com/tzg-nz/ChaoxingAuto)（原版纯协议底座）：提供超星纯协议刷课、9010 风控过码、`cxsecret` 字体反爬解码与测验/作业/考试核心基础。
- [FuckXuexitongPro](https://github.com/declanhe/FuckXuexitongPro)：参考其多源题库回退链、LLM 自动获取模型与连通性测试、覆盖率保护、视频倍速控制及桌面端交互思路。
- [tikuAdapter](https://github.com/itihey/tikuAdapter)（MIT）：提供统一题库接口规范、本地/远程题库聚合服务与 Web 管理后台。
- 开源组件与字体：[PySide6-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets)、[ddddocr](https://github.com/sml2h3/ddddocr)、[Source Han Sans（思源黑体）](https://github.com/adobe-fonts/source-han-sans) 及小米 **MiSans** 字体。

---

## 免责声明

本项目仅供技术学习与交流使用，请勿用于商业用途或大规模滥用，使用所产生的一切后果由使用者自行承担。

# 技术架构与运行机制

本文说明 **ChaoxingPilot** 的整体技术流、视频倍速与双层兜底播放、多源题库与 `TikuAdapter` 自动回写闭环、反爬过码机制以及答题策略。

---

## 一、端到端技术流

```mermaid
flowchart TD
    UI["PySide6 Fluent GUI (主窗口 / 托盘 / 单实例)"] --> CTRL["AppController (后台线程 + 状态锁 + 代次控制)"]
    CTRL --> CX["Chaoxing 纯协议引擎"]

    CX --> LOGIN["登录 / Cookie 复用 (cookies.json)"]
    LOGIN --> CAP["9010 风控自动过码 (ddddocr + 滑块 CV)"]
    CAP --> TASK["课程任务调度 (视频 / 图文 / 测验 / 作业 / 考试)"]

    TASK --> VID["视频播放 (1.0x~2.0x 心跳 isdrag=3->2->4)"]
    VID --> V1["第一层兜底: 禁倍速/未过则降 1.0x + 片尾补报"]
    V1 --> V2["第二层兜底: 本机 Edge 无头 CDP 接管"]

    TASK --> Q["测验 / 作业 / 考试"]
    Q --> FONT["cxsecret 字体反爬解码 (思源黑体 IoU 精排)"]
    FONT --> ENG["TikuEngine 统一答题引擎"]

    ENG --> C1["1. 本地缓存 data/answer_cache.json"]
    C1 --> C2["2. TikuGo 免费公共题库 (默认首位)"]
    C2 --> C3["3. TikuAdapter (未装离线时 20s TTL 快速跳过)"]
    C3 --> C4["4. 其他第三方题库 (言溪 / LIKE)"]
    C4 --> C5["5. LLM 多模型链 (OpenAI 兼容 / 本地 Ollama / 硅基流动)"]
    C5 --> FB["6. 按题型保底 (绝不回写缓存)"]

    Q --> SUB["提交 / 判分校验"]
    SUB --> REC["record_answer() 自动回写"]
    REC --> CACHE["原子写 data/answer_cache.json"]
    REC --> SYNC["JWT -> POST /adapter-service/questions (tiku.db)"]
    SYNC --> QRETRY["失败入队 data/pending_sync.jsonl (支持一键补推)"]
```

---

## 二、视频倍速与两层兜底播放

视频模块采用固定档位倍速下拉框（`1.0x / 1.25x / 1.5x / 1.75x / 2.0x`，默认 `1.5x`），心跳间隔自动对齐服务端 `reportTimeInterval`（限幅 `1..600`，缺省 `60`），内置两层兜底策略：

```text
视频任务启动
  │
  ├── [前置预判] 读取 defaults.schooldoublespeed / property.doublespeed
  │     └── 任一为 0（禁倍速）──► 自动降回 1.0x（防刷完不记账）
  │
  ├── [第一层：纯协议内部兜底]
  │     ├── 片尾 isdrag=4 未判过 ──► 每 5 秒刷新 dtoken 并补报（最多 6 次）
  │     └── >1.0x 仍未通过 ──► 本课程后续视频降级为 1.0x，并对当前视频补跑一次
  │
  └── [第二层：本机 Edge 后台静默接管]
        ├── 纯协议 1.0x 仍不记账且 browser_fallback=True
        │     └── 懒启动系统 msedge.exe（--headless=new / 静音 / 零额外 pip 依赖）
        │         注入会话 Cookie，真实播放器播放并自行心跳记账
        │         课程结束或程序退出时自动回收，绝不误杀用户正常 Edge 进程
        └── 未启用兜底或未检测到 Edge ──► 快速止损并跳过本课程后续视频
```

- **默认完全无打扰**：使用 `--headless=new`、`--mute-audio`、`--no-first-run`、`CREATE_NO_WINDOW` 及防后台节流参数，无弹窗、无任务栏图标、无声音、不抢焦点。
- **独立便携用户目录**：Edge 运行数据保存在 `data/browser_profile/`，启动日志写入 `logs/edge_fallback.log`，不污染系统默认 Edge 配置。
- **排错可见开关**：可在设置页「视频兜底与通用」开启「兜底播放时显示浏览器窗口」观察画面或处理特殊验证。
- **异常区分与进程回收**：前置状态接口瞬时异常/无 `dtoken`/无时长不会误触发全课程降级；Edge 退出超时兜底在 Windows 下通过 `taskkill /T /F` 清理子进程树。

---

## 三、`TikuAdapter` 联动、免密后台与自动回写

### 1. 服务托管与按需安装

- **默认路径**：`data/tikuAdapter/tikuAdapter.exe`（兼容旧版根目录 `tikuAdapter/tikuAdapter.exe`）。
- **默认地址**：查询接口 `http://localhost:8060/adapter-service/search`（仅查本地库可加 `?use=local`），Web 后台 `http://localhost:8060`（默认 `admin` / `123456`）。
- **一键免密后台**：点击 GUI「打开 Web 后台」时，程序会通过本机一次性 `ThreadingHTTPServer` 发起 SSO Cookie 跳转（不在 URL 或浏览器历史暴露密码），并自动在浏览器中登录；远程地址或登录异常时平滑回退为直开。
- **按需导入 / 在线下载（Lite 模式）**：设置页支持「导入本地程序（`.exe` / `.zip` / `.tar.gz`）」与「在线下载安装」（自动解析 GitHub Release、支持自定义 URL/镜像前缀、复用 HTTP 代理、流式进度条与取消按钮）。安装包做 PE 文件头 `MZ` 与防 Zip-Slip / Tar-Slip 校验，原子替换程序并保留既有 `tiku.db` 与 `config.yaml`。
- **进程安全**：静默无黑框启动，日志写入 `logs/tikuAdapter.log`；仅终止由本程序拉起的进程，检测到 8060 端口已有外部实例时直接复用。

### 2. 查询、缓存与补偿闭环

```text
题目进入 TikuEngine
  │
  ├── [纠错重做轮] ──► 跳过缓存与静态题库，携历次错答直连 LLM 重新作答
  │
  └── [常规轮]
        1. 本地缓存 data/answer_cache.json
        2. TikuGo 免费公共题库（默认首位，自带限速与 10 分钟流控冷却）
        3. TikuAdapter (POST /adapter-service/search)
           └─ 本机未安装且端口未监听 → 20s TTL 快速跳过（规避 IPv6 探测延迟）
        4. 其他可选第三方题库 (言溪 / LIKE)
        5. LLM 模型链 (AI / SiliconFlow；支持免 Key 本地 Ollama / LM Studio)
        6. 仍未命中 → 按题型保底 (单选 A / 多选全选 / 判断对，绝不回写缓存)

提交 / 判分后触发 record_answer()
  ├── 必写：原子更新本地 data/answer_cache.json（mkstemp + os.replace）
  ├── 本机未装且未监听端口 → 仅写本地缓存，不入队 pending_sync.jsonl
  ├── 远端回写 (默认 http 模式，推荐)：
  │     自动 GET /adapter-service/user/login 换取 JWT（401/403 强制重登，失败 15s 冷却）
  │     → POST /adapter-service/questions (原始 JWT，JSON 数组格式)
  │     由 tikuAdapter 自行计算精确 hash 并去重写入 tiku.db
  ├── 可选 sqlite / both 模式：
  │     直接 upsert 本地 tiku.db（官方 local 搜索依赖内部 hash，建议保持 http 为主）
  └── 网络失败/服务重启中：
        写入 data/pending_sync.jsonl，恢复后可在 GUI 点击「同步待回写队列」补推
        （回写阶段加锁重读并精准剔除成功项，防止并发丢失新入队数据）
```

---

## 四、反爬、网络与安全机制

- **9010 风控全自动过码**：图形验证码采用 `ddddocr`（仅打包 `common_old.onnx` 模型）；滑块验证码走 `cx_captcha` 纯协议 + `slider_gap.py` 多路 CV 投票（无需 OpenCV FFmpeg 视频库）。
- **`cxsecret` 字体反爬解码**：内置思源黑体 CN Normal（打包期置于 `.internal/fonts/`），256 网格位图 IoU 精排，通吃测验 / 作业 / 考试。
- **网络与线程安全**：
  - 核心网络请求统一设置默认超时（`(10, 30)`），响应停止信号避免无限挂起。
  - 外部 HTTPS 请求默认启用系统 CA 证书校验，仅 loopback 地址允许自签名。
  - GUI 控制器对登录 / 课程刷新使用会话代次保护，对任务启动 / 停止 / 暂停与适配器启停加锁同步，避免并发覆盖与孤儿进程。
  - 配置文件读写加 `RLock`、使用 UTF-8 BOM 兼容解析并在 JSON 损坏时自动备份 `.corrupt.<ts>.bak`。

---

## 五、答题与回写策略

- **选项匹配与乱序正文化**：选项前缀正则要求显式分隔符（不误删英文首字母）；匹配优先级为精确规范化 → 单字母回退 → 相似度（带否定词极性过滤）→ 仅 `opt_clean` 子序列。选择题一律保存选项正文、判断题统一存 `"正确"` / `"错误"`，下次遇到乱序选项仍可精准映射。
- **章节测验**：判分确认答对的客观题以 `verified=True` 高置信度回写；未即时出分的题目受设置开关「作业/考试/未即时判分题目也自动回写」控制；简答题留空不阻塞客观题流程；可设置 `cover_rate` 覆盖率阈值（低于阈值仅暂存不提交）。
- **独立作业 & 考试**：仅在提交/保存成功、非保底答案且非 `TikuAdapter` 自身命中时回写。填空题支持 `##答案##` 格式，作业自动做 HTML 转义并填入 UEditor 字段，考试按空保序写入 `answerEditor<qid><j>` 字段。
- **关于 `sqlite` 与 `http` 回写模式**：内置版 `tikuAdapter.exe` 在 `use=local` 检索时依赖内部计算的 `hash` 索引。**强烈建议保持默认的 `http` 模式**，以确保 100% 命中 `local` 缓存。

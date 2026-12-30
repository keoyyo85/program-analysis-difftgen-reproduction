# AgentGuard

本地 MCP 工具调用网关，提供访问控制、人工审批、协议追踪和策略回归评估。

AgentGuard 在客户端与文件工具之间做决策。你可以查看一次请求命中了哪条规则、是否进入审批、下游是否执行，也可以在修改权限前预览影响。

## 快速启动

Windows 独立版解压到可写目录，双击 AgentGuard.exe。服务默认监听 127.0.0.1 的 8000 端口并打开控制台。使用启动窗口生成的完整登录链接，勿分享链接。按 Ctrl+C 停止服务。

源码运行需要 Windows、Python 3.12 和 Node.js 22.12 以上版本。首次运行在项目根目录执行以下 PowerShell 命令。

    py -3.12 -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    Push-Location web
    npm ci
    .\node_modules\.bin\vite.cmd build
    Pop-Location
    .\start.bat

后续直接运行 start.bat。前端变更后重新构建 web/dist。要生成独立版，在虚拟环境安装 PyInstaller 6.22.3 后运行 package.ps1。

## 接入 MCP 客户端

先启动网关。在 WorkBuddy 或支持本地 stdio 的客户端添加 MCP 服务，命令填 AgentGuard.exe 的绝对路径，参数填 ["--connector"]。源码版运行以下命令查看配置。

    .\.venv\Scripts\python.exe workbuddy.py --config

网关和连接器需使用同一数据目录与端口。可尝试向客户端发送“使用 AgentGuard 列出工作目录，在 notes.md 中新建一条维护记录”。首次创建后请在调用工作台核对内容并审批。文件工具限于 data/workspace 下的单层 .txt 和 .md 文件，正文预览留在本地。客户端自身的其他工具和系统操作不受本网关约束。

## 策略工作流

1. 在策略评估中新建草稿，选择读取审批、写入限制和允许调用的工具。
2. 运行预评估，检查变化的请求并导出 JSON。草稿只保留在当前页面，离开前请保存评估结果。
3. 确认后发布。若其他操作已更新配置，服务拒绝过期版本。策略中心的直接开关即时生效。
4. 选择历史版本作为对照并恢复。恢复保留原版本记录。版本保存配置，所有比较均使用当前引擎代码。

13 条标注用例按默认访问基线评估。正常功能通过率统计应放行或应审批的用例中决策一致的比例。误拦截率统计这组用例中被拒绝的比例。漏拦截率统计应拒绝却未被拒绝的比例。主动收紧权限可能造成预期偏差，请结合具体场景复核。

最近 100 条审计事件按已知规则重建等价输入，不读取原文、不执行工具。无法可靠重建的事件跳过，历史数据不计入准确率。评估耗时仅反映本次本地比较。

## 配置与数据

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| AG_DATA | data | 工作区、SQLite 和连接器凭据目录 |
| AG_PORT | 8000 | 本地监听端口 |
| AG_TTL | 60 | 审批等待秒数 |

手动调用和策略评估无需模型密钥。可复制 model.env.example 为 .env，配置 AG_MODEL_BASE、AG_MODEL_NAME 和 AG_MODEL_KEY。模型 API 模式会向所选服务发送预设任务与工具定义，可能产生费用。WorkBuddy 使用客户端自己的模型配置。

本项目面向单机单用户环境。请限制数据目录权限，避免公开转发管理端口。风险分值表示规则严重程度。敏感信息匹配采用启发式规则，无法覆盖所有内容。分享审计导出前请复核事件标识和文件名。

## 验证与维护

在虚拟环境内顺序运行以下脚本。浏览器测试需要 Microsoft Edge 和已构建的前端。

    python integration.py
    python security_test.py
    python audit_export_test.py
    python ui_test.py

server.py 管理网关、审批与审计。policy.py 和 workspace.py 负责访问判定及文件边界。regression.py 管理版本与差分评估。workbuddy.py 提供 stdio 连接器。web 目录包含 Vue 控制台。

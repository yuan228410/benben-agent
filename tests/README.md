# 测试

全部测试只使用标准库和本地假服务器，不访问真实 API。两个例外（缺依赖时
`SystemExit(0)` 静默跳过，不会报红）：

- `test_web_js.py` 等 5 个前端测试需要 `node` 在 PATH 里。
- `test_web_ui_browser.py` 需要 Chrome/Chromium；macOS/Windows 的 CI 上
  通常找不到可执行文件，实际是跳过状态，本地跑 Linux CI 前请确认装了。

```bash
python3 tests/run_all.py
```

每个测试文件最多跑 240 秒（`run_all.py` 的 `PER_TEST_TIMEOUT`），超时按失败
处理并把已产生的输出打出来、继续其余文件；缺依赖的测试打一行 `SKIP:` 时，
runner 会在末尾点名列出，不算默默通过。`OPENAI_API_KEY` 等连接环境变量会被
runner 清空，避免开发者 shell / CI secret 污染断言。

默认**并行**跑（`min(8, CPU 数)`，`BENBEN_TEST_JOBS=1` 可强制串行）：每个测试
文件一个独立子进程 + 一份独立 HOME，web 测试都用 `--port 0`，所以互不干扰。
串行约 5 分钟、8 路并行 1 分钟内。`SERIAL_TESTS` 里那几个断言亚秒级耗时的
（并行工具、编辑大文件、web attach 等）固定串行，免得抢 CPU 假红。

提交顺序按**上一次每个文件的实测耗时降序**（缓存在系统临时目录的
`benben-test-times-<uid>.json`）。按文件名排时最慢的
`test_web_ui_browser.py` 排在第 134/144 位，轮到它已经收尾，还要再干等
30 多秒；最慢的先提交后 144 个文件从 ~85s 降到 ~63s。缓存丢了不影响正确性
（退回字母序，只是慢些），第一次跑或刚加测试时就是那个情况。不要拿文件大小
去猜耗时——它只是巧合，猜错反而更慢。

## 补充回归覆盖

- `test_agent_reliability.py`、`test_execution_state.py`：任务可靠性与执行状态。
- `test_tool_modes.py`、`test_tool_workflow.py`：固定字段占位、符号筛选与版本写入、歧义提示、审批与差异输出、后台等待、并行边界、跨请求复用、统计、错误抑制和四协议 Schema。
- `test_task_center.py`：会话待办、归档恢复与清理保护、收尾提醒、工具实时与回放状态一致性、四协议序列化、并发冲突、暂停取消、任务干预、证据与恢复（离线模拟）。
- `test_task_progress.py`：循环提醒和停止、源码一致性、参数组合、版本关联、混合批次重试、逐路径权限、整批撤销与失败回滚。
- `python3 -B tests/benchmark_agent_tasks.py`：默认离线；每个协议使用独立目录和脚本化回复，执行读取、跨文件失败、局部重试、诊断和整批撤销，校验文件内容与重试统计。另用同一合成文件比较四协议的重复读取出站字节和整文件/按符号读取请求。`--profile` 仅用于另行授权的联网对比，可多次指定；真实连接测试仅比较合成问答，不执行模型生成的工具调用。
- `test_builtin_efficiency.py`、`test_tool_extensions.py`：内置工具效率、参数归一化、版本行编辑、跨文件预检、批次隔离、并发领取及外部修改保护。
- `test_cache_gateway.py`、`test_prompt_matrix.py`：缓存网关和请求模式组合。
- `test_job_cursor.py`、`test_session_lifecycle_cache.py`：后台输出游标、会话生命周期与缓存。
- `test_web_ui_browser.py`：离线 Chrome 桌面和移动布局交互，含历史懒加载和清空确认、工具语义分组与乱序结果、1200 次工具回放、4000 行补丁合并与任务变化面板、工作区同名目录的默认名自动区分、添加工作区的通知开关（桌面/浏览器，浏览器通知含权限与后台弹出）。
- `test_notifications_live.py`：完成通知开关实时生效（真 Web 服务 + 假模型 + 假 `notify-send` 与假提示音播放器）：`notifications` 改完 `applied` 里有、`restart_required` 里没有，下一轮立刻按新值走（desktop 开→调 notify-send、enabled 关→不写日志也不弹、`sound` 关→只发通知不响、再开立刻恢复）。

## 手动验证（需要真实模型）

`tests/manual_*.py` 不在 `run_all` 里，默认跳过；它们用真实连接验证只有端到端才能
确认的行为（例如"模型实际在哪个目录里执行命令"）。需要时显式打开：

```bash
BENBEN_LIVE_LLM=1 python3 tests/manual_workspace_concurrent_llm.py   # 多会话并发不串台
BENBEN_LIVE_LLM=1 python3 tests/manual_workspace_schedule_llm.py     # 定时任务跑在自己的工作区
BENBEN_LIVE_LLM=1 python3 tests/manual_image_edit_llm.py             # 用输入图做图片编辑
```

也可以单独运行：

```bash
python3 tests/test_agent2.py
python3 tests/test_vision.py
python3 tests/test_skills.py
python3 tests/test_compact.py
python3 tests/test_sessions.py
python3 tests/test_web_images.py
python3 tests/test_generated_images.py
python3 tests/test_image_three_protocols.py
python3 tests/test_robustness.py
python3 tests/test_usage.py
python3 tests/test_reasoning.py
python3 tests/test_anthropic.py
python3 tests/test_responses.py
python3 tests/test_prompt_cache.py
python3 tests/test_tool_arguments.py
python3 tests/test_config.py
python3 tests/test_connect.py
python3 tests/test_web_connections.py
python3 tests/test_shell.py
python3 tests/test_shell_choice.py
python3 tests/test_plan_mode.py
python3 tests/test_prompt_sections.py
python3 tests/test_prompt_truth.py
python3 tests/test_py38_syntax.py
python3 tests/test_tool_ergonomics.py
python3 tests/test_scheduler.py
python3 tests/test_schedule_web.py
python3 tests/test_memory.py
python3 tests/test_config_defaults.py
python3 tests/test_model_info.py
python3 tests/test_auto_compact.py
python3 tests/test_command_timeout.py
python3 tests/test_session_repair.py
python3 tests/test_model_switch.py
python3 tests/test_streaming.py
python3 tests/test_workspace.py
python3 tests/test_maintenance.py
python3 tests/test_session_features.py
python3 tests/test_memory_cleanup.py
python3 tests/test_mcp.py
python3 tests/test_skills_manage.py
python3 tests/test_skills_web.py
python3 tests/test_web_js.py
python3 tests/test_slash_completion.py
python3 tests/test_windows_editor.py
python3 tests/test_uploaded_image_paths.py
python3 tests/test_web_approval.py
python3 tests/test_approval_diff.py
python3 tests/test_settings_web.py
python3 tests/test_plan_sessions_web.py
python3 tests/test_plan_structured.py
python3 tests/test_goal_mode.py
python3 tests/test_goal_web.py
python3 tests/test_tool_cache_isolation.py
python3 tests/test_context_meter.py
python3 tests/test_context_inspect.py
python3 tests/test_outline_cache.py
python3 tests/test_read_files_diff.py
python3 tests/test_web_hardening.py
python3 tests/test_web_attach.py
python3 tests/test_session_workspace.py
python3 tests/test_workspace_isolation_e2e.py
python3 tests/test_web_markdown.py
python3 tests/test_web_stream_render.py
python3 tests/test_web_token.py
python3 tests/test_web_router.py
python3 tests/test_tool_registry.py
python3 tests/test_tool_error_containment.py
python3 tests/test_message_model.py
python3 tests/test_concurrency_isolation.py
python3 tests/test_docs_consistency.py
python3 tests/test_core_features.py
python3 tests/test_tui_palette.py
python3 tests/test_fuzz_inputs.py
python3 tests/test_retention.py
python3 tests/test_architecture_guard.py
python3 tests/test_plan_controller.py
python3 tests/test_parallel_sessions.py
python3 tests/test_spawn_task.py
python3 tests/test_output_offload.py
python3 tests/test_registry_concurrency.py
python3 tests/test_loop_detection.py
python3 tests/test_compact_single_request.py
python3 tests/test_estimate_perf.py
python3 tests/test_chat_lock_scope.py
python3 tests/test_background_and_http.py
python3 tests/test_compact_prompt.py
python3 tests/test_usage_protocol.py
python3 tests/test_gui_tools.py
python3 tests/test_gui_backends.py
python3 tests/test_ssh.py
python3 tests/test_terminal.py
python3 tests/test_stream_cancel.py
python3 tests/test_stream_timeout_settings.py
python3 tests/test_confirm_skip_paths.py
python3 tests/test_parallel_tools.py
python3 tests/test_tool_fixes.py
python3 tests/test_bots.py
```

测试会：

- 使用临时 `HOME`，不会读写真实的 `~/.benben-agent/`；
- 通过 `BENBEN_CONFIG` 使用临时配置文件，`run_all.py` 会统一隔离；
- 使用临时工作区，不会修改项目目录；
- 启动本地假 HTTP 服务模拟 OpenAI Chat、Anthropic Messages 和 OpenAI Responses；
- 失败时以非 0 退出码结束。

| 文件 | 覆盖内容 |
| --- | --- |
| `test_usage.py` | usage 汇总、截断警告 |
| `test_agent2.py` | 工具、搜索、编辑、工作区外绝对路径和 `~`、glob 扫描预算、审批回调、命令审批、工具详情历史、取消 |
| `test_vision.py` | 图片校验、`history_view` |
| `test_skills.py` | 技能发现、技能工具、脚本 |
| `test_skills_manage.py` | 技能创建/更新/删除、默认全局作用域、目录/zip/git 安装、风险扫描、待确认批准、备份、工具暴露、CLI、单技能停用/启用（提示词不列、load_skill 拒、inventory 仍列出、同名不同目录互不影响、删除清记录、状态文件损坏则全启用） |
| `test_skills_web.py` | Web 技能列表/搜索/详情/创建/编辑/删除/安装/批准/拒绝、单技能 disable/enable 与列表/详情的 disabled 标记、禁用模式 |
| `test_skill_install_approval_web.py` | 技能安装/删除的审批在 Web 上弹审批框（不再只藏在「技能」弹窗里）：SSE 收到 `action=install_skill` 的 approval，详情带来源/风险/原因，允许就装上、拒绝就丢弃且不留待批单 |
| `test_web_js.py` | 用 Node 假 DOM 执行内嵌页面脚本，捕获初始化顺序和运行时错误（`web_js_harness.js`）；另有几个专项回归：切会话时日志区不消失、侧栏圆点状态、发送按钮收尾、点开会话渲染历史（本地 busy 卡住时也照常渲染）、工作区分组（会话删光后工作区仍在）、新建会话对话框不把事件对象当路径、设置面板连接与模型保持同步（切连接后模型列表跟着换、无效模型名自动纠正、改模型写回配置、全局默认显示正确），以及输入框单一模型下拉按连接分组、显示提供者和能力配置状态、切换时提交连接和模型 |
| `test_web_approval.py` | Web 审批：允许/拒绝/停止/超时、计划模式严格只读、非流式 409、前端弹窗 HTML |
| `test_approval_diff.py` | 审批框里看得到改了什么：`edit_file` 给带上下文行的 unified diff（`---`/`+++`/`@@`/被删行/新增行/相邻未改行）、`multi_edit` 每个文件各一份、`write_file` 覆盖已有文件时给 diff（能看到被覆盖的原文）、新建文件退回内容预览、内容未变时不显示空 diff 头、拒绝审批时 diff 只作展示而文件保持原样 |
| `test_settings_web.py` | Web 默认设置：读取/保存、立即生效、重启项、校验、密钥隐藏、对话中 409 |
| `test_plan_sessions_web.py` | 计划状态按会话隔离、切换后不串计划、删除后计划清理、恢复会话不还原已删计划；Web 批准/退回 API 记录选中步骤、退回原因并保留计划模式；问题回答、重新提交后的历史、回滚 API、未落盘会话不产生孤儿计划文件 |
| `test_goal_mode.py` | Goal 模式状态机：用户启动和模型 `create_goal`、自动刷新 Goal 工具、暂停/恢复/继续/取消、Progress 工具、里程碑增删改、完成证据与验收命令、失败保持 active、用户确认完成、Plan/Goal 互斥、自动续跑与两轮无进展 blocked、complete_goal handoff、文件持久化/恢复/删除、系统提示词注入 |
| `test_goal_web.py` | Web Goal API 与快捷入口：🎯 按钮/浮层/Goal 条、`/api/goal` 六种动作、runtime/open 返回 goal、Plan 暂停 Goal、空目标与非法 action 拒绝 |
| `test_plan_structured.py` | 结构化计划数据模型：字段归一化/去重/兼容旧格式、严格只读工具列表（含只读 MCP）、`get_plan`、`update_plan_draft`、`request_side_effect` 审批、全部/选中步骤批准、退回原因、执行步骤状态、未回答问题阻止批准、未 running 步骤时写操作硬拦截、步骤/计划级自动验收、模型不更新步骤时强制失败、失败后 replan、历史回滚、问题回答、计划文件持久化/恢复/删除、错误 plan id 和空步骤选择 |
| `test_compact.py` | 会话压缩、compact 标记、恢复 |
| `test_compact_stats_web.py` | 压缩统计要送到浏览器：`compact_history` 的 stats 字段齐全且方向正确、`WebSession.compact` 返回 `(stats, view)` 而不是只回 view、`/api/compact` 回包里六个统计字段都是数字而非 null（走真实 HTTP 对话 + 本地假模型全链路）、前端格式化在字段缺失/为 null 时不输出 undefined |
| `test_reasoning.py` | `--reasoning` 映射和请求字段 |
| `test_anthropic.py` | Anthropic 协议转换、工具循环、Web |
| `test_protocol_integrity.py` | 四协议异常结束、整批工具执行保护、签名与加密状态回传、Socket 缓冲读取、取消和空闲超时（离线） |
| `test_responses.py` | Responses 协议转换、工具循环、Web |
| `test_gemini.py` | Gemini 原生 `generateContent` 协议：请求/响应转换、图片、工具调用与签名回传、流式思考、usage、模型列表、错误处理 |
| `test_sessions.py` | 会话列表、标题、`/session` CLI、导出、迁移、缓存 |
| `test_web_images.py` | 图片懒加载、`/api/image`、token 校验 |
| `test_http_request_cancel.py` | `http_request` 能被停止：连接阶段挂起（本地黑洞 socket，不依赖外网）和读 body 阶段挂起（慢速吐 body）时，停止后 5 秒内退出并说明是用户取消；不取消时正常请求照常返回；无 `cancel_event` 时退回同步路径；连接被拒绝时立刻报错不挂住 |
| `test_generated_images.py` | 图像生成模型的输出不丢：从 `content` part 提取图（三种协议各自的块形状、拒绝 `file://` 和 `javascript:`、数量上限）、拆成占位文字 + 本地 `_generated_images`、不回传给模型、`clean_assistant_message` 和落盘都保留、`history_view` 索引与 `/api/image` 反查一致、流式拿到空回复时回退非流式（假网关复现百炼中转的真实行为）、`/models` 的 `image-generation` 标签识别；另含 Anthropic `image` 块与 Responses `output_image`/`image_generation_call` 的非流式与流式端到端 |
| `test_image_tools.py` | 图片识别/生成工具（内部用另一个模型实现，非 agent）按"配置即能力"工作：配置规范化（未知种类、缺字段、空白、超时、大小写）、`image_tool_settings` 的键即能力判定、**四种配置组合下工具列表的差异**（不配就没有工具，只配一个就只有那一个）、只读模式保留 `describe_image` 去掉 `generate_image`、定时任务两个都去掉、工具签名随配置变化、客户端沿用连接但换模型名、按种类给默认超时、连接名不存在时报错列出已知连接；Web 端 GET/POST、立刻生效、写盘、未知连接/种类/缺字段/类型错误的 400 校验且不污染配置；**输入图（编辑/图生图/多参考）**：路径解析（相对按工作区、绝对直用、`~` 展开）、空路径/不存在/非图片的错误、schema 暴露可选 `images` 且非必填、传图时请求 content 变成文字+image_url 数组、不传图仍是纯字符串、多图按序全部送出、参数类型与超 `MAX_IMAGES` 的拒绝；**落盘**：并发落盘不撞名（12 线程一张不丢）、`{"ref":...}` 形状能被 `history_view` 还原成 data URL；**三协议**：同一份输入图在 chat/anthropic/responses 下各自转成正确的请求体、真实 HTTP 往返后图确在网络上、bmp 在读图阶段就被拒绝 |
| `test_image_three_protocols.py` | 三个协议的输入图与出图在**同一次往返**里互不干扰：chat 的 `image_url` part、anthropic 的 `image` block、responses 的 `output_image`，各自既能送出输入图、又能把响应里的图提取成 `_generated_images`，且输入图与输出图不会被混淆；纯文本回复不会凭空挂图 |
| `test_robustness.py` | 协议响应容错、畸形工具调用容错 |
| `test_config.py` | 配置读写、权限、校验、优先级、模型解析、client 工厂 |
| `test_connect.py` | `/connect` 向导、预设、切换/删除、`--profile`、`--no-env` |
| `test_web_connections.py` | Web 连接设置、会话标题/导出、工具详情、思考/停止控件、会话回收站恢复/永久删除/清空 |
| `test_shell.py` | shell 检测顺序、`$SHELL` 优先、Windows 编码、工具切换、自动回退、系统提示；只读判定的隐藏写入通道（换行绕过、`sed` 的 `e`/`w`/`s///w`/`s///e`/`-f`、`git -c` 的危险配置键）以及正常命令不被误伤 |
| `test_shell_choice.py` | `run_command` 的 `shell` 参数：按指定 shell 执行、不改默认、不回退、只读判定、工具描述 |
| `test_plan_mode.py` | 计划模式：严格只读工具裁剪、结构化 `submit_plan`、提示词、CLI、Web API、配置持久化、会话级计划状态 |
| `test_prompt_sections.py` | 提示词条件注入：GUI/SSH 段只在对应开关打开时出现、默认不含、不重复 schema 已有内容、通用安全约束在任何组合下都在 |
| `test_prompt_truth.py` | 提示词与工具列表必须一致：计划模式按会话取值、`confirm` 决定审批说明、one_shot/scheduled 不承诺弹窗、文件工具如实支持绝对路径、schema 里 `required` 都是已声明的属性 |
| `test_py38_syntax.py` | Python 3.8 兼容性与编译期警告：整份源码能按 3.8 语法解析、`__future__.annotations` 是首个语句、`NamedTuple` 注解不被求值、编译不产生 `SyntaxWarning`、`sre_parse`/`re._parser` 垫片可用、BRE 转义与字面量预过滤行为不变 |
| `test_tool_ergonomics.py` | 工具使用体验：`search`/`glob` 接受单个文件、grep 的 `a\|b` 不再静默漏搜、冗余 `cd <workspace> &&` 被剥离（其它目录不动）、`edit_file` 失败时给出最接近的行号、提示词把专用工具排在 grep 前面 |
| `test_scheduler.py` | 时间表达式、任务存储、只读/完整权限、运行记录、补跑一次、CLI `/schedule`、任务文件不含 API key |
| `test_schedule_web.py` | Web 定时任务 API、轮询通知、启停/运行/记录/删除、禁用模式 |
| `test_memory.py` | 长期记忆、情景记忆、自动日总结、内置定时任务、只读权限、CLI `/memory` |
| `test_git_workspace.py` | 工作区 Git 管理（真实 git、临时 HOME）：仓库识别（普通目录/仓库根/子目录/链接 worktree 四种形态）、`status` 解析（暂存·未暂存·未跟踪·unborn、upstream/ahead/behind、一行同时两列）、3 秒缓存命中与写入后失效、分支名/远端地址/worktree 路径校验（`--upload-pack=x`、`ext::sh -c`、相对路径、仓库内路径、非空目标全部拒绝）、init→commit→remote→push（首次自动 `-u origin`）→branches→checkout -b、分支删除（未合并需 `-D`、强制需 confirm、当前分支拒绝）、worktree 增删（默认两级路径落在配置目录、自动注册工作区、同仓库共用槽位、同名仓库不同槽位、脏目录需 `--force`+confirm、空槽目录清理）、stage/unstage/discard（各段需 confirm、clean 单独再确认）、强制推送（默认 `--force-with-lease`）、clone 到缺失/空目录成功并注册而到非空目录被拒、`/api/git/{action}` 路由（运行中会话 409 而只读仍可用、破坏性动作缺 confirm 400、未知动作 404、空 workspace 400）、`/api/new` 带 `worktree` 的成功与失败路径（非仓库 400、已检出 400、类型错 400，失败不留空会话）、工作区列表带 `git` 摘要与 `worktree_slot` |
| `test_config_defaults.py` | 配置默认值、全部 defaults 优先级、首次创建、CLI 优先级、`/config save`、`--no-config` |
| `test_model_info.py` | 模型能力目录、fallback、模态、上下文用量、远程解析、图片预检、模型能力向导、`/model info` |
| `test_auto_compact.py` | 8 档自动压缩、自定义覆盖、空闲压缩、配置持久化、`/compact auto|idle` |
| `test_command_timeout.py` | 超时必填、超时提示、部分输出、子进程树清理（含 shell 已退出、孙进程留在同一进程组里的孤儿组，`_kill_process_tree` 不看 `poll()` 也能清掉） |
| `test_session_repair.py` | 未完成 tool_call 修复、半行修复、修复幂等 |
| `test_model_switch.py` | `/model list all`、跨连接切换、`--save` 持久化 |
| `test_streaming.py` | OpenAI/Anthropic/Responses 流式组装、UTF-8、降级、重试、流式和非流式取消、CLI `/stream`、Web 事件 |
| `test_resume_replay.py` | `-c` 恢复会话时的历史回显：只取最后 N 个用户回合、`0` 关闭、轮数超过实际回合数不报错、消息列表不被改写（纯显示）、tool_call 折成一行摘要且最多列三个工具名、compact 摘要与图片载体不计入轮数、助手多段文本全部保留、回显走 Markdown 渲染（表格对齐、粗体去标记）、配置默认值与边界校验、CLI 端到端（按配置回显指定轮数、`0` 时只剩消息数那一行） |
| `test_markdown_render.py` | 终端 Markdown 渲染：GFM 表格规则（`\|` 转义不再崩、表头/分隔行单元格数不等不算表格、正文行增删、无竖线行仍属表格、遇块级结构结束）、表格按终端宽度收窄（装得下时逐字节不变、窄列不被折、多列与超宽单列都有界）、ANSI 折行不丢字不切断转义且样式跨行、反斜杠转义、图片/链接/自动链接；流式与非流式输出逐字节等价（20 个样本 × 9 种分片方式）、表格延后到结束才出现、中断不丢字、渲染过程不含光标移动；CLI 端到端（伪终端渲染、管道保持裸 Markdown） |
| `test_workspace.py` | 工作空间校验、`/session new <path>`、`/workspace`、`-c` 恢复自动切换 |
| `test_workspace_lifecycle.py` | 工作空间的生命周期：删光/归档/回收/批量删除会话都不带走工作空间，只有显式删除才真的删，删掉的工作区不会自己回来；删工作区会连带删掉它的全部会话和磁盘目录，且不碰别的工作区；空工作区的目录也会被清掉 |
| `test_workspace_naming.py` | 添加工作区时的显示名：默认取路径最后一段（尾斜杠、中文、空路径都正确）、可以手填、空白被 strip、空名回落默认名、超长与重名被拒且**不留下半成品工作区**（注册与命名是一次表写入）、再次登记可改名但目录名不变、重名判定跳过自己、`_rename_workspace` 与注册共用同一套名字校验、Web 接口 `200/400` 分支与列表回显 |
| `test_workspace_model.py` | 工作区的「新会话默认模型」：没设时列表不带 `model` 键、新会话跟全局；设了写入 `workspaces.json` 并随 `/api/workspaces` 带出，新会话继承（`/api/runtime` 核对实际连接+模型）；**改了只对新会话生效**，设之前建的会话不变；`model: null` 清除后回到跟全局；空模型/未知连接/空工作区/非字符串全部 `400` 且不碰表；给没登记的目录钉模型会顺手登记；钉的连接被删后建会话不挡、`model_applied=false` 并退回全局；在主仓库的 worktree 里新建会话继承主仓库工作区的模型；落盘结构 `{connection, model}` 与 `name/dir` 并存 |
| `test_http_proxy.py` | `http_request` 的代理：`proxy` 参数走本机起的真 HTTP 代理验证（代理收到的是绝对 URL、响应是代理的）；不传/空串直连；`defaults.http_proxy` 作默认、参数优先（两个代理分别记录）；`socks5`/`https`/`file`/无 scheme/无 host/非字符串全拒且不发请求、在审批之前拒；POST 的审批详情带 `via proxy …`；环境变量 `HTTP_PROXY` 仍生效；`_normalize_defaults` 接受合法/空/null、非法 warn 回空；`load_config` 读写与 stderr 警告；`--http-proxy` 解析与默认 None；`POST /api/settings` 立即生效、持久化、非法 `400` 不落盘、清空 |
| `test_http_body_pipeline.py` | `http_request` 的正文管道（读全 → select → 去噪 → 限幅）：select 用在非 JSON 上报出 content-type 与正文开头并提示去掉 select；字段不存在时列出可用字段、下标越界报总数、路径不带多余点号；select 在超预算的大 JSON 上照常工作（以前报 `cannot select from a truncated response`）；大 HTML 才剥 script/style/svg（小页面不动、`<svgfoo>` 不算 svg、自闭合 `<svg class="icon"/>` 不吞后面的正文、`.lower()` 会长字符的 `İ` 不影响切分、未闭合标签按浏览器语义吞到末尾、5 万个未闭合开标签仍在 2s 内）；超预算落盘到会话命名空间并用 `read_file` 读得回来（共享桶不落文件）；`max_chars` 生效且被上限夹住、非整数报错；预算按**字符**算（16 万汉字截到 10 万字符；12 万字节但 4 万字符的不截）；12MB 响应体不挂死、状态行报声明值 `(read stopped at …)` 而不是读到的字节数、落盘提示写明「文件里也缺这一段」且单位是字节（不是 shell 的字符）、截断的说明不重复三遍、select 拒绝读不全的正文；`offload_note(budget=…)`；`prune_offload_files` 按年龄清共享桶与会话子目录并 rmdir 空目录、`trace_days=0` 不清、`prune_data_retention` 真删文件；schema 暴露 `max_chars` 并写明 select 先于截断、HEAD 用法与落盘指针 |
| `test_resume_scope.py` | 裸 `-c` 只恢复**当前工作区**的最新会话（以前扫全部工作区挑最新，`cd A && -c` 会打开 B 的会话并把工作空间切到 B）：挑最新会话的函数带 `workspace=` 参数时按 meta 里的 workspace 过滤、不信任目录名；不带参数仍是全局最新；尾斜杠/未展开路径也能匹配；本工作区没会话时 CLI 提示「no saved sessions in <目录名>」并新建、不碰别的项目；`-c <uuid>` 点名跨工作区照旧恢复并切换 |
| `test_maintenance.py` | 会话回收站、恢复、单个永久删除、prune、`--check`/`--doctor`、SIGTERM 退出 |
| `test_session_features.py` | 会话置顶、归档、大小、CLI 列表标记 |
| `test_memory_cleanup.py` | 长期记忆去重、按数量/时间清理、情景记忆清理 |
| `test_mcp.py` | MCP stdio/HTTP 握手、工具注入、增删改、启停、资源/提示词、只读过滤、计划门控、配置持久化、CLI 向导、端到端调用；握手/列工具失败不留子进程、close() 清孙进程、OAuth token store 的 delete 也是原子写 |
| `test_outline.py` | `read_file_outline` 多语言解析：Python `ast` 嵌套、Go/Rust/TS/JS 等括号计数、通用回退、截断 |
| `test_outline_cache.py` | outline 解析缓存：命中后结果一致、不同 `max_items` 不串、文件改动失效、LRU 上限、并发安全、二进制拒绝 |
| `test_read_files_diff.py` | `read_files` 多文件读取（共享行预算、单文件出错不中断、数量上限）与 `edit_file`/`multi_edit` 的默认摘要及显式 unified diff 回显 |
| `test_list_dir.py` | `list_dir` 排序、大小/条目数显示、隐藏文件、非目录报错 |
| `test_multi_edit.py` | `multi_edit` 跨文件原子提交、顺序应用、失败全回滚 |
| `test_search_context.py` | `search` 的 `context=N` 前后行、`output=lines`、`max_results` 上限；显式点名单文件不再被 `SKIP_EXTENSIONS` 滤掉（目录扫描仍然跳过） |
| `test_compress.py` | 工具输出压缩：保留报错/警告/声明行、JSON 结构、`--no-compress` 回退 |
| `test_context_aging.py` | 老消息老化（`compress.aging`）：只改出站副本（入参不变、返回新 list）、不删消息且 `tool_call_id` 配对不破、旧 tool 结果压成 `[aged]` 摘要（工具名/字符数/`cmd`/首行/artifact 指针）、旧 `tool_calls` 参数换成**合法 JSON** `{"_aged": …}`、最近 `after_messages` 条不动、`enabled=false`/`after_messages=0` 逐字节不变、`arg_min_chars=0` 只关参数、短结果不被撑长、幂等、带 `_compact` 的消息一律不动、已压缩结果报 `original_chars`、边界按 `block` 对齐（加几条新消息不改变老化范围）、`_outbound_view` 先去重再老化且两处出站都接上（`outbound` 与 `/api/context`）、配置/覆盖层/`configure_compression` 三处校验一致、默认策略 4 个值 |
| `test_web_compress.py` | Web 工具输出压缩设置、GET/POST、范围校验、持久化 |
| `test_web_markdown.py` | Web Markdown 渲染：基础语法、行内代码跨边界的强调/链接、引用块内列表、HTML 转义 |
| `test_web_stream_render.py` | 流式增量渲染：中途出现标题/加粗/列表/表格/代码块、节流、结束时内容完整、取消清理 |
| `test_theme_contrast.py` | 主题 token 对比度：所有主题的 muted/dim/faint-2/accent-strong 和状态色对背景达到 4.5:1；`--accent-on-bg`（压在 accent-bg / accent-bg-3 底色上的文字色）对两种强调底色达到 4.5:1，CSS 里不再出现 accent 文字压 accent-bg 的组合；思考块 `--thinking`、占位符 `--text-hint` 也达到 4.5:1；滚动条跟随主题；自动深色与手动深色 token 完全一致；主题色卡不写死 hex、从 `:root[data-theme]` 规则读实际变量 |
| `test_web_token.py` | Web token 开关：默认不需要 token（且忽略传来的 X-Token）、`--web-token` 后页面/API 均拦截错误或缺失的 token、`healthz` 始终免 token、配置 `defaults.web.token` 生效、`--no-web-token` 能覆盖配置 |
| `test_context_meter.py` | 输入框上方的上下文指示器：格式、分段着色、窄屏降级、无悬浮、`usage_live` 驱动实时刷新 |
| `test_context_inspect.py` | 上下文查看器：只读快照、summary/system/tools/body/raw/all、图片 base64 脱敏、本地私有字段不进原始请求、CLI/TUI/Web 接线、`/context` 子命令与右键弹窗 |
| `test_web_hardening.py` | Web 健壮性：`Content-Length` 撒谎/负数不挂死线程、半开连接不拖死服务、顶层异常返回 500 |
| `test_web_security.py` | Web 纵深防御：500 只回 `internal error (id …)` 不回显异常原文（traceback 进 stderr）、4xx/5xx 访问日志（2xx 不打、查询串不打）、跨站 `Origin`/`Sec-Fetch-Site` POST 403、HTML 的 CSP 头、前端重连有上限 |
| `test_file_locks.py` | 跨进程文件锁 `_path_lock`：互斥阻塞、4 进程自增不丢更新、`load_schedule_tasks` 读+重写同锁、`edit_file` 的校验→写盘拿锁、同线程嵌套同一路径不卡死（flock 按打开文件描述计，嵌套二次 open 会阻塞在自己身上）且不同路径互不影响 |
| `test_cross_process_state.py` | 三个共享状态文件的 read-modify-write 都走跨进程锁：`MemoryService.remember` 2×40 并发无重复、`_update_workspaces` 2×40 无丢失、`create_session` 2×40 序号 1..80 唯一无缺口；`compact_memory` 在模型总结期间被 `remember` 插入时跳过（skipped + reason，不声称 merged/after，不留备份，新条目存活），未被打扰时正常完成并留备份 |
| `test_web_attach.py` | 回合事件订阅（`/api/chat/attach`）：仅运行中的回合能订阅（已结束返回 None 让端点补 done）、事件能送达、`publish` 不在回合线程上阻塞（慢 socket 不能拖死整轮）、慢/坏订阅端被摘掉且不影响其他订阅端、队列有界不涨、订阅与回合结束的竞态 200 次、`do_GET` 内的局部变量不能遮蔽模块级的 `lock`（上一版这么写导致其余 GET 端点全 500） |
| `test_docs_consistency.py` | 文档与代码一致：README 工具表/工具总数/行数上限/CLI 参数、模型上下文的查找顺序与覆盖语义、兜底数值、压缩参数、tests/README 覆盖所有测试文件、已移除功能无残留 |
| `test_retention.py` | trace/checkpoint/notification/plan/goal/audit 按天数清理、0 禁用、配置校验；终态计划删除、待批准计划保留；删除会话时 trace/checkpoint 同步清理。 |
| `test_storage_ownership.py` | `~/.benben-agent` 下每一类数据都要有主：`SESSION_ASSET_SWEEPS` 覆盖全部 8 类会话资产（任何 `remove_session_*` 函数没登记就报错）、4 个删除入口统一调 `remove_session_data` 而回收站那 3 条路径不调（还能恢复）；`remove_session_data` 真的清掉 todo/run/agents/ctx/image/offload/checkpoint/trace/plan/plan 归档/goal；计划归档既跟会话删也按年龄清；新增三类保留期（todos/runs 的 `session_state`、`images`、散文件 `strays`）清旧留新、`0` 不启用、都进 `prune_data_retention` 的结果；散文件含 `config.json.before-*`、`tui-keys.log`、旧版 `todos/.lock`、对话已不存在的 `*.jsonl.lock`（活着的对话旁边的锁不碰）；`_todos_dir()`/`_todo_path()`/`_runs_dir()` 跟随运行时改写的 `SESSION_DIR`；回收站保留、purge 后不留孤儿 |
| `test_architecture_guard.py` | 单文件架构守卫：核心入口不调用 `input()`、`_run_turn_impl` 不写 stdout、`report` 事件都在 `AGENT_EVENT_KINDS`、事件带版本、trace 带版本、`docs/` 分层文件和 README 链接齐全。 |
| `test_tui_palette.py` | TUI 语义色：curses/ANSI 共用 token、ANSI 渲染输出青/洋红/黄/红、`NO_COLOR` 降级、行角色分类、Windows VT 辅助与按键常量、鼠标拖选文本按显示列切片（含宽字符/反向拖选）；`addnstr` 按显示宽度截断（CJK 两列）、`_enable_windows_vt` 退出时恢复控制台 mode |
| `test_fuzz_inputs.py` | 固定种子的轻量 fuzz：随机配置值进入 `_normalize_defaults` 不破坏默认结构、权限决策始终合法、会话 replay 和 trace 脱敏/ACP/TUI 文本工具不因畸形输入崩溃 |
| `test_core_features.py` | 0.66 核心能力：权限模式/规则/审计、沙箱 fail-closed 与 bwrap 包装、回合预算、结构化 ToolOutcome、事件总线与脱敏 trace、自定义命令、hooks、通知、新配置字段、工具搜索、rewind/fork 数据层与 ACP prompt 解析 |
| `test_plan_controller.py` | `PlanModeController`：切换/保存/恢复计划模式、无状态会话回落默认值、切模式清挂起计划、CLI 与 Web 各持一份互不干扰；计划状态写入独立目录 |
| `test_parallel_sessions.py` | 多会话并行隔离：占位 id 落成真实 id 后历史仍在、同一会话第二轮沿用同一份记录、新会话不继承旧历史、计划模式不串会话、并行请求互不干扰且服务端无异常栈 |
| `test_session_workspace.py` | 会话级工作区（`SessionWorkspace`）：`Workspace.root`/`shell_state`/`skills` 按上下文变量解析、无绑定时回落进程默认、两个工作区交替绑定互不污染、`read_file` 的相对路径基准随会话、`ShellState` 不共享（一个会话切 shell 不影响另一个）、会话的目录一旦定下不可重绑、记忆条目标注的工作区随会话、系统提示描述的是本会话目录、后台任务按会话归属（看不到/停不掉别人的，报错不泄露别人的 job id）、归属标识不随 uuid 重编而变 |
| `test_workspace_isolation_e2e.py` | 多会话工作区端到端：真起 `--web`，两个会话各在一个工作区时各自回报自己的目录、`/api/new` 不再改进程默认（串台根因）、建完 B 后回头问 A 仍报 A 的目录、会话列表里每行各报自己的目录、`/api/shell` 按会话切换且不影响其他会话 |
| `test_output_offload.py` | 大输出落盘：阈值边界（恰到阈值原样返回、超一字符即落盘）、文件内容与原输出一致且提示里的路径能 `read_file`/`search` 续读、落盘失败退化成截断提示而不谎报文件、文件 0600 与目录 0700、落盘文件随会话删除清理（彻底删除与清空回收站会删、仅移入回收站则保留、多文件全部清掉且不影响其他会话、重复删除与空 uuid 不报错、三条删除路径都挂了清理）、10 MB 硬上限时明确告知文件也缺这一段（不再用「完整输出」措辞）、无空档（超预算一律落盘且声称长度与实际一致）、报错在尾部时仍可见且给模型的长度不超预算、`job_output` 的尾部提示只在真被截断时出现、常量不变量（阈值≥HEAD+TAIL、阈值==MAX_TOOL_OUTPUT、TAIL>0、硬上限>阈值）、调参失当时 head/tail 仍不重叠且省略数不为负 |
| `test_git_summary_undo.py` | git 输出结构化摘要 + 写文件撤销：`git diff` 摘要报文件数/增删数/文件名清单（超 40 个折叠）、非 diff 内容与空输出不产生摘要、`git status` 按暂存/未暂存/未跟踪三列计数（`MM`/`AD` 两列都算、长格式因翻译依赖不解析）、`git log` oneline 与完整格式两种计数（diff 里的 `-hash` 不算提交）、命令识别（`git -C`/env 前缀/`--no-pager` 识别，`sudo`/`sh -c`/非 git 命令不动）、超阈值 diff 截断后摘要仍在最前面、undo 覆盖 write_file/edit_file/multi_edit 三条路径、multi_edit 逐文件存快照并按逆序回滚、无快照/用掉的 stamp/非法 stamp 的报错、会话隔离、快照上限丢最旧、无会话时写入不被快照失败阻断、真实 git 仓库端到端、只读模式拦 undo、**undo 也走审批**（拒绝后文件不改且快照仍在，可重试）、**写盘失败时快照不被吃掉**（写盘失败时 undo 报错但快照保留，修好后能重试成功）、**CRLF 文件的快照字节保真**；**超上限的批次整批不记快照**（消息写 `batch undo unavailable`）、淘汰按批次整组走（两批各 30 个时旧批整组淘汰、新批仍能 `undo(batch=true)`）、**单文件 undo 命中组员会说明「整批已不能再整批撤」**、批次不全时报错写明「记了几个/剩几个」、**非 UTF-8 文件 write_file 报 `not a UTF-8 text file` 而不是冲突**、快照在写盘之前记（写盘失败不留孤儿快照）、**单份 2 MB / 单会话 64 MB 体积上限**、`observe_paths` 命中的文件被 shell 改过也能 undo（变了多个归成一批）、文件被删后 undo 报「no longer exists」、`checkpoints()` 的 ready/conflict/missing 状态与 `checkpoints_text()`、变更日志按会话分桶且 report 用可读大小、**`/undo` 对人类开放**（斜杠命令 + `POST /api/checkpoints` + Web 入口）（Windows 上 undo 不能往每行之间塞空行，`write_file` 的内容按原样落盘） |
| `test_spawn_task.py` | 任务子代理（`spawn_task`）：子任务独立上下文跑完整循环自给终结论、十个角色实际请求、指定文件/符号/命令执行边界、创建重名保护、预设工具白名单与空集、实际请求和执行一致、原地编辑刷新、只读子任务工具裁剪与 `run_command` 白名单（含 `shell` 参数与参数别名归一）、回传消息经 `clean_assistant_message` 清洗、cancel 从父向子传播且不泄漏 watcher 线程、步数上限与非法 `max_steps` 的归一、禁止嵌套、预设 instructions 注入、内置与磁盘预设按字段合并/覆盖/禁用（开关不会抹掉内置描述）、Markdown 往返与非法名拒绝、`save` 与 `all_merged` 形状一致、大小写文件名被跳过且不互相覆盖（大小写不敏感的文件系统上跳过该断言）、未知预设名报错并列出可用名、子代理提示词里的运行时信息（工作目录/步数预算/独立工具配额/只读限制）、父子及并行子代理调用预算互不消耗、父级取消/暂停/清单更新/时间截止仍生效、`manage_task_profile` 的 list/save/delete 与内置预设不可改、工具暴露范围（只读会话/定时任务/子代理都拿不到）、`scheduled_run` 下不提供 `spawn_task` |
| `test_registry_concurrency.py` | `ModelRegistry` 并发安全：`resolve()` 走兜底遍历时用快照而非活字典（防止另一个会话 `merge_remote()` 扩容时抛 `dictionary changed size during iteration`）、写操作持锁、`_sse` 的写入在锁内（命令的 stdout/stderr 两个线程会同时写同一个 SSE 流） |
| `test_loop_detection.py` | 循环检测真的会中断：模型反复用相同参数调只读工具时，先提示两次、再次重复则结束本轮（不是跑满 `max_steps`），最后一条是「本轮停止」告警；**每轮换个文件读、调用各不同但内容都见过时同样判为空转**（这一条能区分「整轮输出完全相同」的旧检测，旧实现会一直跑到步数上限）；改过之后能正常结束；每轮都有真实新内容时不误判（能跑完 10 轮调查）；连续写同一文件不算循环（写操作不参与计数） |
| `test_tool_cache_isolation.py` | 工具列表缓存按会话隔离：缓存键含会话级的 `plan_mode`，缓存在绑定会话上（CLI 无会话时回落 workspace）、`WebSession` 的 `__slots__` 含缓存字段与失效方法、并发下两种计划模式互不串味、同一状态第二次调用命中缓存 |
| `test_tool_capture_scope.py` | `_tool_capture_scope` 统一四个捕获 ContextVar 的 set/reset：作用域内 `_capture_result` 等落到 yield 出的 dict、正常退出/异常后全部复位、`edits=None` 只关编辑捕获、外层已绑的值在退出后恢复而非清空、两个线程各自作用域互不串、源码里不再有手工 set/reset |
| `test_compact_single_request.py` | 压缩改单次请求：只发一次模型调用、超窗口时丢最早的消息、承接旧摘要、预算计算与截断 |
| `test_estimate_perf.py` | token 估算改造：正则数宽字符与旧实现逐字节等价、`context_usage` 只扫描一次历史、`project_context_tokens` 复用传入的本地值 |
| `test_chat_lock_scope.py` | 对话回合不持有全局会话锁：`run_turn` 与 SSE 写入在锁外、锁块足够窄、替换 state 的端点（`/api/open`、`/api/new`、`/api/delete`）在忙时返回 409、回合进行中其他请求仍能快速响应 |
| `test_background_and_http.py` | 后台任务与 HTTP 工具：`background=true` 起任务、`job_output` 读尾部、`job_cancel` 杀进程树、数量上限与自动超时、`http_request` 的 GET/POST/4xx/重定向/非法 URL |
| `test_compact_prompt.py` | 可选章节、分角色请求、50 次滚动压缩、超长消息首尾保留、常见敏感字段脱敏、异常及无收益摘要不得写回 |
| `test_usage_protocol.py` | 前后端 usage 协议：跑一次真实回合拿到后端发出的 usage_live 文本和结构化 data，再喂给页面真实函数——结构化 data 能直接渲染，文本兜底能解出上下文百分比且与快照一致。防止两边字段名再次静默脱节 |
| `test_latency.py` | 首字、思考耗时和消息时间：流式 thinking/content TTFT、thinking_end 耗时、usage 的 think/ttft、turn_end 与 `_latency` 持久化、`_ts` 消息时间与旧日期格式、history_view 可选回放思考、TUI 历史元数据、非流式只记 req、CLI 完成提示 |
| `test_latency_ui.py` | Web 首字/思考状态：延迟指示器实时刷新与清理、思考块 `thinking active/done` 计时、历史思考块的耗时和首字提示 |
| `test_gui_tools.py` | 屏幕工具：默认关闭且 `dispatch` 拒绝执行、`--gui-use` 才暴露、无显示时不给工具、`view_screen` 返回 `ToolImage`、截图作为 tool 结果之后的独立 user 消息发回模型（tool 消息保持纯文本、本地标记不上线）、确认开关控制 `click` 等写操作、只读与定时任务下的工具裁剪、参数校验、PNG/JPEG 尺寸解析、压缩切分不把图片消息当用户回合 |
| `test_gui_backends.py` | GUI 后端与安全：X11/Wayland 检测、新工具 schema、dispatch 参数白名单、`move_mouse`/`clipboard` 审批、窗口相对坐标、敏感窗口拒绝、截图清理、OCR 行分组、`find_text`/`click_text`、稳定等待 |
| `test_ssh.py` | SSH/SFTP：多主机与默认主机、密钥/sshpass 密码、密码不进 argv、host key 策略、连接复用、只读/审批、SFTP 上传下载与原子替换、路径注入、工具暴露 |
| `test_terminal.py` | Web 终端：本地 PTY 生命周期、输出/输入/resize/关闭，WebSSH 交互参数、伪 ssh 输入输出、只读/未知主机拒绝；SFTP 列表解析、上传/下载/建目录/删除路由 |
| `test_stream_cancel.py` | 停止流式请求：流中途静默能被停止且报 `ChatCancelled`（而不是"流提前结束"）、请求一直不返回响应头也能停止（不再卡到 idle 超时）、重试退避期间停止不被延迟、正常流不受影响；`Retry-After` 认 HTTP-date、重试耗尽保留 `__cause__` |
| `test_turn_outcome.py` | 回合结局（outcome）由核心统一产出：正常回答是 `completed`、用户取消是 `stopped`、预算耗尽是 `budget`（不是「达到最大步数」）、模型拒答是 `blocked`、抛异常是 `interrupted`、`ChatError` 是 `error`（任务中心 phase 是 `failed`，不是 `interrupted`）；`turn_end` 事件带 `outcome`/`ok`；任务中心 phase / ACP stopReason / 定时任务报错表都覆盖全部 outcome |
| `test_model_failure_reporting.py` | 模型请求失败（`ChatError`）的表述：SSE 发 `error`、`done.outcome==error`、任务中心 phase `failed`、`max_retries=0` 时不重试、服务端 stderr 打 `[chat] model request failed: …` |
| `test_stream_timeout_settings.py` | 流式超时与重试预算：连接超时与空闲超时是两个独立值（默认 30/60）、两项均可热更新、保存即时生效、换连接后保留新值；`max_retries` 默认 5、可配置且热更新 |
| `test_confirm_skip_paths.py` | 免确认目录：默认包含 /tmp 与 /var/tmp、`write_file`/`edit_file`/`multi_edit` 命中时不再询问、`..` 与符号链接不能逃出白名单、同前缀目录不误匹配、空列表等于全部询问、`multi_edit` 有一个文件在外就询问、只读运行仍然拒绝写入、不影响 shell 重定向的只读判定 |
| `test_parallel_tools.py` | 性能改动的等价性：`tool_schemas` 按签名缓存及失效（含 MCP 同数量换 schema）、同回合工具按「连续读取段」调度（段内只读工具并发且结果顺序/内容与串行一致、写操作是切断点且段间严格串行、写完之后的读取重新执行不被去重、段内取消不产生 tool_call 缺项）、重复 `(tool, args)` 去重返回指向而非副本且不跨越写操作、每个 `tool_call` 都有对应 tool 消息（`submit_plan` 后跳过但占位、中途取消占位、拒绝计划后下一回合不受影响、`submit_plan` 失败不算提交）、并发路径单个工具意外异常不丢整批结果、`search` 字面量预过滤与无预过滤参照逐 pattern 输出一致（含内联 `(?i)`、非 ASCII、VERBOSE、可选量词）、`IncrementalTokenCounter` 与全量 `estimate_tokens` 等价、`compact_history` 原地改写及各类原地修改均被检测、append 保持增量、HTTP 端到端 tool 消息序列 |
| `test_tool_fixes.py` | 基于历史会话统计的工具修补：`cd`/`pushd`/`popd`/`dirs` 前缀的复合命令算只读（confirm 模式不再弹窗，带变量/命令替换/未知选项的仍不算）、`run_command` 描述明确不要 `cd`、工具名/参数名别名（`read_command`、`cmd`/`timeout`/`timeout_ms`、`file`/`file_path`、`query`/`dir` 等）映射后仍走原审批与只读检查、正确拼写的参数不被覆盖、`job_output(wait_seconds)` 阻塞等任务退出且可被取消/上限封顶/非法值忽略 |
| `test_uploaded_image_paths.py` | 上传图片的路径要告诉模型：上传即落盘、消息里带真实路径、落盘时复用已写好的文件不写第二遍、重复落盘幂等、`describe_image` 能吃会话图片引用、工具描述不再说「你不能看图」、CLI 用用户原路径、重新加载后路径仍在、没有图片时不加任何东西 |
| `test_bots.py` | 机器人（bot）：内置默认 bot 不落盘也有出厂人设与准则、Markdown 渲染与解析往返一致、frontmatter 缺失也能解析、保存/删除/复制/恢复出厂、名称与长度校验、会话 meta 记录 bot、切换 bot 追加记录且后写的赢、升级前的旧会话回落到默认 bot、提示词按「身份→平台事实→行为准则→工具指引」分层、bot 的标题被降级因而伪造不了系统段落 |
| `test_web_router.py` | Web 路由框架：精确/参数匹配、重复注册拒绝、405 + Allow、do_GET/do_POST 只调用 `_dispatch`、路由表无重复、WEB_HTML 的 `/api` 路径与注册表双向一致、端到端 405/404 |
| `test_tool_registry.py` | 工具元数据单一事实源：schema 与 `TOOL_METADATA` 双向覆盖、只读/并行/写/GUI/计划状态工具/SSH/记忆集合均由元数据派生、dispatch 从元数据生成、条件工具与 MCP 资源单独处理 |
| `test_tool_exposure.py` | 工具按需暴露：`search_tools` 只在工具撑大（≥30）时给、`list_shells` 只在多种 shell 语法时给、`manage_task_profile` 默认关（`defaults.manage_task_profile`，只读会话开了也不给）、`--no-http`/`http_enabled=false` 后 `http_request` 不给 schema 且 dispatch 拒绝、`spawn_tasks` 并入 `spawn_task(tasks=…)`（task/tasks 二选一校验、旧名仍可 dispatch）、`todo` 描述瘦身到 700 字以内且规则要点仍在 |
| `test_tool_error_containment.py` | 单个工具的意外异常被限制在该次调用：串行路径也捕获 `Exception`、回填 error tool 结果、traceback 到 stderr、回合继续并产出最终回答 |
| `test_message_model.py` | 规范化 `Message`：wire 往返保留 tool_calls/name/私有字段、空可选字段不落 wire、`build_user_message`/`clean_assistant_message` 走同一模型 |
| `test_concurrency_isolation.py` | 多会话并发隔离：并行读取保留会话工作区、`run_turn` 每次绑定独立 `TurnContext`、SSE 锁按连接、SkillManager reload 通知、history 缓存、session 摘要缓存上限、Ssh/Mcp 并发、`_has_command` 缓存、工具签名不解析预设文件 |

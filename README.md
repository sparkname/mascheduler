# MAS Scheduler — 面向软件研发工作流的多智能体动态任务调度系统

按《多智能体动态任务调度系统-毕业设计实施策划方案.docx》5 步路线推进实现。

## 当前进度

- [x] **第 1 步：基础骨架与云端适配层**（已完成并全部验收通过：health 五项 true、pytest 13 passed 含云端真调与 MySQL token 计费落库）
- [x] **第 2 步：调度内核与核心算法**（已完成并全部验收通过：自实现 Kahn/depth/环检测 SCC 反馈/BFS 闭包、多维加权分配器 Cap/Rep/LoadFree/Sem + theta_cap 能力缺口、B1/B2/B3/Ours 策略、Redis Lua 槽位锁与看门狗、结果缓存、EWMA 信誉、Planner JSON 与环自修复；全量 pytest 39 passed 含 10 表述真调 10/10 通过）
- [x] **第 3 步：Agent 通信、三级降级与 HITL 闭环**（BaseAgent+5 角色模板、产物目录规范、Docker 隔离沙箱镜像 `mascheduler-sandbox:1.0` 与本地兜底、L0~L3 降级及 `auto_hitl=false` 失败跳过、挂起快照与 Redis Stream 事件总线 + SSE Last-Event-ID、主动挂起协作式取消、resume Redis 锁+CAS 409、Redis 重启从 MySQL 恢复槽位；7 节点双分支真实云端故障注入+resume DoD 全通过；极简联调页 `GET /debug`）
- [x] **第 4 步：Vue 3 三合一可视化大屏**（已完成并全部验收通过：Vite+Vue3+TS+Pinia+Element Plus+Vue Flow+Dagre LR+ECharts；真实 Chrome 浏览器端到端 DoD 3 部分全过、JS 报错 0 个）
  - DAG 画布：8 状态配色与动效严格对齐方案 §8.2（含 PENDING 上游挂起浅黄锁、READY 呼吸、RUNNING 蓝框脉冲+流动入边、WAITING_HUMAN 琥珀黄 1.2s 强闪、SKIPPED 灰虚线）；手动拖拽坐标 localStorage 持久化不被状态刷新覆盖；SSE 以快照 `last_event_id` 为起点增量订阅、断线原生 `Last-Event-ID` 重连 + 快照静默对齐，刷新页面 `task_id` 与 `started_at` 不变。
  - HITL 闭环弹窗：失败原因 + 近 3 次重试摘要、修改 Prompt / 附加约束 / 接手 Agent 下拉（Auto 或指定实例）/ 高级项（模型档位、超时上限、强制下游重跑）、影响范围提示条；「仅保存不执行」「恢复执行」防连点与 409 冲突刷新；多挂起队列横幅与非打断通知；关闭弹窗或刷新后队列横幅仍可一键重开。
  - 右侧 Agent 面板：6 实例槽位与信誉、当前执行任务与时长、ECharts 完成量堆叠柱图与信誉折线、最近 20 条实时事件。
  - 底部策略对比控制台（`/` 与 `/benchmark` 均直达）：B1/B2/B3/Ours 多选 + A1~A4 消融预设，30 个基准用例（S01~S10 / M01~M10 / C01~C10）已全部用真实 Planner 预生成并冻结 DAG（`benchmarks/frozen_dags/`），跑批默认 `auto_hitl=false` + `cache_enabled=false`，3 秒轮询，四指标（成功率 / Makespan / 平均 Token / Jain 公平指数）并排柱状图 + 均值/标准差表 + 明细点击回放 + CSV 导出。同一时间只允许一个 running 批次，重复启动返回 409。注：交互控制台得分使用运行时节点通过率代理（`score_mode=runtime_node_pass_proxy`），论文与密封终考成绩一律以 `run_all.py` 离线密封终考 `CaseScore` 为准。
- [x] 第 5 步：基准测试与论文实验出图（30 密封用例自检 30/30 满分、反例 30/30 被拒；全量 675 次非专项运行 + HITL/缓存专项完成；7 张 PNG+PDF 图与 Table 1–4 已生成，`plot_results --verify` 505/505 通过；论文初稿/定稿见 `thesis/`。注：前端 `/benchmark` 实时交互控制台为快速反馈使用 `runtime_node_pass_proxy` 代理分，论文与密封终考成绩一律以 `run_all.py` 离线密封终考 `CaseScore` 为准）
  - 密封终考：30 个用例的 `case.yaml` / `test_case.py` / `checks.py` / 参考解全部生成，`benchmarks/selfcheck_cases.py` 在断网 Docker 沙箱自检 **30/30 参考解满分 + 30/30 空壳反例全拒**。`contract_prompt` 公开注入 Designer/Coder/Tester，`test_case.py` 绝不进入运行时 Prompt。
  - `scorer.py`：`CaseScore = 0.50×PytestPassRate + 0.30×AcceptancePassRate + 0.20×StaticRuleScore`，`success = CaseScore≥0.85 且 PytestPassRate>0`；`run_metrics.py` 统计三段不重叠 Token（输入未命中/缓存命中/输出）、真实费用、Coder 双实例忙时 Jain 指数。
  - `benchmarks/run_all.py`：一条命令无人值守跑完 Pilot/主对比/消融/敏感性/HITL+缓存专项；冻结 DAG、交错执行、CSV+JSONL 双写断点续跑、成本/Token 熔断、Ctrl+C 优雅停止。
  - `benchmarks/plot_results.py`：从原始 CSV 生成 7 张论文图（dpi=300 PNG + PDF 矢量、英文坐标、指定色板）与 Table 1–4（CSV/Markdown/LaTeX），`--verify` 从 CSV 独立复算校验全部图数据一致。

## 环境准备说明

1. **Docker Desktop**：需在宿主机正常启动（WSL2 后端依赖 `wsl.exe`）。
   本机 `3306` 端口已被 Windows 本地 `MySQL80` 服务占用，因此容器 MySQL 默认映射到 **3307**
   （`.env` 中 `DATABASE_URL=mysql+aiomysql://root:dev123456@127.0.0.1:3307/mscheduler`）。
   Redis 映射 `127.0.0.1:6379`，默认密码 `devredis123`（见 `.env` 中 `REDIS_URL`）。
   修改 compose 后请执行 `docker compose up -d` 使 Redis 密码与端口绑定生效。
   Docker 沙箱为默认模式：Docker 不可用时节点会失败，不会再静默落到宿主机执行生成代码。
   仅排障时可显式设置 `SANDBOX_MODE=local`。

2. **API Key（支持 AMD Token Lab / 硅基流动 / DeepSeek 官方三通道）**：
   - **当前全量实验主通道：AMD Token Lab**（OpenAI 兼容入口 `https://api.tokenlab.amd.com/v1`，`TOKENLAB_API_KEY=tl-...`），`MODEL_MAIN=DeepSeek-V4-Flash`、`MODEL_PRO=DeepSeek-V4-Flash`、`MODEL_LIGHT=Qwen3.8-27B`。Token Lab 不提供 `/v1/embeddings`，语义分量自动切换确定性本地 256 维哈希 Embedding；其 `usage.cost` 为免费额度点数而非人民币，`cost_yuan` 字段仅用于预算账本记账，论文成本对比以三段 Token 消耗为准。
   - 硅基流动：模型 ID 带 `/`（如 `deepseek-ai/DeepSeek-V3.2`）自动路由到 `SILICONFLOW_API_KEY`；余额 ≤ 0 时所有接口（含免费 bge-m3）返回 402 `balance insufficient`，批测探针会提前熔断以避免写入假 0 分。
   - DeepSeek 官方：填入 `DEEPSEEK_API_KEY`，并把 `MODEL_MAIN`/`MODEL_PRO` 设为对应官方模型 ID。

## 快速启动（第 1 步）

```bash
# 1. 启动 MySQL + Redis
docker compose up -d

# 2. 后端虚拟环境（已建在 backend/.venv；如重建可用 python -m venv backend/.venv）
cd backend
.venv/Scripts/python.exe -m pip install -r requirements.txt

# 3. 执行数据库迁移（创建 5 张核心表）
.venv/Scripts/python.exe -m alembic upgrade head

# 4. 运行测试
.venv/Scripts/python.exe -m pytest tests/ -v

# 5. 启动 FastAPI（默认仅本机 8000 端口；答辩机不要绑 0.0.0.0）
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

健康检查：`curl http://127.0.0.1:8000/api/health`

- `mysql` / `redis` / `docker_sandbox` 表示本地依赖连通性
- `deepseek_key` / `siliconflow_key` 表示 `.env` 中已填入有效格式的 API Key（填入非占位符后自动变 true）

## 前端启动与使用（第 4 步）

```bash
# 方式一（推荐，单端口直接体验完整大屏）：构建生产包后由 FastAPI 直接托管
cd frontend
npm install --registry=https://registry.npmmirror.com
npm run build
# 确保后端 uvicorn 已在 8000 端口运行（不要用 --reload 跑长跑批）：
# 浏览器直接访问：
#   http://127.0.0.1:8000/            主工作台（默认选中底部「策略对比」Tab）
#   http://127.0.0.1:8000/benchmark   同一工作台并定位到策略对比控制台

# 方式二：前端热更新开发模式（Vite 5173 端口，自动把 /api 代理到 8000）
cd frontend
npm run dev
# 浏览器访问 http://127.0.0.1:5173/

# 前端类型检查
npm run type-check
```

大屏内置两个一键验收入口：
1. **「一键 HITL 故障演示」**：载入内置 7 节点预设（A→B→D 与 C→E→F 汇合 G），在启动前给 B 注入持续故障并设 `max_retries=1`（`auto_hitl=true`），B 耗尽重试后进入 `WAITING_HUMAN` 琥珀黄强闪并弹出 HITL 窗口；修改目标描述并指定 `CoderAgent-2` 点击「恢复执行」，可观察上游与并行分支零重跑、仅重跑当前节点及下游子图直至最终 `SUCCESS`。
2. **策略对比控制台「快速演示」**：B1/B2/B3/Ours 四策略在 S01、S02 冻结 DAG 上交错跑批（共 8 个 Job），实时查看四张指标柱状图与汇总表；也可切换全部 30 用例、调整重复次数与 A1~A4 消融预设跑正式实验。
3. 浏览器自动化端到端验收脚本（需本机已安装 Chrome 与 `playwright`）：`python scripts/verify_step4_dod_browser.py`。

## 第 5 步：基准实验与论文出图

```bash
# 1. 30 密封用例自检（Docker 断网沙箱，30 正样本 + 30 空壳反样本）
cd benchmarks
../backend/.venv/Scripts/python.exe selfcheck_cases.py

# 2. Pilot 24 次预实验（3 简单 + 3 中等 × B1/B2/B3/Ours × 1），实测成本与耗时
../backend/.venv/Scripts/python.exe run_all.py --suite pilot --max-cost-yuan 120

# 3. 一条命令无人值守跑完全部实验（断点续跑：重跑同一命令自动跳过已完成组合）
../backend/.venv/Scripts/python.exe run_all.py --suite all --workers 4
#   --workers N 启动 N 个隔离工作进程，每个进程独占 6 实例池（独立 Redis 槽位命名空间），
#   顶层并发仍为 1，保证 makespan/Jain 口径与单机独占执行一致，墙钟吞吐约提升 2~3 倍
#   中断后 Ctrl+C 会收尾在跑任务并打印续跑命令；预算熔断默认 120 元
#   仅跑特定套件/用例：--suite ablation --cases S01,M01,C01 --repeat 3 --batch-id my_exp

# 4. 生成 7 张高清论文图（PNG dpi=300 + PDF 矢量）与 Table 1-4，并复算校验
../backend/.venv/Scripts/python.exe plot_results.py --verify
```

结果目录 `benchmarks/results/`：
- `step5_<suite>.csv` + `.journal.jsonl`：每次运行的全量指标（密封得分、分档、Token 三段、费用、Jain、忙时、Stream 区间）；
- `step5_<batch>_hitl_summary.csv` / `_hitl_gantt.csv`：HITL 整图重跑 vs 局部断点续传甘特与恢复节省比；
- `step5_<batch>_cache.csv`：缓存开关冷/热轮次对比；
- `fig1..fig7_*.png/.pdf`、`table_1..4_*.{csv,md,tex}`、`paper_figures_manifest.json`、`verify_report.json`。

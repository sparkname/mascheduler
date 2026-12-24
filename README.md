# MAS Scheduler — 面向软件研发工作流的多智能体动态任务调度系统

按《多智能体动态任务调度系统-毕业设计实施策划方案.docx》5 步路线推进实现。

## 当前进度

- [x] **第 1 步：基础骨架与云端适配层**（已完成并全部验收通过：health 五项 true、pytest 13 passed 含云端真调与 MySQL token 计费落库）
- [x] **第 2 步：调度内核与核心算法**（已完成并全部验收通过：自实现 Kahn/depth/环检测 SCC 反馈/BFS 闭包、多维加权分配器 Cap/Rep/LoadFree/Sem + theta_cap 能力缺口、B1/B2/B3/Ours 策略、Redis Lua 槽位锁与看门狗、结果缓存、EWMA 信誉、Planner JSON 与环自修复；全量 pytest 39 passed 含 10 表述真调 10/10 通过）
- [x] **第 3 步：Agent 通信、三级降级与 HITL 闭环**（BaseAgent+5 角色模板、产物目录规范、Docker 隔离沙箱镜像 `mascheduler-sandbox:1.0` 与本地兜底、L0~L3 降级及 `auto_hitl=false` 失败跳过、挂起快照与 Redis Stream 事件总线 + SSE Last-Event-ID、主动挂起协作式取消、resume Redis 锁+CAS 409、Redis 重启从 MySQL 恢复槽位；7 节点双分支真实云端故障注入+resume DoD 全通过；极简联调页 `GET /debug`）
- [ ] 第 4 步：Vue 3 三合一可视化大屏
- [ ] 第 5 步：基准测试与论文实验出图

## 环境准备说明

1. **Docker Desktop**：需在宿主机正常启动（WSL2 后端依赖 `wsl.exe`）。
   本机 `3306` 端口已被 Windows 本地 `MySQL80` 服务占用，因此容器 MySQL 默认映射到 **3307**
   （`.env` 中 `DATABASE_URL=mysql+aiomysql://root:dev123456@127.0.0.1:3307/mscheduler`）。
   Redis 映射 `6379`。

2. **API Key（支持 DeepSeek 官方 / 硅基流动双通道）**：
   - 若只使用硅基流动（本项目当前配置）：模型 ID 带 `/`（如 `deepseek-ai/DeepSeek-V4.1-Flash`）会自动路由到 `SILICONFLOW_API_KEY`；对话与 `BAAI/bge-m3` Embedding 共用一把 Key。
   - 注意：硅基流动在账户余额 ≤ 0 时会拦截所有接口（含免费 bge-m3，返回 402 `balance insufficient`），需先充值少量余额（20~50 元足够开发与 Pilot）。
   - 若使用 DeepSeek 官方：填入 `DEEPSEEK_API_KEY`，并把 `MODEL_MAIN`/`MODEL_PRO` 设为 `deepseek-flash`/`deepseek-v4-pro`。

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

# 5. 启动 FastAPI（默认 8000 端口）
.venv/Scripts/python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

健康检查：`curl http://127.0.0.1:8000/api/health`

- `mysql` / `redis` / `docker_sandbox` 表示本地依赖连通性
- `deepseek_key` / `siliconflow_key` 表示 `.env` 中已填入有效格式的 API Key（填入非占位符后自动变 true）

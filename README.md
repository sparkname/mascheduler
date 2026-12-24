# MAS Scheduler — 面向软件研发工作流的多智能体动态任务调度系统

按《多智能体动态任务调度系统-毕业设计实施策划方案.docx》5 步路线推进实现。

## 当前进度

- [x] **第 1 步：基础骨架与云端适配层**（Docker Compose MySQL8/Redis7、FastAPI `/api/health`、SQLAlchemy 5 表 + Alembic、LLMClient 思考开关/L0 重试/计费、EmbeddingClient + Redis 缓存、单测）
- [ ] 第 2 步：调度内核与核心算法
- [ ] 第 3 步：Agent 通信、三级降级与 HITL 闭环
- [ ] 第 4 步：Vue 3 三合一可视化大屏
- [ ] 第 5 步：基准测试与论文实验出图

## 环境准备说明

1. **Docker Desktop**：需在宿主机正常启动（WSL2 后端依赖 `wsl.exe`）。
   本机 `3306` 端口已被 Windows 本地 `MySQL80` 服务占用，因此容器 MySQL 默认映射到 **3307**
   （`.env` 中 `DATABASE_URL=mysql+aiomysql://root:dev123456@127.0.0.1:3307/mscheduler`）。
   Redis 映射 `6379`。

2. **API Key**：复制 `.env.example` 为 `.env`，填入真实：
   - `DEEPSEEK_API_KEY`（主推理 `deepseek-flash` / 攻坚 `deepseek-v4-pro`）
   - `SILICONFLOW_API_KEY`（Embedding `BAAI/bge-m3` + 轻量模型）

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

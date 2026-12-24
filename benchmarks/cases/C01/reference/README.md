# 限流短链服务

## 快速启动
`uvicorn app.main:app --port 8000`

## 接口列表
POST /links, GET /{code}, GET /links/{code}/stats, POST /config/rate-limit

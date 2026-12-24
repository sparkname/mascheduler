# Todo REST 服务

## 快速启动
安装依赖后运行：`uvicorn app.main:app --reload --port 8000`，OpenAPI 文档位于 /docs。

## 接口列表
- POST /todos：创建待办
- GET /todos：标签筛选与截止时间排序
- POST /todos/batch_status：批量更新状态
- GET /todos/{todo_id}：详情
- DELETE /todos/{todo_id}：软删除

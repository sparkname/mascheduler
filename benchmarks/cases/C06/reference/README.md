# 多租户 RBAC

## 启动
uvicorn app.main:app

## 说明
基于 X-Tenant-ID 行级隔离与 X-User-Role 权限校验。

"""30 sealed benchmark cases S01-S10 / M01-M10 / C01-C10 (§9.3).

`requirement` is the clean user-facing requirement stored on Job and shown in UI.
`planner_requirement()` appends the expected artifact signature convention
(solution.py vs FastAPI app/main.py + SQLite) so frozen DAGs agree on module names.
"""
from __future__ import annotations

from typing import Any

# (case_id, title, level, kind, requirement_summary, test_focus)
_RAW_CASES: list[tuple[str, str, str, str, str, str]] = [
    # ---- S01~S10 简单单模块 (solution.py) ----
    ("S01", "滑动窗口限流器", "easy", "module",
     "实现线程安全的内存滑动窗口限流器，支持自定义窗口秒数与最大请求数，提供 SlidingWindowRateLimiter(window_seconds, max_requests) 类及 allow(key) 接口（支持传入当前时间戳可选参数便于测试），窗口边界准确且不串 key。",
     "模拟时间戳边界、超阈值拒绝、不同 key 隔离"),
    ("S02", "通用 LRU 缓存", "easy", "module",
     "实现容量受限的 LRU 缓存类 LRUCache(capacity)，支持 get(key, default=None)、put(key, value, ttl=None)、delete(key) 与过期 TTL 惰性清理，get/put 均为 O(1) 复杂度（使用 OrderedDict 或双向链表）。",
     "容量淘汰顺序、访问刷新热度、过期清理"),
    ("S03", "短链生成与解析核心", "easy", "module",
     "实现短链 ID 生成与解析纯逻辑模块（solution.py），提供 ShortLinkCodec(expire_seconds=3600) 类，支持 encode(url)->短码、decode(code)->原url（过期或不存在抛 ValueError）、Base62 编解码与碰撞处理。",
     "编解码互逆、万级生成无重复、过期短链拒绝解析"),
    ("S04", "数据加密封装工具", "easy", "module",
     "实现对称加解密封装工具模块 solution.py（优先使用标准库 hashlib/hmac 派生密钥流与 HMAC 完整性校验的 AuthenticatedCipher 类，禁止 ECB 与硬编码密钥；若环境有 cryptography 可用 Fernet），提供 encrypt(plaintext: str)->str 与 decrypt(token: str)->str，密文随机且篡改后解密抛 ValueError。",
     "密文随机性、加解密还原、篡改密文抛异常"),
    ("S05", "日志统计解析器", "easy", "module",
     "编写解析 Nginx 风格访问日志的脚本模块 solution.py，提供 parse_access_logs(lines: list[str]) -> dict 函数，返回 {\"status_counts\": dict, \"top_paths\": list[tuple[str,int]], \"avg_latency_ms\": float}，兼容含脏行、空行、乱序时间戳的样例日志。",
     "喂入含脏行、空行、乱序时间戳样例，断言统计值精确相等"),
    ("S06", "金额与中文大写转换", "easy", "module",
     "实现金额转中文财务大写字符串模块 solution.py，提供 amount_to_chinese_upper(amount) -> str（接受 int/float/Decimal/str，精确到分四舍五入，正确处理负数、0 元、万级/亿级连续零、角分边界）。",
     "0 元、万/亿连续零、角分边界、负数用例全对"),
    ("S07", "JSON 扁平化与还原", "easy", "module",
     "实现嵌套 dict/list 与点分隔路径键值对互转模块 solution.py，提供 flatten(obj: dict) -> dict 与 unflatten(flat: dict) -> dict，支持数组下标（如 a.b[0].c 或 a.b.0.c 并约定一致）、空字典与空数组保留。",
     "双向转换恒等性、空字典/空数组、特殊键边界"),
    ("S08", "布隆过滤器模拟", "easy", "module",
     "实现布隆过滤器模块 solution.py，提供 BloomFilter(capacity: int, error_rate: float = 0.01) 类，内置位数组与多哈希种子（仅用标准库 hashlib 实现双哈希生成多个哈希位），支持 add(item)、might_contain(item) 与 estimated_false_positive_rate()。",
     "已加入元素零漏报、未加入元素误判率低于阈值"),
    ("S09", "任务优先级调度队列", "easy", "module",
     "实现优先级任务队列模块 solution.py，提供 PriorityTaskQueue 类，支持 push(task_id, priority, payload=None, delay_seconds=0.0) 和 pop(now=None)（高优先级数值大者优先，同优先级 FIFO，延迟任务到期前不出队，并支持 peek_ready(now=None)）。",
     "不同优先级出队顺序、同优先级 FIFO、延迟不到期不出队"),
    ("S10", "CSV 清洗合并工具", "easy", "module",
     "实现 CSV 清洗合并工具模块 solution.py，提供 merge_csv(csv_text_a: str, csv_text_b: str, key: str, how: str = \"inner\", columns: list[str] | None = None) -> str 函数，支持不同列顺序按主键内连接/左连接、按主键去重、引号逗号转义与缺失列默认值空串，输出规范 CSV 字符串。",
     "输出 CSV 行数与字段值、引号逗号转义、缺失列默认值"),

    # ---- M01~M10 中等 CRUD ----
    ("M01", "图书借阅管理接口", "medium", "fastapi",
     "设计并实现 FastAPI 图书与借阅 CRUD 服务（入口 app/main.py 暴露 app 对象，使用 SQLite :memory: 或临时文件持久化），含图书库存副本数控制、借书/还书状态流转与逾期标记 REST 接口。",
     "TestClient 调接口：副本扣减、借完拒绝、重复还书报错"),
    ("M02", "商品订单与库存扣减", "medium", "module",
     "实现商品与订单管理的纯逻辑事务模块 solution.py（内置 SQLite 存储类 OrderService(db_path=':memory:')），提供 create_product(name, price, stock)、place_order(user_id, product_id, qty)->order_id（原子扣减库存、防超卖）、cancel_order(order_id)（回补库存）与 get_stock(product_id)。",
     "并发或连续下单库存不为负、取消回补、金额小计正确"),
    ("M03", "学生成绩管理与统计 API", "medium", "fastapi",
     "实现学生/课程/成绩管理与统计 FastAPI 服务（app/main.py 暴露 app，SQLite 存储），提供录入成绩、按课程排名、按班级计算均分与及格率的 REST 接口，缺考 None 不计入均分，均分四舍五入保留 2 位小数并支持分页返回总数。",
     "TestClient 验证均分四舍五入、缺考 None 不计入均分、分页总数"),
    ("M04", "待办事项 REST 服务", "medium", "fastapi",
     "实现带标签筛选、截止时间排序、状态批量更新与软删除的 Todo FastAPI 服务（app/main.py 暴露 app，SQLite 存储），含 OpenAPI 文档说明与 README。",
     "TestClient 全流程 CRUD、筛选组合正确"),
    ("M05", "博客文章与评论系统", "medium", "fastapi",
     "实现博客文章与评论 FastAPI 系统（app/main.py 暴露 app，SQLite 存储）：文章发布、草稿/发布状态流转、评论楼中楼回复（parent_id）与文章 comment_count 同步更新，草稿不可被公开接口访问。",
     "TestClient 验证评论增删后 comment_count 同步、草稿不可公开访问"),
    ("M06", "优惠券发放与核销", "medium", "module",
     "实现优惠券发放与核销逻辑模块 solution.py（CouponService 类），支持满减/折扣模板、有效期、发行量与每人限领次数限制，提供 create_template、claim(user_id, template_id)、redeem(user_id, coupon_id, order_amount)->float（返回优惠金额）。",
     "超库存领券失败、超人均限领失败、门槛核销金额正确"),
    ("M07", "会议室预约冲突检测", "medium", "module",
     "实现会议室预约冲突检测模块 solution.py（MeetingRoomService 类），提供 add_room(room_id)、book(room_id, user_id, start_ts, end_ts)->booking_id（拒绝同会议室时间段重叠，边界相接不算冲突）、cancel(booking_id)、free_slots(room_id, day_start_ts, day_end_ts)->list[tuple[int,int]] 全天空闲时段查询。",
     "边界相接不算冲突、真重叠拒绝、取消后重约成功"),
    ("M08", "停车场计费引擎", "medium", "module",
     "实现停车场计费引擎 solution.py（ParkingBillingEngine 类，支持配置免费时长、首小时费率、后续每小时费率、24小时封顶与夜间折扣时段），提供 enter_plate(plate, ts)、exit_plate(plate, ts)->float 返回应收费用，未入场车辆出场抛 ValueError。",
     "不同停留时长费用精确匹配、免费时长内 0 元、未入场出场抛错"),
    ("M09", "员工考勤统计系统", "medium", "module",
     "实现员工考勤统计模块 solution.py（AttendanceService 类），支持打卡记录导入、迟到/早退判定（弹性分钟阈值可配）、跨零点打卡归属上班日期、缺卡标记与月度出勤天数/加班时长汇总 summarize_month(emp_id, year_month)->dict。",
     "跨零点打卡归属日期、缺卡处理、多规则汇总正确"),
    ("M10", "银行账户转账事务", "medium", "module",
     "实现银行账户事务模块 solution.py（BankService(db_path=':memory:') 类），提供 open_account(name, initial_balance)->account_id、deposit、withdraw 与 transfer(from_id, to_id, amount)->tx_id 转账接口，转账使用数据库事务保证原子性（任一方失败全部回滚）并记录流水表 query_transactions(account_id)。",
     "余额不足转账后两账户余额均不变且流水无半截记录"),

    # ---- C01~C10 复杂多服务协作 ----
    ("C01", "带限流与统计的短链服务", "hard", "fastapi",
     "实现完整短链 FastAPI Web 服务（app/main.py 暴露 app，SQLite 存储）：短码生成、302 跳转接口、按访问者 IP 滑动窗口限流（超限返回 429）、点击量统计查询接口与限流阈值配置接口。",
     "TestClient 验证跳转码 302、超限 429、点击数准确增长"),
    ("C02", "秒杀抢购防超卖系统", "hard", "module",
     "实现高并发秒杀防超卖核心模块 solution.py（SeckillService 类，线程安全锁保护库存）：库存预热 init_stock(activity_id, stock)、用户抢购 buy(activity_id, user_id)->bool（原子扣减、一人限购一次防重复抢购）、订单查询 get_orders(activity_id) 与售罄状态 is_sold_out(activity_id)。",
     "多线程并发抢购成交严格不超库存、无一人多单、售罄后全 False"),
    ("C03", "进程内消息队列与订阅推送", "hard", "module",
     "实现进程内消息队列与订阅模块 solution.py（MessageBroker 类）：主题 Topic 订阅 subscribe(topic, group, consumer_id)、publish(topic, payload)->msg_id、poll(group, consumer_id)、ack(msg_id, consumer_id)、未 ack 超时重投（requeue_unacked(timeout_sec)）与超过最大重试次数进死信队列 list_dead_letters()。",
     "多消费者组独立消费互不影响、超时重投、超重试进死信"),
    ("C04", "分布式定时任务调度器内核", "hard", "module",
     "实现定时任务调度内核模块 solution.py（SchedulerKernel(db_path) 类，支持 SQLite 持久化）：Cron 五段表达式解析 next_run_time(cron_expr, after_ts)、基于时间戳租约锁的抢任务 acquire_lease(task_id, worker_id, lease_sec)（同一时刻只有一个 worker 成功）、失败重试标记与执行日志查询 query_logs(task_id)。",
     "Cron 下次触发时间正确、租约竞争唯一成功、超时重调度"),
    ("C05", "在线商城下单支付退款闭环", "hard", "module",
     "实现在线商城交易闭环模块 solution.py（MallService 类）：购物车结算 checkout(cart_items)->order_id、订单状态机（待支付/已支付/已发货/已完成/退款中/已退款）流转、第三方支付 Mock 回调幂等 pay_callback(order_id, idempotency_key)（重复回调只处理一次）与申请退款 refund(order_id)（退款成功回补库存，已发货禁止直接退款）。",
     "重复回调只处理一次（幂等键）、已发货禁直接退款、库存回补正确"),
    ("C06", "多租户 RBAC 权限系统", "hard", "fastapi",
     "设计多租户 RBAC 权限 FastAPI 系统（app/main.py 暴露 app，SQLite 四表 tenants/users/roles/permissions 及关联表），实现请求头 X-Tenant-ID 数据行级租户隔离与角色权限校验依赖/装饰器，跨租户访问返回 404 或无权限返回 403，提供用户/角色/资源 CRUD 接口。",
     "TestClient 验证租户 A 无法读取/修改租户 B 数据、无权限角色 403"),
    ("C07", "API 网关核心中间件", "hard", "fastapi",
     "实现 API 网关核心中间件 FastAPI 应用（app/main.py 暴露 app）：支持路由映射转发（本地模拟后端 handler 字典路由）、Bearer Token 鉴权（无 Token 或错误 Token 401，可用配置 token）、按路由维度限流（触发 429）、请求日志落盘/内存查询接口与响应耗时 X-Response-Time 响应头。",
     "TestClient 验证无 Token 401、未知路由 404、限流 429、携带 X-Response-Time"),
    ("C08", "实时排行榜与积分结算", "hard", "module",
     "实现高并发积分排行榜模块 solution.py（Leaderboard 类，线程安全）：update_score(user_id, delta, ts=None) 增减积分，分数相同时先达到该分数者排前，支持 top_k(k)->list[tuple[user_id,score]]、rank(user_id) 与 snapshot() 生成不可变结算快照（后续加分不影响快照）。",
     "同分按达成时间先后排序、分数更新重排、快照不被后续加分影响"),
    ("C09", "大文件分片上传与合并服务", "hard", "module",
     "实现文件分片上传与合并模块 solution.py（MultipartUploadManager 类，指定根目录存储）：init_upload(file_name, total_chunks, file_md5=None)->upload_id（支持秒传检查）、upload_chunk(upload_id, chunk_index, data: bytes)->md5（校验可选分片 MD5，支持乱序与断点续传）、list_uploaded_chunks(upload_id)、complete_upload(upload_id)->bytes（合并为完整字节，缺片抛 ValueError 并在消息中指出缺失分片号）。",
     "乱序分片合并字节完全一致、缺片报错指出缺失分片号、断点续传"),
    ("C10", "订单—库存—通知 Saga 协同", "hard", "module",
     "模拟微服务下订单创建、库存预占、积分扣减三步 Saga 流程模块 solution.py（SagaCoordinator 类）：execute_order(order_req)->dict 按序调用可独立注入故障的 order_service / inventory_service / points_service 客户端接口，任一步失败触发已执行步骤的逆向补偿（取消订单/释放库存/退回积分），并提供补偿日志表 query_compensation_logs()。",
     "库存不足时全流程无脏写、积分异常时已预占库存自动释放、补偿日志完整"),
]


def _build_case(row: tuple[str, str, str, str, str, str]) -> dict[str, Any]:
    cid, title, level, kind, req, focus = row
    level_label = {"easy": "简单", "medium": "中等", "hard": "复杂"}[level]
    expected_file = "app/main.py" if kind == "fastapi" else "solution.py"
    sig_hint = (
        f"产物入口固定为 {expected_file}，" + (
            "必须暴露 FastAPI 应用对象 `app`（位于 app/main.py，数据库使用 SQLite 内存或临时文件，沙箱断网无外部 MySQL）"
            if kind == "fastapi"
            else "所有核心类与函数定义在 solution.py 顶层，便于直接 `from solution import ...` 导入"
        ) + f"；本题隐藏验收重点方向（仅供拆解子任务覆盖度参考，不要编造具体测试代码）：{focus}。"
    )
    return {
        "id": cid,
        "case_id": cid,
        "title": title,
        "level": level,
        "level_label": level_label,
        "kind": kind,
        "expected_file": expected_file,
        "requirement": req,
        "test_focus": focus,
        "signature_hint": sig_hint,
    }


CASES: list[dict[str, Any]] = [_build_case(r) for r in _RAW_CASES]


def _attach_sealed_contracts() -> None:
    """Attach public interface contract from case.yaml (never sealed test code)."""
    from pathlib import Path

    import yaml

    cases_dir = Path(__file__).resolve().parents[3] / "benchmarks" / "cases"
    for c in CASES:
        yml = cases_dir / c["id"] / "case.yaml"
        if yml.exists():
            meta = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
            c["contract_prompt"] = str(meta.get("contract_prompt") or "")
            c["expected_signature"] = str(meta.get("expected_signature") or "")
            c["score_threshold"] = float(meta.get("score_threshold") or 0.85)
        else:
            c["contract_prompt"] = c["signature_hint"]
            c["expected_signature"] = c["expected_file"]
            c["score_threshold"] = 0.85


CASE_MAP: dict[str, dict[str, Any]] = {c["id"]: c for c in CASES}

assert len(CASES) == 30, f"expected 30 cases, got {len(CASES)}"
assert sum(1 for c in CASES if c["level"] == "easy") == 10
assert sum(1 for c in CASES if c["level"] == "medium") == 10
assert sum(1 for c in CASES if c["level"] == "hard") == 10

_attach_sealed_contracts()


def get_case(case_id: str) -> dict[str, Any]:
    if case_id not in CASE_MAP:
        raise KeyError(f"未知用例编号 {case_id}")
    return CASE_MAP[case_id]

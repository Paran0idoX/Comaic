# Comaic 工程文档索引

本目录采用 **“精简 `AGENTS.md` + 专题按需读取（Progressive Disclosure）”** 模式维护，服务于人类开发者与 AI Agent。

修改代码前，先读根目录 [`AGENTS.md`](../AGENTS.md) 了解全局红线与分层原则，再按本次改动涉及的领域查阅下方对应文档；**不要在每次任务中通读全部专题文档**，按需打开即可。

## 文档目录

| 文档 | 适用场景 | 核心内容 |
| --- | --- | --- |
| [`architecture-map.md`](./architecture-map.md) | 定位文件、新增模块、排查后台任务 | 仓库目录全景、业务域代码地图、统一 `backend/jobs` 后台任务框架生命周期 |
| [`database-and-migrations.md`](./database-and-migrations.md) | 修改 ORM、新增字段/枚举、编写 Alembic 迁移 | 数据表分组总览、方言可移植 `JSONType` 与外键约束、Alembic 迁移步骤与验收要点 |
| [`storage.md`](./storage.md) | 修改图片上传、对象存储后端、对象访问接口或 GC | `ObjectStore` 协议、本地/内存实现、内容寻址入库、`/api/objects/{id}/content` 与孤儿回收 |
| [`frontend-and-api.md`](./frontend-and-api.md) | 改接口、SSE 流、错误码、前端页面、状态或文案 | 前端目录与路由、后台 Job 订阅（无 KeepAlive）、HTTP/SSE 契约、统一错误码与 i18n 流程 |
| [`testing-and-verification.md`](./testing-and-verification.md) | 写测试、做回归验收、排查实测脚本边界 | 变更类型 → 必跑命令矩阵、`pytest`、前端检查、离线 E2E、显式收费实测说明 |
| [`domains/outline-and-scripts.md`](./domains/outline-and-scripts.md) | 改大纲对话、角色基准、分页规划、Writer/Supervisor/Jev | 大纲主子 Agent、分段锁定、并发名额、Jev 初筛、可配置审查规则与试审协议 |
| [`domains/references-and-specs.md`](./domains/references-and-specs.md) | 改画面设定、参考图库、按页选图或 ImageSpec 编译 | 草稿派生与保存应用、参考图互斥确认、视觉摘要提示词流水线、选图回退与三类 ImageSpec |
| [`domains/generation-and-eval.md`](./domains/generation-and-eval.md) | 改生图 Provider、ComfyUI workflow 或一致性评测 | Provider 与工具预设、binding/slot、冻结快照续跑、ViStoryBench 旁路评测 |

## 文档维护原则

- **代码与文档同 PR / 同次提交更新**：改完结构、表、契约、规则或测试入口时，同步更新对应文档，不把新细则随意堆回 `AGENTS.md`。
- **保持事实可验证**：文档中引用的文件路径、表名、接口前缀、命令和枚举值必须与当前源码一致，清理已被替代的旧表述。
- **区分用户文档与工程文档**：面向最终用户的功能介绍与启动步骤维护在 `README.md` / `README.zh-CN.md`；面向开发的架构、契约、不变量与验证矩阵维护在本目录及 `AGENTS.md`。
- **严守公开仓库红线**：任何文档不得写入真实密钥、个人目录、私有服务地址或真实用户故事数据。

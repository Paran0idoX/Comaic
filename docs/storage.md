# 对象存储与二进制访问规范

Comaic 将所有持久化二进制产物（漫画生成图 `comic_image`、独立参考原图 `visual_asset`、参考图生成产物 `reference_image`）统一抽象为 `ObjectStore` 接口，并通过 `stored_object` 元数据表管理对象键、内容哈希、MIME 与大小。业务代码不再拼接或持久化本地绝对/相对文件路径。

## 1. 模块布局与配置

核心文件位于 [`backend/storage/`](../backend/storage/)：

| 文件 | 职责 |
| --- | --- |
| `base.py` | 定义 `ObjectMeta`、`ObjectStore` Protocol、错误类型（`ObjectStorageError` / `ObjectNotFoundError` / `InvalidObjectKeyError`）、键/前缀校验与 `object_url(object_id)` |
| `local.py` | `LocalObjectStore`（MVP 默认后端）：路径逃逸与软链接逃逸校验、临时文件 `fsync` + `os.replace` 原子写、幂等删除与零拷贝 `materialize()` |
| `memory.py` | `InMemoryObjectStore`：线程安全内存实现，供单测和 `url_for()` 307 跳转测试使用 |
| `factory.py` | 根据 [`backend/config.py`](../backend/config.py) 的 `Settings` 创建/缓存单例 `get_object_store()`，支持测试注入 `configure_object_store()` / `reset_object_store()` |
| `ingest.py` | `ImageIngestService`：统一图片校验（50 MB 大小上限以兼容 8MP/16MP 4K 无损 PNG、单边 16384 px / 64M 像素分辨率上限、防解压炸弹、PNG/JPEG/WebP 白名单、PIL `verify()` + `load()` 解码验证）、内容寻址键生成与 `stored_object` 去重登记 |
| `variants.py` | 白名单缩略图档位（`160` / `480` / `960`）、按 `sha256` 内容寻址的 WebP 衍生缓存（`variants/{sha256[:2]}/{sha256}_w{w}.webp`）、进程内按 key 单飞锁与缩略图清理 |
| `gc.py` | `collect_unreferenced_objects()` 与命令行入口 `python -m backend.storage.gc` |

环境变量（配置于 [`backend/.env.example`](../backend/.env.example)）：

- `STORAGE_BACKEND`：默认 `local`，可选 `memory`（测试用）。
- `STORAGE_LOCAL_ROOT`：本地存储根目录，默认 `data/objects`（相对路径锚定到仓库根目录）。
- `WORK_DIR`：外部子进程临时工作目录，默认 `data/work`（如 ViStoryBench 评测运行目录，成功后清理，失败时保留排障）。

## 2. 对象键、内容寻址与写入顺序

- **键规范**：`validate_object_key()` 仅允许相对正斜杠路径，禁止空键、前导/尾随 `/`、`..`、`.`、反斜杠、`NUL` 字节与盘符；`LocalObjectStore._resolve_path()` 额外逐级拒绝指向根目录外的软链接。
- **内容寻址**：所有通过 `ImageIngestService` 入库的图片统一使用：
  ```text
  images/{sha256[:2]}/{sha256}.{ext}
  ```
  其中 `ext` 由 PIL 解码后的真实格式映射（`png` / `jpg` / `webp`），天然消除文件名冲突、路径遍历与同图重复落盘。
- **写入顺序不变量**：
  1. 写前校验（格式、体积、PIL 解码）；
  2. 先幂等写入 `ObjectStore`；
  3. 再在调用方数据库事务中登记或复用 `stored_object`（使用 `begin_nested()` 吸收并发插入同 key 的唯一键冲突），并写入业务表外键 `object_id`。
  若数据库回滚，仅产生可由 GC 清理的孤儿对象，绝不会出现指向不存在对象的悬空数据库引用。

## 3. 统一对象访问接口与分级缩略图

- 路由定义于 [`backend/api/objects.py`](../backend/api/objects.py)：`GET /api/objects/{object_id}/content`（可选查询参数 `?w=160|480|960`）。
- 所有业务响应仅返回 `object_id` 与原图 `object_url`（由 `object_url(object_id)` 生成为 `/api/objects/{object_id}/content`），不再暴露 `local_path` 或业务域专属的 `/file` 路由；前端在列表、卡片与连看预览处通过 `frontend/src/utils/imageUrl.ts` 的 `thumbnailUrl(url, 160 | 480 | 960)` 按需附加宽度参数，点击灯箱放大查看或下载原图仍使用原始 `object_url`。
- 访问行为：
  - 若传入 `w` 但不在白名单 `ALLOWED_THUMBNAIL_WIDTHS`（`160` / `480` / `960`）内，返回 `422`（稳定错误码 `common.validation_error`）；
  - 若 `store.url_for(key, expires_in=..., width=w)` 返回预签名或 CDN/云存储图片处理 URL，返回 `307 Temporary Redirect` 跳转至外部地址，业务后端不参与缩放与中转；
  - 否则在本地/非直链存储下：不带 `w` 时按 `stored_object.content_type` 流式输出原图；带 `w` 时经 `resolve_image_variant()` 优先命中 `variants/{sha256[:2]}/{sha256}_w{w}.webp` 磁盘缓存，首次未命中时按 `variant_key` 单飞加锁用 Pillow 等比缩小（不放大）并转码 WebP 落盘后输出，统一附带 `X-Content-Type-Options: nosniff` 与 `Cache-Control: public, max-age=31536000, immutable`；
  - 路由保持同步函数定义（`def`），由 FastAPI 放入线程池执行缩放与 IO，不阻塞事件循环；记录不存在或底层对象缺失均返回 `404`（稳定错误码 `storage.object_not_found`）。
- **上传路由注意**：图片上传接口 `POST /api/visual-settings/projects/{project_id}/assets/upload` 保持同步函数定义（`def`），由 FastAPI 自动放入线程池执行 PIL 解码与对象写入，避免阻塞事件循环。

## 4. 外部子进程物化（`materialize`）与 TOCTOU 防护

- 外部工具需要真实文件路径时（例如 ViStoryBench 子进程），必须使用 `with store.materialize(keys) as paths:` 局部获取路径，绝不假设 `ObjectStore` 一定落在本地目录。
- 参考图上传到 ComfyUI 或外部 OpenAI Images API 前，统一通过 `read_verified_object_bytes()` 单次读取对象字节并即时核对 SHA256，消除先校验后读取的 TOCTOU 窗口。

## 5. 孤儿对象清理（GC）

业务表对 `stored_object.id` 使用 `ondelete="RESTRICT"`，项目删除或候选替换不会级联删除底层对象，避免误删共享内容寻址对象。回收交由定期或手动 GC 完成：

```bash
# 仅预览可回收的过期孤儿对象与未登记孤儿文件
python -m backend.storage.gc --dry-run --min-age-hours 24

# 执行实际回收（逐条事务先删 stored_object 并 flush 验证外键 RESTRICT，再删底层对象并提交）
python -m backend.storage.gc --min-age-hours 24
```

GC 会扫描 `OBJECT_REFERENCE_COLUMNS`（`comic_image.object_id`、`visual_asset.object_id`、`reference_image.object_id`），保护所有被引用对象以及创建时间未满 `min_age_hours` 的新对象；删除过期原图时会联动清理其 `variants/` 衍生缩略图。对于存活原图的 `variants/` 缩略图缓存不会误报为 `orphan_blobs`，已失去原图的残留衍生缓存会在非 `dry_run` 模式下顺手清理；对底层未登记到 `stored_object` 的原图孤儿文件，GC 仍在 `orphan_blobs` 中报告而不直接删除，避免误伤并发上传中的文件。

## 6. 扩展云对象存储（S3 / OSS）

未来接入 S3/MinIO/OSS 时，只需：
1. 在 `backend/storage/` 新增实现类（如 `s3.py`），满足 `ObjectStore` Protocol（实现 `put` / `open` / `read_bytes` / `exists` / `stat` / `delete` / `iter_keys` / `url_for(key, *, expires_in=..., width=...)` / `materialize`）；其中 `url_for` 可在 `width` 不为空时直接返回带云厂商图片处理或 CDN 缩放参数的 URL，实现业务后端零缩放开销；
2. 在 `backend/config.py` 补充对应 bucket/endpoint/credential 配置项；
3. 在 `backend/storage/factory.py` 注册新的 `storage_backend` 分支；
4. 复用 `backend/tests/test_object_storage.py` 中的 `ObjectStore` 契约测试验证。
业务 Service、Repository、ORM 与前端无需改动。

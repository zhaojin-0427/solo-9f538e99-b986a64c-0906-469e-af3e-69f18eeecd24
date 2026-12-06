# 舞监发令服务（Stage Manager Cue Service）

剧场合排用的舞监发令服务。每条提示（cue）列出各岗位的口令和**须先就绪的前置岗位**；
岗位凭稿号报就绪，前置齐备才受理；未发令可改稿，改版后受影响岗位须重报；
有循环等待直接退回；现行稿全员就绪才发令，每条提示只发一次并留档。
数据用 SQLite 持久化，FastAPI 自带 `/docs` 可直接演示。

## 业务规则

1. **稿件结构**：一条提示含多个岗位，每岗位有口令 `command` 和直接前置 `requires`。
2. **循环等待退回**：建稿/改稿时做有向图环检测；有环（含自等待、悬空前置）整体退回，
   不留新版，原稿照用。
3. **凭稿号报就绪**：回报必须带稿号（版本号）。稿号不是现行稿一律拒收——
   **旧稿回报不能算进新版**（409）。
4. **前置门槛**：直接前置岗位未全部按现行稿就绪时，回报暂不受理（409），
   并返回尚在等待的岗位。
5. **未发令可改稿**：每次改稿生成新稿号（v1 → v2 …），历史稿件全部保留。
6. **改版重报范围**：
   - 口令或等待关系被改的岗位必须重报；
   - 新版中**直接或间接等待**这些岗位的岗位，一并重报（反向依赖 BFS 求传递闭包）；
   - 新增岗位无旧就绪，同样列入须重报；
   - 其余岗位保留现行稿就绪状态，也允许主动一并重报（幂等）。
7. **舞监视图**：可查各岗位在等谁，区分直接等待与传递依赖上的未就绪岗位。
8. **发令**：凭稿号发令，稿号须为现行稿且**全员就绪**，否则拒绝（409）；
   每条提示只发一次，发令时把当次口令与等待关系快照留档；发令后封档，不可再改稿/回报。

## 技术栈与目录

- FastAPI + Pydantic v2 + SQLAlchemy 2.x + SQLite（单文件，挂载卷持久化）
- pytest + TestClient 关键流程自测

```
app/
  main.py        # 应用入口、统一业务异常处理
  database.py    # SQLite 引擎/会话，CUE_DB_PATH 可覆盖库路径
  models.py      # cues / drafts / ready_reports / firing_records 四张表
  schemas.py     # 请求响应模型（/docs 中文说明）
  services.py    # 领域逻辑：校验、环检测、改版失效集、受理、发令、等待视图
  routes.py      # HTTP 路由
tests/           # 11 个关键流程用例
scripts/smoke.sh # 真实进程端到端冒烟脚本
Dockerfile, docker-compose.yml
```

## 启动方式

### Docker Compose（推荐交付方式）

```bash
docker compose up --build
# 服务: http://localhost:8000
# 接口文档（可直接演示）: http://localhost:8000/docs
# 健康检查: http://localhost:8000/health
```

SQLite 文件位于容器内 `/data/stage.db`，由 compose 命名卷 `stage-data` 持久化，
重启/重建容器数据不丢。

### 本地直接运行

```bash
pip install -r requirements.txt
export CUE_DB_PATH=./data/stage.db   # 可选，默认 /data/stage.db
uvicorn app.main:app --reload --port 8000
```

## 接口一览（前缀 /api）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/cues` | 建提示并出初稿（循环等待 400 退回） |
| GET | `/api/cues` | 提示列表与全员就绪概况 |
| GET | `/api/cues/{id}` | 现行稿各岗位口令、等待关系、就绪状态 |
| POST | `/api/cues/{id}/revise` | 改稿出新版本，返回须重报/保留/删除岗位 |
| POST | `/api/cues/{id}/ready` | 岗位凭稿号报就绪（前置齐备才受理） |
| GET | `/api/cues/{id}/waiting` | 舞监查各岗位在等谁（直接+传递） |
| POST | `/api/cues/{id}/fire` | 凭稿号发令（全员就绪、只发一次、快照留档） |
| GET | `/api/cues/{id}/firing` | 查当次口令留档，未发令返回 null |

业务违例统一返回 `4xx` + `{"detail": "中文原因"}`。

## /docs 演示流程（音响口令变更场景）

1. `POST /api/cues` 建「开场提示」：音响（无前置）、灯光（等音响）、幕工（等灯光+音响）。
2. 直接让幕工报就绪 → 409，提示尚在等待灯光、音响。
3. 依次 `POST /ready`：音响 v1 → 灯光 v1 → 幕工 v1，`all_ready=true`。
4. `POST /revise` 把音响口令改为「新音效起」→ 返回三岗位全部 `invalidated`
   （灯光、幕工直接/间接等音响）。
5. 用旧稿号 v1 报就绪 → 409「旧稿回报不能算进新版」。
6. 按 v2 重新报就绪；再 `POST /fire`（带 `"version": 2`）→ 返回口令快照；
   再次发令 → 409；`GET /firing` 可查留档。

请求体示例：

```json
// POST /api/cues
{
  "title": "开场提示",
  "positions": [
    {"position": "音响", "command": "音效起", "requires": []},
    {"position": "灯光", "command": "面光起", "requires": ["音响"]},
    {"position": "幕工", "command": "开幕", "requires": ["灯光", "音响"]}
  ]
}
// POST /api/cues/1/ready
{"position": "音响", "version": 1}
// POST /api/cues/1/fire
{"version": 2}
```

## 自测

```bash
pip install -r requirements-dev.txt
pytest -q
# 真实进程冒烟（先启动服务到 127.0.0.1:8011，再跑）
bash scripts/smoke.sh
```

## 已实现 / 已验证 / 待补项

### 已实现

- 稿件建改与环检测：重名、自等待、悬空前置、循环等待全部 400 退回且不落库
- 稿号化就绪回报：旧稿号拒收、前置门槛受理、幂等重报
- 改版失效集：变更岗位 + 反向传递依赖全部须重报，无关岗位保留就绪，删除岗位清理旧回报
- 舞监等待视图：直接等待与传递未就绪分开列出
- 发令封档：现行稿 + 全员就绪校验、每提示一次、口令快照留档、封档后写操作全拒
- SQLite 四张表持久化；Docker Compose 一键启动，命名卷保数据；`/docs` 中文接口文档

### 已验证

- `pytest`：11 个用例全部通过（建稿状态、循环退回、受理门槛、旧稿拒收、
  改版失效/保留、循环改版回滚、等待视图、发令门槛/单次/封档、坏稿校验、完整 happy path）
- 真实 uvicorn 进程 + 文件 SQLite 端到端冒烟通过（`scripts/smoke.sh`）
- 重启进程后数据与留档仍在（持久化验证）
- `/docs` 与 `/openapi.json` 正常返回全部 8 个业务路径

### 待补项 / 已知边界

- 本环境无 Docker 守护进程，**镜像未实际构建运行**，仅交付 Dockerfile/compose 配置
  （已在本机用同一 uvicorn 命令完成等价验证）
- 单 uvicorn worker 部署（SQLite 单文件写入）；高并发多 worker 需换 WAL/外部数据库
- 未接入认证鉴权，默认信任内网舞监终端；对外暴露需加 API Key/SSO
- 时间戳用 UTC；前端展示需自行转时区
- 未做分页（排练场景提示量有限），提示量很大时列表接口需补分页参数

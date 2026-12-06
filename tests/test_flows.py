"""关键流程自测：循环退回、受理门槛、改版重报、旧稿拒收、全员发令与留档。"""
from __future__ import annotations


# 示例稿件：音响 -> 灯光 -> 幕工（幕工须等灯光与音响就绪）
SCENARIO = {
    "title": "开场提示",
    "positions": [
        {"position": "音响", "command": "音效起", "requires": []},
        {"position": "灯光", "command": "面光起", "requires": ["音响"]},
        {"position": "幕工", "command": "开幕", "requires": ["灯光", "音响"]},
    ],
}


def _state(client, cue_id):
    r = client.get(f"/api/cues/{cue_id}")
    assert r.status_code == 200
    return r.json()


def _pos(state, name):
    return next(p for p in state["positions"] if p["position"] == name)


def test_create_and_initial_state(client):
    r = client.post("/api/cues", json=SCENARIO)
    assert r.status_code == 201
    state = r.json()
    assert state["current_version"] == 1
    assert state["all_ready"] is False
    assert state["fired"] is False
    assert _pos(state, "幕工")["requires"] == ["灯光", "音响"]
    # 无人就绪时，仅无前置的音响可受理
    assert _pos(state, "音响")["accepted"] is True
    assert _pos(state, "灯光")["accepted"] is False
    assert _pos(state, "幕工")["accepted"] is False


def test_cycle_is_rejected_without_draft(client):
    cyclic = {
        "title": "循环稿",
        "positions": [
            {"position": "音响", "command": "a", "requires": ["幕工"]},
            {"position": "幕工", "command": "b", "requires": ["音响"]},
        ],
    }
    r = client.post("/api/cues", json=cyclic)
    assert r.status_code == 400
    assert "循环等待" in r.json()["detail"]
    assert client.get("/api/cues").json() == []


def test_prerequisites_gate_and_ordered_reporting(client):
    cue_id = client.post("/api/cues", json=SCENARIO).json()["cue_id"]

    # 前置未齐：幕工先报被拒
    r = client.post(f"/api/cues/{cue_id}/ready", json={"position": "幕工", "version": 1})
    assert r.status_code == 409
    assert "前置岗位未齐备" in r.json()["detail"]

    # 音响就绪 -> 灯光才被受理 -> 幕工最后
    assert client.post(f"/api/cues/{cue_id}/ready",
                       json={"position": "音响", "version": 1}).status_code == 200
    r = client.post(f"/api/cues/{cue_id}/ready",
                    json={"position": "灯光", "version": 1})
    assert r.status_code == 200
    r = client.post(f"/api/cues/{cue_id}/ready",
                    json={"position": "幕工", "version": 1})
    assert r.status_code == 200

    state = _state(client, cue_id)
    assert state["all_ready"] is True
    assert all(p["ready"] for p in state["positions"])


def test_old_version_report_rejected(client):
    cue_id = client.post("/api/cues", json=SCENARIO).json()["cue_id"]
    client.post(f"/api/cues/{cue_id}/ready", json={"position": "音响", "version": 1})

    # 改版到 v2（仅改音响口令）
    new_positions = [dict(p) for p in SCENARIO["positions"]]
    new_positions[0]["command"] = "音效起（修订）"
    r = client.post(f"/api/cues/{cue_id}/revise", json={"positions": new_positions})
    assert r.status_code == 200
    assert r.json()["version"] == 2

    # 旧稿号 v1 回报拒收
    r = client.post(f"/api/cues/{cue_id}/ready",
                    json={"position": "音响", "version": 1})
    assert r.status_code == 409
    assert "旧稿回报" in r.json()["detail"]


def test_revision_invalidates_changed_and_dependents_others_keep_ready(client):
    cue_id = client.post("/api/cues", json=SCENARIO).json()["cue_id"]
    for pos in ("音响", "灯光", "幕工"):
        client.post(f"/api/cues/{cue_id}/ready", json={"position": pos, "version": 1})
    assert _state(client, cue_id)["all_ready"] is True

    # 改音响口令：音响 + 直接/间接等它的灯光、幕工全部失效重报
    new_positions = [dict(p) for p in SCENARIO["positions"]]
    new_positions[0]["command"] = "音效起（修订）"
    r = client.post(f"/api/cues/{cue_id}/revise", json={"positions": new_positions})
    body = r.json()
    assert set(body["invalidated"]) == {"音响", "灯光", "幕工"}
    assert body["carried"] == []

    state = _state(client, cue_id)
    assert all(not p["ready"] for p in state["positions"])


def test_revision_keeps_unaffected_positions(client):
    base = {
        "title": "多岗位",
        "positions": [
            {"position": "音响", "command": "音效起", "requires": []},
            {"position": "灯光", "command": "面光起", "requires": []},
            {"position": "幕工", "command": "开幕", "requires": ["灯光"]},
        ],
    }
    cue_id = client.post("/api/cues", json=base).json()["cue_id"]
    for pos in ("音响", "灯光", "幕工"):
        client.post(f"/api/cues/{cue_id}/ready", json={"position": pos, "version": 1})

    # 只改音响口令：灯光链不受影响，灯光与幕工保留就绪
    new_positions = [dict(p) for p in base["positions"]]
    new_positions[0]["command"] = "音效起（修订）"
    r = client.post(f"/api/cues/{cue_id}/revise", json={"positions": new_positions})
    body = r.json()
    assert body["invalidated"] == ["音响"]
    assert set(body["carried"]) == {"灯光", "幕工"}

    state = _state(client, cue_id)
    assert _pos(state, "音响")["ready"] is False
    assert _pos(state, "灯光")["ready"] is True
    assert _pos(state, "幕工")["ready"] is True
    assert state["all_ready"] is False

    # 音响按新稿重报后全员就绪（保留岗位也可主动重报，幂等受理）
    r = client.post(f"/api/cues/{cue_id}/ready",
                    json={"position": "音响", "version": 2})
    assert r.status_code == 200
    assert _state(client, cue_id)["all_ready"] is True


def test_cycle_revision_is_rolled_back(client):
    cue_id = client.post("/api/cues", json=SCENARIO).json()["cue_id"]
    cyclic = [
        {"position": "音响", "command": "音效起", "requires": ["幕工"]},
        {"position": "灯光", "command": "面光起", "requires": ["音响"]},
        {"position": "幕工", "command": "开幕", "requires": ["灯光"]},
    ]
    r = client.post(f"/api/cues/{cue_id}/revise", json={"positions": cyclic})
    assert r.status_code == 400
    # 退回后现行稿仍是 v1，原稿照用
    state = _state(client, cue_id)
    assert state["current_version"] == 1
    assert _pos(state, "音响")["command"] == "音效起"


def test_waiting_overview_transitive(client):
    cue_id = client.post("/api/cues", json=SCENARIO).json()["cue_id"]
    client.post(f"/api/cues/{cue_id}/ready", json={"position": "音响", "version": 1})

    r = client.get(f"/api/cues/{cue_id}/waiting")
    assert r.status_code == 200
    rows = {row["position"]: row for row in r.json()["rows"]}
    assert rows["音响"]["ready"] is True
    # 灯光直接等音响，但音响已就绪 -> 无等待
    assert rows["灯光"]["waiting_for"] == []
    # 幕工直接等灯光/音响；灯光未就绪，且无额外传递项
    assert rows["幕工"]["waiting_for"] == ["灯光"]
    assert rows["幕工"]["transitive_unready"] == []


def test_fire_requires_all_ready_and_snapshots_once(client):
    cue_id = client.post("/api/cues", json=SCENARIO).json()["cue_id"]

    # 未全员就绪不能发令
    r = client.post(f"/api/cues/{cue_id}/fire", json={"version": 1})
    assert r.status_code == 409
    assert "全员就绪" in r.json()["detail"]

    for pos in ("音响", "灯光", "幕工"):
        client.post(f"/api/cues/{cue_id}/ready", json={"position": pos, "version": 1})

    # 错稿号发令被拒
    r = client.post(f"/api/cues/{cue_id}/fire", json={"version": 9})
    assert r.status_code in (404, 409)

    r = client.post(f"/api/cues/{cue_id}/fire", json={"version": 1})
    assert r.status_code == 200
    record = r.json()
    assert record["version"] == 1
    assert {p["position"] for p in record["snapshot"]} == {"音响", "灯光", "幕工"}

    # 只发一次
    r = client.post(f"/api/cues/{cue_id}/fire", json={"version": 1})
    assert r.status_code == 409
    assert "只发一次" in r.json()["detail"]

    # 发令后封档：改稿、回报均拒
    r = client.post(f"/api/cues/{cue_id}/revise",
                    json={"positions": SCENARIO["positions"]})
    assert r.status_code == 409
    r = client.post(f"/api/cues/{cue_id}/ready",
                    json={"position": "音响", "version": 1})
    assert r.status_code == 409

    # 留档可查
    r = client.get(f"/api/cues/{cue_id}/firing")
    assert r.status_code == 200
    assert r.json()["snapshot"][0]["command"] == "音效起"


def test_dangling_reference_and_self_wait_rejected(client):
    bad = {
        "title": "坏稿",
        "positions": [
            {"position": "音响", "command": "a", "requires": ["不存在"]},
        ],
    }
    r = client.post("/api/cues", json=bad)
    assert r.status_code == 400
    assert "不在本版稿件中" in r.json()["detail"]

    bad2 = {
        "title": "自等稿",
        "positions": [
            {"position": "音响", "command": "a", "requires": ["音响"]},
        ],
    }
    r = client.post("/api/cues", json=bad2)
    assert r.status_code == 400
    assert "不能等待自身" in r.json()["detail"]


def test_revision_add_and_remove_positions(client):
    """新增岗位进入须重报集；删除岗位的旧就绪回报被清理。"""
    base = {
        "title": "增减岗",
        "positions": [
            {"position": "音响", "command": "音效起", "requires": []},
            {"position": "灯光", "command": "面光起", "requires": []},
        ],
    }
    cue_id = client.post("/api/cues", json=base).json()["cue_id"]
    for pos in ("音响", "灯光"):
        client.post(f"/api/cues/{cue_id}/ready", json={"position": pos, "version": 1})

    # 新增效果岗（无前置），删除灯光岗
    new_positions = [
        {"position": "音响", "command": "音效起", "requires": []},
        {"position": "效果", "command": "回声", "requires": []},
    ]
    body = client.post(f"/api/cues/{cue_id}/revise",
                       json={"positions": new_positions}).json()
    assert body["removed"] == ["灯光"]
    assert body["invalidated"] == ["效果"]
    assert body["carried"] == ["音响"]

    state = _state(client, cue_id)
    assert {p["position"] for p in state["positions"]} == {"音响", "效果"}
    assert _pos(state, "音响")["ready"] is True
    assert _pos(state, "效果")["ready"] is False

    # 被删岗位再报就绪应报“不在现行稿中”
    r = client.post(f"/api/cues/{cue_id}/ready",
                    json={"position": "灯光", "version": 2})
    assert r.status_code == 400
    assert "不在现行稿" in r.json()["detail"]


def test_revision_requires_change_invalidates_chain(client):
    """等待关系本身变化（不改口令）同样触发失效并沿依赖链传播。"""
    base = {
        "title": "关系变更",
        "positions": [
            {"position": "音响", "command": "a", "requires": []},
            {"position": "灯光", "command": "b", "requires": []},
            {"position": "幕工", "command": "c", "requires": ["灯光"]},
        ],
    }
    cue_id = client.post("/api/cues", json=base).json()["cue_id"]
    for pos in ("音响", "灯光", "幕工"):
        client.post(f"/api/cues/{cue_id}/ready", json={"position": pos, "version": 1})

    # 灯光改为等音响（口令不动）：灯光失效，幕工间接等灯光 -> 一并失效；音响保留
    new_positions = [
        {"position": "音响", "command": "a", "requires": []},
        {"position": "灯光", "command": "b", "requires": ["音响"]},
        {"position": "幕工", "command": "c", "requires": ["灯光"]},
    ]
    body = client.post(f"/api/cues/{cue_id}/revise",
                       json={"positions": new_positions}).json()
    assert set(body["invalidated"]) == {"灯光", "幕工"}
    assert body["carried"] == ["音响"]

    # 重报顺序门槛仍生效：音响已就绪(保留)，灯光可报，随后幕工
    assert client.post(f"/api/cues/{cue_id}/ready",
                       json={"position": "灯光", "version": 2}).status_code == 200
    assert client.post(f"/api/cues/{cue_id}/ready",
                       json={"position": "幕工", "version": 2}).status_code == 200
    assert _state(client, cue_id)["all_ready"] is True


def test_full_happy_path_with_revision(client):
    """端到端：初稿就绪 -> 音响口令变更 -> 受影响岗位重报 -> 全员就绪发令留档。"""
    cue_id = client.post("/api/cues", json=SCENARIO).json()["cue_id"]
    for pos in ("音响", "灯光", "幕工"):
        client.post(f"/api/cues/{cue_id}/ready", json={"position": pos, "version": 1})

    new_positions = [dict(p) for p in SCENARIO["positions"]]
    new_positions[0]["command"] = "新音效起"
    rev = client.post(f"/api/cues/{cue_id}/revise", json={"positions": new_positions}).json()
    assert rev["version"] == 2
    assert set(rev["invalidated"]) == {"音响", "灯光", "幕工"}

    # 按依赖顺序重报
    for pos in ("音响", "灯光", "幕工"):
        r = client.post(f"/api/cues/{cue_id}/ready", json={"position": pos, "version": 2})
        assert r.status_code == 200, r.text

    fired = client.post(f"/api/cues/{cue_id}/fire", json={"version": 2}).json()
    assert fired["snapshot"][0]["command"] == "新音效起"
    assert client.get(f"/api/cues/{cue_id}").json()["fired"] is True

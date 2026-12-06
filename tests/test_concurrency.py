"""改稿与就绪回报交错的并发自测。

业务背景：音响改口令时，灯光正好报就绪。两类入账顺序都要得到正确结果：
- 回报先入账：按现有改稿规则结转——未受改动影响的岗位在新版仍就绪，
  被改岗位照旧重报；
- 改稿先入账：旧稿号回报拒收（409），已登记的新版就绪状态保留。

实现上同提示的写操作由进程内 cue 级写锁串行，且数据库会话在锁内开启，
配合连接池归还回滚，保证后入账者的事务快照一定晚于先入账者的提交。

本模块共用一个真实 uvicorn 线程（模块级夹具），各用例用独立提示互不干扰，
避免反复重建引擎/模块带来的串扰。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
from httpx import Client


BASE = {
    "title": "并行岗位提示",
    "positions": [
        {"position": "音响", "command": "音效起", "requires": []},
        {"position": "灯光", "command": "面光起", "requires": []},
    ],
}

REVISED = [
    {"position": "音响", "command": "新音效起", "requires": []},
    {"position": "灯光", "command": "面光起", "requires": []},
]

CYCLIC = [
    {"position": "音响", "command": "x", "requires": ["灯光"]},
    {"position": "灯光", "command": "面光起", "requires": ["音响"]},
]

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture(scope="module")
def base_url():
    """独立子进程跑真实 uvicorn，配专属 SQLite 文件，进程级隔离不受其他用例影响。

    子进程是与交付形态一致的真实多线程服务端，最能暴露连接池/WAL 的并发问题。
    """
    db_fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(db_fd)
    port = _free_port()
    env = dict(os.environ, CUE_DB_PATH=db_path)
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "app.main:app",
            "--host", "127.0.0.1", "--port", str(port), "--log-level", "error",
        ],
        cwd=str(_REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            if proc.poll() is not None:
                output = proc.stdout.read().decode() if proc.stdout else ""
                raise RuntimeError(f"uvicorn 提前退出：{output}")
            try:
                with Client() as c:
                    if c.get(f"{url}/health").status_code == 200:
                        break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("uvicorn 健康检查超时")
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        # 若服务端异常退出，把其输出带到测试失败信息里便于排查
        if proc.stdout is not None and proc.returncode not in (0, -15):
            sys.stderr.write("\n--- uvicorn output ---\n" + proc.stdout.read().decode() + "\n")
        for suffix in ("", "-wal", "-shm"):
            p = Path(db_path + suffix)
            if p.exists():
                p.unlink()


@pytest.fixture()
def client(base_url):
    with Client(base_url=base_url, timeout=15.0) as c:
        yield c


def _pos(state, name):
    return next(p for p in state["positions"] if p["position"] == name)


def _create_with_both_ready(client) -> int:
    created = client.post("/api/cues", json=BASE)
    assert created.status_code == 201, created.text
    cue_id = created.json()["cue_id"]
    for pos in ("音响", "灯光"):
        r = client.post(f"/api/cues/{cue_id}/ready",
                        json={"position": pos, "version": 1})
        assert r.status_code == 200, f"{pos} 回报失败 HTTP={r.status_code}: {r.text}"
    return cue_id


def test_order_a_ready_booked_first_is_carried_into_revision(client):
    """顺序A：灯光 v1 回报先入账，随后改稿。未受影响的灯光结转保留 v2 就绪。"""
    cue_id = _create_with_both_ready(client)

    body = client.post(f"/api/cues/{cue_id}/revise", json={"positions": REVISED}).json()
    assert body["version"] == 2
    assert body["invalidated"] == ["音响"]          # 被改岗位照旧重报
    assert body["carried"] == ["灯光"]              # 未受改动影响，结转

    state = client.get(f"/api/cues/{cue_id}").json()
    assert state["current_version"] == 2
    assert _pos(state, "灯光")["ready"] is True
    assert _pos(state, "灯光")["ready_version"] == 2
    assert _pos(state, "音响")["ready"] is False     # 该重报的岗位照旧未就绪

    # 音响按新稿重报后全员就绪
    assert client.post(f"/api/cues/{cue_id}/ready",
                       json={"position": "音响", "version": 2}).status_code == 200
    assert client.get(f"/api/cues/{cue_id}").json()["all_ready"] is True


def test_order_b_revision_first_rejects_stale_report_keeps_ready(client):
    """顺序B：改稿先入账，灯光随后持旧稿号 v1 回报 -> 409，已登记就绪保留。"""
    cue_id = _create_with_both_ready(client)
    assert client.post(f"/api/cues/{cue_id}/revise",
                       json={"positions": REVISED}).status_code == 200

    r = client.post(f"/api/cues/{cue_id}/ready",
                    json={"position": "灯光", "version": 1})
    assert r.status_code == 409
    assert "旧稿回报" in r.json()["detail"]

    state = client.get(f"/api/cues/{cue_id}").json()
    assert _pos(state, "灯光")["ready"] is True      # 已登记的就绪状态保留
    assert _pos(state, "灯光")["ready_version"] == 2
    assert _pos(state, "音响")["ready"] is False


def test_concurrent_interleave_never_loses_carried_ready(client):
    """真实并发压测：交错结果必须等价于某一种串行顺序，且不丢已就绪状态。

    复刻任务场景：音响、灯光都已凭 v1 报就绪（“回报明明受理了”）。随后音响
    改口令的改稿与灯光的一次（重复/确认性）v1 回报并发。无论谁先拿 cue 写锁：
    - 现行稿必为 v2，音响必未就绪（口令被改，须重报）；
    - 灯光未受改动影响：改稿先走则按结转规则保留 v2 就绪，回报先走则其已登记
      的 v1 就绪在改稿时同样结转 v2——灯光最终必在 v2 就绪，绝不被误记未就绪；
    - 并发的那笔回报仅可能 200（先拿锁，幂等）或 409 旧稿拒收（后拿锁）。
    """
    rounds = 30
    observed = set()
    for i in range(rounds):
        cue_id = _create_with_both_ready(client)  # 音响、灯光均已受理 v1 就绪

        barrier = threading.Barrier(2)
        results: dict = {}

        def report():
            barrier.wait()
            results["ready"] = client.post(
                f"/api/cues/{cue_id}/ready",
                json={"position": "灯光", "version": 1},
            )

        def revise():
            barrier.wait()
            results["revise"] = client.post(
                f"/api/cues/{cue_id}/revise", json={"positions": REVISED}
            )

        t1 = threading.Thread(target=report)
        t2 = threading.Thread(target=revise)
        t1.start(); t2.start(); t1.join(timeout=20); t2.join(timeout=20)

        assert results["revise"].status_code == 200, results["revise"].text
        code = results["ready"].status_code
        assert code in (200, 409), results["ready"].text
        observed.add(code)

        state = client.get(f"/api/cues/{cue_id}").json()
        assert state["current_version"] == 2
        assert _pos(state, "音响")["ready"] is False, \
            f"round {i}: 音响口令已改必须重报，实际 {_pos(state, '音响')}"
        assert _pos(state, "灯光")["ready"] is True, \
            f"round {i}: 灯光未受改动影响必须保留/结转就绪，实际 {_pos(state, '灯光')}"
        assert _pos(state, "灯光")["ready_version"] == 2

    # 两种入账顺序在压测中都应真实出现，证明用例确实覆盖了交错
    assert observed == {200, 409}, observed


def test_rejected_revision_keeps_current_draft_and_reports(client):
    """改稿退回（循环等待）时不留新版，现行稿和已收回报照用。"""
    cue_id = _create_with_both_ready(client)
    r = client.post(f"/api/cues/{cue_id}/revise", json={"positions": CYCLIC})
    assert r.status_code == 400
    assert "循环等待" in r.json()["detail"]

    state = client.get(f"/api/cues/{cue_id}").json()
    assert state["current_version"] == 1
    assert _pos(state, "音响")["ready"] is True
    assert _pos(state, "灯光")["ready"] is True

    # 其他提示的回报照常受理，不受这条提示改稿退回影响
    other = client.post("/api/cues", json=BASE).json()["cue_id"]
    assert client.post(f"/api/cues/{other}/ready",
                       json={"position": "音响", "version": 1}).status_code == 200


def test_post_revision_gates_reflect_new_version(client):
    """新版生效后，等待关系、可报就绪与发令门槛全部以新版实际就绪状态为准。"""
    base = {
        "title": "链上改版",
        "positions": [
            {"position": "音响", "command": "音效起", "requires": []},
            {"position": "灯光", "command": "面光起", "requires": ["音响"]},
        ],
    }
    revised = [
        {"position": "音响", "command": "新音效起", "requires": []},
        {"position": "灯光", "command": "面光起", "requires": ["音响"]},
    ]
    cue_id = client.post("/api/cues", json=base).json()["cue_id"]
    for pos in ("音响", "灯光"):
        client.post(f"/api/cues/{cue_id}/ready", json={"position": pos, "version": 1})

    assert client.post(f"/api/cues/{cue_id}/revise",
                       json={"positions": revised}).status_code == 200

    # 未全员就绪不能发令
    r = client.post(f"/api/cues/{cue_id}/fire", json={"version": 2})
    assert r.status_code == 409 and "全员就绪" in r.json()["detail"]

    # 灯光等音响，音响未重报前灯光回报被门槛挡住
    r = client.post(f"/api/cues/{cue_id}/ready",
                    json={"position": "灯光", "version": 2})
    assert r.status_code == 409 and "前置岗位未齐备" in r.json()["detail"]

    waiting = client.get(f"/api/cues/{cue_id}/waiting").json()
    rows = {row["position"]: row for row in waiting["rows"]}
    assert rows["灯光"]["waiting_for"] == ["音响"]
    assert rows["音响"]["ready"] is False

    # 按新版重报后才可发令
    assert client.post(f"/api/cues/{cue_id}/ready",
                       json={"position": "音响", "version": 2}).status_code == 200
    assert client.post(f"/api/cues/{cue_id}/ready",
                       json={"position": "灯光", "version": 2}).status_code == 200
    fired = client.post(f"/api/cues/{cue_id}/fire", json={"version": 2})
    assert fired.status_code == 200
    assert fired.json()["snapshot"][0]["command"] == "新音效起"

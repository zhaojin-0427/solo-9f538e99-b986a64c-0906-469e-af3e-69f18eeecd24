#!/usr/bin/env bash
# 端到端冒烟：音响口令变更 -> 幕工重核 -> 重报 -> 发令留档
set -euo pipefail
BASE=http://127.0.0.1:8011
j() { python3 -c "import sys,json;print(json.dumps(json.load(sys.stdin),ensure_ascii=False,indent=2))"; }

echo "== 1. 建提示（音响->灯光->幕工，循环稿另测退回） =="
CYCLE=$(curl -s -o /tmp/smoke/cycle.json -w "%{http_code}" -X POST "$BASE/api/cues" -H 'Content-Type: application/json' \
  -d '{"title":"循环","positions":[{"position":"音响","command":"a","requires":["幕工"]},{"position":"幕工","command":"b","requires":["音响"]}]}')
echo "循环稿 HTTP=$CYCLE: $(cat /tmp/smoke/cycle.json)"

CUE=$(curl -s -X POST "$BASE/api/cues" -H 'Content-Type: application/json' -d '{
  "title":"开场提示",
  "positions":[
    {"position":"音响","command":"音效起","requires":[]},
    {"position":"灯光","command":"面光起","requires":["音响"]},
    {"position":"幕工","command":"开幕","requires":["灯光","音响"]}
  ]}')
CID=$(echo "$CUE" | python3 -c "import sys,json;print(json.load(sys.stdin)['cue_id'])")
echo "cue_id=$CID"

echo "== 2. 幕工前置未齐直接报，应 409 =="
curl -s -o /tmp/smoke/r.json -w "HTTP=%{http_code}\n" -X POST "$BASE/api/cues/$CID/ready" -H 'Content-Type: application/json' \
  -d '{"position":"幕工","version":1}'; cat /tmp/smoke/r.json; echo

echo "== 3. 按依赖顺序全员报就绪 =="
for P in 音响 灯光 幕工; do
  curl -s -o /dev/null -w "$P ready HTTP=%{http_code}\n" -X POST "$BASE/api/cues/$CID/ready" -H 'Content-Type: application/json' \
    -d "{\"position\":\"$P\",\"version\":1}"
done

echo "== 4. 舞监查等待视图 =="
curl -s "$BASE/api/cues/$CID/waiting" | j

echo "== 5. 音响口令改版 v2：三岗位全部失效重报 =="
curl -s -X POST "$BASE/api/cues/$CID/revise" -H 'Content-Type: application/json' -d '{
  "positions":[
    {"position":"音响","command":"新音效起","requires":[]},
    {"position":"灯光","command":"面光起","requires":["音响"]},
    {"position":"幕工","command":"开幕","requires":["灯光","音响"]}
  ],"note":"音响口令调整"}' | j

echo "== 6. 旧稿号 v1 回报应被拒收 =="
curl -s -o /tmp/smoke/r.json -w "HTTP=%{http_code}\n" -X POST "$BASE/api/cues/$CID/ready" -H 'Content-Type: application/json' \
  -d '{"position":"音响","version":1}'; cat /tmp/smoke/r.json; echo

echo "== 7. 按 v2 重报并查状态 =="
for P in 音响 灯光 幕工; do
  curl -s -o /dev/null -w "$P ready(v2) HTTP=%{http_code}\n" -X POST "$BASE/api/cues/$CID/ready" -H 'Content-Type: application/json' \
    -d "{\"position\":\"$P\",\"version\":2}"
done
curl -s "$BASE/api/cues/$CID" | j

echo "== 8. 错稿号发令被拒，随后凭 v2 发令 =="
curl -s -o /tmp/smoke/r.json -w "fire v1 HTTP=%{http_code}\n" -X POST "$BASE/api/cues/$CID/fire" -H 'Content-Type: application/json' -d '{"version":1}'; cat /tmp/smoke/r.json; echo
curl -s -X POST "$BASE/api/cues/$CID/fire" -H 'Content-Type: application/json' -d '{"version":2}' | j

echo "== 9. 重复发令应 409；留档可查 =="
curl -s -o /tmp/smoke/r.json -w "refire HTTP=%{http_code}\n" -X POST "$BASE/api/cues/$CID/fire" -H 'Content-Type: application/json' -d '{"version":2}'; cat /tmp/smoke/r.json; echo
curl -s "$BASE/api/cues/$CID/firing" | j

echo "== 10. SQLite 文件落盘确认 =="
ls -la /tmp/smoke/
python3 -c "
import sqlite3
con = sqlite3.connect('/tmp/smoke/stage.db')
for row in con.execute(\"select name from sqlite_master where type='table' order by name\"):
    print('table:', row[0])
print('drafts:', con.execute('select cue_id, version, note from drafts').fetchall())
print('ready rows:', con.execute('select position, ready_version from ready_reports').fetchall())
print('firing:', con.execute('select cue_id, version from firing_records').fetchall())
"
echo "SMOKE OK"

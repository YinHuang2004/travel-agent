#!/usr/bin/env bash
# 定点验证 A6（多模态）：删除旧图片chunk → 增量重导（新城市推断）→ 检索命中 image_citations
set -u
cd "$(dirname "$0")/.."
PORT=8205
export VIDEO_RETRIEVAL_ENABLED=1 MULTIMODAL_ENABLED=1 AUTH_ENABLED=0
uv run uvicorn app.web.main:app --port $PORT > logs/smoke_server_fix.log 2>&1 &
SRV=$!
sleep 12
PASS=0; FAIL=0
# 汇总断言结果，保留后续清理和诊断步骤的执行机会。
check() { if [ "$2" -eq 0 ]; then echo "[PASS] $1"; PASS=$((PASS+1)); else echo "[FAIL] $1"; FAIL=$((FAIL+1)); fi; }
# 每五秒读取任务状态，最长等待三十分钟后返回 timeout。
wait_task() { local tid=$1 i; for i in $(seq 1 360); do
  st=$(curl -s "http://127.0.0.1:$PORT/api/import/$tid" | python -c "import sys,json;print(json.load(sys.stdin).get('status',''))" 2>/dev/null)
  if [ "$st" = "success" ] || [ "$st" = "failed" ]; then echo "$st"; return; fi; sleep 5; done; echo timeout; }

# 1) 删除旧图片chunk（旧 city 是全名）
ENC=$(python -c "import urllib.parse;print(urllib.parse.quote('三亚亚龙湾日落实拍.png'))")
curl -s -X DELETE "http://127.0.0.1:$PORT/api/admin/kb/docs/$ENC" > /dev/null
# 2) 增量导入（图片文件视为新增，用新 guess_city_loose 入库）
tid=$(curl -s -X POST "http://127.0.0.1:$PORT/api/import" -H "Content-Type: application/json" -d '{"rebuild":false}' | python -c "import sys,json;print(json.load(sys.stdin)['task_id'])")
st=$(wait_task $tid)
check "F1 图片增量重导成功" $([ "$st" = "success" ]; echo $?)
# 3) 检索命中图片
sse=$(curl -sN -X POST "http://127.0.0.1:$PORT/api/chat" -H "Content-Type: application/json" -d '{"query":"有没有三亚亚龙湾的图片？","session_id":"fix-img"}' --max-time 300)
echo "$sse" | grep -q "image_citations"; check "F2 image_citations 事件" $?
echo "$sse" | grep -q "三亚亚龙湾日落实拍.png"; check "F3 图片URL/文件返回" $?
kill $SRV 2>/dev/null
echo "FIX RESULT: PASS=$PASS FAIL=$FAIL"

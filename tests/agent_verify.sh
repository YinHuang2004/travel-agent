#!/usr/bin/env bash
# Agent 单任务真链路冒烟（9 项事件/日志断言；不是 9 个任务成功率）
# 断言：① itinerary 事件出现 ② 服务器日志有 Agent 工具循环痕迹 ③ 无"降级到固定流水线" ④ citations 非空
set -u
cd "$(dirname "$0")/.."
PORT=8206
PASS=0; FAIL=0
# 汇总每条断言但不中断脚本，确保一次运行能看到全部失败项。
check() { if [ "$2" -eq 0 ]; then echo "[PASS] $1"; PASS=$((PASS+1)); else echo "[FAIL] $1"; FAIL=$((FAIL+1)); fi; }

export AGENT_ENABLED=1 AGENT_REVIEW_ENABLED=1
uv run uvicorn app.web.main:app --port $PORT > logs/agent_verify_server.log 2>&1 &
SRV=$!
sleep 14

# 规划类问题：应走 planner → 工具循环 → plan_itinerary → 复核 → itinerary 事件
sse=$(curl -sN -X POST "http://127.0.0.1:$PORT/api/chat" -H "Content-Type: application/json" \
  -d '{"query":"从上海出发，2026年12月5日去成都3天，2位成人1位儿童，总预算8000元，高铁优先，住亲子酒店，不吃辣，请规划行程","session_id":"agent-verify"}' --max-time 420)
echo "$sse" | grep -q "^event: start"; check "V1 SSE start 事件" $?
echo "$sse" | grep -q "event: itinerary"; check "V2 itinerary 结构化行程事件" $?
echo "$sse" | grep -q '"days"'; check "V3 行程 JSON 含 days 字段" $?
echo "$sse" | grep -q "event: citations"; check "V4 citations 事件" $?
echo "$sse" | grep -q "event: done"; check "V5 done 事件（完整走完）" $?

# 日志断言：真实走了工具循环，且零降级
grep -q "工具 search_kb" logs/agent_verify_server.log; check "V6 工具循环真实执行（search_kb）" $?
grep -q "plan_itinerary" logs/agent_verify_server.log; check "V7 plan_itinerary 被调用" $?
if grep -q "降级到固定流水线" logs/agent_verify_server.log; then check "V8 零降级（无降级日志）" 1; else check "V8 零降级（无降级日志）" 0; fi
grep -q "行程复核" logs/agent_verify_server.log; check "V9 复核节点执行" $?

kill $SRV 2>/dev/null
echo "AGENT-VERIFY RESULT: PASS=$PASS FAIL=$FAIL"

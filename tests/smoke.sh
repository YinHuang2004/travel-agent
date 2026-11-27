#!/usr/bin/env bash
# ============================================================
# 冒烟测试套件（本轮升级全部新能力）
# 前置：LLM 配额可用则完整验证；不可用时依赖降级路径仍可验证
#       检索/导入/鉴权/增量（citations 在 LLM 之前产生，不受影响）
# 用法：bash tests/smoke.sh 2>&1 | tee smoke_result.txt
# ============================================================
set -u
cd "$(dirname "$0")/.."
PASS=0; FAIL=0
check() { # check <名称> <表达式结果0/1>
  if [ "$2" -eq 0 ]; then echo "[PASS] $1"; PASS=$((PASS+1)); else echo "[FAIL] $1"; FAIL=$((FAIL+1)); fi
}
wait_task() { # 轮询导入任务直到结束（最多20分钟）
  local tid=$1 jar=${2:-} i
  for i in $(seq 1 240); do
    if [ -n "$jar" ]; then
      st=$(curl -s -b "$jar" "http://127.0.0.1:$PORT/api/import/$tid" | python -c "import sys,json;print(json.load(sys.stdin).get('status',''))" 2>/dev/null)
    else
      st=$(curl -s "http://127.0.0.1:$PORT/api/import/$tid" | python -c "import sys,json;print(json.load(sys.stdin).get('status',''))" 2>/dev/null)
    fi
    if [ "$st" = "success" ] || [ "$st" = "failed" ]; then echo "$st"; return; fi
    sleep 5
  done
  echo timeout
}

# ============ 场景A：基础服务（AUTH 关，视频+多模态开）============
echo "======== A. 基础服务 + v2迁移 + 增量 + 视频/图片 ========="
PORT=8201
export VIDEO_RETRIEVAL_ENABLED=1 MULTIMODAL_ENABLED=1 AUTH_ENABLED=0 MULTI_TENANT_ENABLED=0
uv run uvicorn app.web.main:app --port $PORT > logs/smoke_server_a.log 2>&1 &
SRV_A=$!
sleep 12

# A1 服务健康
curl -s "http://127.0.0.1:$PORT/api/kb/status" | grep -q chunks; check "A1 服务启动 /api/kb/status" $?

# A2 全量重建导入（v2 schema 迁移 + 视频/图片样例入库）
tid=$(curl -s -X POST "http://127.0.0.1:$PORT/api/import" -H "Content-Type: application/json" -d '{"rebuild":true}' | python -c "import sys,json;print(json.load(sys.stdin)['task_id'])")
st=$(wait_task $tid)
check "A2 全量重建导入成功（v2迁移+样例）" $([ "$st" = "success" ]; echo $?)
chunks=$(curl -s "http://127.0.0.1:$PORT/api/kb/status" | python -c "import sys,json;print(json.load(sys.stdin)['chunks'])")
echo "    切片数=$chunks"

# A3 增量导入幂等：无变更时秒级完成
tid=$(curl -s -X POST "http://127.0.0.1:$PORT/api/import" -H "Content-Type: application/json" -d '{"rebuild":false}' | python -c "import sys,json;print(json.load(sys.stdin)['task_id'])")
st=$(wait_task $tid)
note=$(curl -s "http://127.0.0.1:$PORT/api/import/$tid" | python -c "import sys,json;print(json.load(sys.stdin).get('note',''))" 2>/dev/null)
echo "    增量note=$note"
check "A3 增量幂等（未变更全跳过）" $([ "$st" = "success" ] && echo "$note" | grep -q "未变更跳过"; echo $?)

# A4 文件变更 → 增量替换
cp data/docs/美食推荐/成都美食推荐.md /tmp/cd_food.bak
echo "\n\n## 测试增量（临时追加）" >> data/docs/美食推荐/成都美食推荐.md
tid=$(curl -s -X POST "http://127.0.0.1:$PORT/api/import" -H "Content-Type: application/json" -d '{"rebuild":false}' | python -c "import sys,json;print(json.load(sys.stdin)['task_id'])")
st=$(wait_task $tid)
note=$(curl -s "http://127.0.0.1:$PORT/api/import/$tid" | python -c "import sys,json;print(json.load(sys.stdin).get('note',''))" 2>/dev/null)
echo "    变更note=$note"
check "A4 变更文件增量替换（变更1新增0）" $([ "$st" = "success" ] && echo "$note" | grep -q "变更 1"; echo $?)
cp /tmp/cd_food.bak data/docs/美食推荐/成都美食推荐.md

# A5 视频检索：citations 命中字幕文件（含时间轴）；配额耗尽时检索链有 ~70s LLM 重试，放宽超时
sse=$(curl -sN -X POST "http://127.0.0.1:$PORT/api/chat" -H "Content-Type: application/json" -d '{"query":"亚龙湾建议游玩多长时间？","session_id":"smoke-video"}' --max-time 300)
echo "$sse" | grep -q "三亚亚龙湾讲解.srt"; check "A5 视频检索命中字幕（时间轴定位）" $?
echo "$sse" | grep -q "start_time"; check "A5b citations 含起止时间" $?

# A6 多模态检索：image_citations 事件 + 图片URL
sse=$(curl -sN -X POST "http://127.0.0.1:$PORT/api/chat" -H "Content-Type: application/json" -d '{"query":"有没有三亚亚龙湾的图片？","session_id":"smoke-img"}' --max-time 300)
echo "$sse" | grep -q "image_citations"; check "A6 多模态 image_citations 事件" $?
echo "$sse" | grep -q "三亚亚龙湾日落实拍.png"; check "A6b 图片URL/文件返回" $?

# A7 Agent 降级：规划类问题（LLM 不可用 → 无感回退固定流水线，不 5xx）
sse=$(curl -sN -X POST "http://127.0.0.1:$PORT/api/chat" -H "Content-Type: application/json" -d '{"query":"帮我规划3天成都亲子行程","session_id":"smoke-agent"}' --max-time 300)
echo "$sse" | grep -q "^event: start"; check "A7 Agent 降级回退（规划题不 5xx，正常出 SSE 帧）" $?

# A8 增量缺失标记：临时移走一个文件 → 增量扫描标 missing
mv data/docs/交通指南/杭州交通指南.md /tmp/hz_move.md
tid=$(curl -s -X POST "http://127.0.0.1:$PORT/api/import" -H "Content-Type: application/json" -d '{"rebuild":false}' | python -c "import sys,json;print(json.load(sys.stdin)['task_id'])")
st=$(wait_task $tid)
miss=$(curl -s "http://127.0.0.1:$PORT/api/admin/kb/missing" | python -c "import sys,json;d=json.load(sys.stdin);print(len(d.get('missing',[])))" 2>/dev/null)
check "A8 源文件缺失被标记 missing" $([ "$miss" -ge 1 ] 2>/dev/null; echo $?)
mv /tmp/hz_move.md data/docs/交通指南/杭州交通指南.md

# A9 管理接口（AUTH 关=匿名放行）+ 删除文档生效（中文路径需 URL 编码）
ENC=$(python -c "import urllib.parse;print(urllib.parse.quote('三亚亚龙湾讲解.srt'))")
del=$(curl -s -X DELETE "http://127.0.0.1:$PORT/api/admin/kb/docs/$ENC")
echo "$del" | grep -q '"ok":true'; check "A9a 删除文档接口" $?
sse=$(curl -sN -X POST "http://127.0.0.1:$PORT/api/chat" -H "Content-Type: application/json" -d '{"query":"亚龙湾建议游玩多长时间？","session_id":"smoke-video2"}' --max-time 300)
echo "$sse" | grep -vq "三亚亚龙湾讲解.srt"; check "A9b 删除后检索不再命中" $?
# 恢复：重新增量导入该样例
tid=$(curl -s -X POST "http://127.0.0.1:$PORT/api/import" -H "Content-Type: application/json" -d '{"rebuild":false}' | python -c "import sys,json;print(json.load(sys.stdin)['task_id'])")
st=$(wait_task $tid)
check "A9c 删除后增量导入恢复（视为新增）" $([ "$st" = "success" ]; echo $?)

kill $SRV_A 2>/dev/null; sleep 3

# ============ 场景B：鉴权（AUTH 开，httpOnly Cookie + CSRF + RBAC）============
echo "======== B. 认证 / RBAC / Cookie / CSRF ========="
PORT=8202
export AUTH_ENABLED=1 MULTI_TENANT_ENABLED=0 VIDEO_RETRIEVAL_ENABLED=0 MULTIMODAL_ENABLED=0 AUTH_DB_PATH=./data/smoke_auth.db
rm -f data/smoke_auth.db data/smoke_auth.db-shm data/smoke_auth.db-wal
uv run uvicorn app.web.main:app --port $PORT > logs/smoke_server_b.log 2>&1 &
SRV_B=$!
sleep 12
J=/tmp/smoke_cookies; rm -f $J

# B1 未认证访问受保护接口 → 401
code=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$PORT/api/sessions")
check "B1 未认证 /api/sessions → 401" $([ "$code" = "401" ]; echo $?)

# B2 种子管理员登录 → Set-Cookie HttpOnly
hdr=$(curl -s -D - -o /dev/null -c $J -X POST "http://127.0.0.1:$PORT/api/auth/login" -H "Content-Type: application/json" -d '{"username":"admin","password":"admin123456"}')
echo "$hdr" | grep -qi "set-cookie: tr_access"; check "B2a 登录下发 tr_access cookie" $?
echo "$hdr" | grep -qi "httponly"; check "B2b cookie HttpOnly 属性" $?
echo "$hdr" | grep -qi "samesite=strict"; check "B2c cookie SameSite=Strict 属性" $?

# B3 cookie 携带访问会话列表 → 200
code=$(curl -s -o /dev/null -w "%{http_code}" -b $J "http://127.0.0.1:$PORT/api/sessions")
check "B3 cookie 鉴权访问 → 200" $([ "$code" = "200" ]; echo $?)

# B4 错误 token → 401
code=$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer bad.token.here" "http://127.0.0.1:$PORT/api/sessions")
check "B4 错误 Bearer → 401" $([ "$code" = "401" ]; echo $?)

# B5 Bearer 兼容路径（CLI/评估脚本）→ 200
tok=$(curl -s -X POST "http://127.0.0.1:$PORT/api/auth/login" -H "Content-Type: application/json" -d '{"username":"admin","password":"admin123456"}' | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")
code=$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer $tok" "http://127.0.0.1:$PORT/api/sessions")
check "B5 Bearer 兼容路径 → 200" $([ "$code" = "200" ]; echo $?)

# B6 注册普通用户（伪造 admin 字段也必须被忽略）→ 调管理接口 → 403
curl -s -X POST "http://127.0.0.1:$PORT/api/auth/register" -H "Content-Type: application/json" -d '{"username":"smokeuser","password":"smoke123456","role":"admin"}' > /dev/null
J2=/tmp/smoke_cookies_user; rm -f $J2
curl -s -c $J2 -X POST "http://127.0.0.1:$PORT/api/auth/login" -H "Content-Type: application/json" -d '{"username":"smokeuser","password":"smoke123456"}' > /dev/null
code=$(curl -s -o /dev/null -w "%{http_code}" -b $J2 "http://127.0.0.1:$PORT/api/admin/kb/docs")
check "B6 普通用户调 admin 接口 → 403" $([ "$code" = "403" ]; echo $?)

# B7 CSRF：伪造 Origin 的写操作 → 403
code=$(curl -s -o /dev/null -w "%{http_code}" -b $J -X POST "http://127.0.0.1:$PORT/api/chat" -H "Content-Type: application/json" -H "Origin: http://evil.example.com" -d '{"query":"三亚有什么景点","session_id":"smoke-csrf"}')
check "B7 跨站 Origin 写操作 → 403" $([ "$code" = "403" ]; echo $?)

# B8 refresh 旋转 + logout 吊销（注意：curl -c 会自动更新 jar，测"旧token已吊销"需显式带旧值）
OLD_REFRESH=$(grep tr_refresh $J | awk '{print $7}')
r1=$(curl -s -b $J -c $J -X POST "http://127.0.0.1:$PORT/api/auth/refresh" -H "Origin: http://127.0.0.1:$PORT")
echo "$r1" | grep -q '"ok":true'; check "B8a refresh 刷新成功" $?
code=$(curl -s -o /dev/null -w "%{http_code}" -H "Cookie: tr_refresh=$OLD_REFRESH" -H "Origin: http://127.0.0.1:$PORT" -X POST "http://127.0.0.1:$PORT/api/auth/refresh")
check "B8b 旧 refresh 已被旋转吊销 → 401" $([ "$code" = "401" ]; echo $?)
curl -s -b $J -X POST "http://127.0.0.1:$PORT/api/auth/logout" -H "Origin: http://127.0.0.1:$PORT" > /dev/null
code=$(curl -s -o /dev/null -w "%{http_code}" -b $J -H "Origin: http://127.0.0.1:$PORT" -X POST "http://127.0.0.1:$PORT/api/auth/refresh")
check "B8c logout 吊销 refresh → 刷新 401" $([ "$code" = "401" ]; echo $?)

kill $SRV_B 2>/dev/null; sleep 3
rm -f data/smoke_auth.db data/smoke_auth.db-shm data/smoke_auth.db-wal

# ============ 场景C：多租户行级隔离（AUTH+MULTI 开）============
echo "======== C. 多租户行级隔离 ========="
PORT=8203
export AUTH_ENABLED=1 MULTI_TENANT_ENABLED=1 AUTH_DB_PATH=./data/smoke_auth.db
rm -f data/smoke_auth.db data/smoke_auth.db-shm data/smoke_auth.db-wal
TRAVEL_ADMIN_PASSWORD=alice1234567 uv run python scripts/create_admin.py --username alice@a --tenant-id a > /dev/null
TRAVEL_ADMIN_PASSWORD=bob123456789 uv run python scripts/create_admin.py --username bob@b --tenant-id b > /dev/null
uv run uvicorn app.web.main:app --port $PORT > logs/smoke_server_c.log 2>&1 &
SRV_C=$!
sleep 12

# 准备两租户测试文档：用户 alice@a / bob@b → 租户 id = @ 后缀（a / b）→ 目录 data/docs/{租户id}/
mkdir -p "data/docs/a/美食推荐" "data/docs/b/美食推荐"
cp data/docs/美食推荐/成都美食推荐.md "data/docs/a/美食推荐/甲租户专属美食.md"
cp data/docs/美食推荐/成都美食推荐.md "data/docs/b/美食推荐/乙租户专属美食.md"

# 两租户管理员已在服务启动前通过受信任 CLI 创建，各自登录并导入。
JA=/tmp/smoke_ta; JB=/tmp/smoke_tb; rm -f $JA $JB
curl -s -c $JA -X POST "http://127.0.0.1:$PORT/api/auth/login" -H "Content-Type: application/json" -d '{"username":"alice@a","password":"alice1234567"}' > /dev/null
curl -s -c $JB -X POST "http://127.0.0.1:$PORT/api/auth/login" -H "Content-Type: application/json" -d '{"username":"bob@b","password":"bob123456789"}' > /dev/null

tid=$(curl -s -b $JA -X POST "http://127.0.0.1:$PORT/api/import" -H "Content-Type: application/json" -d '{"rebuild":true}' | python -c "import sys,json;print(json.load(sys.stdin)['task_id'])")
st=$(wait_task $tid $JA)
check "C1 租户A 导入成功" $([ "$st" = "success" ]; echo $?)
tid=$(curl -s -b $JB -X POST "http://127.0.0.1:$PORT/api/import" -H "Content-Type: application/json" -d '{"rebuild":true}' | python -c "import sys,json;print(json.load(sys.stdin)['task_id'])")
st=$(wait_task $tid $JB)
check "C2 租户B 导入成功" $([ "$st" = "success" ]; echo $?)

# C3 文档列表按租户隔离
da=$(curl -s -b $JA "http://127.0.0.1:$PORT/api/admin/kb/docs")
db=$(curl -s -b $JB "http://127.0.0.1:$PORT/api/admin/kb/docs")
check "C3a 租户A 只见自己的文档" $(echo "$da" | grep -q "甲租户专属" && ! echo "$da" | grep -q "乙租户专属"; echo $?)
check "C3b 租户B 只见自己的文档" $(echo "$db" | grep -q "乙租户专属" && ! echo "$db" | grep -q "甲租户专属"; echo $?)

# C4 检索行级隔离：租户B 问美食 → citations 不含租户A文档（citations 在 LLM 前产生，不受配额影响）
sse=$(curl -sN -b $JB -X POST "http://127.0.0.1:$PORT/api/chat" -H "Content-Type: application/json" -H "Origin: http://127.0.0.1:$PORT" -d '{"query":"成都美食推荐","session_id":"smoke-tenant-b"}' --max-time 300)
echo "$sse" | grep -vq "甲租户专属美食"; check "C4 租户B 检索不见租户A文档" $?
echo "$sse" | grep -q "乙租户专属美食"; check "C4b 租户B 检索命中本租户文档" $?

kill $SRV_C 2>/dev/null
rm -rf "data/docs/a" "data/docs/b"
rm -f data/smoke_auth.db data/smoke_auth.db-shm data/smoke_auth.db-wal

echo ""
echo "======== 冒烟结果：PASS=$PASS FAIL=$FAIL ========"
[ $FAIL -eq 0 ] && echo "SMOKE-ALL-PASS" || echo "SMOKE-HAS-FAILURES"

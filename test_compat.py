#!/usr/bin/env python3
"""行为测试：从 main.py 抽取真实函数源码执行，验证 NapCat / SnowLuma 两种协议端兼容性。
（ast 抽取真源码而非复制逻辑 —— 源码改了探针自动跟着走）
背景：SnowLuma 的 get_group_system_msg 返回 data 为数组（NapCat 为 dict+join_requests），
旧代码 data.get("join_requests") 直接抛 'list' object has no attribute 'get'。
"""
import ast
import asyncio
import sys

SRC = open("main.py", encoding="utf-8").read()
tree = ast.parse(SRC)


def extract_func(name):
    """按名字抽取函数源码（不含装饰器）。找不到就退出 —— 探针显式报错，不静默。"""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(SRC, node)
    print(f"!! 探针抽不到函数 {name} —— 源码可能被重构，探针需要跟上")
    sys.exit(2)


class FakeClient:
    def __init__(self, resp):
        self.resp = resp
        self.calls = []

    async def send_action(self, action, params):
        self.calls.append(action)
        return self.resp


class FakeAdapter:
    def __init__(self, resp):
        self._client = FakeClient(resp)

    def get_client(self):
        return self._client


class FakePlatform:
    platform = "QQ"
    name = "qq1"


class FakeEvent:
    session = type("S", (), {"session_id": "12345"})()
    adapter = FakePlatform()


def extract_assignment(name):
    """按名字抽取顶层/类层赋值语句源码（如 _SEGMENT_PLACEHOLDERS 字典）。"""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    return ast.get_source_segment(SRC, node)
    print(f"!! 探针抽不到赋值 {name} —— 源码可能被重构，探针需要跟上")
    sys.exit(2)


class Dummy:
    enable_essence = True
    enable_join_request = True
    enable_notice = True

    # 真实函数注入（真源码签名引用 KiraMessageBatchEvent，仅注解 —— def 时求值，需先备好桩）
    ns = {"KiraMessageBatchEvent": object}
    import asyncio as _asyncio_mod
    import json as _json_mod
    ns["asyncio"] = _asyncio_mod
    ns["json"] = _json_mod
    ns["logger"] = type("L", (), {"info": staticmethod(lambda *a, **k: None),
                                  "warning": staticmethod(lambda *a, **k: None),
                                  "debug": staticmethod(lambda *a, **k: None)})()
    ns["_UNKNOWN_ACTION_RE"] = __import__("re").compile(
        r"unknown|不支持|not.?support|invalid action|未实现|不存在|no such", __import__("re").I)
    for fname in ("_fetch_pending_requests", "check_join_requests",
                  "list_essence", "_request_key", "_parse_essence_item",
                  "_flag_sequence", "_snowluma_sub_type",
                  "_flag_event_type", "_classify_group_event",
                  "_dispatch_join_request", "_handle_request_event",
                  "_segments_to_text", "_web_msg_content_to_text",
                  "_fetch_msg_text", "delete_notice", "_load_seen_flags"):
        code = extract_func(fname)
        exec(compile(ast.Module(body=[ast.parse(code).body[0]], type_ignores=[]),
                     "<extracted>", "exec"), ns)
    exec(extract_assignment("_SEGMENT_PLACEHOLDERS"), ns)
    exec(extract_assignment("JOIN_MODE_RULES"), ns)
    _fetch_pending_requests = ns["_fetch_pending_requests"]
    check_join_requests = ns["check_join_requests"]
    list_essence = ns["list_essence"]
    _request_key = staticmethod(ns["_request_key"])
    _flag_sequence = staticmethod(ns["_flag_sequence"])
    _snowluma_sub_type = staticmethod(ns["_snowluma_sub_type"])
    _classify_group_event = staticmethod(ns["_classify_group_event"])
    _flag_event_type = staticmethod(ns["_flag_event_type"])
    _dispatch_join_request = ns["_dispatch_join_request"]
    _handle_request_event = ns["_handle_request_event"]
    _parse_essence_item = ns["_parse_essence_item"]
    _web_msg_content_to_text = staticmethod(ns["_web_msg_content_to_text"])
    _fetch_msg_text = staticmethod(ns["_fetch_msg_text"])
    delete_notice = ns["delete_notice"]
    _load_seen_flags = ns["_load_seen_flags"]
    _SEGMENT_PLACEHOLDERS = ns["_SEGMENT_PLACEHOLDERS"]

    def __init__(self):
        self._seen_flags = {}
        self.emitted = []
        self.notified = []
        self.join_request_mode = "ask_master"
        self.saved = 0
        self.logged = []
        self.action_calls = []
        self.essence_data = []
        # get_msg 反查用的 client（None = 不可用，list_essence 应跳过反查）
        self.msg_client = None
        # 删公告行为表：action → None(成功) 或 错误消息；缺省按「未知 action」处理
        self.notice_behavior = {}
        # ctx 桩：check_join_requests 走 ctx.adapter_mgr.get_adapter(event.adapter.name)
        adapter = FakeAdapter({"status": "ok", "retcode": 0, "data": [
            {"request_id": 2001, "group_id": 123, "requester_uin": 999,
             "requester_nick": "小红", "message": "拉我", "checked": False,
             "flag": "slreq:1:2001:123:1:0"},
        ]})
        self.ctx = type("Ctx", (), {"adapter_mgr": type(
            "M", (), {"get_adapter": staticmethod(lambda name: adapter)})()})()

    def _get_qq_client(self, event):
        return self.msg_client

    def _save_seen_flags(self):
        self.saved += 1

    async def _emit_group_event(self, adapter_name, adapter, group_id, group_name, text):
        self.emitted.append(text)
        return True

    async def _notify_master(self, adapter, text):
        self.notified.append(text)
        return True

    def _is_admin(self, event):
        return True

    def _log_operation(self, op, operator, target, detail):
        self.logged.append((op, operator, target, detail))

    def _format_time(self, ts):
        return str(ts)

    async def _call_group_action(self, event, action, params, op_name, target="", need_group=True):
        self.action_calls.append(action)
        if action == "get_essence_msg_list":
            return self.essence_data, None, "op"
        if action in ("_del_group_notice", "_delete_group_notice"):
            # 缺省模拟 LLOneBot：不认识 _del_group_notice
            err = self.notice_behavior.get(action, f"Unknown action '{action}'")
            if err:
                return None, f"❌ {op_name}失败: {err}", "op"
            return {}, None, "op"
        return None, f"未知action {action}", "op"


# _fetch_msg_text 内部直接引用 GroupManagerPlugin._segments_to_text ——
# 用 shim 类提供同名 classmethod，保证抽取的真源码能解析到真实实现
class _Shim:
    _SEGMENT_PLACEHOLDERS = Dummy._SEGMENT_PLACEHOLDERS
    _segments_to_text = classmethod(Dummy.ns["_segments_to_text"])
    _flag_event_type = staticmethod(Dummy.ns["_flag_event_type"])


Dummy.ns["GroupManagerPlugin"] = _Shim
Dummy._segments_to_text = _Shim._segments_to_text

PASS, FAIL = 0, []


def check(name, cond, detail=""):
    global PASS
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL.append(name)
        print(f"  ✗ {name}" + (f"  [{detail}]" if detail else ""))


d = Dummy()

print("== A. get_group_system_msg 兼容性 ==")

# A1: NapCat dict 格式
napcat = {"status": "ok", "retcode": 0, "data": {"invited_requests": [], "InvitedRequest": [],
          "join_requests": [
              {"request_id": 1001, "group_id": 123, "requester_uin": 888,
               "requester_nick": "小明", "message": "求带", "actor": 0},
              {"request_id": 1002, "group_id": 123, "requester_uin": 889,
               "requester_nick": "已处理", "message": "", "actor": 555},
          ]}}
pending, err = asyncio.run(d._fetch_pending_requests(FakeAdapter(napcat)))
check("A1 NapCat dict 格式不报错", err is None and pending is not None)
# actor 是邀请人/操作者，不是"已处理"标记 —— 两条都应保留
check("A1 actor 不再误过滤", len(pending) == 2)

# A2: SnowLuma list 格式（本次线上报错的场景）
snow = {"status": "ok", "retcode": 0, "data": [
    {"request_id": 2001, "group_id": 123, "requester_uin": 999, "requester_nick": "小红",
     "message": "拉我", "checked": False, "flag": "slreq:1:2001:123:1:0"},
    {"request_id": 2000, "group_id": 123, "requester_uin": 778, "requester_nick": "已处理",
     "message": "", "checked": True, "flag": "slreq:1:2000:123:1:0"},
]}
pending, err = asyncio.run(d._fetch_pending_requests(FakeAdapter(snow)))
check("A2 SnowLuma list 格式不报错（'list' object has no attribute get 已修）",
      err is None and pending is not None)
check("A2 checked=True 的申请被过滤",
      len(pending) == 1 and str(pending[0]["request_id"]) == "2001")

# A3: SnowLuma 空数组
pending, err = asyncio.run(d._fetch_pending_requests(FakeAdapter({"status": "ok", "retcode": 0, "data": []})))
check("A3 空数组 → 0 条待处理", err is None and pending == [])

# A4: data 为 null（两端都可能出现）
pending, err = asyncio.run(d._fetch_pending_requests(FakeAdapter({"status": "ok", "retcode": 0, "data": None})))
check("A4 data=null → 0 条且不崩", err is None and pending == [])

# A5: 失败响应
pending, err = asyncio.run(d._fetch_pending_requests(FakeAdapter({"status": "failed", "message": "boom"})))
check("A5 失败响应正常返回 err", err == "boom" and pending is None)

# A6: NapCat join_requests 没有 requester_uin → 用 invitor_uin（= user1 = 申请人）
napcat2 = {"status": "ok", "data": {"join_requests": [
    {"request_id": 1101, "group_id": 123, "invitor_uin": 2386319623,
     "requester_nick": "拾雨", "message": "hi", "checked": False, "actor": 0},
], "invited_requests": [
    {"request_id": 1102, "group_id": 456, "invitor_uin": 999,
     "invitor_nick": "bot", "actor": 12345, "checked": False, "message": ""},
]}}
pending, err = asyncio.run(d._fetch_pending_requests(FakeAdapter(napcat2)))
by_id = {str(p["request_id"]): p for p in (pending or [])}
check("A6 NapCat 缺 requester_uin → 用 invitor_uin",
      by_id.get("1101", {}).get("requester_uin") == "2386319623")
check("A6 invited_requests 被忽略（群管不处理自邀）",
      "1102" not in by_id, str(by_id))
check("A6 只保留加群申请", len(by_id) == 1, str(by_id))

# A7: SnowLuma 邀请（requester==invitor）→ invite
snow2 = {"status": "ok", "data": [
    {"request_id": 2101, "group_id": 456, "requester_uin": 12345,
     "requester_nick": "邀请人", "invitor_uin": 12345, "invitor_nick": "邀请人",
     "message": "", "checked": False, "flag": "slreq:1:2101:456:2:0"},
    {"request_id": 2102, "group_id": 123, "requester_uin": 2386319623,
     "requester_nick": "拾雨", "invitor_uin": 0, "invitor_nick": "",
     "message": "hi", "checked": False, "flag": "slreq:1:2102:123:1:0"},
]}
pending, err = asyncio.run(d._fetch_pending_requests(FakeAdapter(snow2)))
by_id = {str(p["request_id"]): p for p in (pending or [])}
check("A7 SnowLuma eventType=2 自邀被忽略", "2101" not in by_id, str(by_id))
check("A7 SnowLuma add 保留", by_id.get("2102", {}).get("_sub_type") == "add")

print("== B. check_join_requests 工具（flag 展示）==")
ev = FakeEvent()
out = asyncio.run(d.check_join_requests(ev))
check("B1 SnowLuma 下查询不崩且展示规范 flag", "slreq:1:2001:123:1:0" in out and "2001" in out)
check("B2 展示用 flag 不再只是 request_id", "request_flag=slreq:" in out)

print("== C. list_essence 兼容性 ==")
d2 = Dummy()
# C1: NapCat/SnowLuma 都是段数组 content
d2.essence_data = [{"sender_nick": "甲", "sender_id": 1, "sender_time": 100,
                    "content": [{"type": "text", "data": {"text": "精华正文"}},
                                {"type": "image", "data": {"url": "http://x"}}]}]
out = asyncio.run(d2.list_essence(FakeEvent(), 10))
check("C1 段数组 content 提取纯文本", "精华正文" in out and "http" not in out)
# C2: 防御性 —— 字符串 content（万一旧版/其他端）也能显示
d2.essence_data = [{"sender_nick": "乙", "sender_id": 2, "sender_time": 100, "content": "老式字符串"}]
out = asyncio.run(d2.list_essence(FakeEvent(), 10))
check("C2 字符串 content 仍正常", "老式字符串" in out)
# C3: content 缺失不崩
d2.essence_data = [{"sender_nick": "丙", "sender_id": 3, "sender_time": 100}]
out = asyncio.run(d2.list_essence(FakeEvent(), 10))
check("C3 content 缺失不崩", "丙" in out)

print("== D. list_essence 四形态正文兼容（v1.2.4 核心修复）==")

# D1: 旧版 SnowLuma 透传 QQ web 原始格式 —— msg_content / sender_uin /
#     add_digest_*，无 message_id（2026-10-08 用户线上命中的真实场景）
D1_ITEM = {"sender_nick": "爱理奈", "sender_uin": "769690776", "sender_time": 1753934607,
           "add_digest_uin": "111", "add_digest_nick": "C7", "add_digest_time": 1753934700,
           "msg_content": [{"msg_type": 1, "text": "网线保住了，下次还测233"}]}
d2.essence_data = [D1_ITEM]
out = asyncio.run(d2.list_essence(FakeEvent(), 10))
check("D1 旧 SnowLuma 透传格式显示正文", "网线保住了，下次还测233" in out)
check("D1 无 message_id 时明确标注", "id=不可用" in out)
check("D1 显示设置人 add_digest_nick", "C7设置" in out)

# D2: 旧 SnowLuma 混合格式：text + image + face
d2.essence_data = [{"sender_nick": "乙", "sender_time": 100, "msg_content": [
    {"msg_type": 1, "text": "看这个"}, {"msg_type": 3, "image_url": "http://x"},
    {"msg_type": 2, "face_index": 14}]}]
out = asyncio.run(d2.list_essence(FakeEvent(), 10))
check("D2 混合内容占位符渲染", "看这个[图片][表情]" in out)

# D3: LLOneBot 形态 —— 只有元数据，无 content/msg_content，有 message_id
#     → get_msg 反查出正文
D3_ITEM = {"sender_id": 769690776, "sender_nick": "爱理奈", "sender_time": 1753934607,
           "operator_id": 111, "operator_nick": "C7", "operator_time": 1753934700,
           "message_id": -12345}
d3 = Dummy()
d3.essence_data = [D3_ITEM]
d3.msg_client = FakeClient({"status": "ok", "data": {
    "time": 1753934607,
    "message": [{"type": "text", "data": {"text": "反查到的正文"}},
                {"type": "image", "data": {"url": "http://y"}}]}})
out = asyncio.run(d3.list_essence(FakeEvent(), 10))
check("D3 LLOneBot 无 content → get_msg 反查正文", "反查到的正文[图片]" in out)
check("D3 输出携带 message_id 供 unset 使用", "id=-12345" in out)
check("D3 get_msg 被调用一次", d3.msg_client.calls == ["get_msg"])

# D4: NapCat 形态 —— content 段数组 + 无 sender_time → 回退 operator_time
d4 = Dummy()
d4.essence_data = [{"sender_nick": "甲", "operator_nick": "C7", "operator_time": 1753934700,
                    "message_id": 777, "content": [{"type": "text", "data": {"text": "hi"}}]}]
out = asyncio.run(d4.list_essence(FakeEvent(), 10))
check("D4 无 sender_time 回退 operator_time", "[1753934700]" in out and "hi" in out)

# D5: 全部获取渠道失败 → 诚实占位，不崩不留白
d5 = Dummy()
d5.essence_data = [{"sender_nick": "丙", "sender_time": 100}]
out = asyncio.run(d5.list_essence(FakeEvent(), 10))
check("D5 无内容显示 [内容不可用]", "[内容不可用]" in out)

# D6: get_msg 反查失败（有 id 但接口报错）→ 占位，不崩
d6 = Dummy()
d6.essence_data = [{"sender_nick": "丁", "sender_time": 100, "message_id": 999}]
d6.msg_client = FakeClient({"status": "failed", "message": "消息不存在"})
out = asyncio.run(d6.list_essence(FakeEvent(), 10))
check("D6 反查失败显示 [内容不可用]", "[内容不可用]" in out)

# D7: 反向验证 —— 旧逻辑（v1.2.3）对 D1/D3 必然空正文（证明 bug 真实存在、探针有效）
def _old_parse(it):
    """v1.2.3 旧解析逻辑的逐字复刻（验证用）"""
    content = it.get("content")
    if isinstance(content, list):
        parts = []
        for seg in content:
            if isinstance(seg, dict) and seg.get("type") == "text":
                parts.append(str((seg.get("data") or {}).get("text") or ""))
        content = "".join(parts)
    elif not isinstance(content, str):
        content = ""
    return content.strip()

check("D7 反向验证：旧逻辑对旧 SnowLuma 格式必然空正文", _old_parse(D1_ITEM) == "")
check("D7 反向验证：旧逻辑对 LLOneBot 格式必然空正文", _old_parse(D3_ITEM) == "")

# D8: data 非数组（协议端异常返回 dict）→ 报错不崩（旧代码 dict 切片直接 KeyError）
d8 = Dummy()
d8.essence_data = {"msg_list": []}
out = asyncio.run(d8.list_essence(FakeEvent(), 10))
check("D8 data 非数组诚实报错不崩", out.startswith("❌") and "格式异常" in out)

print("== E. delete_notice 三端双名兜底 ==")

# E1: NapCat/SnowLuma —— 首选名直接成功，不触发第二次调用
de = Dummy()
de.notice_behavior = {"_del_group_notice": None}
out = asyncio.run(de.delete_notice(FakeEvent(), "nid1"))
check("E1 首选名成功", out.startswith("✅") and de.action_calls == ["_del_group_notice"])

# E2: LLOneBot —— 首选名 Unknown action → 自动换名成功
de2 = Dummy()
de2.notice_behavior = {"_delete_group_notice": None}
out = asyncio.run(de2.delete_notice(FakeEvent(), "nid2"))
check("E2 未知 action 自动换名重试成功", out.startswith("✅")
      and de2.action_calls == ["_del_group_notice", "_delete_group_notice"])

# E3: 真实失败（权限不足）—— 不触发第二次调用，原样报错
de3 = Dummy()
de3.notice_behavior = {"_del_group_notice": "机器人不是群管理员"}
out = asyncio.run(de3.delete_notice(FakeEvent(), "nid3"))
check("E3 权限失败不盲目重试", out.startswith("❌") and de3.action_calls == ["_del_group_notice"])

# E4: 错误措辞大小写/变体（"NOT SUPPORTED"）也能识别换名
de4 = Dummy()
de4.notice_behavior = {"_del_group_notice": "Action NOT SUPPORTED",
                       "_delete_group_notice": None}
out = asyncio.run(de4.delete_notice(FakeEvent(), "nid4"))
check("E4 错误措辞变体识别", out.startswith("✅") and len(de4.action_calls) == 2)

print("== F. _load_seen_flags 类型回归（set() bug）==")

import tempfile
df = Dummy()
bad = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
bad.write("{损坏的json")
bad.close()
df._seen_flags_path = lambda: __import__("pathlib").Path(bad.name)
df._load_seen_flags()
check("F1 JSON 损坏兜底为 dict", isinstance(df._seen_flags, dict))
try:
    df._seen_flags["k"] = None
    check("F2 兜底后可正常赋值（旧 set() 会抛 TypeError）", True)
except TypeError:
    check("F2 兜底后可正常赋值（旧 set() 会抛 TypeError）", False)
check("F3 源码不再出现 set() 兜底", "self._seen_flags = set()" not in SRC)

print("== G. 禁言状态判定（shut_up_timestamp 是截止时间，不是布尔值）==")

import time as _time_mod
ns_g = {"time": _time_mod}
for fname in ("_normalize_ts", "_mute_expiry"):
    _code = extract_func(fname)
    exec(compile(ast.Module(body=[ast.parse(_code).body[0]], type_ignores=[]),
                 "<g>", "exec"), ns_g)
_normalize_ts = ns_g["_normalize_ts"]
_mute_expiry = ns_g["_mute_expiry"]
NOW = 1_764_000_000

check("G1 0 = 未禁言", _mute_expiry(0, NOW) == 0)
check("G2 缺失 = 未禁言", _mute_expiry(None, NOW) == 0)
check("G3 过去的到期时间 = 已解除（旧代码会误报）", _mute_expiry(NOW - 3600, NOW) == 0)
check("G4 未来 = 禁言中", _mute_expiry(NOW + 600, NOW) == NOW + 600)
check("G5 字符串时间戳", _mute_expiry(str(NOW + 600), NOW) == NOW + 600)
check("G6 毫秒时间戳归一化", _mute_expiry((NOW + 600) * 1000, NOW) == NOW + 600)
check("G7 脏数据 = 未禁言", _mute_expiry("abc", NOW) == 0)
check("G8 _normalize_ts 毫秒转秒", _normalize_ts(NOW * 1000) == NOW)
check("G9 源码不再用 shut_up_timestamp > 0 判断",
      "shut_up_timestamp > 0" not in SRC)


print("== H. SnowLuma eventType=22（成员邀请他人）与自邀忽略 ==")

snow3 = {"status": "ok", "data": [
    {"request_id": 2201, "group_id": 188395693, "requester_uin": 111,
     "requester_nick": "拉比", "invitor_uin": 3506046659,
     "invitor_nick": "hliko", "message": "",
     "checked": False, "flag": "slreq:1:2201:188395693:22:0"},
    {"request_id": 2202, "group_id": 188395693, "requester_uin": 222,
     "requester_nick": "拉菲", "invitor_uin": 3506046659,
     "invitor_nick": "hliko", "message": "",
     "checked": False, "flag": "slreq:1:2202:188395693:22:0"},
]}
pending, err = asyncio.run(d._fetch_pending_requests(FakeAdapter(snow3)))
by_id = {str(p["request_id"]): p for p in (pending or [])}
check("H1 22 归加群申请", all(p.get("_sub_type") == "add" for p in pending or []))
check("H2 22 申请人是 requester", by_id.get("2201", {}).get("requester_uin") == "111")
check("H3 22 邀请人是 invitor", by_id.get("2201", {}).get("_inviter_uin") == "3506046659")
check("H4 22 邀请人昵称", by_id.get("2201", {}).get("_inviter_nick") == "hliko")
check("H5 同一邀请人两个申请人都在", {"2201", "2202"} <= set(by_id))

ev22 = {"sub_type": "invite", "user_id": 3506046659, "invited_id": 111,
        "flag": "slreq:1:2201:188395693:22:0"}
sub, uid, inv = d._classify_group_event(ev22, "999")
check("H6 事件 22 → add", sub == "add")
check("H7 事件 22 申请人=invited_id", uid == "111")
check("H8 事件 22 邀请人=user_id", inv == "3506046659")

ev2 = {"sub_type": "invite", "user_id": 12345, "invited_id": 999,
       "flag": "slreq:1:7:600:2:0"}
check("H9 事件 eventType=2 自邀被忽略", d._classify_group_event(ev2, "999") == ("", "", ""))

ev_legacy = {"sub_type": "invite", "user_id": 12345,
             "flag": "invite:600:12345"}
check("H10 旧 invite flag 自邀被忽略",
      d._classify_group_event(ev_legacy, "999") == ("", "", ""))

ev_add = {"sub_type": "add", "user_id": 111, "invitor_id": 3506046659}
sub, uid, inv = d._classify_group_event(ev_add, "999")
check("H11 LLOneBot add 带 invitor_id", (sub, uid, inv) == ("add", "111", "3506046659"))

ev_napcat_invite = {"sub_type": "invite", "user_id": 12345}
check("H12 NapCat 自邀（无 invited_id）被忽略",
      d._classify_group_event(ev_napcat_invite, "999") == ("", "", ""))


# H13/H14：实际通知文案（不是只看字段）
r22 = {
    "group_id": "188395693", "group_name": "绿岛酒吧",
    "requester_uin": "111", "requester_nick": "拉比",
    "message": "", "flag": "slreq:1:2201:188395693:22:0",
    "request_id": "2201", "_sub_type": "add",
    "_inviter_uin": "3506046659", "_inviter_nick": "hliko",
}
d.join_request_mode = "ask_master"
d.emitted.clear()
asyncio.run(d._dispatch_join_request("qq1", object(), r22))
text = d.emitted[-1] if d.emitted else ""
check("H13 通知含申请人 QQ", "111" in text, text)
check("H13 通知含申请人昵称", "拉比" in text, text)
check("H13 通知含邀请人 QQ", "3506046659" in text, text)
check("H13 通知含邀请人昵称", "hliko" in text, text)
check("H13 通知 sub_type=add", "sub_type=add" in text, text)
check("H13 不再写成邀请 bot", "邀请你加入群" not in text, text)
check("H13 不再出现群邀请标题", "系统事件：群邀请" not in text, text)
d.join_request_mode = "notify_only"
d.notified.clear()
asyncio.run(d._dispatch_join_request("qq1", object(), r22))
ntext = d.notified[-1] if d.notified else ""
check("H14 notify_only 含申请人", "申请人：拉比(111)" in ntext, ntext)
check("H14 notify_only 含邀请人", "邀请人：hliko(3506046659)" in ntext, ntext)
d.join_request_mode = "ask_master"


# H15/H16：事件入口（真实 _handle_request_event）——22 入库，自邀静默跳过
class _Client22:
    self_id = "999"
    async def send_action(self, action, params):
        if action == "get_group_info":
            return {"data": {"group_name": "绿岛酒吧"}}
        if action == "get_stranger_info":
            return {"data": {"nickname": f"N{params.get('user_id')}"}}
        return {}

class _Adapter22:
    def __init__(self, client):
        self._client = client
    def get_client(self):
        return self._client

_client22 = _Client22()
_adapter22 = _Adapter22(_client22)
d._fake_adapter = _adapter22
d._get_qq_adapters = lambda: [("qq1", _adapter22)]
_dispatch_calls = []
async def _fake_dispatch(adapter_name, adapter, r):
    _dispatch_calls.append(r)
    return True
d._dispatch_join_request = _fake_dispatch

_ev22 = {
    "post_type": "request", "request_type": "group", "sub_type": "invite",
    "group_id": 188395693, "user_id": 3506046659, "invited_id": 111,
    "comment": "", "flag": "slreq:1:2201:188395693:22:0",
}
asyncio.run(d._handle_request_event(_ev22, _client22))
check("H15 事件 22 入库", len(_dispatch_calls) == 1, str(_dispatch_calls))
if _dispatch_calls:
    r = _dispatch_calls[0]
    check("H15 事件 22 申请人", r.get("requester_uin") == "111", str(r))
    check("H15 事件 22 邀请人", r.get("_inviter_uin") == "3506046659", str(r))
    check("H15 事件 22 申请人昵称", r.get("requester_nick") == "N111", str(r))
    check("H15 事件 22 邀请人昵称", r.get("_inviter_nick") == "N3506046659", str(r))

_dispatch_calls.clear()
_seen_before = len(d._seen_flags)
_ev2 = {
    "post_type": "request", "request_type": "group", "sub_type": "invite",
    "group_id": 700, "user_id": 12345, "invited_id": 999,
    "comment": "", "flag": "slreq:1:7:700:2:0",
}
asyncio.run(d._handle_request_event(_ev2, _client22))
check("H16 自邀不触发通知", len(_dispatch_calls) == 0, str(_dispatch_calls))
check("H16 自邀静默记 seen", len(d._seen_flags) == _seen_before + 1)

print(f"\n{'='*46}\n通过 {PASS} 条" + (f"，失败 {len(FAIL)} 条: {FAIL}" if FAIL else "，全部绿 ✓"))
sys.exit(1 if FAIL else 0)

"""OneBot `request` 事件通道（好友申请 / 加群申请 / 群邀请）。

KiraAI 3.1.2 ~ 3.4.0（含 dev）的 NapCat 客户端只把
`message` / `notice` / `meta_event` 分发给插件：

    core/adapter/src/qq/napcat_client/client.py
        if "post_type" in data:
            if post_type == "message": ...
            elif post_type == "notice": ...
            elif post_type == "meta_event": ...
            else:
                pass          # ← request 在这里被丢掉
            return

协议端本身是实时的（NapCat / LLOneBot / SnowLuma 都发 `request.friend` /
`request.group`），只是框架没转发。本模块补上这条通道，并保证**未来兼容**：

1. **原生优先**：客户端已经有 `request_event()` / `on_request()`（例如未来
   框架按我们提交的 PR 实现），或 `handle_message` 本身已经会分发 request
   （源码里出现 `post_type == "request"`），就直接注册，**不打补丁**。
2. **补丁兜底**：否则给客户端类包一层 `handle_message`，只截
   `post_type=request`；处理完仍然调用原方法 —— 将来框架在
   `handle_message` 里加了原生分发，我们不会把它吞掉。
3. **幂等**：重复调用只装一次；补丁带 `_qqe2_request_hook` 标记，
   不会被二次包装。
4. **可卸载**：插件卸载时反注册处理器，并在安全时还原原方法。

所有来源（原生 / 补丁）最终都汇入同一组 handler，由 `request_center`
按 `(adapter, kind, flag)` 去重，因此"原生 + 补丁"同时存在也不会重复通知。
"""

from __future__ import annotations

import asyncio
import builtins
import inspect
import weakref
from typing import Any, Awaitable, Callable

from core.plugin import logger

# handler(data: dict, client: Any) -> None
RequestHandler = Callable[[dict, Any], Awaitable[None] | None]

# ==================== 跨热重载共享状态 ====================
# 2026-11-29 热更新审计：
# KiraAI 的 `load_plugin_from_dir` 只 pop 入口模块（main.py），
# `qq_core.request_events` 可能仍留在 sys.modules；即使被清掉，
# 旧的 `handle_message` 补丁闭包仍引用旧模块的 `_HANDLERS`。
# 把状态放进 builtins（key 含模块名，天然按插件隔离），
# 新旧模块实例共享同一份 handler / 补丁表 —— 热更新不会残留旧实例。
_STATE_KEY = "__qqe2_request_events_state__:" + __name__


def _get_state() -> dict:
    """取得（或创建）本插件在进程内的共享状态。"""
    state = getattr(builtins, _STATE_KEY, None)
    if not isinstance(state, dict):
        state = {
            "handlers": [],
            "patched": {},   # id(cls) -> (cls, 原 handle_message)
            "native": None,  # WeakKeyDictionary[client, callback]
        }
        setattr(builtins, _STATE_KEY, state)
    return state


_STATE = _get_state()
_HANDLERS: list[RequestHandler] = _STATE["handlers"]
_PATCHED: dict[int, tuple[type, Any]] = _STATE["patched"]
_NATIVE_CLIENTS: Any = _STATE["native"]
if _NATIVE_CLIENTS is None:  # pragma: no cover - 解释器没有 weakref 时退回 dict
    try:
        _NATIVE_CLIENTS = weakref.WeakKeyDictionary()
    except Exception:  # pragma: no cover
        _NATIVE_CLIENTS = {}
    _STATE["native"] = _NATIVE_CLIENTS

# ==================== 处理器注册 ====================


def add_handler(handler: RequestHandler) -> None:
    """注册一个 request 处理器（重复注册只保留一份）。

    热更新但旧实例没走 terminate 时，同一插件类的新实例会顶掉旧实例的
    处理器，避免"旧插件还在后台发通知"的残留。
    """
    owner = getattr(handler, "__self__", None)
    if owner is not None:
        owner_type = type(owner)
        for other in list(_HANDLERS):
            obj = getattr(other, "__self__", None)
            if obj is not None and obj is not owner and type(obj) is owner_type:
                try:
                    _HANDLERS.remove(other)
                except ValueError:
                    pass
    if handler not in _HANDLERS:
        _HANDLERS.append(handler)


def remove_handler(handler: RequestHandler) -> None:
    """反注册处理器（插件卸载/热更新时调用）。"""
    try:
        _HANDLERS.remove(handler)
    except ValueError:
        pass


def handler_count() -> int:
    """当前注册的处理器数量（测试/健康检查用）。"""
    return len(_HANDLERS)


def has_handlers() -> bool:
    return bool(_HANDLERS)


# ==================== 原生能力探测 ====================


def _class_dispatches_requests(cls: type) -> bool:
    """客户端自身的 `handle_message` 是否已经分发 request（源码探测）。

    只在没有 `request_event()` 的情况下作为辅助判断：
    未来框架可能直接在 `handle_message` 里加 `elif post_type == "request"`。
    源码拿不到时返回 False（保守地打补丁；补丁会调用原方法，不会漏事件）。
    """
    fn = getattr(cls, "handle_message", None)
    if not callable(fn):
        return False
    try:
        src = inspect.getsource(fn)
    except (OSError, TypeError):  # pragma: no cover - 动态/编译产物
        return False
    return 'post_type == "request"' in src or "post_type == 'request'" in src


def _make_native_cb(client: Any) -> RequestHandler:
    async def _cb(data: dict) -> None:
        await _dispatch(data, client)

    return _cb


def _register_native(client: Any) -> bool:
    """尝试使用框架原生的 request 注册接口；成功返回 True。"""
    if _NATIVE_CLIENTS is not None:
        try:
            if client in _NATIVE_CLIENTS:
                return True
        except TypeError:  # pragma: no cover - 不可哈希对象
            pass

    # 1) 我们提给上游的 PR 形状：client.request_event() 装饰器
    factory = getattr(client, "request_event", None)
    if callable(factory):
        try:
            cb = _make_native_cb(client)
            factory()(cb)
            _remember_native(client, cb)
            return True
        except Exception as e:  # pragma: no cover - 第三方实现差异
            logger.debug(f"[QQ增强2] request_event() 注册失败: {e}")

    # 2) 另一种常见形状：client.on_request(cb)
    direct = getattr(client, "on_request", None)
    if callable(direct):
        try:
            cb = _make_native_cb(client)
            direct(cb)
            _remember_native(client, cb)
            return True
        except Exception as e:  # pragma: no cover
            logger.debug(f"[QQ增强2] on_request() 注册失败: {e}")

    # 3) 回调表里已经有 request 槽位，且类本身会分发
    callbacks = getattr(client, "event_callbacks", None)
    if isinstance(callbacks, dict) and "request" in callbacks:
        if not _class_dispatches_requests(type(client)):
            return False
        try:
            cb = _make_native_cb(client)
            callbacks["request"].append(cb)
            _remember_native(client, cb)
            return True
        except Exception as e:  # pragma: no cover
            logger.debug(f"[QQ增强2] event_callbacks['request'] 注册失败: {e}")

    return False


def _remember_native(client: Any, cb: RequestHandler) -> None:
    try:
        _NATIVE_CLIENTS[client] = cb  # type: ignore[index]
    except Exception:  # pragma: no cover
        pass


# ==================== 补丁 ====================


async def _dispatch(data: dict, client: Any) -> None:
    """把事件分发给所有处理器。

    处理器必须**立即返回**（重活各自 create_task），否则会堵住 WebSocket
    收包循环。这里仍加 5 秒超时兜底，防止第三方处理器写错。
    """
    for handler in list(_HANDLERS):
        try:
            result = handler(data, client)
            if inspect.isawaitable(result):
                await asyncio.wait_for(result, timeout=5.0)
        except asyncio.TimeoutError:
            logger.warning("[QQ增强2] request 处理器超时（5s），已跳过")
        except Exception as e:
            logger.warning(f"[QQ增强2] request 处理器异常: {type(e).__name__}: {e}")


def _patch_class(cls: type) -> bool:
    """给客户端类补上 request 分发；成功返回 True。"""
    if id(cls) in _PATCHED:
        return True

    original = getattr(cls, "handle_message", None)
    if not callable(original):
        return False

    async def _patched(self: Any, data: dict) -> Any:
        if isinstance(data, dict) and data.get("post_type") == "request":
            await _dispatch(data, self)
            # 继续走原逻辑：当前版本会丢弃 request；未来版本若原生分发，
            # 这里会正常触发原生回调（重复由 request_center 去重）。
            try:
                return await original(self, data)
            except Exception as e:  # pragma: no cover - 未来实现差异
                logger.debug(f"[QQ增强2] 原 handle_message 处理 request 异常: {e}")
                return None
        return await original(self, data)

    _patched._qqe2_request_hook = True  # type: ignore[attr-defined]
    _patched._qqe2_original = original  # type: ignore[attr-defined]
    cls.handle_message = _patched  # type: ignore[method-assign]
    _PATCHED[id(cls)] = (cls, original)
    logger.info(
        f"[QQ增强2] 已为 {getattr(cls, '__name__', cls)} 安装 request 事件钩子"
    )
    return True


def ensure_hook(client: Any) -> str:
    """确保该客户端能收到 request 事件。

    Returns:
        "native"      原生接口可用，已注册；
        "patched"     已安装补丁；
        "unsupported" 客户端没有 handle_message，且无原生接口；
        "none"        client 为空。
    """
    if client is None:
        return "none"
    try:
        if _register_native(client):
            return "native"
    except Exception as e:  # pragma: no cover
        logger.debug(f"[QQ增强2] 原生 request 探测异常: {e}")

    cls = type(client)
    if id(cls) in _PATCHED:
        return "patched"
    if _patch_class(cls):
        return "patched"
    return "unsupported"


def uninstall() -> None:
    """反注册所有处理器，并在安全时还原被我们包过的方法。"""
    _HANDLERS.clear()
    for cls, original in list(_PATCHED.values()):
        current = getattr(cls, "handle_message", None)
        if (
            getattr(current, "_qqe2_request_hook", False)
            and getattr(current, "_qqe2_original", None) is original
        ):
            cls.handle_message = original  # type: ignore[method-assign]
    _PATCHED.clear()
    # 原生路径：把我们的 callback 从客户端回调表里**精确摘掉**。
    # 只 clear 注册表会让旧 callback 留在 event_callbacks 里，热重载后
    # 越挂越多，同一个 request 会被分发多次（虽然 request_center 会去重，
    # 但会浪费 IO 且日志噪音）。
    try:
        for client, callback in list(_NATIVE_CLIENTS.items()):
            callbacks = getattr(client, "event_callbacks", None)
            if not isinstance(callbacks, dict):
                continue
            try:
                callbacks.get("request", []).remove(callback)
            except (ValueError, AttributeError):
                pass
    except Exception:  # pragma: no cover
        pass
    try:
        _NATIVE_CLIENTS.clear()  # type: ignore[union-attr]
    except Exception:  # pragma: no cover
        pass

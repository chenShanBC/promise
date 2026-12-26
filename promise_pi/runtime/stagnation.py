"""最小停滞检测：稳定指纹与连续工具结果窗口。

这里只实现两条确定性规则，不调用模型，也不读写数据库。
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from collections.abc import Mapping


@dataclass(frozen=True)
class ToolStep:
    """用于停滞判断的一条工具结果。"""

    tool_name: str
    args: object
    status: str
    receipt: object
    exit_code: int | None = None


@dataclass(frozen=True)
class StagnationHit:
    """一次停滞命中：规则、稳定签名与窗口大小。"""

    kind: str
    signature: str
    count: int


def _canonical(value) -> str:
    """生成跨进程稳定的规范化 JSON。"""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _digest(value) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return _canonical(value)


def error_signature(tool_name: str, error_text, exit_code: int | None = None) -> str:
    """工具名、脱敏回执文本和可选退出码的稳定指纹。"""
    return _digest(
        {
            "tool_name": _text(tool_name),
            "error_text": _text(error_text),
            "exit_code": exit_code,
        }
    )


def call_signature(tool_name: str, args) -> str:
    """工具名与参数的稳定指纹；参数按规范化 JSON 处理。"""
    return _digest({"tool_name": _text(tool_name), "args": args})


def _as_step(step) -> ToolStep:
    if isinstance(step, ToolStep):
        return step
    if isinstance(step, Mapping):
        return ToolStep(
            tool_name=str(step.get("tool_name", "")),
            args=step.get("args"),
            status=str(step.get("status", "")),
            receipt=step.get("receipt"),
            exit_code=step.get("exit_code"),
        )
    raise TypeError("recent_steps 的元素必须是 ToolStep 或映射")


def check_stagnation(recent_steps, repeat: int = 3) -> StagnationHit | None:
    """检查最近 ``repeat`` 条工具结果；错误规则优先于调用规则。"""
    if isinstance(repeat, bool) or not isinstance(repeat, int) or repeat < 1:
        raise ValueError("repeat 必须是正整数")
    steps = [_as_step(step) for step in recent_steps]
    if len(steps) < repeat:
        return None
    window = steps[-repeat:]

    if all(step.status == "error" for step in window):
        signatures = {
            error_signature(step.tool_name, step.receipt, step.exit_code)
            for step in window
        }
        if len(signatures) == 1:
            return StagnationHit(
                kind="repeat_error",
                signature=next(iter(signatures)),
                count=repeat,
            )

    signatures = {call_signature(step.tool_name, step.args) for step in window}
    if len(signatures) == 1:
        return StagnationHit(
            kind="repeat_call",
            signature=next(iter(signatures)),
            count=repeat,
        )
    return None

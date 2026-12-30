"""CLI 只显示进度，不打印工具参数、原始回执和密钥。"""

import sys
from concurrent.futures import ThreadPoolExecutor

from ..config import model_settings, parse_args, system_prompt
from ..core.messages import ModelRequest, ToolRequest, ToolResult, UserInput
from .redaction import SecretRedactor


def _progress(message):
    if isinstance(message, ModelRequest):
        print(f"[model] Step {message.step}", flush=True)
    elif isinstance(message, ToolRequest):
        print(f"[tool] {message.call.name}", flush=True)
    elif isinstance(message, ToolResult):
        print(f"[tool] {message.name}: {message.status}", flush=True)


def _initialize(args, redact):
    # 只预加载依赖、创建组件。模型请求和工具执行仍由主线程发起。
    from ..core.bootstrap import bootstrap

    prompt = system_prompt(args.cwd, args.permission_mode)
    return bootstrap(args, prompt, model_settings(), redact)


def _read_task():
    while True:
        task = input("promise> ").lstrip("\ufeff").strip()
        if task:
            return task


def _start(args, redact):
    if args.task is not None:
        return args.task, _initialize(args, redact)

    # 主线程接收首条输入，后台只初始化一次。进入对话循环前回收工作线程。
    with ThreadPoolExecutor(max_workers=1) as loader:
        pending = loader.submit(_initialize, args, redact)
        task = _read_task()
        if task == "/exit":
            return task, None
        if not pending.done():
            print("[启动] 正在加载模型和工具，请稍候…", flush=True)
        return task, pending.result()


def main() -> int:
    args = parse_args()
    redact = SecretRedactor()
    code = 0
    try:
        try:
            task, runtime = _start(args, redact)
        except (ImportError, OSError, ValueError, TypeError) as exc:
            print(f"初始化失败（{type(exc).__name__}）", file=sys.stderr)
            return 2
        if runtime is None:
            return 0

        from langsmith import tracing_context

        with tracing_context(enabled=False):
            while task != "/exit":
                result = runtime.run(UserInput(redact.text(task)), _progress)
                code = int(bool(result.error))
                if result.error:
                    print(result.error, file=sys.stderr)
                else:
                    print(f"回答: {result.answer}")
                task = _read_task()
        return 0
    except EOFError:
        return code
    except KeyboardInterrupt:
        print("\n已中断，已执行的修改不会回滚。", file=sys.stderr)
        return 130

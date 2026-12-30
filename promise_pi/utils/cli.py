"""CLI 只显示进度，不打印工具参数、原始回执和密钥。"""

import sys

from langsmith import tracing_context

from ..config import model_settings, parse_args, system_prompt
from ..core.bootstrap import bootstrap
from ..core.messages import ModelRequest, ToolRequest, ToolResult, UserInput
from .redaction import SecretRedactor


def _progress(message):
    if isinstance(message, ModelRequest):
        print(f"[model] Step {message.step}", flush=True)
    elif isinstance(message, ToolRequest):
        print(f"[tool] {message.call.name}", flush=True)
    elif isinstance(message, ToolResult):
        print(f"[tool] {message.name}: {message.status}", flush=True)


def main() -> int:
    args = parse_args()
    redact = SecretRedactor()
    try:
        prompt = system_prompt(args.cwd, args.permission_mode)
        runtime = bootstrap(args, prompt, model_settings(), redact)
    except (OSError, ValueError, TypeError) as exc:
        print(f"初始化失败（{type(exc).__name__}）", file=sys.stderr)
        return 2

    task = args.task
    code = 0
    with tracing_context(enabled=False):
        try:
            while True:
                if task is None:
                    task = input("promise> ").lstrip("\ufeff").strip()
                if task == "/exit":
                    return 0
                if task:
                    result = runtime.run(UserInput(redact.text(task)), _progress)
                    code = int(bool(result.error))
                    if result.error:
                        print(result.error, file=sys.stderr)
                    else:
                        print(f"回答: {result.answer}")
                task = None
        except EOFError:
            return code
        except KeyboardInterrupt:
            print("\n已中断，已执行的修改不会回滚。", file=sys.stderr)
            return 130

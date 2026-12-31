"""Promise CLI 入口。"""

import sys
from concurrent.futures import ThreadPoolExecutor

from ... import __version__
from ...config import model_settings, parse_args, system_prompt
from ...core.event_data import clean
from ...core.messages import UserInput
from ...utils.redaction import SecretRedactor
from .renderer import TerminalRenderer
from .startup import first_task, interactive_size, next_task


def _initialize(args, redact):
    # 只预加载依赖、创建组件。模型请求和工具执行仍由主线程发起。
    from ...core.bootstrap import bootstrap

    prompt = system_prompt(args.cwd, args.permission_mode)
    return bootstrap(args, prompt, model_settings(), redact)


def _read_task(renderer):
    size = interactive_size(renderer)
    if size:
        return next_task(renderer, size)
    while True:
        task = input(renderer.prompt).lstrip("\ufeff").strip()
        if task:
            return task


def _help_text(args):
    """内置命令说明。只读启动参数，不进入 Runtime，也不请求模型。"""
    return "\n".join([
        f"Promise Coding Agent V{__version__} · 内置命令（不调用模型）",
        "",
        "命令",
        "  /help  显示本帮助",
        "  /exit  退出会话，已写入的文件不会回滚",
        "",
        "快捷操作",
        "  Ctrl+C        中断并退出，已执行的修改不会回滚",
        "  Ctrl+D        结束输入（EOF）并退出",
        "  空行          忽略，继续等待下一条输入",
        "  -v/--verbose  启动时添加，显示任务 ID、模型 Step 和工具调用 ID",
        "",
        "权限模式（--permission-mode 启动时选择）",
        "  workspace  默认。list_dir、read、write、edit、glob、grep 限于工作区，并保护 .git、.env 等路径",
        "  full       list_dir、read、write、edit、glob、grep 可按当前系统用户权限访问工作区外",
        "  glob/grep  默认从工作区搜索。full 下可用绝对路径或 ../ 指定其他目录",
        "  shell      两种模式都以当前用户权限从工作区启动，不受工作区或受保护路径限制",
        "",
        "基本使用",
        "  python -m promise_pi [选项] [首条任务]",
        "  在 promise> 提示符下输入任务交给模型执行，完成后可继续追问，会话历史只保存在内存中。",
        "  模型调用次数、总时长和费用没有自动上限；单次 shell 命令默认 30 秒，可用 --command-timeout 调整。",
        "",
        "当前会话",
        f"  工作区      {args.cwd}",
        f"  权限模式    {args.permission_mode}",
        f"  命令超时    {args.command_timeout} 秒",
        f"  调试模式    {'开' if args.verbose else '关'}",
    ])


def _start(args, redact, renderer):
    size = interactive_size(renderer) if args.task is None else None
    if not size:
        renderer.banner(args)
    if args.task is not None:
        return args.task, _initialize(args, redact)

    # 主线程接收首条输入，后台只初始化一次。进入对话循环前回收工作线程。
    with ThreadPoolExecutor(max_workers=1) as loader:
        pending = loader.submit(_initialize, args, redact)
        task = first_task(renderer, args, size) if size else _read_task(renderer)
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
        renderer = TerminalRenderer(verbose=args.verbose)
        try:
            task, runtime = _start(args, redact, renderer)
        except (ImportError, OSError, ValueError, TypeError) as exc:
            print(f"初始化失败（{type(exc).__name__}）", file=sys.stderr)
            return 2
        if runtime is None:
            return 0

        from langsmith import tracing_context

        with tracing_context(enabled=False):
            while task != "/exit":
                if task == "/help":
                    print(_help_text(args))
                else:
                    result = runtime.run(UserInput(redact.text(task)), on_event=renderer.handle)
                    code = int(bool(result.error))
                    if result.error:
                        print(clean(result.error, redact.text), file=sys.stderr)
                    else:
                        renderer.answer(clean(result.answer, redact.text))
                task = _read_task(renderer)
        return 0
    except EOFError:
        return code
    except KeyboardInterrupt:
        print("\n已中断，已执行的修改不会回滚。", file=sys.stderr)
        return 130

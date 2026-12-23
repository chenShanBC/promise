# -m 是 Python 的命令行选项，m 代表 module（模块）。
# python -m promise_pi 让 Python 按名字查找 promise_pi。
# 找到的是一个包，所以 Python 会执行包里的 __main__.py（本文件）。

# .cli 前面的点表示从同一个包的 cli.py 导入 main。
from .cli import main

# main() 先执行并返回整数。SystemExit(code) 是 Python 内置的退出异常类型，这里用它创建一个携带退出码的异常对象。
# raise 会抛出该对象，停止当前执行路径。Python 在退出过程中仍会执行适用的 finally 清理。
# 如果 SystemExit 传播到解释器顶层，进程按该退出码结束，通常不打印异常堆栈。main() 返回 0 时表示正常结束。
raise SystemExit(main())

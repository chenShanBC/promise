# Promise 离线开发包

1. 安装 Windows x64 版 Python 3.12（含 pip 和 venv），确保 py -3.12 或 python 可用。
2. 将整个 ZIP 解压到新的可写目录。双击 scripts\setup.cmd，等待依赖检查和测试完成。脚本会创建 .venv，已有兼容环境会被复用并按锁定版本安装依赖。命令行自动运行可加 --no-pause。
3. 在解压后的项目根目录打开 cmd，运行 .venv\Scripts\python.exe -m promise_pi --help 查看参数。
4. 要使用模型，请自行配置 LLM_API_KEY、LLM_MODEL 和可选的 LLM_BASE_URL，见 [启动说明](promise_pi/README.md)。调用远程模型需要网络。

## 维护发行包

在原 Git 工作树根目录执行。联网补齐依赖时运行 scripts\update-wheels.cmd，已有完整 wheels 时可跳过。运行 py -3.12 scripts\package-offline.py 生成 dist 下的新 ZIP。脚本读取 Git 已跟踪源码、测试和文档的工作区内容，包含未提交修改。另包含脚本 required 清单中明确列出的新增模块和测试。其他新增源码应先纳入 Git。解压使用无需 Git。

requirements-dev.txt 声明开发依赖。requirements-dev.lock 锁定 Windows x64 CPython 3.12 的版本和 wheel 哈希。补包脚本只下载锁定版本。升级依赖时应在干净环境重新解析开发清单、同步更新锁文件，并重新验收解压包。vendor/wheels 和 dist 不入库。

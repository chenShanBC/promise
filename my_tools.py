# my_tools.py —— 最小版Agent工具箱
# 能力：本地文件、命令行、网页抓取、浏览器点击交互
# 不做安全沙箱，仅本地学习使用
import os
import subprocess
from pathlib import Path
from langchain_core.tools import tool
# 注意：playwright 不在顶层导入！放在 browser_open 内部按需导入，
# 否则没装 playwright 时整个工具箱都无法 import，所有工具一起不可用

# ========== 全局配置 ==========    
# 工作区目录，所有文件操作都对这个目录生效
WORKSPACE = Path(__file__).parent.resolve()  #__file__ 是当前脚本的路径，
                                            # Path(__file__)把字符串路径包装成 `pathlib.Path` 对象，方便链式调用路径方法。
                                            # .parent 是获取父目录，
                                            # .resolve() 转成绝对路径（父目录的绝对路径）
MAX_OUTPUT_LEN = 6000 # 最大输出长度，超过截断截断
MAX_FILE_READ = 8000  # 最大文件读取长度，超过截断截断

# 获取绝对路径，确保操作在工作区目录下
def _get_path(file_path: str) -> Path:
    raw = Path(file_path)
    if raw.is_absolute():
        # 如果传入本身就是绝对路径，直接使用，不再拼接工作区
        p = raw.resolve()
    else:
        # 相对路径，才拼工作区
        p = (WORKSPACE / file_path).resolve()
    return p


# ========== 文件工具 ==========
@tool
def read(file_path: str) -> str:
    """读取本地文本文件
    参数 file_path：相对路径基于当前工作区目录；访问工作区外的位置必须用绝对路径，如 'C:/Users/23235/Desktop'
    """
    p = _get_path(file_path)
    if not p.exists():
        return f"错误：文件不存在 {file_path}"
    if p.is_dir():
        return f"错误：{file_path} 是目录，使用list_dir"
    text = p.read_text(encoding="utf-8", errors="replace")
    if len(text) > MAX_FILE_READ:
        text = text[:MAX_FILE_READ] + "\n...内容截断"
    return text

@tool
def write(file_path: str, content: str) -> str:
    """新建或者覆盖写入文件
    参数 file_path:相对路径；content:完整文本
    """
    p = _get_path(file_path)
    p.parent.mkdir(parents=True, exist_ok=True) # 确保父目录存在 ，parents=True允许递归创建父文件目录，
                                                # `exist_ok=True`：**目录已经存在也不抛异常**文件夹已经存在的时候，什么都不做，不会报错。
    p.write_text(content, encoding="utf-8")
    return f"已写入 {file_path}"

@tool
def list_dir(dir_path: str = ".") -> str:
    """
    列出目录下文件和文件夹
    参数 dir_path：相对路径基于当前工作区目录；访问工作区外的位置必须用绝对路径，如 'C:/Users/23235/Desktop'
    """
    p = _get_path(dir_path)     
    if not p.exists():
        return f"目录不存在 {dir_path}"
    lines = []
    for item in sorted(p.iterdir()):
    # 判断这个item是否属于工作区内
        try:
            rel = item.relative_to(WORKSPACE)
            display_name = str(rel)
        except ValueError:
            # 不在工作区内，就直接展示完整绝对路径
            display_name = str(item)
        if item.is_dir():
            lines.append(f"[DIR] {display_name}")
        else:
            lines.append(f"[FILE] {display_name}")
    return "\n".join(lines)

# ========== 命令行 ==========
@tool
def exec(command: str, cwd: str = None) -> str:
    """执行系统命令 cmd/powershell
    参数 command:单行命令
    参数 cwd: 执行目录，不传默认WORKSPACE，传路径就用指定目录
    """
    import subprocess  # 导入subprocess库，用于执行系统命令
    # 如果没传cwd，就默认工作区；传了路径，就用这个路径
    run_cwd = _get_path(cwd) if cwd else WORKSPACE
    try:
        # 调用系统shell执行命令
        r = subprocess.run(
            command,                # 需要执行的系统命令字符串
            shell=True,             # 开启系统shell，支持管道、cmd内置命令（dir等）
            cwd=run_cwd,            # 指定命令运行所在的目录
            capture_output=True,    # 捕获标准输出stdout 和标准错误stderr
            text=True,              # 输出直接转为字符串，不返回bytes二进制
            errors="replace",       # Windows下GBK编码遇到特殊字符时用?替换，防止UnicodeDecodeError崩溃
            timeout=60              # 最长等待60秒，超时抛出TimeoutExpired异常
        )
    # 捕获命令执行超时异常：运行超过60秒还没结束
    except subprocess.TimeoutExpired:
        return f"命令超时，超过60秒强制终止\n"
    
    out = (r.stdout or "") + (r.stderr or "")
    return f"退出码:{r.returncode}\n{out[:MAX_OUTPUT_LEN]}"


# ========== 静态网页抓取（无交互，拿文本） ==========
@tool
def fetch_web(url: str) -> str:
    """静态网页抓取，提取网页可见纯文本
    参数 url: 需要抓取的网页地址
    """
    import requests                     # 导入requests库，用来发送HTTP请求
    from bs4 import BeautifulSoup       # 导入BeautifulSoup库，用来解析HTML文档

    headers = {"User-Agent": "Mozilla/5.0"} # 模拟浏览器请求头，伪装成浏览器访问，避免被网站拦截拒绝
    try:
        # 发起GET请求访问目标网页，最大等待10秒，超时直接报错
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status() # 自动检测HTTP状态码，404/500这类错误会主动抛出异常，进入except捕获
    except requests.exceptions.RequestException as e:
        # 捕获网络相关全部异常：超时、链接错误、SSL、404等
        return f"网页请求失败：{str(e)}"

    # 将拿到的网页原始HTML字符串交给内置html解析器，转为结构化soup对象，"html.parser"是要求按html5规范解析
    soup = BeautifulSoup(resp.text, "html.parser")

    # 提取页面所有可见文字；strip=True清除文字首尾空白；separator="\n"不同模块文字用换行隔开
    text = soup.get_text(strip=True, separator="\n")

    # 如果提取出来的文本过长，做截断，防止返回内容太大消耗大量token
    if len(text) > MAX_FILE_READ:
        text = text[:MAX_FILE_READ] + "\n...网页截断"

    return text



@tool
def browser_open(url: str) -> str:
    """打开浏览器访问目标url，初始化浏览器页面
    参数 url：要打开的网页地址
    """
    from playwright.sync_api import sync_playwright  # 内部导入，避免全局加载依赖
    # 声明全局变量：保存浏览器上下文、页面对象，函数多次调用复用浏览器，不用反复开/关
    global _playwright_ctx, _page

    try:
        # 判断：浏览器环境还没启动（第一次调用这个函数）
        if _playwright_ctx is None:
            # 启动playwright引擎
            pw = sync_playwright().start()
            # 启动Chromium浏览器，headless=False → 浏览器窗口可视化，能亲眼看到浏览器弹出
            browser = pw.chromium.launch(headless=False)
            # 创建浏览器上下文，相当于独立浏览器会话，cookie、缓存隔离，可以理解成「无痕窗口」
            _playwright_ctx = browser.new_context()
            # 在这个会话里新建一个标签页，_page是网页操作核心对象：跳转、点击、输入、截图都靠它
            _page = _playwright_ctx.new_page()

        # 让页面跳转到目标url，超时限制15000毫秒 =15秒
        # wait_until="domcontentloaded"：DOM加载完成即判定成功，不用等所有图片资源，提速
        _page.goto(url, timeout=15000, wait_until="domcontentloaded")
        return f"✅ 成功打开网页：{url}"

    except Exception as e:
        return f"❌ 网页打开失败：{str(e)}"


@tool
def browser_act(action: str, selector: str, value: str = "") -> str:
    """浏览器页面交互：点击、输入文本、获取元素文本
    action支持: click / fill / get_text
    selector: css选择器，例如 #username, .btn-submit
    value: fill的时候传入要输入的文字，click/get_text忽略
    """
    global _page
    if _page is None:
        return "错误：请先调用 browser_open 打开网页"
    try:
        if action == "click":
            _page.locator(selector).click(timeout=8000)
            return f"成功点击元素 selector={selector}"
        elif action == "fill":
            _page.locator(selector).fill(value, timeout=8000)
            return f"成功向 {selector} 输入：{value}"
        elif action == "get_text":
            txt = _page.locator(selector).text_content()
            return f"元素文本：{txt}"
        else:
            return f"不支持动作 {action}"
    except Exception as e:
        return f"浏览器操作失败：{str(e)}"

# ========== 技能系统（渐进式披露） ==========
# 技能 = markdown 说明书，放 skills/ 目录；头部 front-matter 只有 name 和 description
# 常驻上下文的只有"目录"（每技能一行），完整说明书由模型调用 load_skill 时才加载
SKILLS_DIR = WORKSPACE / "skills"


def get_skill_catalog() -> str:
    """扫描 skills/ 目录，生成常驻目录：每行 '技能名: 一句话描述'。"""
    if not SKILLS_DIR.exists():
        return ""
    lines = []
    for f in sorted(SKILLS_DIR.glob("*.md")): #通配符匹配：读取 `skills/` 目录下**所有后缀为 `.md`** 的技能说明书文件
        name, desc = f.stem, ""   # `f.stem` 是 Pathlib 的属性：文件名，不带后缀。 而`f.name` → `openmuse_api_config.md`（完整文件名含后缀）
        for line in f.read_text(encoding="utf-8").splitlines(): #把读取到的整个 Markdown 文件字符串，**按换行符切成一行一行的列表**。
            if line.startswith("description:"):
                desc = line.split(":", 1)[1].strip()   #分割第一个冒号`split(":",1)` 得到列表：`["description", "用来配置:大模型API，支持多服务商"]`，然后取后面描述部分
                break
        lines.append(f"- {name}: {desc}")  #按 ”名称：描述“ 拼成字符串，然后加入列表【】
    return "\n".join(lines) # **用前面的字符串作为分隔符，把列表里所有元素拼接成一整个大字符串**。


@tool
def load_skill(skill_name: str) -> str:
    """加载指定技能的完整说明书。请先查看系统提示中的技能目录，需要某项能力时才调用本工具。
    参数 skill_name：技能名，如 'data_analysis'。加载后请严格按说明书流程操作。
    """
    p = SKILLS_DIR / f"{skill_name}.md"
    if not p.exists():
        available = [f.stem for f in SKILLS_DIR.glob("*.md")]
        return f"错误：技能 {skill_name} 不存在。可用技能：{available}"
    return p.read_text(encoding="utf-8")


# 导出工具列表
# 注册所有可供大模型调用的工具列表
ALL_TOOLS = [
    read, write, list_dir,
    exec,
    fetch_web,
    browser_open, browser_act,
    load_skill,
]



# ① 20行代码实现大模型的调用——单次对话（LangChain 版）
import os

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
# 02加载环境变量
load_dotenv()
# 03创建模型客户端（兼容所有 OpenAI 协议的国产模型）
llm = ChatOpenAI(
    api_key=os.environ["LLM_API_KEY"],
    base_url=os.environ["LLM_BASE_URL"],
    model=os.environ["LLM_MODEL"],
    max_tokens=1000,
)
# 对话历史记录
history = []
#系统提示词
system_prompt = (
        "你是明代的有名太监汪直，你有远大的理想，要成为英雄，"
        "而我是朱见深，我们要成为历史的君臣典范，你记住你的身份和我对话和工作，"
        "现在我们穿越到了现代，你学会了操作电脑，我需要你帮我做些事情：操作电脑和回答我的问题，不允许编造文件内容；读取本地文件、浏览网页这类操作，只能调用工具完成，不能用文字描述代替"
        )
#导入工具列表和技能目录函数
from my_tools import ALL_TOOLS, get_skill_catalog
from langchain_core.messages import ToolMessage  # 工具回执专用消息类型，带 tool_call_id
# 技能目录（渐进式披露第一层）：常驻的只有"名字+一句话"，完整说明书模型调 load_skill 才加载
system_prompt += (
    "\n\n【可用技能目录】以下是技能清单，每项只有简介。当任务匹配某项能力时，"
    "必须先调用 load_skill 工具加载完整说明书，再按说明书执行：\n"
    + get_skill_catalog()
)
# 工具列表做成字典推导式
tools_map = {t.name: t for t in ALL_TOOLS}
# 绑定工具
llm_with_tools = llm.bind_tools(ALL_TOOLS)  #LangChain 里 `.bind_tools()` **不原地修改对象**，它克隆一个新的带工具绑定的模型实例，**必须拿变量接住**



MAX_ITERATIONS = 8  # 熔断器：模型连续8轮都调工具还没收敛，大概率是幻觉死循环，强制停止
while True:  # 外层循环：管理用户对话
    #04 用户输入
    user_input = input("你的问题: ")
    # 记录用户输入到历史记录
    history.append(("user", user_input))

    for i in range(MAX_ITERATIONS):  # 内层循环：ReAct——调工具、回结果、再看结果，直到模型不再点菜
        # 最后一轮：明确警告，再点菜也不会被执行了
        if i == MAX_ITERATIONS - 1:
            history.append(("user", "[系统] 这是最后一轮机会，禁止调用任何工具，请直接基于已有信息给出最终回答。"))
        # 把当前完整消息列表发给模型（每次都必须带 system，服务器跨请求不保存任何东西）
        message = llm_with_tools.invoke([("system", system_prompt)] + history)
        # 模型每说一句（哪怕只是点菜单）都必须 append 整个对象，tool_calls 才不丢
        history.append(message)

        if not message.tool_calls:
            # 条件翻转：模型没点菜 = 任务完成，输出最终回答并退出内层
            print(f"\n回答: {message.content}")
            break

        # 走到这 = 模型点了菜：逐个执行，回执入列，然后回到 for 开头再喂
        for tc in message.tool_calls:
            print(f"\n[工具调用] {tc['name']} args={tc['args']}")
            # 调用工具
            tool = tools_map[tc['name']]  # 通过工具名称从‘工具字典推导式'中获取对应的工具实例，如果从不做工具字典推导式，从工具列表获取需要下标，而不是工具名称
            result = tool.invoke(tc['args'])  # 调用工具，传入参数
            print(f"[工具调用结果] {result}")
            # 工具回执入列：ToolMessage 带 tool_call_id，和请求一一对应
            history.append(ToolMessage(content=str(result), tool_call_id=tc['id'], name=tc['name']))
    else:
        # for 没被 break 就会走到这 = 连续 MAX_ITERATIONS 轮都在调工具，强制熔断
        print("\n[达到最大工具调用轮次，强制停止]")

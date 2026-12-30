from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage

from promise_pi.core.bootstrap import assemble, bootstrap
from promise_pi.core.messages import (
    ModelRequest, ModelResponse, ToolCall, ToolRequest, ToolResult, UserInput,
)
from promise_pi.component_01_agent_loop import AgentLoop
from promise_pi.utils.redaction import SecretRedactor


def test_real_assembly_binds_tools_and_reuses_session(tmp_path):
    args = SimpleNamespace(cwd=tmp_path, permission_mode="workspace", command_timeout=30)
    with patch("promise_pi.component_02_model.model.ChatOpenAI") as client:
        runtime = bootstrap(args, "system", {"model": "offline"}, SecretRedactor())
        bind = client.return_value.bind_tools
        assert {t["function"]["name"] for t in bind.call_args.args[0]} == {
            "read", "write", "edit", "list_dir", "grep", "glob", "shell",
        }
        invoke = bind.return_value.invoke
        invoke.side_effect = [AIMessage(content="first"), AIMessage(content="second")]
        assert runtime.run(UserInput("one"), lambda _: None).answer == "first"
        assert runtime.run(UserInput("two"), lambda _: None).answer == "second"
        assert [m.content for m in invoke.call_args.args[0]] == ["system", "one", "first", "two"]


def test_replacement_handlers_support_nine_steps():
    class FakeModel:
        def handle(self, request: ModelRequest) -> ModelResponse:
            if request.step > 1:
                assert request.history[-1].output == "mock read"
            if request.step == 9:
                return ModelResponse(text="done")
            return ModelResponse(calls=(ToolCall(str(request.step), "read", {}),))

    class FakeTools:
        def handle(self, request: ToolRequest) -> ToolResult:
            return ToolResult(request.call.call_id, request.call.name, "success", "mock read")

    runtime = assemble(AgentLoop("system"), FakeModel(), FakeTools())
    progress = []
    assert runtime.run(UserInput("test"), progress.append).answer == "done"
    assert [type(m) for m in progress] == [
        ModelRequest, ModelResponse, ToolRequest, ToolResult,
    ] * 8 + [ModelRequest, ModelResponse]

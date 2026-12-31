"""旧入口兼容层。实际投递由 core.runtime 负责。"""

from .core.bootstrap import assemble as _assemble, bootstrap as assemble

__all__ = ["Runtime", "assemble"]


class Runtime:
    def __init__(self, loop, model, tools):
        self._runtime = _assemble(loop, model, tools)

    def run(self, user, report=None, *, on_event=None):
        return self._runtime.run(user, report, on_event=on_event)

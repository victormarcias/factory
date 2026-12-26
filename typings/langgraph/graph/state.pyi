"""The part of the graph API that this project uses, with full types."""

from collections.abc import Callable

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command, StateSnapshot

class CompiledStateGraph[S]:
    def invoke(
        self, input: S | Command[str] | None, config: RunnableConfig | None = None
    ) -> object: ...
    def get_state(self, config: RunnableConfig) -> StateSnapshot: ...
    def update_state(
        self,
        config: RunnableConfig,
        values: dict[str, object],
        as_node: str | None = None,
    ) -> RunnableConfig: ...

class StateGraph[S]:
    def __init__(self, state_schema: type[S]) -> None: ...
    def add_node(self, node: str, action: Callable[[S], dict[str, object]]) -> None: ...
    def add_edge(self, start_key: str, end_key: str) -> None: ...
    def add_conditional_edges(self, source: str, path: Callable[[S], str]) -> None: ...
    def compile(
        self, checkpointer: BaseCheckpointSaver[str]
    ) -> CompiledStateGraph[S]: ...

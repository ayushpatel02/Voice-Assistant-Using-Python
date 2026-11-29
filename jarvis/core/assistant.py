"""The Assistant: the single entry point every interface calls.

Builds the brain, skill registry, services, and platform layer from settings,
and exposes one method — :meth:`handle` — that turns user text into a Response.
Interfaces (CLI, voice, web, bot) depend on this; it depends on none of them.
"""

from __future__ import annotations

import asyncio

from ..config.settings import Settings, load_settings
from ..llm.base import LLMProvider
from ..llm.factory import build_llm
from ..platform.base import PlatformController
from ..platform.factory import build_platform
from ..services import Services
from ..skills.base import Context
from ..skills.registry import Registry, build_registry
from .response import Response
from .router import Router
from .session import Session


class Assistant:
    def __init__(
        self,
        settings: Settings,
        llm: LLMProvider,
        registry: Registry,
        services: Services,
        platform: PlatformController,
        router: Router,
    ) -> None:
        self.settings = settings
        self.llm = llm
        self.registry = registry
        self.services = services
        self.platform = platform
        self.router = router

    @classmethod
    def create(
        cls,
        settings: Settings | None = None,
        *,
        allow_power: bool = False,
    ) -> "Assistant":
        settings = settings or load_settings()
        llm = build_llm(settings)
        registry = build_registry(settings)
        services = Services.create(settings)
        platform = build_platform(allow_power=allow_power)
        router = Router(
            llm=llm,
            registry=registry,
            system_prompt=settings.assistant.persona,
            max_iterations=settings.llm.max_tool_iterations,
        )
        return cls(settings, llm, registry, services, platform, router)

    def _context(self, session: Session) -> Context:
        return Context(
            settings=self.settings,
            session=session,
            services=self.services,
            platform=self.platform,
        )

    def handle(self, text: str, session: Session) -> Response:
        return self.router.run(text, session, self._context(session))

    async def ahandle(self, text: str, session: Session) -> Response:
        """Await a turn. Used by the streaming voice backends."""
        return await self.router.arun(text, session, self._context(session))

    async def adispatch_tool(self, name: str, args: dict, session: Session) -> str:
        """Run one skill by name, off the event loop.

        The Voice Agent backend needs this: there the model lives on
        Deepgram's side and asks only for a function's result, so the
        tool-call loop in :class:`~jarvis.core.router.Router` is not involved.
        Context is built here rather than in the backend, so skills keep
        receiving exactly what they receive from every other face.
        """
        return await asyncio.to_thread(
            self.registry.dispatch, name, args, self._context(session)
        )

    def new_session(self, channel: str = "cli") -> Session:
        return Session(channel=channel)

    def shutdown(self) -> None:
        self.services.shutdown()

"""Used AWS CRT IO declarations, following installed public docstrings."""

from threading import Event

class EventLoopGroup:
    shutdown_event: Event
    def __init__(
        self, num_threads: int | None = None, cpu_group: int | None = None
    ) -> None: ...

class HostResolverBase: ...

class DefaultHostResolver(HostResolverBase):
    def __init__(
        self, event_loop_group: EventLoopGroup, max_hosts: int = 16
    ) -> None: ...

class ClientBootstrap:
    shutdown_event: Event
    def __init__(
        self, event_loop_group: EventLoopGroup, host_resolver: HostResolverBase
    ) -> None: ...

class SocketOptions: ...

class TlsContextOptions:
    def __init__(self) -> None: ...
    def override_default_trust_store(self, rootca_buffer: bytes) -> None: ...

class ClientTlsContext:
    def __init__(self, options: TlsContextOptions) -> None: ...

class InputStream: ...
